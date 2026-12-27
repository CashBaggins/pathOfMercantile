"""Disposable WAL fixtures. No desktop, operating archive or OCR executable."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import numpy as np

from merchant_capture.contention import Writes
from merchant_capture.live import Session
from merchant_capture.producer import begin, complete, drained, closed_sessions
from merchant_capture.runtime import status
from merchant_capture.store import Archive


class Contention(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.folder / "observations.sqlite3"
        shapes = dict(
            close=(22, 23),
            merchant=(26, 116),
            earnings=(20, 197),
            page=(37, 71),
            ex=(23, 34),
            empty=(38, 38),
        )
        np.savez(
            self.folder / "refs.npz",
            **{
                k: np.arange(h * w, dtype=np.uint8).reshape(h, w)
                for k, (h, w) in shapes.items()
            },
        )
        self.db = self.enterContext(closing(sqlite3.connect(self.path, timeout=0.15)))
        self.db.execute("pragma journal_mode=wal")
        self.addCleanup(self.db.rollback)

    def start(self, sid="fixture"):
        owner = Session(self.folder, sid, None)
        owner.start()
        self.addCleanup(owner.close)
        self.addCleanup(self.db.rollback)
        return owner

    def until(self, test, seconds=3):
        deadline = time.monotonic() + seconds
        while not test():
            if time.monotonic() >= deadline:
                self.fail("Worker did not reach expected state")
            time.sleep(0.01)

    def facts(self):
        return [
            json.loads(body)
            for (body,) in self.db.execute("select body from fact order by rowid")
        ]

    def test_idle_completion_never_competes_for_sqlite_writer(self):
        with closing(Archive(self.path)) as store:
            begin(store, "a", 0.0)
            self.db.execute("begin immediate")
            store.db.execute("pragma busy_timeout=0")
            complete(store.db)
            self.assertFalse(store.db.in_transaction)
            self.db.rollback()
            with store.db:
                store.add("live/a", 1.0, "notice")
            drained(store, "a", 2.0, final=True)
            self.assertFalse(closed_sessions(self.path))
            store.recognize(None, None)
            complete(store.db)
            self.assertEqual(closed_sessions(self.path), ["a"])

    def test_concurrent_fact_and_input_retry_one_decode_order_and_visibility(self):
        decoding, resume = threading.Event(), threading.Event()

        def read(*args):
            decoding.set()
            self.assertTrue(resume.wait(4))
            return [{"line": 1}]

        with patch("merchant_capture.store.read_notice", side_effect=read) as ocr:
            a = self.start()
            self.assertTrue(
                a.enqueue(100, "notice", np.ones((20, 20), np.uint8), side=1, ys=[2])
            )
            self.assertTrue(decoding.wait(3))
            try:
                # OCR cannot hold the writer lock. Simulate a competing
                # connection winning it immediately before fact commit.
                self.db.execute("begin immediate")
                resume.set()
                self.until(lambda: a.writes.retries.get("fact"))
                for t in [102, 101, 101, 104]:
                    self.assertTrue(a.enqueue(t, "notice", role="quiet"))
                self.until(lambda: a.writes.retries.get("input"))
                status(a, "open")
                health = json.loads((self.folder / "health.json").read_text())
                blocked = health["persistence"]["blocked_since"]
                self.assertEqual(set(blocked), {"input", "fact"})
                self.assertEqual(
                    self.db.execute("select count(*) from pending").fetchone(), (1,)
                )
                self.assertFalse(self.facts())
                self.assertTrue(all(t.is_alive() for t in a.threads))
            finally:
                resume.set()
                self.db.rollback()
            self.until(lambda: len(self.facts()) == 4)
            self.assertTrue(a.close())
            self.assertEqual(ocr.call_count, 1)
            self.assertEqual([r["t"] for r in self.facts()], [100, 102, 101, 104])
            self.assertEqual(self.facts()[0]["rows"], [{"line": 1}])
            self.assertFalse(a.writes.blocked)
            self.assertEqual(a.stored["quiet"], 3)
            self.assertIsNone(a.failure)

    def test_pressure_drops_are_explicit_and_committed_prefix_is_unchanged(self):
        owner = self.start()
        self.db.execute("begin immediate")
        owner.probe.emit(1.0, "notice", role="quiet")
        self.until(lambda: owner.writes.retries.get("input"))
        for i in range(2, 17):
            owner.probe.emit(float(i), "notice", role="quiet")
        self.assertEqual(owner.queue.qsize(), 12)
        self.assertEqual(owner.probe.dropped, 14.0)
        self.assertGreater(owner.drops, 0)
        self.db.rollback()
        self.assertTrue(owner.close())
        facts = self.facts()
        self.assertEqual([f["t"] for f in facts[:-1]], list(range(1, 14)))
        self.assertEqual((facts[-1]["t"], facts[-1]["reason"]), (14.0, "queue full"))
        self.assertFalse(self.db.execute("select 1 from pending").fetchone())

    def test_shutdown_deadline_keeps_durable_input_and_next_owner_replays_once(self):
        entered, resume = threading.Event(), threading.Event()

        def read(*args):
            entered.set()
            resume.wait(4)
            return []

        with patch("merchant_capture.store.read_notice", side_effect=read):
            owner = self.start("old")
            self.assertTrue(
                owner.enqueue(20, "notice", np.ones((20, 20), np.uint8), side=1, ys=[2])
            )
            self.assertTrue(entered.wait(3))
            try:
                self.db.execute("begin immediate")
                resume.set()
                self.until(lambda: owner.writes.retries.get("fact"))
                then = time.monotonic()
                self.assertFalse(owner.close(timeout=0.25))
                self.assertLess(time.monotonic() - then, 1.0)
                self.until(lambda: all(not t.is_alive() for t in owner.threads))
                self.assertFalse(closed_sessions(self.path))
                self.assertTrue(owner.writes.blocked)
                self.assertFalse(self.facts())
                self.assertEqual(
                    self.db.execute("select count(*) from pending").fetchone(), (1,)
                )
            finally:
                resume.set()
                self.db.rollback()
            # Open without an acknowledged drain is an interruption, not
            # permission to classify the uncovered tail as quiet.
            b = self.start("new")
            self.assertTrue(b.enqueue(50, "notice"))
            self.assertTrue(b.close())
            self.assertEqual(closed_sessions(self.path), ["old", "new"])
            facts = self.facts()
            self.assertEqual(
                sum(f["t"] == 20 and f["kind"] == "notice" for f in facts), 1
            )
            self.assertEqual(
                sum(f.get("reason") == "producer interrupted" for f in facts), 1
            )
            self.assertEqual(len(facts), 3)
            with closing(Archive(self.path)) as store:
                self.assertFalse(store.recognize(None, None))
                complete(store.db)
                self.assertEqual(facts, self.facts())

    def test_delayed_reader_past_close_cannot_write_under_a_new_owner(self):
        started, release = threading.Event(), threading.Event()

        def slow(*args):
            started.set()
            release.wait(5)
            return [{"stale": True}]

        owner = self.start()
        with patch("merchant_capture.store.read_notice", side_effect=slow):
            self.assertTrue(
                owner.enqueue(10, "notice", np.ones((5, 6), np.uint8), side=1, ys=[0])
            )
            self.assertTrue(started.wait(3))
            self.assertFalse(owner.close(timeout=0.35))
            self.assertTrue(owner.written.is_set())
        try:
            self.assertFalse(closed_sessions(self.path))
            with patch(
                "merchant_capture.store.read_notice", return_value=[{"new": True}]
            ):
                b = self.start("another")
                self.until(lambda: "fixture" in closed_sessions(self.path))
                self.assertTrue(b.close())
        finally:
            release.set()
        self.until(lambda: all(not t.is_alive() for t in owner.threads))
        self.assertEqual(self.facts()[0]["rows"], [{"new": True}])

    def test_temporary_busy_during_final_drain_recovers_under_same_owner(self):
        owner = self.start()
        owner.enqueue(100, "notice")
        self.until(lambda: len(self.facts()) == 1)
        self.db.execute("begin immediate")
        result = []
        thread = threading.Thread(target=lambda: result.append(owner.close(timeout=2)))
        thread.start()
        try:
            self.until(lambda: owner.writes.retries.get("drain"))
            self.assertFalse(closed_sessions(self.path))
        finally:
            self.db.rollback()
            thread.join(3)
        self.assertEqual(result, [True])
        self.assertEqual(len(self.facts()), 1)

    def test_restart_conflict_and_no_duplicate_producer_on_failed_seal(self):
        with closing(Archive(self.path)) as store:
            with patch("merchant_capture.producer._seal", side_effect=RuntimeError):
                with self.assertRaises(RuntimeError):
                    begin(store, "x", 2)
            self.assertFalse(store.db.in_transaction)
            self.assertFalse(store.db.execute("select 1 from producer").fetchone())
        self.db.execute("begin immediate")
        a = Session(self.folder, "x", None)
        thread = threading.Thread(target=a.start)
        thread.start()
        try:
            self.until(lambda: a.writes.retries.get("startup"))
            self.assertFalse(a.threads)
        finally:
            self.db.rollback()
            thread.join(3)
        self.assertTrue(a.close())
        self.assertEqual(closed_sessions(self.path), ["x"])
        self.assertEqual(len(self.facts()), 1)
        self.assertEqual(self.facts()[0]["kind"], "gap")

    def test_health_replace_denied_is_independent_of_worker_progress(self):
        owner = self.start()
        with patch(
            "merchant_capture.runtime.os.replace", side_effect=PermissionError
        ), self.assertLogs("merchant_capture.runtime", level="WARNING"):
            status(owner, "open")
        self.assertTrue(owner.enqueue(1, "notice", role="quiet"))
        self.assertTrue(owner.close())
        self.assertIsNone(owner.failure)
        self.assertFalse(owner.writes.retries)
        self.assertEqual(len(self.facts()), 1)

    def test_extended_busy_and_other_exceptions(self):
        # An extended result code from a stale WAL snapshot must retry
        # outside the transaction. A filesystem exception must propagate.
        writes = Writes()
        seen = []

        def work():
            seen.append(1)
            if len(seen) == 1:
                busy = sqlite3.OperationalError("synthetic")
                busy.sqlite_errorcode = sqlite3.SQLITE_BUSY_SNAPSHOT
                raise busy
            return 7

        self.assertEqual(writes.run("fact", work, commit=True), 7)
        self.assertEqual(writes.retries, {"fact": 1})
        self.assertEqual(writes.blocked, {})
        with self.assertRaises(PermissionError):
            writes.run("other", lambda: self._denied(), commit=True)
        self.assertEqual(writes.retries, {"fact": 1})

    @staticmethod
    def _denied():
        raise PermissionError

    def test_sqlite_fault_is_not_an_optical_gap_and_non_locks_do_not_loop(self):
        with closing(Archive(self.path)) as store:
            with store.db:
                store.add("s", 2.0, "balance", np.ones((10, 10), np.uint8))
            writes = Writes()
            with patch.object(
                store, "pixels", side_effect=sqlite3.OperationalError("disk I/O")
            ) as read:
                with self.assertRaises(sqlite3.OperationalError):
                    writes.run("fact", lambda: store.recognize(None, None))
                read.assert_called_once()
            self.assertFalse(writes.retries)
            self.assertFalse(store.recognition_errors)
            self.assertEqual(
                store.db.execute("select count(*) from pending").fetchone(), (1,)
            )
            self.assertFalse(self.facts())
