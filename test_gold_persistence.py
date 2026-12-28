"""Real, independent SQLite connections. No screen, game, live database or event handles."""
from contextlib import closing, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sqlite3
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import campaign_gold as gold
import gold_persistence as gp
from gold_sessions import Session, iso
import inventory_value
import trade_gold


class Persistence(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(StringIO()))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "observations.sqlite3"
        self.enterContext(patch.object(gold, "DB", self.path))
        self.db = self.connect()
        gold.initialize(self.db)
        self.other = self.connect()
        self.zone = SimpleNamespace(code="MapA", scene="Field", level=75)
        self.session = Session(self.db, 100)
        self.ledger = gold.Ledger(self.db, self.session.id, recorder=self.session)
        self.addCleanup(self.release)

    def release(self):
        self.other.rollback()
        if self.session.writer.spool:
            self.session.writer.spool.close()

    def connect(self):
        return self.enterContext(closing(sqlite3.connect(self.path, timeout=.02)))

    def reader(self):
        self.other.execute("BEGIN")
        self.other.execute("SELECT count(*) FROM gold_states").fetchone()

    def tick(self, at, value=None, trace=None, *, ledger=None, session=None):
        ledger = ledger or self.ledger
        session = session or self.session
        previous = ledger.previous
        for _ in range(3):
            read = ledger.sample(value, (self.zone.code, self.zone.scene, 1), iso(at))
        ok = session.update(at, "foreground", "hidden" if value is None else "visible",
                            self.zone, read, trace=trace)
        if not ok:
            ledger.previous = previous
            ledger.interrupt()
        return ok

    def status(self):
        return json.loads(gp.health(self.path).read_bytes())

    def events(self):
        return self.db.execute(
            "SELECT observed_utc,balance,net,visibility FROM wallet ORDER BY rowid"
        ).fetchall()

    def session_row(self):
        return self.db.execute(
            "SELECT start,seen,ended,last_read FROM gold_sessions WHERE id=?", (self.session.id,)
        ).fetchone()

    def test_commit_lock_on_periodic_checkpoint_and_again_on_finish(self):
        self.tick(100)
        self.reader()
        before = time.monotonic()
        self.tick(101.25)
        self.assertLess(time.monotonic() - before, 1)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.session_row(), (100, 100, None, None))
        self.assertEqual(self.status()["state"], "buffering")
        self.assertFalse(self.session.finish(timeout=.05))
        self.assertEqual(self.status()["state"], "deferred")
        self.assertEqual(self.status()["memory_only"], 0)
        self.assertLess(time.monotonic() - before, 2)
        self.other.rollback()
        gp.recover(self.db)
        self.assertEqual(self.session_row(), (100, 101.25, 101.25, None))
        self.assertEqual(self.db.execute("SELECT start,stop FROM gold_states").fetchall(),
                         [(100, 101.25)])

    def test_confirmations_and_transitions_replay_atomically(self):
        self.tick(100, 105)
        self.reader()
        trace = {"events": [{"id": 1}], "inventory_v1": [{"x": 3}]}
        self.tick(101, 113, trace)
        trace["events"].clear()
        self.tick(102, 88, {"xp_bar": [102, 40]})
        self.assertEqual(len(self.events()), 1)
        self.assertEqual(self.session_row(), (100, 100, None, 100))
        self.assertFalse(self.db.in_transaction)
        self.other.rollback()
        self.session.writer.pump(force=True)
        self.tick(102.25, 88, {"xp_bar": [102, 40]})
        self.assertTrue(self.session.finish())
        self.assertEqual(self.events(), [(iso(100), 105, None, "initial"),
                                         (iso(101), 113, 8, "visible"),
                                         (iso(102), 88, -25, "visible")])
        self.assertEqual(self.session_row(), (100, 102.25, 102.25, 102.25))
        states = list(self.db.execute("SELECT start,stop,trace FROM gold_states ORDER BY start"))
        self.assertEqual([(a,b) for a,b,_ in states], [(100,101), (101,102), (102,102.25)])
        self.assertEqual(json.loads(states[1][2])["events"], [{"id": 1}])

    def test_competing_writer_and_stale_heartbeat(self):
        self.tick(100, 60)
        self.other.execute("BEGIN IMMEDIATE")
        self.other.execute("CREATE TABLE external_writer(t)")
        for tick in range(1, 90):
            self.tick(100 + tick / 4, 60 + tick, {"tick": tick})
        self.assertEqual(len(self.events()), 1)
        self.assertLess(self.session.writer.retries, 20)
        with self.assertRaises(ValueError):
            trade_gold.confirmed(self.root, 109, now=122)
        self.other.commit()
        self.assertTrue(self.session.finish())
        self.assertEqual(self.session_row(), (100, 122.25, 122.25, 122.25))
        self.assertEqual(len(self.events()), 90)
        self.assertEqual(sum(r[2] or 0 for r in self.events()), 89)
        self.assertEqual(self.db.execute("SELECT sum(stop-start) FROM gold_states").fetchone()[0], 22.25)
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_deferred_shutdown_recovers_before_resume(self):
        self.tick(100, 900)
        self.other.execute("BEGIN EXCLUSIVE")
        self.tick(101, 915)
        self.tick(102, 908)
        self.assertFalse(self.session.finish(timeout=0))
        self.other.rollback()
        db = self.connect()
        new = Session(db, 238, self.session.id)
        self.assertEqual(new.id, self.session.id)
        ledger = gold.Ledger(db, new.id, recorder=new)
        self.tick(238, 920, ledger=ledger, session=new)
        new.finish()
        self.assertEqual(self.session_row(), (100, 238, 238, 238))
        self.assertEqual(self.events()[-1], (iso(238), 920, 12, "interrupted"))
        self.assertEqual(self.db.execute(
            "SELECT start,stop FROM gold_states WHERE focus='unobserved'"
        ).fetchall(), [(102, 238)])
        self.assertEqual(self.db.execute("SELECT count(*) FROM gold_sessions").fetchone()[0], 1)

    def test_replay_after_interrupted_ack(self):
        self.reader()
        self.tick(101, 420)
        self.tick(102, 421)
        self.session.finish(timeout=0)
        self.other.rollback()
        with closing(sqlite3.connect(gp.pending(self.path))) as side:
            packets = [json.loads(b) for b, in side.execute("SELECT body FROM queue ORDER BY seq")]
        gp._apply(self.db, packets)  # Crash before sidecar DELETE.
        gp.recover(self.db)
        gp.recover(self.db)
        self.assertEqual(len(self.events()), 2)
        self.assertEqual(self.session_row(), (100, 102, 102, 102))
        self.assertTrue(self.session.finish())
        self.assertEqual(len(self.events()), 2)

    def test_corrupt_or_wrong_owner_cannot_override_existing_session(self):
        self.reader()
        self.tick(101, 17)
        self.session.finish(timeout=0)
        self.other.rollback()
        with self.db:
            self.db.execute("UPDATE gold_recorder SET owner='new owner'")
        with self.assertRaisesRegex(ValueError, "different session owner"):
            gp.recover(self.db)
        with closing(sqlite3.connect(gp.pending(self.path))) as side, side:
            side.execute("UPDATE queue SET checksum=zeroblob(32)")
        with self.assertRaisesRegex(ValueError, "Damaged"):
            gp.recover(self.db)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.events(), [])

    def test_overflow_explicit_gap_and_next_read_compares_to_retained_value(self):
        self.tick(100, 100)
        self.reader()
        with patch.object(gp, "MAX_PACKETS", 1):
            self.assertTrue(self.tick(101, 120))
            self.assertFalse(self.tick(102, 140))
            self.assertFalse(self.tick(103, 80))
            self.assertEqual(self.status()["state"], "gap")
        self.other.rollback()
        self.session.writer.pump(force=True)
        self.tick(103.5, 105)
        self.assertTrue(self.session.finish())
        self.assertEqual(self.events()[-1], (iso(103.5), 105, -15, "interrupted"))
        self.assertEqual(self.db.execute(
            "SELECT start,stop FROM gold_states WHERE focus='unobserved'"
        ).fetchall(), [(101, 103.5)])
        self.assertEqual(self.status()["dropped"], 2)

    def test_spool_limit_reserves_a_final_gap(self):
        self.tick(100, 100)
        self.reader()
        with patch.object(gp, "MAX_BYTES", 100):
            self.assertFalse(self.tick(101, 900))
            self.assertFalse(self.session.finish(timeout=0))
        self.other.rollback()
        gp.recover(self.db)
        self.assertEqual(self.session_row(), (100, 101, 101, 100))
        self.assertEqual(len(self.events()), 1)
        self.assertEqual(self.db.execute(
            "SELECT stop-start FROM gold_states WHERE focus='unobserved'"
        ).fetchone(), (1,))

    def test_sidecar_unavailable_is_visible_and_memory_drains(self):
        self.reader()
        with patch.object(gp, "_open_spool", side_effect=sqlite3.OperationalError("offline")):
            self.tick(100, 1)
            self.assertEqual(self.status()["memory_only"], 1)
            self.tick(101, 3)
        self.other.rollback()
        self.assertTrue(self.session.finish())
        self.assertEqual(len(self.events()), 2)
        self.assertEqual(self.status()["state"], "ended")

    def test_startup_waits_and_is_interruptible(self):
        self.session.finish()
        self.other.execute("BEGIN EXCLUSIVE")
        self.assertIsNone(gold.start_recorder(self.db, 105, None, lambda: True))
        self.assertEqual(self.status()["state"], "starting")
        def release():
            self.other.rollback()
            return False
        started = gold.start_recorder(self.db, 110, None, release)
        started.update(112, "foreground", "hidden", self.zone)
        started.finish()
        self.assertEqual(self.db.execute(
            "SELECT start,stop FROM gold_states WHERE session=? AND focus='unobserved'", (started.id,)
        ).fetchall(), [(110, 112)])

    def test_shutdown_retries_and_independent_cleanup(self):
        self.reader()
        self.tick(101, 15)
        characters, merchant = Mock(), Mock()
        characters.close.side_effect = RuntimeError("unavailable")
        with patch.object(gp.time, "sleep", side_effect=lambda _: self.other.rollback()), \
                patch.object(gold.review_jobs, "launch") as review:
            gold.finish_recorder(self.db, self.session, characters, merchant)
            review.assert_called_once_with(self.path, self.session.id)
        characters.close.assert_called_once()
        merchant.close.assert_called_once()
        self.assertEqual(self.session_row(), (100, 101, 101, 101))

    def test_other_failures_are_not_treated_as_locks(self):
        self.db.execute("DROP TABLE gold_states")
        characters, merchant = Mock(), Mock()
        with self.assertRaisesRegex(sqlite3.OperationalError, "no such table"):
            self.tick(101, 30)
        self.assertEqual(self.events(), [])
        with patch.object(self.session, "finish", side_effect=RuntimeError("test")):
            with self.assertRaises(RuntimeError):
                gold.finish_recorder(self.db, self.session, characters, merchant)
        characters.close.assert_called_once()
        merchant.close.assert_called_once()

    def test_last_point_survives_deferred_finish_and_resume(self):
        self.reader()
        self.tick(101, 17, {"inventory_v1": [{"id": 1}]})
        self.session.finish(timeout=0)
        self.other.rollback()
        restored = Session(self.db, 115, self.session.id)
        restored.update(115, "foreground", "hidden", self.zone)
        restored.finish()
        point = self.db.execute("SELECT stop,trace FROM gold_states WHERE start=101").fetchone()
        self.assertEqual(point[0], 101)
        self.assertEqual(json.loads(point[1]), {"inventory_v1": [{"id": 1}]})
        gap = self.db.execute(
            "SELECT max(stop-start) FROM gold_states WHERE focus='unobserved'"
        ).fetchone()[0]
        self.assertAlmostEqual(gap, 14)

    def test_backed_off_retry_preserves_default_mode_for_other_writer(self):
        self.session.finish()
        db = self.connect()
        session = gold.start_recorder(db, 105, None, lambda: False)
        self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        self.assertGreaterEqual(db.execute("PRAGMA synchronous").fetchone()[0], 2)
        self.reader()
        with patch.object(gp.time, "monotonic", return_value=500):
            for i in range(8):
                session.update(105+i/10, "foreground", "hidden", self.zone, trace={"i": i})
        self.assertEqual(session.writer.retries, 1)
        self.other.rollback()
        self.other.execute("CREATE TABLE currency_checks(k INTEGER PRIMARY KEY)")
        with self.other:
            self.other.execute("INSERT INTO currency_checks VALUES (1)")
        self.assertTrue(session.finish())
        self.assertEqual(db.execute("SELECT k FROM currency_checks").fetchone(), (1,))
        self.assertEqual(db.execute("SELECT count(*) FROM gold_states").fetchone()[0], 8)

    def test_existing_wal_is_unchanged_and_writer_contention_still_queues(self):
        self.session.finish()
        self.assertEqual(self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        started = gold.start_recorder(self.db, 105, None, lambda: False)
        self.assertEqual(self.db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.reader()
        started.update(106, "foreground", "hidden", self.zone)
        self.assertEqual(started.writer.retries, 0)
        self.other.rollback()
        self.other.execute("BEGIN IMMEDIATE")
        started.update(107, "foreground", "hidden", self.zone)
        self.assertEqual(started.writer.retries, 1)
        self.other.rollback()
        self.assertTrue(started.finish())

    def test_wallet_replay_releases_reader_before_calculation(self):
        def compute(snapshot, changes):
            self.tick(101, 120)
            self.assertEqual(self.session_row()[1], 101)
            self.assertEqual(snapshot.execute("SELECT count(*) FROM wallet").fetchone()[0], 0)
            return []
        with patch.object(inventory_value, "recent_in_snapshot", side_effect=compute):
            inventory_value.recent(self.root, SimpleNamespace(session=(self.session.id,), receipts=[1]))
        self.assertFalse(gp.pending(self.path).exists())


if __name__ == "__main__":
    unittest.main()
