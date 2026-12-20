"""Exercise revision capture, the existing delivery queue, and isolated replay."""
import base64
from datetime import timedelta
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import archive_sync as sync
import archive_wire as wire
import campaign_gold
from nas.automation import maintenance
import review_archive as archive
import review_audit
import session_review
from test_historical_analysis import change


class TestReviewArchive(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.remote = self.root / "remote"
        self.desktop = self.remote / "desktop"
        self.desktop.mkdir(parents=True)
        self.queue = sqlite3.connect(":memory:")
        self.addCleanup(self.queue.close)
        sync.initialize(self.queue)
        self.sid = "a" * 32
        self.db = sqlite3.connect(self.root / "observations.sqlite3")
        self.addCleanup(self.db.close)
        campaign_gold.initialize(self.db)
        with self.db:
            self.db.execute("insert into gold_sessions values(?,100,200,200,NULL)", (self.sid,))
        self.folder = self.root / "live/reviews"
        self.notes = self.folder / (self.sid + ".history.json")
        self.evidence = self.folder / (self.sid + ".evidence.json")
        wire.save(self.notes, dict(session_id=self.sid, context=[]))
        wire.save(self.evidence, [])
        self.page = session_review.write_review(self.db, self.root, self.sid)
        self.status = {"errors": {}}

    def capture(self, reconcile=False):
        return archive.capture(self.queue, self.root, "Test", self.status, reconcile)

    def packets(self):
        return self.queue.execute("select digest,content from pending order by created").fetchall()

    def test_migration_gate_does_not_block_ordinary_rows(self):
        self.assertEqual(self.capture(), 1)
        key, blob = self.packets()[0]
        self.assertEqual(self.capture(), 0)
        sync.enqueue(self.queue, [wire.record("Test", "state", "s", wire.now().isoformat(), {})])
        sync.deliver(self.queue, self.remote)
        self.assertEqual((self.desktop / (key + ".csv.gz.review")).read_bytes(), blob)
        self.assertEqual(len(list(self.desktop.glob("*.csv.gz"))), 1)
        wire.save(self.remote / "results/review-schema.json", dict(version=1))
        sync.deliver(self.queue, self.remote)
        path = self.desktop / (key + ".csv.gz")
        self.assertEqual(maintenance.unpack(path, "Test")[0], key)
        self.assertFalse(list(self.desktop.glob("*.review")))
        wire.save(self.remote / "results/acks" / (key + ".json"), dict(digest=key, committed="yes"))
        self.assertGreater(sync.deliver(self.queue, self.remote), 0)
        self.assertEqual(len(self.packets()), 1)
        self.assertEqual(self.capture(True), 0)
        self.assertIn((key, blob), self.packets())

    def test_revisions_roundtrip_including_reversion_and_old_notes(self):
        first = self.page.read_bytes()
        old = self.notes.read_bytes()
        self.assertEqual(self.capture(), 1)
        wire.save(
            self.notes,
            dict(session_id=self.sid, context=[dict(a=110, b=150, label="Rest", exclude=True)]),
        )
        self.assertEqual(self.capture(), 1)
        self.notes.write_bytes(old)
        self.assertEqual(self.capture(), 1)
        self.assertEqual(self.capture(), 0)
        versions = list(archive.revisions(r for _, b in self.packets() for r in archive.unpack_rows(b)))
        self.assertEqual(len(versions), 3)
        self.assertEqual(archive.extract(*versions[1])["model"]["history"]["notes"][0]["label"], "Rest")
        path = archive.restore(archive.extract(*versions[0]), self.root / "restored")
        self.assertEqual(path.read_bytes(), first)
        self.assertEqual((path.parent / self.notes.name).read_bytes(), old)
        self.assertEqual((path.parent / self.evidence.name).read_bytes(), b"[]")
        with self.assertRaises(FileExistsError):
            archive.restore(archive.extract(*versions[0]), self.folder)

    def test_open_or_broken_session_never_displaces_good_revision(self):
        self.assertEqual(self.capture(), 1)
        self.notes.write_text('{"session_id":"wrong"}')
        self.assertEqual(self.capture(), 0)
        self.assertTrue(self.status["errors"])
        self.assertEqual(len(self.packets()), 1)
        self.status["errors"].clear()
        with self.db:
            self.db.execute("update gold_sessions set ended=NULL")
        self.assertEqual(self.capture(), 0)
        self.assertFalse(self.status["errors"])

    def test_missing_reordered_duplicate_or_damaged_fragments(self):
        with patch.object(archive, "CHUNK", 120):
            self.assertEqual(self.capture(), 1)
        rows = list(archive.unpack_rows(self.packets()[0][1]))
        self.assertGreater(len(rows), 2)
        for bad in (rows[1:], rows + rows[:1]):
            with self.assertRaises(ValueError):
                list(archive.revisions(bad))
        key, parts = next(archive.revisions(reversed(rows)))
        self.assertEqual(archive.extract(key, parts)["session"], self.sid)
        parts[1]["body"] = "AAAA"
        with self.assertRaises((OSError, ValueError, EOFError)):
            archive.extract(key, parts)

    def test_audit_refresh_on_new_version_only(self):
        out = self.root / "audit.md"
        self.assertFalse(review_audit.refresh(self.queue, out))
        self.assertEqual(self.capture(), 1)
        self.assertTrue(review_audit.refresh(self.queue, out))
        old = out.read_bytes()
        self.assertFalse(review_audit.refresh(self.queue, out))
        self.notes.unlink()
        self.assertEqual(self.capture(), 1)
        self.assertTrue(review_audit.refresh(self.queue, out))
        self.assertNotEqual(out.read_bytes(), old)
        self.assertEqual(out.read_text(encoding="utf8").count("## "), 2)
        self.queue.execute("UPDATE review_revisions SET content=x'00'")
        out.unlink()
        with self.assertRaises(ValueError):
            review_audit.refresh(self.queue, out)

    def test_daily_dump_distinguishes_lag_from_missing_or_corrupt_reviews(self):
        self.assertEqual(self.capture(), 1)
        _, blob = self.packets()[0]
        self.queue.execute("DELETE FROM pending")
        path = self.root / "auto-2025-01-01.dump"

        def snapshot(contents, when):
            path.write_bytes(contents)
            wire.save(
                self.root / "index.json",
                dict(
                    latest=path.name,
                    dumps={path.name: dict(digest=wire.digest(contents), created=when.isoformat())},
                ),
            )

        def verify():
            return archive.verify_backup(self.queue, self.root, "Test")

        snapshot(b"old", wire.now() - timedelta(days=1))
        with patch.object(archive, "dump_rows", return_value=[]) as rows:
            self.assertEqual(verify(), dict(verified=0, waiting=1))
            self.assertEqual(verify(), dict(verified=0, waiting=1))
            self.assertEqual(rows.call_count, 1)
            snapshot(b"missing", wire.now() + timedelta(days=1))
            with self.assertRaisesRegex(ValueError, "missing"):
                verify()
        snapshot(b"current", wire.now() + timedelta(days=2))
        path.write_bytes(b"damaged")
        with self.assertRaisesRegex(ValueError, "checksum"):
            verify()
        path.write_bytes(b"current")
        with patch.object(archive, "dump_rows", return_value=archive.unpack_rows(blob)):
            self.assertEqual(verify(), dict(verified=1, waiting=0))


class AuditTests(unittest.TestCase):
    def sample(self, parts, path=None, vendor=True):
        note = dict(seq=10, basis="Independent video", parts=parts)
        if path is not None:
            note["balance_path"] = path
        payload = wire.encode({"annotations": [note] if parts else []})
        return dict(
            model=dict(
                changes=[change(30, kind="town", panels=["vendor"] if vendor else [])],
                states=[dict(a=9.1, b=9.6, focus="foreground", wallet="unreadable")],
                readings=2,
                opening=100,
                closing=130,
            ),
            notes={"history.json": base64.b64encode(payload).decode()},
        )

    def test_money_and_timing_are_separate_from_evidence(self):
        b = self.sample({"Vendor receipts": 30}, [100, 110, 130])
        [row] = review_audit.audit(b)
        self.assertEqual(row["status"], "Same source")
        self.assertEqual(row["steps"], 2)
        self.assertEqual(row["net"], 30)
        self.assertAlmostEqual(row["unreadable"], 0.5)
        b["model"]["opening"] = 101
        with self.assertRaises(ValueError):
            review_audit.audit(b)

    def test_review_never_drives_predictions(self):
        for parts, expected in [
            ({"Rewards": 30}, "Source conflict"),
            ({"Other gains": 30}, "Source unresolved in review"),
            ({"Vendor receipts": 50, "Campaign map": -20}, "Offset within one reading"),
            ({}, "No review"),
        ]:
            [row] = review_audit.audit(self.sample(parts))
            self.assertEqual(row["automatic"], "Vendor receipts")
            self.assertEqual(row["status"], expected)
        [row] = review_audit.audit(self.sample({"Rewards": 30}, vendor=False))
        self.assertEqual(row["status"], "No automatic source")

    def test_anchors_must_agree_with_wallet(self):
        for path in [[], [100, 129], [100, False, 130], [101, 130], [100, 100, 130], [100, -1, 130]]:
            with self.assertRaises(ValueError):
                review_audit.audit(self.sample({"Vendor receipts": 30}, path))
