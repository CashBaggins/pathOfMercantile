"""Small private fixtures only. No scheduled job, network, UI or live journal."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import archive_progress
import archive_sync
from archive_progress import CopyProgress, Progress
from archive_wire import digest, read, save
import execution_archive as journal
import wealth


class Recovery(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.profile = self.root / "test"
        self.local = self.root / "local"
        self.remote = self.root / "offline"
        self.ledger = self.local / "execution-backup.json"
        self.path = journal.folder(self.profile) / "journal.sqlite3"
        self.path.parent.mkdir(parents=True)
        self.db = self.enterContext(closing(sqlite3.connect(self.path, timeout=0)))
        self.db.executescript(
            """
            PRAGMA page_size=4096;
            PRAGMA journal_mode=WAL;
            PRAGMA application_id=0x45455831;
            CREATE TABLE attempts(id TEXT PRIMARY KEY);
            CREATE TABLE readings(body BLOB);
            CREATE TABLE links(val);
            CREATE TABLE changes(val);
            CREATE TABLE decisions(val);
            CREATE TABLE claims(val);
            CREATE TABLE runs(started,stopped);
            INSERT INTO attempts VALUES('A');
            INSERT INTO readings VALUES(zeroblob(1600000));
            INSERT INTO runs VALUES(1,NULL);
        """
        )
        self.state = dict(started="test")
        self.progress = Progress(self.local, self.state)

    def backup(self):
        return journal.backup(
            self.profile, self.remote, self.local, progress=self.progress
        )

    def stats(self):
        return self.state["copies"]["execution_snapshot"]

    def test_writer_during_backup_preserves_snapshot_then_catches_up_close(self):
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        original = CopyProgress.__call__
        checkpoints = []

        def advance(monitor, *args):
            original(monitor, *args)
            if monitor.stats["steps"] == 2:
                with self.db:
                    self.db.execute("INSERT INTO changes VALUES(1)")
                    self.db.execute("UPDATE runs SET stopped=2")
                checkpoints.append(
                    self.db.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
                )

        def transfer(*args, **kwargs):
            checkpoints.append(
                self.db.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
            )
            return restore(*args, **kwargs)

        restore = journal.restore_check
        with patch.object(CopyProgress, "__call__", advance), patch.object(
            journal, "restore_check", transfer
        ):
            current = self.backup()
        self.assertIsNone(current["closed"])
        self.assertEqual(current["signature"][3], 0)
        self.assertTrue(self.stats()["pinned"])
        self.assertEqual(self.stats()["regressions"], 0)
        self.assertGreater(checkpoints[0][1], checkpoints[0][2])
        self.assertEqual(checkpoints[1][1], checkpoints[1][2])
        final = self.backup()
        self.assertEqual((final["closed"], final["signature"][3]), (2, 1))
        restored = self.root / "restored"
        journal.restore_check(
            Path(final["folder"]) / final["file"], restored, final["sha256"]
        )
        with closing(sqlite3.connect(restored)) as check:
            self.assertEqual(check.execute("SELECT stopped FROM runs").fetchone(), (2,))
        self.assertEqual(self.backup()["state"], "unchanged")

    def test_non_wal_is_unpinned_and_reports_recopy_without_busy(self):
        self.assertEqual(
            self.db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete"
        )
        original = CopyProgress.__call__

        def advance(monitor, *args):
            original(monitor, *args)
            if monitor.stats["steps"] == 2:
                with self.db:
                    self.db.execute("UPDATE runs SET stopped=2")

        with patch.object(CopyProgress, "__call__", advance):
            self.assertEqual(self.backup()["closed"], 2)
        stats = self.stats()
        self.assertFalse(stats["pinned"])
        self.assertEqual(
            (stats["regressions"], stats["busy"], stats["locked"]), (1, 0, 0)
        )

    def test_physical_growth_defers_and_releases(self):
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        original = CopyProgress.__call__

        def pressure(monitor, *args):
            original(monitor, *args)
            if monitor.stats["steps"] == 1:
                with self.db:
                    self.db.execute("INSERT INTO changes VALUES(2)")

        with patch.object(CopyProgress, "__call__", pressure), patch.object(
            journal, "MAX_WAL_GROWTH", 1
        ):
            with self.assertRaisesRegex(TimeoutError, "WAL growth"):
                self.backup()
        self.assertEqual(self.stats()["limit"], "wal_growth")
        self.assertFalse(self.ledger.exists())
        self.assertFalse(self.remote.exists())
        self.assertEqual(
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone(), (0, 0, 0)
        )
        self.assertEqual(self.backup()["signature"][3], 1)

    def test_actual_exclusive_lock_and_known_locked_callback(self):
        lock = self.enterContext(closing(sqlite3.connect(self.root / "blocked")))
        lock.execute("CREATE TABLE test(id)")
        source = self.enterContext(
            closing(sqlite3.connect(self.root / "blocked", timeout=0))
        )
        target = self.enterContext(closing(sqlite3.connect(":memory:")))
        lock.execute("BEGIN EXCLUSIVE")
        monitor = CopyProgress("isolated")

        def unlock(*args):
            monitor(*args)
            lock.rollback()

        source.backup(target, progress=unlock, sleep=0.001)
        self.assertEqual(monitor.stats["busy"], 1)
        self.assertTrue(monitor.stats["done"])
        self.assertEqual(monitor.stats["regressions"], 0)
        separate = CopyProgress("synthetic")
        separate(sqlite3.SQLITE_LOCKED, 0, 0)
        self.assertEqual((separate.stats["busy"], separate.stats["locked"]), (0, 1))

    def test_deadline_on_done_still_requires_verification(self):
        # Force a one-step backup. A zero time budget simulates DONE arriving late.
        self.db.execute("DELETE FROM readings")
        self.db.commit()
        self.db.execute("VACUUM")
        with patch.object(journal, "COPY_SECONDS", 0):
            with patch.object(
                journal, "restore_check", side_effect=ValueError("corrupt")
            ):
                with self.assertRaisesRegex(ValueError, "corrupt"):
                    self.backup()
            self.assertTrue(self.stats()["late_done"])
            self.assertFalse(self.ledger.exists())
            self.assertFalse(list(self.remote.rglob("*.gz")))
            self.assertEqual(self.backup()["state"], "verified")
            self.assertTrue(self.stats()["late_done"])

    def test_delivery_survives_timeout_and_previous_verified_point_survives_retry(self):
        old = self.backup()
        old_file = Path(old["folder"]) / old["file"]
        previous = digest(old_file.read_bytes())
        with self.db:
            self.db.execute("UPDATE runs SET stopped=2")
        config = dict(league="Test", start_utc="2000-01-01T00:00:00Z")
        save(self.profile / "league.json", config)
        save(self.profile / "my_currency.json", {"Chaos Orb": 1})
        wealth.record(self.profile, {"Chaos Orb": 1}, "Reference")
        save(self.remote / "active.json", dict(profile=config))
        with closing(sqlite3.connect(self.profile / "observations.sqlite3")) as db:
            db.execute("CREATE TABLE wallet(id INTEGER, observed_utc TEXT)")

        def cycle():
            return archive_sync.sync(
                self.profile, self.local, self.remote, self.root / "absent"
            )

        with patch.object(journal, "COPY_SECONDS", 0):
            first = cycle()
            self.assertEqual(set(first["errors"]), {"execution"})
            self.assertIn("deadline", first["errors"]["execution"])
            self.assertIsNone(first["execution"])
            stats = first["copies"]["execution_snapshot"]
            self.assertEqual(
                (stats["limit"], stats["busy"], stats["done"]), ("time", 0, False)
            )
            self.assertEqual(first["previous_execution_checked"], old["checked"])
            self.assertEqual(read(self.ledger), old)
            self.assertEqual(read(self.local / "progress.json")["phase"], "finished")
            self.assertIn("character", first["stages"])
            self.assertGreater(first["pending"], 0)
            (packet,) = (self.remote / "desktop").glob("*.csv.gz")
            key = digest(packet.read_bytes())
            ack = self.remote / "results" / "acks" / (key + ".json")
            save(ack, dict(digest="wrong", committed="fixture"))
            self.assertEqual(cycle()["pending"], first["pending"])
            save(ack, dict(digest=key, committed="fixture"))
            last = cycle()
            self.assertEqual(last["acknowledged"], first["pending"])
            self.assertEqual(last["pending"], 0)
            self.assertIn("execution", last["errors"])
        self.assertEqual(digest(old_file.read_bytes()), previous)
        self.assertEqual(read(self.ledger), old)
        result = cycle()
        self.assertEqual(result["errors"], {})
        self.assertEqual(result["execution"]["closed"], 2)
        self.assertNotEqual(result["execution"]["file"], old["file"])
        self.assertTrue(old_file.exists())
        self.assertEqual(cycle()["execution"]["state"], "unchanged")

    def test_interrupted_stage_and_diagnostic_failure_do_not_claim_verification(self):
        with self.assertRaises(KeyboardInterrupt), patch.object(
            journal, "restore_check", side_effect=KeyboardInterrupt
        ):
            self.backup()
        self.assertFalse(self.ledger.exists())
        self.assertEqual(
            read(self.local / "progress.json")["phase"], "execution_verify"
        )
        self.state = dict(started="retry")
        self.progress = Progress(self.local, self.state)
        self.assertEqual(self.state["previous_unfinished"]["phase"], "execution_verify")
        with patch.object(archive_progress, "save", side_effect=PermissionError):
            self.assertEqual(self.backup()["state"], "verified")
        self.assertIn("diagnostics", self.state)
        self.assertTrue(read(self.ledger)["sha256"])
