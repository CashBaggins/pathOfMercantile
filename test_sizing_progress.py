"""Offline checks of the watcher counter, its lifetime and the authoritative path."""
import json
import tempfile
import unittest
from itertools import count
from pathlib import Path
from queue import SimpleQueue
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock, patch

import arbitrage_opportunity as arb
import sizing_progress


class ProgressPath(type(Path())):
    """Keep simulated locks away from concurrent wallet and journal writes."""


class ProgressTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.profile = Path(folder.name)
        self.path = self.profile / "test.progress.json"
        self.enterContext(patch.object(sizing_progress, "Path", ProgressPath))
        self.writer = sizing_progress.SizingProgress()
        self.clock = SimpleNamespace(monotonic=count().__next__)
        self.enterContext(patch.object(sizing_progress, "time", self.clock))
        self.started, self.release = Event(), Event()
        self.addCleanup(self.drain)

    def drain(self):
        self.release.set()
        worker = self.writer._worker
        if worker:
            worker.join(10)
            self.assertFalse(worker.is_alive())

    def stall(self):
        self.started.set()
        if not self.release.wait(10):
            raise TimeoutError("test did not release storage")

    def hold_first_sample(self):
        # Delay a real temporary file, after writing JSON but before close.
        def dump(sample, file):
            json.dump(sample, file)
            if not self.started.is_set():
                self.stall()

        self.enterContext(patch.object(sizing_progress, "json", SimpleNamespace(dump=dump)))
        self.track_renames()

    def track_renames(self):
        self.renames = SimpleQueue()
        replace = Path.replace

        def track(tmp, path):
            replace(tmp, path)
            self.renames.put((path, json.loads(path.read_bytes())))

        self.enterContext(patch.object(ProgressPath, "replace", track))

    def test_one_pending_sample_throttled_latest_wins(self):
        self.hold_first_sample()
        self.clock.monotonic = iter([0, .01, .15, .31, .32]).__next__
        with self.writer.attempt(self.path) as report:
            report(1, 5, 0)
            self.assertTrue(self.started.wait(5))
            for n in range(2, 6):
                report(n, 5, 100 * n)
            self.release.set()
            self.assertEqual(self.renames.get(timeout=5), (self.path, dict(route=1, total=5, sizes=0)))
            self.assertEqual(self.renames.get(timeout=5), (self.path, dict(route=4, total=5, sizes=400)))
        self.drain()
        self.assertTrue(self.renames.empty())

    def test_same_id_retry_and_supersession_disarm_older_callbacks(self):
        self.hold_first_sample()
        with self.writer.attempt(self.path) as first:
            first(8, 9, 88)
            self.assertTrue(self.started.wait(5))
            worker = self.writer._worker
            first(9, 9, 99)
        self.assertFalse(self.release.is_set())
        other = self.profile / "other.progress.json"
        with self.writer.attempt(other) as second:
            second(4, 5, 44)
            with self.writer.attempt(self.path) as retry:
                self.assertIs(worker, self.writer._worker)
                retry(1, 2, 0)
                first(9, 9, 999)
                second(5, 5, 55)
                self.release.set()
                self.assertEqual(self.renames.get(timeout=5), (self.path, dict(route=1, total=2, sizes=0)))
        self.drain()
        self.assertTrue(self.renames.empty())
        self.assertEqual(list(self.profile.iterdir()), [self.path])

    def test_in_flight_replace_fences_retirement_but_never_a_sizing_step(self):
        replace = Path.replace
        advanced, retired = Event(), Event()
        order = []

        def slow_replace(tmp, path):
            self.stall()
            replace(tmp, path)
            order.append("commit")

        def size():
            with self.writer.attempt(self.path) as report:
                report(1, 2, 0)
                self.started.wait(5)
                report(2, 2, 256)
                advanced.set()
            order.append("retired")
            retired.set()

        with patch.object(ProgressPath, "replace", slow_replace):
            producer = Thread(target=size, daemon=True)
            producer.start()
            try:
                self.assertTrue(self.started.wait(5))
                self.assertTrue(advanced.wait(5))
                self.assertFalse(retired.is_set())
            finally:
                self.release.set()
                producer.join(10)
            self.drain()
        self.assertEqual(order[0], "commit")
        self.assertEqual(order[-1], "retired")

    def test_sharing_violation_preserves_old_file_and_retries_without_another_sample(self):
        self.path.write_text("{}")
        replace = Path.replace
        recovered = Event()

        def locked_once(tmp, path):
            if not self.started.is_set():
                self.started.set()
                raise PermissionError("locked")
            self.stall()
            replace(tmp, path)
            recovered.set()

        with patch.object(ProgressPath, "replace", locked_once), patch.object(sizing_progress, "print", create=True) as warn:
            with self.writer.attempt(self.path) as report:
                report(1, 2, 1)
                self.assertTrue(self.started.wait(5))
                self.assertEqual(self.path.read_text(), "{}")
                self.release.set()
                self.assertTrue(recovered.wait(5))
            warn.assert_not_called()
        self.drain()
        self.assertEqual(json.loads(self.path.read_bytes()), dict(route=1, total=2, sizes=1))
        self.assertEqual(list(self.profile.iterdir()), [self.path])

    def test_persistent_lock_is_bounded_and_reported_once(self):
        done = Event()
        unlink = Path.unlink

        def cleaned(tmp, **kwargs):
            unlink(tmp, **kwargs)
            done.set()

        with patch.object(ProgressPath, "replace", side_effect=PermissionError("locked")) as replace, \
                patch.object(ProgressPath, "unlink", cleaned), patch.object(sizing_progress, "print", create=True) as warn:
            with self.writer.attempt(self.path) as report:
                report(1, 1, 1)
                self.assertTrue(done.wait(5))
            self.drain()
            self.assertEqual(replace.call_count, 6)
            warn.assert_called_once()
        self.assertEqual(list(self.profile.iterdir()), [])

    def test_staging_failure_does_not_stop_future_samples(self):
        opened = sizing_progress.NamedTemporaryFile

        def fail_once(*args, **kwargs):
            if not self.started.is_set():
                self.started.set()
                raise OSError("no space")
            return opened(*args, **kwargs)

        self.track_renames()
        with patch.object(sizing_progress, "NamedTemporaryFile", fail_once), \
                patch.object(sizing_progress, "print", create=True) as warn:
            with self.writer.attempt(self.path) as report:
                report(1, 2, 0)
                self.assertTrue(self.started.wait(5))
                report(2, 2, 300)
                self.assertEqual(self.renames.get(timeout=5), (self.path, dict(route=2, total=2, sizes=300)))
            warn.assert_not_called()
        self.drain()

    def test_interrupt_cancels_in_flight_and_queued_samples(self):
        self.hold_first_sample()
        with self.assertRaises(KeyboardInterrupt), self.writer.attempt(self.path) as report:
            report(1, 2, 1)
            self.assertTrue(self.started.wait(5))
            report(2, 2, 2)
            raise KeyboardInterrupt
        self.drain()
        self.assertTrue(self.renames.empty())
        self.assertEqual(list(self.profile.iterdir()), [])

    def test_missing_worker_and_closed_console_cannot_mask_sizing_error(self):
        with patch.object(Thread, "start", side_effect=RuntimeError("unavailable")), \
                patch.object(sizing_progress, "print", create=True, side_effect=BrokenPipeError):
            with self.assertRaisesRegex(ValueError, "invalid depth"), self.writer.attempt(self.path) as report:
                report(1, 1, 0)
                raise ValueError("invalid depth")
        self.assertIsNone(self.writer._worker)

    def test_terminal_publication_and_recheck_are_independent_of_stalled_progress(self):
        (self.profile / "live" / "plans").mkdir(parents=True)
        self.hold_first_sample()
        gold = dict(session="demo", balance=125)
        wallet = {"A": 1}
        fees = {"A": 10}
        events = []

        def calculate(*args, **kwargs):
            args[5](1, 2, 0)
            self.assertTrue(self.started.wait(5))
            return dict(best_loop=None, search={})

        def write(path, data):
            events.append(path.name)

        snapshot = Mock(return_value=(gold, [], []))
        with patch.multiple(arb, PROFILE=self.profile, SETTINGS=SimpleNamespace(session="desk-test", profile=None),
                            ARBITRAGE_ALERT_FILE=self.profile / "demo-alert.json",
                            _sizing_progress=self.writer, portfolio_result=calculate,
                            verify_live=lambda *_: events.append("verified"), funding_snapshot=snapshot,
                            read_json=lambda _: wallet, load_gold_costs=lambda _: fees), \
                patch.object(arb.protocol, "write", side_effect=write) as save, \
                patch.object(arb.protocol, "mark", side_effect=events.append):
            args = (7, {}, None, "league", None, {"mode": "refresh"}, {}, [], {"A": 1}, fees, wallet, "time")
            arb.live_portfolio(*args)
            self.assertEqual(events, ["desk-test-7.input.json", "sizing", "revalidating", "verified",
                                      "revalidated", "publishing", "demo-alert.json", "alert_published"])
            events.clear()
            snapshot.side_effect = [(gold, [], []), (dict(gold, balance=124), [], [])]
            with self.assertRaises(arb.BalanceChanged):
                arb.live_portfolio(*args)
            self.assertEqual(events, ["desk-test-7.input.json", "sizing", "revalidating", "verified"])
            # An authoritative publication error must still reach the caller.
            snapshot.side_effect = None
            save.side_effect = [None, PermissionError("alert locked")]
            with self.assertRaisesRegex(PermissionError, "alert locked"):
                arb.live_portfolio(*args)
            self.assertEqual(events[-1], "publishing")
            events.clear()
            save.side_effect = PermissionError("input locked")
            with self.assertRaisesRegex(PermissionError, "input locked"):
                arb.live_portfolio(*args)
            self.assertEqual(events, [])
            self.assertFalse(self.release.is_set())
        self.drain()
        self.assertTrue(self.renames.empty())
