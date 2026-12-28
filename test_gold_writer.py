"""The real recorder and real independent SQLite connections, never live observation."""
from contextlib import closing, nullcontext, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import campaign_gold as gold
import gold_coverage
import gold_persistence as gp
from gold_sessions import Session, iso
import trade_gold
import session_review


ZONE = SimpleNamespace(code="map", scene="Field", level=70)


def until(check):
    deadline = time.monotonic() + 5
    while not check():
        if time.monotonic() >= deadline:
            raise AssertionError("Recorder did not reach the expected checkpoint")
        time.sleep(.005)


def change(session, at, value, trace=None):
    """One already confirmed change, without inventing duration in the DB."""
    ledger = session.ledger
    previous = ledger.previous
    for i in range(3):
        ok = ledger.sample(value, (ZONE.code, ZONE.scene, 1), iso(at - (2-i)*.08))
    assert ok
    accepted = session.update(at, "foreground", "visible", ZONE, True, trace=trace)
    if not accepted:
        ledger.previous = previous
        ledger.interrupt()
    return accepted


def open_session(db, start=100, *args, **kwargs):
    s = Session(db, start, *args, background=True, **kwargs)
    s.ledger = gold.Ledger(db, s.id, recorder=s)
    return s


def crash(path, stage):
    """Run inside a disposable child. Exit without cleanup at one named boundary."""
    db = sqlite3.connect(path)
    gold.initialize(db)
    s = open_session(db)
    change(s, 101, 100)
    until(lambda: s.writer.stats()["persisted"] == 1)
    if stage == "precommit":
        write = gp._write
        started = threading.Event()

        def stall(conn, packets):
            write(conn, packets)
            started.set()
            if not threading.Event().wait(10):
                raise RuntimeError("Child failed to exit")

        gp._write = stall
        change(s, 102, 95)
        assert started.wait(5)
        change(s, 103, 92)
        assert s.writer.stats()["memory_only"] == 2
    else:
        db.execute("BEGIN IMMEDIATE")
        change(s, 102, 95)
        change(s, 103, 92)
        until(lambda: s.writer.durable == 3)
        if stage == "committed":
            # Leave the committed prefix in the outbox before its retirement.
            sync = s.writer._sync

            def interrupted(missing=None):
                if s.writer.ack == 3:
                    os._exit(79)
                sync(missing)

            s.writer._sync = interrupted
            db.rollback()
            threading.Event().wait(10)
            os._exit(80)
        if stage == "terminal":
            assert not s.finish(timeout=0)
            assert s.writer.durable == 4
    os._exit(79)


class OrderedTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(StringIO()))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "observations.sqlite3"
        self.db = self.enterContext(closing(sqlite3.connect(self.path, timeout=0)))
        gold.initialize(self.db)
        self.lock = self.enterContext(closing(sqlite3.connect(self.path, timeout=0)))

    def start(self, **options):
        s = open_session(self.db, **options)
        self.addCleanup(self.stop, s)
        return s

    def stop(self, s):
        self.lock.rollback()
        if s.writer.thread.is_alive():
            s.finish()

    def events(self):
        return self.db.execute("SELECT observed_utc,balance,net,visibility FROM wallet ORDER BY rowid").fetchall()

    def terminal(self, s):
        self.assertFalse(s.writer.thread.is_alive())
        h = json.loads(gp.health(self.path).read_bytes())
        self.assertEqual((h["state"], h["session"], h["persisted"], h["queued"]),
                         ("ended", s.id, s.writer.seq, 0))
        return h

    def test_slow_success_never_waits_or_reorders_and_preserves_source_times(self):
        entered, release = threading.Event(), threading.Event()
        write = gp._write

        def slow(db, packets):
            write(db, packets)
            entered.set()
            if not release.wait(5):
                raise AssertionError("A submit waited on its own writer")

        s = self.start()
        with patch.object(gp, "_write", slow):
            try:
                self.assertTrue(change(s, 101, 100))
                self.assertTrue(entered.wait(5))
                self.assertFalse(s.writer.pressured)
                trace = {"events": [{"id": "before"}]}
                for i, v in enumerate([110, 125, 140], 102):
                    self.assertTrue(change(s, i, v, trace))
                trace["events"][0]["id"] = "after"
                self.assertTrue(s.writer.pressured)
                self.assertEqual(self.events(), [])
                self.assertEqual(self.db.execute("SELECT seen,last_read FROM gold_sessions").fetchone(),
                                 (100, None))
                stats = s.writer.stats()
                self.assertEqual((stats["memory_only"], stats["queued"], stats["persisted"]), (4, 4, 0))
                with self.assertRaises(ValueError):
                    trade_gold.confirmed(self.root, 101, now=106)
            finally:
                release.set()
            self.assertTrue(s.finish())
        self.assertEqual(self.events(), [(iso(101),100,None,"initial"),(iso(102),110,10,"visible"),
                                         (iso(103),125,15,"visible"),(iso(104),140,15,"visible")])
        # Equal traces share a span. A later mutation must not change that original body.
        self.assertEqual(list(self.db.execute("SELECT start,stop FROM gold_states WHERE trace LIKE '%before%'")),
                         [(102,104)])
        h = self.terminal(s)
        self.assertEqual((h["retries"], h["dropped"]), (0, 0))
        self.assertGreaterEqual(h["peak_queued"], 4)
        self.assertGreaterEqual(h["peak_memory_only"], 4)

    def test_reader_blocks_commit_and_other_writer_blocks_begin_then_replay(self):
        s = self.start()
        self.lock.execute("BEGIN")
        self.lock.execute("SELECT * FROM gold_sessions").fetchall()
        change(s, 101, 40)
        until(lambda: s.writer.durable == 1)
        self.assertEqual(self.events(), [])
        self.assertEqual(s.writer.stats()["state"], "buffering")
        self.lock.rollback()
        until(lambda: s.writer.stats()["persisted"] == 1)
        self.lock.execute("BEGIN IMMEDIATE")
        change(s, 102, 45)
        until(lambda: s.writer.durable == 2)
        self.assertEqual(len(self.events()), 1)
        change(s, 103, 80)
        self.lock.rollback()
        self.assertTrue(s.finish())
        h = self.terminal(s)
        self.assertEqual([e[1] for e in self.events()], [40,45,80])
        for phase in ("begin_busy", "commit_busy"):
            self.assertGreater(h["timing"]["counts"][phase], 0)
        self.assertEqual(h["dropped"], 0)
        gp.recover(self.db)
        self.assertEqual(len(self.events()), 3)

    def test_repeated_main_and_side_failure_with_recovery(self):
        s = self.start()
        with patch.object(gp, "_apply", side_effect=sqlite3.OperationalError("disk full")), \
                patch.object(gp, "_open_spool", side_effect=sqlite3.OperationalError("side unavailable")):
            change(s, 101, 10)
            until(lambda: s.writer.timing.snapshot()["counts"].get("spool_save_error"))
            self.assertEqual(s.writer.stats()["memory_only"], 1)
            self.assertEqual(s.writer.retries, 0)
            self.assertFalse(self.events())
        change(s, 102, 12)
        self.assertTrue(s.finish())
        self.assertEqual([e[1] for e in self.events()], [10,12])
        self.assertGreater(self.terminal(s)["timing"]["counts"]["primary_errors"], 0)

    def test_in_flight_spool_never_acknowledges_a_new_arrival(self):
        blocked, release = threading.Event(), threading.Event()
        real = gp._open_spool

        def pause(path):
            blocked.set()
            if not release.wait(5):
                raise AssertionError("Side I/O blocked admission")
            return real(path)

        s = self.start()
        self.lock.execute("BEGIN IMMEDIATE")
        with patch.object(gp, "_open_spool", pause):
            try:
                change(s, 101, 20)
                self.assertTrue(blocked.wait(5))
                change(s, 102, 21)
                self.assertEqual(s.writer.stats()["memory_only"], 2)
            finally:
                release.set()
            until(lambda: s.writer.durable == 2)
        with closing(sqlite3.connect(gp.pending(self.path))) as db:
            self.assertEqual(list(db.execute("SELECT seq FROM queue ORDER BY seq")), [(1,), (2,)])
        self.lock.rollback()
        self.assertTrue(s.finish())

    def test_bounded_overload_exposes_gap_and_preserves_next_net(self):
        s = self.start()
        change(s, 101, 10)
        until(lambda: s.writer.stats()["persisted"] == 1)
        self.lock.execute("BEGIN IMMEDIATE")
        with patch.object(gp, "MAX_PACKETS", 1):
            self.assertTrue(change(s, 102, 20))
            self.assertFalse(change(s, 103, 30))
            self.assertFalse(change(s, 104, 50))
            self.assertEqual(s.writer.stats()["state"], "gap")
        self.lock.rollback()
        until(lambda: s.writer.stats()["persisted"] == 2)
        self.assertTrue(change(s, 105, 24))
        self.assertTrue(s.finish())
        self.assertEqual(self.events()[-1], (iso(105), 24, 4, "interrupted"))
        self.assertEqual(self.terminal(s)["dropped"], 2)
        self.assertEqual(list(self.db.execute("SELECT start,stop FROM gold_states WHERE focus='unobserved'")),
                         [(100,101),(102,105)])

    def test_byte_limit_and_reserved_deferred_terminal(self):
        s = self.start()
        change(s, 100.5, 90)
        until(lambda: s.writer.stats()["persisted"] == 1)
        self.lock.execute("BEGIN IMMEDIATE")
        with patch.object(gp, "MAX_BYTES", 20):
            self.assertFalse(change(s, 101, 500))
            self.assertFalse(s.finish(timeout=0))
        self.assertEqual(s.writer.stats()["state"], "deferred")
        self.assertEqual(s.writer.stats()["memory_only"], 0)
        self.lock.rollback()
        gp.recover(self.db)
        gp.recover(self.db)
        self.assertEqual(self.db.execute("SELECT seen,ended,last_read FROM gold_sessions").fetchone(),
                         (101,101,100.5))
        self.assertEqual([e[1]for e in self.events()], [90])

    def test_zero_duration_points_and_independent_inventory(self):
        s = self.start()
        sightings = gold.WalletSightings()
        for i, at in enumerate((101,110,121,127)):
            s.ledger.interrupt()
            s.ledger.sample(50, (ZONE.code,ZONE.scene,1), iso(at))
            sight = sightings.observe("visible", iso(at), 50, None, 1, False, True)
            inventory = [{"utc":iso(at-2), "receipt":at, "id":str(i)}]
            if i == 1:
                inventory.append({"gap":"overrun", "lost":9})
            self.assertTrue(s.update(at+.01, "foreground","visible",ZONE, sampled=iso(at),
                                     trace={"gold_v1":sight, "inventory_v1":inventory}))
        self.assertTrue(s.finish())
        self.assertFalse(self.events())
        self.db.row_factory = sqlite3.Row
        rows = list(map(dict,self.db.execute("SELECT * FROM gold_states ORDER BY start")))
        self.assertEqual([json.loads(z["trace"])["inventory_v1"][0]["id"]for z in rows if z["trace"]],
                         ["0","1","2","3"])
        points = gold_coverage.tentative(s.id, 100, 128, rows)
        self.assertEqual(len(points), 4)
        review = session_review.review(self.db, self.root, s.id, enriched=False)
        self.assertEqual(review["gold_coverage"]["tentative"], points)
        self.assertFalse(review["readings"])
        self.assertFalse(review["changes"])
        self.assertIsNone(self.db.execute("SELECT last_read FROM gold_sessions").fetchone()[0])
        self.assertEqual(self.terminal(s)["timing"]["counts"]["inventory_lost"],9)

    def test_stalled_optional_health_and_log_overflow_do_not_own_the_commit(self):
        entered, resume, returned = threading.Event(), threading.Event(), threading.Event()

        def delayed(*args, **kwargs):
            entered.set()
            resume.wait(5)
            returned.set()

        with patch.object(gp, "_publish", delayed):
            s = self.start()
            try:
                self.assertTrue(entered.wait(5))
                for i in range(120):
                    s.writer.log("no raw packet", i)
                change(s, 101, 200)
                self.assertTrue(s.finish())
                self.assertFalse(returned.is_set())
                self.assertEqual([e[1]for e in self.events()], [200])
                self.assertGreater(s.writer.timing.snapshot()["counts"]["log_overflow"],0)
            finally:
                resume.set()
                s.writer.diagnostics.thread.join(2)

    def test_logs_and_late_visibility_cannot_refresh_funding(self):
        # A blocked message sink cannot delay a commit. Readers must still
        # see the tick clock, even if UI delivery happens much later.
        entered, release = threading.Event(), threading.Event()

        def pause(*args, **kwargs):
            entered.set()
            release.wait(5)

        s = self.start()
        with patch("gold_writer.print", pause, create=True):
            try:
                change(s, 101, 45)
                self.assertTrue(entered.wait(5))
                change(s, 102, 46, trace={"gold_v1": {"first": iso(101.84), "at": iso(102),
                                                       "state": "confirmed", "value": 46, "n": 3}})
                until(lambda: s.writer.stats()["persisted"] == 2)
                self.assertEqual(trade_gold.confirmed(self.root, 101, now=103)["balance"], 46)
                with self.assertRaises(ValueError):
                    trade_gold.confirmed(self.root, 101, now=108, manual_age=True)
                self.assertEqual([e[0] for e in self.events()], [iso(101), iso(102)])
            finally:
                release.set()
        self.assertTrue(s.finish())

    def test_stale_owner_fails_closed_without_replaying_as_another_owner(self):
        s = self.start()
        with self.db:
            self.db.execute("UPDATE gold_recorder SET owner='other'")
        self.assertTrue(change(s, 101, 35))
        until(lambda: s.writer.failure)
        with self.assertRaisesRegex(RuntimeError, "Gold writer failed"):
            s.finish()
        self.assertFalse(self.events())
        self.assertIsNone(self.db.execute("SELECT ended FROM gold_sessions").fetchone()[0])
        self.assertFalse(gp.pending(self.path).exists())
        self.assertEqual(s.writer.stats()["persisted"], 0)

    def test_shutdown_undurable_when_both_paths_blocked(self):
        s = self.start()
        self.lock.execute("BEGIN IMMEDIATE")
        with patch.object(gp, "_open_spool", side_effect=sqlite3.OperationalError("unavailable")):
            change(s, 101, 90)
            self.assertFalse(s.finish(timeout=0))
        report = s.writer.stats()
        self.assertEqual((report["state"], report["memory_only"]), ("undurable shutdown", 2))
        self.assertFalse(self.events())
        self.assertIsNone(self.db.execute("SELECT ended FROM gold_sessions").fetchone()[0])

    def test_startup_deferred_final_and_recovery_under_new_owner(self):
        with (patch.object(gold, "DB", self.path),
              patch.object(gold.review_jobs, "transition", return_value=nullcontext()),
              patch.object(gold.review_jobs, "launch") as launch):
            def begin(at, resume=None):
                s = gold.start_recorder(self.db, at, resume, lambda: False, background=True)
                self.addCleanup(self.stop, s)
                s.ledger = gold.Ledger(self.db, s.id, recorder=s)
                return s

            first = begin(100)
            self.lock.execute("BEGIN IMMEDIATE")
            change(first, 101, 60)
            gold.finish_recorder(self.db, first, None, None)
            launch.assert_not_called()
            self.assertEqual(first.writer.stats()["state"], "deferred")
            self.assertFalse(self.events())
            self.lock.rollback()
            second = begin(110, first.id)
            self.assertEqual(second.id, first.id)
            self.assertNotEqual(first.writer.owner, second.writer.owner)
            self.assertEqual([e[1] for e in self.events()], [60])
            change(second, 111, 58)
            gold.finish_recorder(self.db, second, None, None)
            launch.assert_called_once_with(self.path, first.id)
            self.assertEqual(self.events()[-1], (iso(111), 58, -2, "interrupted"))
            self.assertEqual(self.db.execute("SELECT start,ended FROM gold_sessions").fetchone(),
                             (100, 111))

    def test_optional_reporter_cannot_prevent_recording(self):
        start = threading.Thread.start

        def fail_optional(thread):
            if thread.name == "Gold diagnostics":
                raise RuntimeError("no thread available")
            start(thread)

        with patch.object(threading.Thread, "start", fail_optional):
            s = self.start()
            change(s, 101, 77)
            self.assertTrue(s.finish())
            self.assertEqual([e[1] for e in self.events()], [77])
            self.assertEqual(s.writer.stats()["timing"]["counts"]["diagnostics_unavailable"], 1)

    def test_hard_exit_on_each_side_of_commit(self):
        for stage,expected in (("precommit",[100]),("spooled",[100,95,92]),
                               ("committed",[100,95,92]),("terminal",[100,95,92])):
            with self.subTest(stage=stage):
                path = self.root / (stage+".sqlite3")
                child = subprocess.run(
                    [sys.executable,"-B","-c","import sys; from test_gold_writer import crash; "
                     "crash(sys.argv[1],sys.argv[2])", str(path),stage],
                    cwd=Path(__file__).parent, capture_output=True, timeout=25)
                self.assertEqual(child.returncode,79,child.stderr)
                with closing(sqlite3.connect(path)) as db:
                    gp.recover(db)
                    gp.recover(db)
                    start,session,ended = db.execute("SELECT start,id,ended FROM gold_sessions").fetchone()
                    self.assertEqual(start,100)
                    self.assertEqual(ended,103 if stage=="terminal" else None)
                    self.assertEqual([r[0]for r in db.execute("SELECT balance FROM wallet ORDER BY rowid")],
                                     expected)
                    resumed = open_session(db,120,session,interrupted=ended is None)
                    try:
                        self.assertEqual(resumed.id,session)
                        change(resumed,121,88)
                    finally:
                        self.assertTrue(resumed.finish())
                    self.assertEqual(db.execute("SELECT start,ended FROM gold_sessions").fetchone(),(100,121))
                    self.assertEqual(db.execute("SELECT net,visibility FROM wallet ORDER BY rowid DESC"
                                                " LIMIT 1").fetchone(), (88-expected[-1],"interrupted"))
                    self.assertIn((103 if len(expected)==3 else 101,121),
                                  list(db.execute("SELECT start,stop FROM gold_states WHERE focus='unobserved'")))
