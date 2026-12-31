"""Provisional estimates only. No game, hooks, capture processes or production folders."""
from copy import deepcopy
from pathlib import Path
from queue import SimpleQueue
import sqlite3
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

import pandas as pd

import desk_shortlist
import early_check
import gui
import preview_worker as worker
import scan_desk
import scan_planner as planner
import scan_preview
import test_scan_planner as fixtures
from test_desk_shortlist import preview
from test_scan_planner import SESSION


def state():
    plan = planner.prepare(fixtures.BASE, 8, planner.CROSSES)
    return dict(session=SESSION, league="L", capture_id="one", service="ocr", phase="capturing",
                last_scan_id=9, pairs=plan["pairs"])


class Inputs(unittest.TestCase):
    def setUp(self):
        self.state = state()
        self.plan = planner.prepare(fixtures.BASE, 8, planner.CROSSES)
        self.inputs = dict(wallet={"a": 1}, gold={"balance": 60}, held=[], pending=[], fees={}, request=self.plan)
        self.frame = pd.DataFrame(dict(lot_id=["funding", "mark", "comparison"], stock=[5, 6, 7]))
        self.added = pd.concat([self.frame, pd.DataFrame(dict(lot_id=["extra"], stock=[8]))], ignore_index=True)
        self.enterContext(patch.object(worker, "_Pixels"))
        self.task = worker.Discovery(Path("."), Path("."), self.state)
        self.pipe = []
        self.reader = self.enterContext(patch.object(worker.engine, "load_and_filter_data", return_value=self.frame))
        self.inspect = self.enterContext(patch.object(worker.coverage, "inspect", return_value=(
            {"markets": [], "usable": 3}, self.frame)))
        self.engine = self.enterContext(patch.object(worker.preview_engine, "discovery",
            side_effect=lambda *a: dict(items=[dict(books=[])], revision="same")))
        self.a = self.snapshot(self.frame)
        self.b = self.snapshot(self.added)

    def snapshot(self, frame):
        files = {lot + ext: (64, 123) for lot in frame.lot_id for ext in (".json", ".png")}
        return set(frame.lot_id), (files, (len(frame), 20), None), deepcopy(self.inputs)

    def test_pure_append_during_and_between_passes(self):
        # An unpaired file can still be changing as the extra lot arrives.
        self.a[1][0]["extra.json"] = (1, 1)
        self.task._snapshot = Mock(side_effect=[self.a, self.b, self.b, self.b, self.b])
        self.reader.side_effect = [self.frame, self.added, self.added]
        for _ in range(3):
            self.task.update(self.pipe.append)
        self.assertEqual([row["revision"] for row in self.pipe], ["same", "same"])
        self.assertEqual(self.engine.call_count, 2)  # no repeated scoring on an unchanged set

    def test_revised_rows_and_finances_are_not_additions(self):
        for n in range(len(self.frame)):
            changed = self.added.copy()
            changed.loc[n, "stock"] += 1
            self.reader.side_effect = [self.frame, changed]
            self.task._snapshot = Mock(side_effect=[self.a, self.b])
            self.task.update(self.pipe.append)
            self.assertIsNone(self.pipe.pop())
        self.reader.side_effect = None
        for key in self.inputs:
            with self.subTest(key=key):
                revised = deepcopy(self.b)
                revised[2][key] = "different"
                self.task._snapshot = Mock(side_effect=[self.a, revised])
                self.task.update(self.pipe.append)
                self.assertIsNone(self.pipe.pop())
        for name in ("comparison.png", "mark.json"):
            changed = deepcopy(self.b)
            changed[1][0][name] = (64, 124)
            self.assertFalse(worker._preserved(self.a, changed, self.frame, self.added))

    def test_lost_source_vs_conflicting_evidence(self):
        missing = self.snapshot(self.frame.iloc[1:])
        self.assertIsNone(worker._preserved(self.a, missing, self.frame, self.frame.iloc[1:]))
        changed = self.frame.iloc[1:].copy()
        changed.iloc[0, 1] += 1
        self.assertFalse(worker._preserved(self.a, missing, self.frame, changed))
        self.reader.side_effect = [self.frame, self.frame.iloc[1:]]
        self.task._snapshot = Mock(side_effect=[self.a, missing])
        with self.assertRaises(worker.Waiting):
            self.task.update(self.pipe.append)
        self.assertEqual(self.pipe, [])

    def test_empty_wallet_is_missing_evidence_but_invalid_counts_revoke(self):
        for wallet, reason in (({}, "Checking wallet"), ({"a": -1}, None)):
            with patch.object(worker.protocol, "read", return_value=wallet):
                with self.assertRaises(ValueError) as failure:
                    worker._inputs(Path("."), self.plan, self.state)
                self.assertEqual(worker._delay(failure.exception), reason)

    def test_real_worker_classifies_gaps_and_conflicts_separately(self):
        self.task._snapshot = Mock(side_effect=[
            self.a, self.a, ValueError(worker.engine.trade_gold.OFFLINE),
            sqlite3.OperationalError("busy"), PermissionError("busy"), self.a, self.a,
            ValueError("Capture superseded or offline")])
        sink = SimpleNamespace(send=self.pipe.append)
        parent = Mock()
        parent.is_alive.side_effect = [True]*6 + [False]
        with (patch.object(worker, "parent_process", return_value=parent),
              patch.object(worker.planner, "snapshot", return_value=self.plan),
              patch.object(worker, "Discovery", return_value=self.task),
              patch.object(worker.time, "sleep")):
            worker.serve(sink, None, None, self.state, None, events=True)
        self.assertTrue(any(isinstance(m, tuple) and m[0] == "timing" for m in self.pipe))
        values = [m for m in self.pipe if not isinstance(m, tuple) or m[0] != "timing"]
        self.assertEqual([m["revision"] if isinstance(m, dict) else m for m in values],
                         ["same", ("hold", "Checking gold"), ("hold", "Checking wallet"),
                          ("hold", "Checking evidence"), "same", None, "done"])

    def test_running_desk_can_launch_updated_worker_before_reload(self):
        self.task._snapshot = Mock(side_effect=[
            self.a, self.a, ValueError(worker.engine.trade_gold.OFFLINE), self.a, self.a])
        parent = Mock()
        parent.is_alive.side_effect = [True, True, True, False]
        sink = MagicMock(send=self.pipe.append)
        with (patch.object(worker, "parent_process", return_value=parent),
              patch.object(worker.planner, "snapshot", return_value=self.plan),
              patch.object(worker, "Discovery", return_value=self.task),
              patch.object(worker.time, "sleep")):
            scan_preview._child(sink, None, None, self.state, None)
        self.assertEqual([m["revision"] if isinstance(m, dict) else m for m in self.pipe],
                         ["same", None, "same", "done"])
        with patch.object(worker, "serve", side_effect=RuntimeError):
            scan_preview._child(sink, None, None, self.state, None)
            scan_preview._child(sink, None, None, self.state, None, events=True)
        self.assertEqual(self.pipe[-2:], [None, ("failed", "RuntimeError")])


class Service(unittest.TestCase):
    def setUp(self):
        self.state = state()
        self.started = Event()
        self.release = Event()
        self.enterContext(patch.object(scan_preview.protocol.Timing, "save"))
        self.run = self.enterContext(patch.object(scan_preview.PreviewService, "_run"))
        self.run.side_effect = self.run_once

    def run_once(self, epoch, context):
        self.started.set()
        self.release.wait(5)

    def connect(self):
        self.service = scan_preview.PreviewService(".", ".", SESSION)
        self.addCleanup(self.service._thread.join, 3)
        self.addCleanup(self.release.set)
        self.addCleanup(self.service.close)
        self.feed = desk_shortlist.Feed(SESSION, self.service)
        self.feed.poll(self.state, {})
        self.assertTrue(self.started.wait(2))

    def test_single_restart_epoch_fence_and_no_loop(self):
        ready = Event()
        def die(epoch, context):
            if self.run.call_count == 1:
                self.started.set()
                self.release.wait(4)
                raise EOFError()
            self.service._publish(epoch - 1, preview(self.state))
            ready.set()
            raise OSError()
        self.run.side_effect = die
        self.connect()
        exhausted = Event()
        hold = self.service._hold
        def observe(reason):
            hold(reason)
            if reason == "Preview unavailable":
                exhausted.set()
        with patch.object(self.service, "_hold", side_effect=observe):
            self.release.set()
            self.assertTrue(ready.wait(3) and exhausted.wait(3))
            for _ in range(100):
                self.assertIsNone(self.service.poll(self.state))
            self.assertEqual(self.run.call_count, 2)
            self.assertEqual(self.service.reason, "Preview unavailable")

    def test_worker_restart_recovers_this_scan_and_rejects_the_retired_generation(self):
        ready, finish = Event(), Event()
        self.addCleanup(finish.set)

        def recover(epoch, context):
            if self.run.call_count == 1:
                self.started.set()
                self.release.wait(3)
                raise EOFError()
            self.service._publish(epoch, preview(self.state, revision="recovered"))
            self.service._publish(epoch - 1, None)
            ready.set()
            finish.wait(3)

        self.run.side_effect = recover
        self.connect()
        self.release.set()
        try:
            self.assertTrue(ready.wait(2))
            self.feed.poll(self.state, {})
            self.assertEqual(self.feed.preview["revision"], "recovered")
            self.assertTrue(self.service.current(self.feed.preview))
            self.assertEqual(self.run.call_count, 2)
            events = [x["event"] for x in self.service._trace.events]
            self.assertIn("worker_failed", events)
            self.assertIn("received", events)
        finally:
            finish.set()

    def test_dated_rows_revoke_all_keys_even_between_hook_and_dispatch(self):
        self.connect()
        d = scan_desk.Desk()
        d.block = ""
        d.active = planner.prepare(fixtures.BASE, 8, planner.CROSSES)
        d.shortlist, d.progress, d.capture_state = self.feed, "Capturing", self.state
        epoch = self.service._epoch
        original = preview(self.state, as_of_utc=early_check.now())
        original["items"][0]["terms"] = [dict(give=a, take=b) for a, b in original["items"][0]["candidate"]["legs"]]
        original["items"] = [dict(original["items"][0], index=n) for n in range(3)]
        def show(event):
            self.service._publish(epoch, event)
            self.feed.poll(self.state, {})
            scan_desk.render(d)
            return d.rendered_preview
        live = show(original)
        self.assertTrue(live)
        d.block = "Checking shared files"
        d.pause_preview(True)
        scan_desk.render(d)
        self.assertIsNone(d.rendered_preview)
        self.assertEqual(d.submitted_preview["items"], live["items"])
        d.block = ""
        overlay = SimpleNamespace(desk=d, scan_process=object(), preview_keys=live, update_display=Mock())
        events = SimpleQueue()
        with (patch.object(gui, "preview_foreground", return_value=True),
              patch.object(early_check, "queue", return_value=True) as claim):
            for index in range(3):
                handler = gui.preview_handler(overlay, index, events)
                self.assertFalse(handler(False))
                self.assertFalse(handler(True))
            self.assertIsNone(show(("hold", "Checking gold")))
            self.assertEqual(d.submitted_preview["items"], live["items"])
            with self.assertRaises(ValueError):
                early_check.choose(d.submitted_preview, 0, early_check.now())
            self.assertTrue(gui.preview_handler(overlay, 0, events)(False))
            overlay.preview_keys = show(original)
            self.assertFalse(self.service.current(live))
            for _ in range(3):
                gui.ArbitrageOverlay.pick_preview(overlay, *events.get_nowait())
            claim.assert_not_called()
            self.assertFalse(gui.preview_handler(overlay, 2, events)(False))
            gui.ArbitrageOverlay.pick_preview(overlay, *events.get_nowait())
            self.assertEqual(claim.call_args.args[2]["item"]["index"], 2)
            self.assertEqual(claim.call_count, 1)
        self.feed.poll(dict(self.state, capture_id="other"), {})
        self.assertFalse(self.service.current(overlay.preview_keys))
        self.assertIsNone(self.feed.preview)
