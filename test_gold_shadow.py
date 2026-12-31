"""Frozen clocks, temporary databases, no game, profile or production channels."""
import os
from pathlib import Path
import queue
import sqlite3
import time
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

import gold_shadow as shadow
import trade_gold
import test_gold_writer as fixtures
from test_gold_writer import ZONE, change, open_session, until


ORIGINAL_OFFER = shadow._offer


class Buffer(bytearray):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class GoldComparison(unittest.TestCase):
    def setUp(self):
        fixtures.OrderedTests.setUp(self)
        self.t = 100.
        self.buf, self.events = Buffer(shadow._SIZE), []
        for name, value in dict(
            ENABLED=True, _process=lambda pid: 1., _mapping=lambda folder: self.buf,
            _offer=lambda folder, preview, data: self.events.append(data),
            time=SimpleNamespace(time=lambda: self.t, monotonic=lambda: self.t,
                                 perf_counter=time.perf_counter, perf_counter_ns=time.perf_counter_ns),
        ).items():
            self.enterContext(patch.object(shadow, name, value))
        self.s = self.begin()

    def begin(self, **options):
        session = open_session(self.db, start=self.t, **options)
        self.addCleanup(fixtures.OrderedTests.stop, self, session)
        return session

    def drain(self):
        until(lambda: not self.s.writer.stats()["queued"])

    def tick(self, t):
        self.t = t
        self.assertTrue(self.s.update(t, "foreground", "hidden", ZONE))

    def initial(self):
        self.t = 101
        self.assertTrue(change(self.s, self.t, 100))
        self.drain()
        self.tick(102)
        self.drain()

    def read(self, verdict, expected, stage="preview", start=101):
        args = dict(now=self.t, manual_age=True)
        if expected is None:
            with self.assertRaisesRegex(ValueError, "Gold tracker unavailable"):
                trade_gold.confirmed(self.root, start, stage=stage, **args)
        else:
            answer = trade_gold.confirmed(self.root, start, stage=stage, **args)
            self.assertEqual(answer, trade_gold.confirmed(self.root, start, **args))
            self.assertEqual(answer["balance"], expected)
        self.assertEqual(self.events[-1]["verdict"], verdict)

    def test_ledger_iso_microsecond_precision_matches_sqlite(self):
        self.t = 101.1234567
        self.assertTrue(change(self.s, self.t, 100))
        self.drain()
        self.tick(102.5)
        self.drain()
        self.read("agree", 100)
        s = self.events[-1]["sample"]
        self.assertGreater(s["observed"], s["read"])
        future = dict(s, observed=s["observed"] + .000001)
        self.assertEqual(shadow._reason(future, 101, self.t, self.t, 4, None), "invalid")

    def test_delayed_writer_and_unchanged_gold_versus_stalled_sampler(self):
        self.initial()
        self.read("agree", 100)
        self.lock.execute("BEGIN IMMEDIATE")
        for n in range(103, 110):
            self.tick(n)
        self.read("candidate", None)
        self.assertEqual(self.events[-1]["baseline"], "seen_stale")
        self.assertEqual(self.events[-1]["sample"]["amount"], 100)
        self.assertEqual(self.events[-1]["sample"]["read"], 101)
        self.t += 4.01
        self.read("sampler_stale", None)
        self.lock.rollback()
        self.drain()
        self.read("sampler_stale", None)
        self.tick(115)
        self.drain()
        self.read("no_confirmation", 100)
        self.assertEqual(self.s.writer.stats()["dropped"], 0)

    def test_outage_at_final_requires_an_agreeing_sizing_for_this_scan(self):
        self.initial()
        self.read("agree", 100, "sizing")
        self.lock.execute("BEGIN IMMEDIATE")
        for n in range(103, 110):
            self.tick(n)
        self.read("candidate", None, "final")
        self.read("sizing_changed", None, "final", start=102)
        self.read("candidate", None, "sizing", start=102)
        self.read("sizing_changed", None, "final", start=102)
        self.lock.rollback()
        self.drain()
        self.read("agree", 100, "sizing", start=102)
        self.read("agree", 100, "final", start=102)

    def test_spend_and_return_same_number_requires_new_sizing(self):
        self.initial()
        self.read("agree", 100, "sizing")
        self.lock.execute("BEGIN IMMEDIATE")
        self.t = 103
        self.assertTrue(change(self.s, self.t, 60))
        until(lambda: self.s.writer.stats()["memory_only"] == 0)
        self.read("pending_amount", 100)
        self.t = 104
        self.assertTrue(change(self.s, self.t, 100))
        self.read("pending_amount", 100)
        self.lock.rollback()
        self.drain()
        self.tick(105)
        self.drain()
        self.read("sizing_changed", 100, "final")
        self.read("agree", 100, "retry")
        self.read("agree", 100, "sizing")
        self.read("agree", 100, "final")
        self.assertEqual([x[0] for x in self.db.execute("SELECT balance FROM wallet ORDER BY rowid")],
                         [100, 60, 100])

    def test_committed_spend_supersedes_only_after_receipt(self):
        self.initial()
        self.lock.execute("BEGIN IMMEDIATE")
        self.t = 103
        self.assertTrue(change(self.s, self.t, 60))
        self.read("pending_amount", 100)
        self.lock.rollback()
        self.drain()
        # No new sample yet, so the published prefix is deliberately conservative.
        self.read("pending_amount", 60)
        self.tick(104)
        self.drain()
        self.read("agree", 60)

    def test_exclusive_reader_error_preserved_even_if_diagnostics_fail(self):
        self.initial()
        self.lock.execute("BEGIN EXCLUSIVE")
        self.read("candidate", None)
        self.assertEqual(self.events[-1]["baseline"], "SQLITE_BUSY")
        with patch.object(shadow, "_offer", side_effect=RuntimeError):
            with self.assertRaisesRegex(ValueError, "Gold tracker unavailable") as error:
                trade_gold.confirmed(self.root, 101, now=self.t, stage="preview", manual_age=True)
            self.assertEqual(error.exception.__cause__.sqlite_errorcode, sqlite3.SQLITE_BUSY)
        self.lock.rollback()
        with patch.object(shadow, "_offer", side_effect=RuntimeError):
            result = trade_gold.confirmed(self.root, 101, now=self.t, stage="preview", manual_age=True)
            self.assertEqual(result["balance"], 100)

    def test_rejected_debit_never_resurrects_on_hidden_tick(self):
        self.initial()
        self.read("agree", 100)
        original = self.buf[:]
        with patch("gold_persistence.MAX_PACKETS", 0):
            self.t = 103
            self.assertFalse(change(self.s, self.t, 60))
        self.read("rejected", 100)
        self.buf[:] = original
        self.read("regressed", 100)
        self.tick(104)
        self.drain()
        self.read("no_confirmation", 100)
        self.t = 105
        self.assertTrue(change(self.s, self.t, 60))
        self.drain()
        self.tick(106)
        self.drain()
        self.read("agree", 60)

    def test_same_session_resume_changes_owner_and_does_not_reuse_confirmation(self):
        self.initial()
        old = self.s
        self.read("agree", 100, "sizing")
        original = self.buf[:]
        self.assertTrue(old.finish())
        self.read("absent", None)
        self.t = 103
        self.s = self.begin(resume_id=old.id)
        self.assertNotEqual(self.s.writer.owner, old.writer.owner)
        self.tick(104)
        self.drain()
        self.read("other_run", 100, "final")
        self.read("no_confirmation", 100, start=104)
        self.t = 105
        self.assertTrue(change(self.s, self.t, 100))
        self.drain()
        self.tick(106)
        self.drain()
        self.read("agree", 100, start=104)
        self.buf[:] = original
        self.read("old_owner", 100, start=104)

    def test_torn_regressing_missing_and_dead_never_count_as_recoveries(self):
        self.initial()
        original = self.buf[:]
        self.buf[20] ^= 1
        self.read("torn", 100)
        self.tick(103)
        self.drain()
        self.read("agree", 100)
        newer = self.buf[:]
        self.buf[:] = original
        self.read("regressed", 100)
        self.buf[:] = newer
        with patch.object(shadow, "_process", return_value=None):
            self.read("dead", 100)
        with patch.object(shadow, "_mapping", side_effect=PermissionError):
            self.read("unavailable", 100)
        shadow.revoke(self.s.writer, disable=True)
        self.read("absent", 100)
        self.assertTrue(change(self.s, 104, 50))
        self.drain()
        self.t = 104
        self.read("absent", 50)

    def test_old_reader_and_disabled_shadow_do_no_work(self):
        self.initial()
        with patch.object(shadow, "ENABLED", False):
            trade_gold.confirmed(self.root, 101, now=102, manual_age=True, stage="preview")
        trade_gold.confirmed(self.root, 101, now=102, manual_age=True)
        trade_gold.confirmed(self.root, 101, now=102, stage="sizing")
        self.assertFalse(self.events)

    def test_legacy_reader_calls_original_interface_once(self):
        import arbitrage_opportunity as arb
        calls = []

        def legacy(folder, started, *, manual_age):
            calls.append((folder, started, manual_age))
            return 100

        with patch.object(arb, "trade_gold", SimpleNamespace(confirmed=legacy)):
            self.assertEqual(arb._scan_gold(self.root, 101, "retry"), 100)
        self.assertEqual(calls, [(self.root, 101, True)])

    def test_stale_sql_during_spend_cannot_count_as_recovery(self):
        self.initial()
        self.lock.execute("BEGIN IMMEDIATE")
        self.t = 103
        self.assertTrue(change(self.s, self.t, 60))
        for n in range(104, 109):
            self.tick(n)
        self.read("pending_amount", None)
        self.assertEqual(self.events[-1]["baseline"], "seen_stale")
        self.lock.rollback()
        self.drain()
        self.tick(109)
        self.drain()
        self.read("agree", 60)

    def test_failure_starting_probe_and_full_diagnostic_queue(self):
        self.initial()
        with patch.object(shadow, "begin", side_effect=PermissionError):
            self.assertEqual(trade_gold.confirmed(self.root, 101, now=102, manual_age=True,
                                                  stage="preview")["balance"], 100)
        self.assertFalse(self.events)
        with patch.object(shadow, "_sink", queue.Queue(1)), patch.object(shadow, "_losses", 0):
            ORIGINAL_OFFER(self.root, True, {})
            ORIGINAL_OFFER(self.root, True, {})
            self.assertEqual(shadow._losses, 1)

    def test_failure_publishing_cannot_stop_admission(self):
        self.initial()
        with patch.object(shadow.Publisher, "publish", side_effect=OSError):
            self.assertTrue(change(self.s, 103, 50))
        self.drain()
        self.t = 103
        self.read("absent", 50)
        self.assertIsNone(self.s.writer.shadow)

    def test_race_during_read_and_foreign_session(self):
        self.initial()
        probe = shadow.begin(self.root, 101, "preview", 4)
        self.t = 103
        self.assertTrue(change(self.s, 103, 60))
        self.drain()
        self.tick(104)
        self.drain()
        probe.finish(dict(session=self.s.id, balance=100))
        self.assertEqual(self.events[-1]["verdict"], "changed_during_read")
        probe = shadow.begin(self.root, 101, "preview", 4)
        probe.finish(dict(session="other", balance=60))
        self.assertEqual(self.events[-1]["verdict"], "session_mismatch")

    def test_retry_and_final_use_existing_funds_while_reader_comparison_holds(self):
        import arbitrage_opportunity as arb
        import gold_shadow_report
        self.initial()
        timer = SimpleNamespace(time=lambda: self.t)
        with (patch.object(trade_gold, "time", timer),
              patch.object(arb.trade_log, "history", return_value=[dict(Status="Pending",
                           Prediction='{"best_loop":{"orders":[{"give":"A"}]}}')]),
              patch.object(arb.stash_coverage, "latest", return_value={}),
              patch.object(arb.stash_coverage, "funding_counts", return_value={"A": 2})):
            for phase in ("preview", "sizing", "final"):
                if phase == "final":
                    self.lock.execute("BEGIN IMMEDIATE")
                    self.t = 103
                    self.assertTrue(change(self.s, 103, 60))
                result, pending, held = arb.funding_snapshot(
                    self.root, {"started": 101}, {"A": 2, "B": 3}, stage=phase)
                self.assertEqual((result["balance"], pending, held), (100, [[{"give":"A"}]], ["B"]))
        data = gold_shadow_report.summarize(self.events)
        self.assertEqual(data["stages"], {"preview": 1, "sizing": 1, "final": 1})
        self.assertEqual(data["pending_lower_than_sql"], 1)
        self.assertEqual(data["comparison"], {"agree": 2, "pending_amount": 1})
        self.assertIn("Inconclusive", data["interpretation"])

    def test_hold_duration_is_per_scan_and_right_censored(self):
        import gold_shadow_report
        self.initial()
        self.lock.execute("BEGIN IMMEDIATE")
        for t in range(103, 108):
            self.tick(t)
        self.read("candidate", None)
        self.read("candidate", None, "retry")
        self.lock.rollback()
        self.drain()
        self.t = 108
        self.read("agree", 100)
        result = gold_shadow_report.summarize(self.events)
        self.assertEqual((result["closed_holds"], result["open_holds"]), (1, 1))
        self.assertEqual(result["next_success_seconds"]["p50"], 1)

    def test_pending_credit_and_no_initial_confirmation(self):
        self.tick(101)
        self.drain()
        with self.assertRaisesRegex(ValueError, "Show inventory"):
            trade_gold.confirmed(self.root, 101, now=101, manual_age=True, stage="preview")
        self.assertEqual(self.events[-1]["verdict"], "no_confirmation")
        self.t = 102
        self.assertTrue(change(self.s, 102, 0))
        self.drain()
        self.tick(103)
        self.drain()
        self.read("agree", 0)
        self.lock.execute("BEGIN IMMEDIATE")
        self.t = 104
        self.assertTrue(change(self.s, 104, 100))
        self.read("pending_amount", 0)


@unittest.skipUnless(os.name == "nt", "Windows-only transport")
class WindowsTransport(unittest.TestCase):
    def test_real_mapping_and_exited_producer_with_surviving_reader(self):
        folder = Path.cwd() / ("test-" + uuid4().hex)
        token = uuid4().hex
        with patch.object(shadow, "TRIAL", token), shadow._mapping(folder) as buf:
            # Keep the mapping alive explicitly after its owner process exits.
            code = """import os,sys,pathlib,gold_shadow as g
g.TRIAL=sys.argv[1]
with g._mapping(pathlib.Path(sys.argv[2])) as buf:
    buf[:]=g._frame(dict(pid=os.getpid(),created=g._process(os.getpid())))
    print('published',flush=True)
    sys.stdin.readline()
"""
            with subprocess.Popen([sys.executable, "-B", "-c", code, token, str(folder)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  creationflags=subprocess.CREATE_NO_WINDOW) as child:
                self.assertEqual(child.stdout.readline().strip(), b"published")
                self.assertEqual(shadow._snapshot(folder)[0]["pid"], child.pid)
                self.assertIsNone(shadow._snapshot(folder.parent)[0])
                child.communicate(b"stop\n", timeout=5)
                self.assertIsNone(shadow._snapshot(folder)[0])
