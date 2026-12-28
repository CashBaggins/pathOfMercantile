"""Actual v1 collision fixture plus offline examples for ARCHIVE_REVISIONS.md.

The wire proposal below is test data only. No service, new sender or database upgrade.
"""
from contextlib import closing
import csv
import gzip
import io
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import archive_export
import archive_sync
from archive_wire import digest, encode, record, save
from campaign_gold import initialize
from gold_sessions import Session, iso


def packet(blob):
    return list(map(tuple, csv.reader(io.StringIO(gzip.decompress(blob).decode()))))


def project(archive, key):
    """One original and successive complete revisions. Never order by delivery."""
    current = archive.get(key)
    if current is None:
        return None
    league, _, interval = key
    number = 1
    while True:
        nxt = archive.get(
            (league, "state_revision", json.dumps([json.loads(interval), number]))
        )
        if not nxt:
            break
        revision = json.loads(nxt[4])
        if revision["parent"] != digest(encode(current)):
            raise ValueError("Parent mismatch")
        current = tuple(revision["row"])
        if current[:3] != key or current[3] != archive[key][3]:
            raise ValueError("Different interval")
        number += 1
    return current


def receive(archive, rows):
    """Model only the immutable-key check and packet atomicity of nas/import.sql."""
    new = {}
    for row in rows:
        key = row[:3]
        existing = archive.get(key, new.get(key))
        if existing and (
            existing[3] != row[3] or json.loads(existing[4]) != json.loads(row[4])
        ):
            raise ValueError("Conflicting record key")
        new[key] = row
    archive.update(new)


class StateRevisions(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        db = self.enterContext(
            closing(sqlite3.connect(self.root / "observations.sqlite3"))
        )
        initialize(db)
        session = Session(db, 100)
        area = SimpleNamespace(code="Test", scene="Atlas", level=1)
        copy = dict(
            kind="device_copy",
            session=session.id,
            player="P",
            id="one",
            utc=iso(101),
            at=iso(101),
            source_tick=101,
            item=dict(kind="waystone", name="Fixture", tier=1),
        )
        session.update(
            101, "foreground", "visible", area, trace=dict(watch="P", device_v1=[copy])
        )
        self.before = list(archive_export.records(self.root, "Fixture"))
        session.retain_arrivals(
            "device_v1",
            [dict(copy, id="two", utc=iso(101.25), at=iso(101.25))],
            cutoff=101.5,
        )
        self.assertTrue(session.finish())
        self.after = list(archive_export.records(self.root, "Fixture"))
        (self.base,) = (
            r for r in self.before if r[1] == "state" and json.loads(r[4]).get("trace")
        )
        (self.child,) = (r for r in self.after if r[:3] == self.base[:3])
        (self.closed,) = (r for r in self.after if r[1] == "session")
        self.db = self.enterContext(closing(sqlite3.connect(":memory:")))
        archive_sync.initialize(self.db)

    def test_v1_key_collision_and_real_queue_isolation(self):
        self.assertEqual(self.base[:4], self.child[:4])
        self.assertNotEqual(self.base[4], self.child[4])
        archive = {}
        receive(archive, self.before)
        # Baseline packed both fresh rows together. Either order fails.
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            receive(archive, [self.closed, self.child])
        self.assertNotIn(self.closed[:3], archive)
        self.assertEqual(archive[self.base[:3]], self.base)

        # Candidate preserves the existing packet and separates the correction.
        self.assertEqual(archive_sync.enqueue(self.db, self.before), len(self.before))
        self.assertEqual(archive_sync.enqueue(self.db, self.after), 2)
        self.assertEqual(archive_sync.enqueue(self.db, self.after), 0)
        self.deliver_except_conflict(archive, self.child, len(self.before) + 1)
        self.assertEqual(archive[self.base[:3]], self.base)

    def test_ordinary_packets_remain_bounded_and_one_terminal_failure_is_local(self):
        for stream in (
            "device_v1",
            "inventory_v1",
            "inventory_probe_v1",
            "npc_offers_v1",
        ):
            data = json.loads(self.child[4])
            data["trace"] = {stream: data["trace"]["device_v1"]}
            terminal = (*self.child[:4], json.dumps(data))
            ordinary = [self.base] * 4001
            batches = list(archive_sync._packets([*ordinary, terminal, self.closed]))
            self.assertIn([terminal], batches)
            self.assertLessEqual(max(map(len, batches)), 4000)
            self.assertEqual(
                [r for batch in batches for r in batch],
                [*ordinary, terminal, self.closed],
            )

    def revision(self, parent=None, row=None):
        return record(
            self.base[0],
            "state_revision",
            [json.loads(self.base[2]), 1],
            self.child[3],
            dict(parent=parent or digest(encode(self.base)), row=row or self.child),
        )

    def test_proposed_revision_can_arrive_first_or_last_and_repeat(self):
        key = self.base[:3]
        revision = self.revision()
        for rows in ((revision, self.base), (self.base, revision)):
            archive = {}
            for row in rows:
                receive(archive, [row])
                receive(archive, [row])
                if len(archive) == 1:
                    self.assertEqual(project(archive, key), archive.get(key))
            self.assertEqual(archive[key], self.base)
            self.assertEqual(len(archive), 2)
            current = project(archive, key)
            self.assertEqual(current, self.child)
            self.assertEqual(
                [e["id"] for e in json.loads(current[4])["trace"]["device_v1"]],
                ["one", "two"],
            )

    def test_proposed_isolation_conflict_has_no_receipt_but_session_commits(self):
        archive = {}
        receive(archive, [self.base, self.revision()])
        conflict = self.revision(row=self.base)
        for row in (conflict, self.closed):
            archive_sync.enqueue(self.db, [row])
        self.deliver_except_conflict(archive, conflict, 1)
        self.assertEqual(project(archive, self.base[:3]), self.child)

    def deliver_except_conflict(self, archive, conflict, expected):
        remote = self.root / "fixture"
        archive_sync.deliver(self.db, remote)
        for path in (remote / "desktop").glob("*.csv.gz"):
            rows = packet(path.read_bytes())
            if conflict in rows:
                with self.assertRaisesRegex(ValueError, "Conflicting"):
                    receive(archive, rows)
                continue
            receive(archive, rows)
            key = digest(path.read_bytes())
            save(
                remote / "results" / "acks" / (key + ".json"),
                dict(digest=key, committed="fixture"),
            )
        self.assertEqual(archive_sync.deliver(self.db, remote), expected)
        self.assertEqual(archive[self.closed[:3]], self.closed)
        (pending,) = self.db.execute("SELECT content FROM pending").fetchall()
        self.assertEqual(packet(pending[0]), [conflict])

    def test_proposed_wrong_parent_and_unrelated_state_never_replace_evidence(self):
        for variant in (self.revision(parent="wrong"), self.revision(row=self.closed)):
            archive = {}
            receive(archive, [variant, self.base])
            with self.assertRaises(ValueError):
                project(archive, self.base[:3])
            self.assertEqual(archive[self.base[:3]], self.base)
            self.assertEqual(archive[variant[:3]], variant)
