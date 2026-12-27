"""Private input never required. Fake navigation, real planner, OCR queue, coverage and watcher."""
from copy import deepcopy
from datetime import datetime, timezone
from queue import SimpleQueue
from types import SimpleNamespace
import unittest
import time
from unittest.mock import Mock, patch

import arbitrage_opportunity as engine
import desk_quotes
import early_check as early
import game_data_get as scanner
import game_gui_navigator as nav
import gui
import preview_worker
import scan_pause
import scan_planner as planner
import scan_protocol as protocol
import test_scan_planner as fixtures
from test_scan_planner import SESSION


class HandoffTests(unittest.TestCase):
    poll = fixtures.ManualScanTests.poll

    def setUp(self):
        fixtures.ManualScanTests.setUp(self)
        self.request = self.desk.start()
        self.configured = planner.bind(self.root, self.root, SESSION, 0, self.request)
        self.file = planner.path(self.root, SESSION, 0)
        self.device = device = Mock(FocusLost=scan_pause.FocusLost, focus_lost=None)
        self.enterContext(patch.object(scanner, "nav", device))
        # This fixture calls the single-step preview, outside its retrying
        # service loop. Schedule the pulse before the read instead of racing
        # a Windows replace. Busy heartbeat handling has its own queue tests.
        self.enterContext(patch.object(protocol, "_keep_alive", return_value=None))
        self.enterContext(patch.object(preview_worker, "DigitReader", return_value=self.reader))
        device.capture_market_data.side_effect = self.capture
        device.select_currency.side_effect = self.select
        device.require_game_focus.side_effect = self.assert_focus
        device._exchange_layout.return_value = None
        self.calls = []
        self.pick = self.value = None
        self.point = 9
        self.interrupt = self.stale = self.lost = False
        self.delivery = None
        self.wait_for_signal = early.Handoff.wait
        self.enterContext(patch.object(early.Handoff, "wait", lambda h: self.drain(h)))

    def assert_focus(self):
        if self.device.focus_lost and self.device.focus_lost.is_set():
            raise scan_pause.FocusLost("Game interrupted")

    def select(self, name, side):
        if len(self.calls) == 8 and self.interrupt and not self.pick:
            self.issue()
            raise scan_pause.FocusLost("Picker open")

    def issue(self):
        self.pick = early.choose(self.value, 0, early.now())
        self.desk.capture_state = self.state
        overlay = SimpleNamespace(scan_process=object(), desk=self.desk, update_display=Mock())
        with patch.object(gui, "PROFILE", self.root):
            gui.ArbitrageOverlay.pick_preview(overlay, self.value, 0, self.pick["pressed"])
            gui.ArbitrageOverlay.pick_preview(overlay, self.value, 0, early.now())
        self.assertEqual(self.desk.queued, self.pick)
        panel, _ = gui.scan_desk.render(self.desk)
        self.assertEqual(panel.size, (gui.scan_desk.WIDTH, gui.scan_desk.HEIGHT))
        self.assertIsNone(self.desk.rendered_preview)
        overlay.update_display.assert_called_once()
        self.assertFalse(early.queue(self.root, self.state, self.pick))

    def capture(self, scan_id, screenshot_index, currency_have, currency_want, **identity):
        self.calls.append((scan_id, screenshot_index))
        if scan_id == 0 and len(self.calls) == self.point:
            self.issue()  # Arrives during a write. Return only after this lot is complete.
            self.assertFalse(self.device.close_for_handoff.called)
        self.state = protocol.read(self.root/"run_state.json")
        if scan_id == 1 and screenshot_index == 0:
            self.desk.poll(self.root, self.root, {}, None, None, True)
            self.assertEqual(self.desk.active["preview_ref"], early.reference(self.pick))
        lot = f"scan_{scan_id:06d}_{screenshot_index:03d}"
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        meta = dict(scan_id=scan_id, session=SESSION, league="L", lot_id=lot, currency_have=currency_have,
                    currency_want=currency_want, timestamp_utc=stamp, **identity)
        protocol.write(self.root/"pending"/(lot+".json"), meta)
        (self.root/"pending"/(lot+".png")).write_bytes(b"mock")
        if scan_id == 0 and screenshot_index == 7:
            protocol.write(self.root / "capture_status.json",
                           dict(capture_id=self.state["capture_id"], at=time.time()))
            self.process_ocr()
            worker = preview_worker.Discovery(self.root, self.root, self.state)
            worker.update(lambda v: setattr(self, "value", dict(v, generation=1)))
            self.assertTrue(self.value["items"])
            self.assertEqual(self.state["phase"], "capturing")

    def process_ocr(self):
        # The isolated queue has no independent laptop heartbeat. Publish
        # the fixture's real progress even on a busy test volume.
        self.queue.poll()
        pulse = self.root / "ocr_status.json"
        protocol.write(pulse, dict(protocol.read(pulse), at=time.time()))

    def drain(self, handoff):
        import win32event
        # Real signal, no blocking in tests. The last posted book is still pending.
        self.assertEqual(win32event.WaitForSingleObject(handoff.ready, 0), win32event.WAIT_TIMEOUT)
        if self.lost:
            self.device.focus_lost.set()
        self.process_ocr()
        engine.poll_scan()
        self.assertEqual(win32event.WaitForSingleObject(handoff.ready, 0), win32event.WAIT_OBJECT_0)
        self.wait_for_signal(handoff)  # Real process wake-up, already signalled above.
        self.prior = protocol.read(self.alert)
        self.assertEqual(self.prior["plan"]["mode"], "early_stop")
        self.assertFalse(self.prior["profitable"])
        import market_evidence
        self.assertNotIn("best_loop", self.prior)
        self.assertIsNone(market_evidence.confirmation(self.prior))
        self.assertFalse(engine.OPPORTUNITY_LOG_FILE.exists())
        self.assertFalse(engine.ROBUST_RATES_LOG_FILE.exists())
        self.assertFalse(self.file.with_suffix(".input.json").exists())
        if self.stale:
            pulse = self.root/"ocr_status.json"
            protocol.write(pulse, dict(protocol.read(pulse), service="new"))
        if self.delivery:
            self.delivery()

    def run_scan(self):
        scanner.run_plan(self.root, self.root, SESSION, 0, self.configured, "L",
                         self.request, self.device, scanner.capture_cycle)

    def finish(self):
        self.process_ocr()
        engine.poll_scan()
        return protocol.read(self.alert)

    def test_inflight_pin_then_late_arrival_then_fresh_focus(self):
        self.run_scan()
        record = self.finish()
        self.assertTrue(record["profitable"])
        self.desk.queued = None
        self.poll()
        self.assertTrue(gui.desk_assessment.official(record))
        self.assertTrue(self.desk.evidence["reports"])
        self.assertEqual(self.desk.evidence["change"]["failed"], 0)
        self.assertEqual(self.calls, [(0, i) for i in range(9)] + [(1, i) for i in range(3)])
        self.assertEqual(record["plan"]["selected"], self.pick["item"]["candidate"])
        self.assertEqual(desk_quotes.previous_terms(self.prior, record), self.pick["item"]["terms"])
        self.assertEqual(record["plan"]["preview_ref"], early.reference(self.pick))
        self.assertNotEqual(protocol.read(self.root/"run_state.json")["capture_id"], self.pick["capture_id"])
        self.assertEqual(self.prior["coverage"]["verified"], 9)
        self.assertEqual(self.prior["coverage"]["markets"][-1]["status"], "unvisited")
        history = gui.scan_desk.market_search.history(self.root)
        self.assertIn("Stopped at 9/10", history[-1]["title"])
        self.assertEqual(self.device.open_trade_window.call_count, 2)
        self.device.close_for_handoff.assert_called_once()
        self.device.verify_closed_exchange.assert_called_once()
        self.assertIn("verified_quote", self.file.with_suffix(".choice.jsonl").read_text())
        self.assertEqual(len(list((self.root/"completed").glob("*.png"))), 12)

    def test_failed_trailing_discovery_read_keeps_verified_books_distinct_from_unvisited(self):
        original = self.reader.read.side_effect

        def read(image):
            if image.stem == "scan_000000_008":
                raise ValueError("unreadable late book")
            return original(image)

        self.reader.read.side_effect = read
        self.run_scan()
        report = self.prior["coverage"]
        self.assertEqual(report["verified"], 8)
        self.assertEqual([m["status"] for m in report["markets"][-2:]], ["excluded", "unvisited"])
        self.assertTrue(self.finish()["profitable"])

    def test_failed_focused_book_cannot_promote_preview(self):
        self.run_scan()
        self.reader.read.side_effect = ValueError("missing digits")
        result = self.finish()
        self.assertTrue(result.get("problem"))
        self.assertFalse(result.get("profitable"))
        self.assertFalse(engine.OPPORTUNITY_LOG_FILE.exists())
        self.assertIn("unavailable", self.file.with_suffix(".choice.jsonl").read_text())

    def test_unclear_return_to_trader_stops_before_opening_another_exchange(self):
        self.device.verify_closed_exchange.side_effect = scan_pause.FocusLost("still open")
        with patch.object(scan_pause, "wait_for_request", side_effect=SystemExit(23)), self.assertRaises(SystemExit):
            self.run_scan()
        self.assertEqual(self.device.open_trade_window.call_count, 1)
        self.device.close_for_handoff.assert_called_once()
        self.assertEqual(self.prior["coverage"]["verified"], 9)
        self.assertIn("paused", self.file.with_suffix(".choice.jsonl").read_text())

    def test_final_market_race_and_no_second_launch(self):
        self.point = 10
        self.run_scan()
        self.assertTrue(self.finish()["profitable"])
        self.assertEqual(self.prior["coverage"]["verified"], 10)
        self.assertFalse(early.queue(self.root, self.state, self.pick))
        focused = planner.snapshot(self.root, SESSION, 1)
        with self.assertRaises(ValueError):
            planner.bind(self.root, self.root, SESSION, 1, focused)

    def test_cross_run_choice_cannot_be_queued(self):
        self.point = None
        self.run_scan()
        wrong = dict(early.choose(self.value, 0, early.now()), capture_id="other")
        self.assertFalse(early.queue(self.root, self.state, wrong))
        with self.assertRaises(ValueError):
            early.verify_pick(wrong, self.state, 9)

    def test_no_choice_uses_entire_plan_and_late_key_loses(self):
        self.point = None
        self.run_scan()
        self.assertFalse(early.queue(self.root, self.state, early.choose(self.value, 0, early.now())))
        record = self.finish()
        self.assertEqual(record["plan"]["mode"], "discovery")
        self.assertTrue(record["plan"]["candidates"])
        self.assertEqual(len(self.calls), 10)
        self.device.close_for_handoff.assert_not_called()
        self.device.close_trade_window.assert_called_once()

    def test_lost_focus_while_ocr_drains_requires_resume_before_input(self):
        self.lost = True
        def verify_pause(*args, **kwargs):
            self.assertEqual(self.device.open_trade_window.call_count, 1)
        with patch.object(scan_pause, "wait_for_request", side_effect=verify_pause) as wait, patch.object(scan_pause.time, "sleep"):
            self.run_scan()
        wait.assert_called_once()
        self.assertTrue(self.finish()["profitable"])

    def test_picker_interruption_never_escapes_or_reopens_without_consent(self):
        self.interrupt = True
        with patch.object(scan_pause, "wait_for_request", side_effect=SystemExit(23)), self.assertRaises(SystemExit):
            self.run_scan()
        self.device.close_for_handoff.assert_not_called()
        self.device.close_trade_window.assert_not_called()
        self.assertEqual(self.device.open_trade_window.call_count, 1)
        self.assertEqual(self.prior["handoff"]["boundary"], 8)
        self.assertEqual(len(self.calls), 8)

    def test_changed_service_prevents_handoff(self):
        self.stale = True
        with self.assertRaises(ValueError):
            self.run_scan()
        self.assertEqual(len(self.calls), 9)
        self.assertIn("unavailable", self.file.with_suffix(".choice.jsonl").read_text())

    def test_missing_selector_stops_after_confirmed_dismissal_without_new_navigation(self):
        def miss(name, side):
            if len(self.calls) == 8 and not self.pick:
                self.issue()
                raise nav.MissingResult(name, side, SimpleNamespace(search_point=(1, 1)))

        self.device.MissingResult = nav.MissingResult
        self.device.select_currency.side_effect = miss
        self.device.dismiss_missing_result.return_value = True
        self.run_scan()
        self.assertEqual(self.prior["handoff"]["boundary"], 9)
        self.assertEqual(self.prior["coverage"]["markets"][8]["reason"], "Selector unresolved")
        self.assertTrue(self.finish()["profitable"])
        self.assertEqual(len(self.calls), 8 + 3)

    def test_aborted_write_does_not_launch_or_claim_a_boundary(self):
        issue = self.issue

        def interrupted():
            issue()
            raise SystemExit("capture aborted")

        self.issue = interrupted
        with self.assertRaises(SystemExit):
            self.run_scan()
        self.device.close_for_handoff.assert_not_called()
        self.assertEqual(self.device.open_trade_window.call_count, 1)
        state = protocol.read(self.root / "run_state.json")
        self.assertEqual(state["phase"], "aborted")
        self.assertNotIn("handoff", state)
        self.assertIn("before_boundary", self.file.with_suffix(".choice.jsonl").read_text())

    def test_no_watcher_or_no_receipt_means_no_fresh_check(self):
        with patch.object(early.Handoff, "wait"), self.assertRaises(protocol.Pending):
            self.run_scan()
        self.assertEqual(self.device.open_trade_window.call_count, 1)
        self.assertEqual(protocol.read(self.root/"run_state.json")["last_scan_id"], 0)
        self.assertEqual(len(self.calls), 9)
        self.assertIn("unavailable", self.file.with_suffix(".choice.jsonl").read_text())

    def test_transient_desk_error_before_ocr_or_cursor_does_not_spend_the_pin(self):
        import win32event

        def drain(gate):
            def waiting():
                self.assertEqual(win32event.WaitForSingleObject(gate.ready, 0), win32event.WAIT_TIMEOUT)
            with patch.object(gui.scan_desk, "read_json", side_effect=OSError):
                self.desk.poll(self.root, self.root, {}, None, None, True)
            waiting()
            self.desk.poll(self.root, self.root, {}, None, None, True, failure="Run changed during read")
            waiting()
            self.process_ocr()
            with patch.object(protocol, "service_id", side_effect=protocol.Offline):
                self.desk.poll(self.root, self.root, {}, None, None, True)
            waiting()
            # Alert publication and cursor commit are separate. Recover without
            # re-running the analysis or treating its absence as an empty quote.
            with patch.object(engine, "set_last_processed_scan", return_value=False):
                engine.poll_scan()
            waiting()
            with patch.object(engine, "run_analysis") as rerun:
                engine.poll_scan()
                rerun.assert_not_called()
            self.assertEqual(win32event.WaitForSingleObject(gate.ready, 0), win32event.WAIT_OBJECT_0)
            self.wait_for_signal(gate)

        with patch.object(early.Handoff, "wait", drain):
            self.run_scan()
        checked = self.finish()
        self.assertEqual(checked["plan"]["preview_ref"], early.reference(self.pick))
        self.assertEqual(self.calls, [(0, i) for i in range(9)] + [(1, i) for i in range(3)])

    def cancellation(self):
        import win32event
        event = win32event.CreateEvent(None, True, False, None)
        self.addCleanup(event.Close)
        self.enterContext(patch.object(scan_pause, "cancel_handle", event))
        return lambda: win32event.SetEvent(event)

    def test_cancel_during_lot_write_retains_lot_and_preempts_queued_check(self):
        cancel = self.cancellation()
        original = self.issue

        def stop():
            original()
            cancel()

        self.issue = stop
        with self.assertRaises(SystemExit) as exc:
            self.run_scan()
        self.assertEqual(exc.exception.code, protocol.EXIT_CANCELLED)
        self.assertTrue((self.root/"pending"/"scan_000000_008.png").exists())
        state = protocol.read(self.root/"run_state.json")
        self.assertEqual((state["phase"], state["last_scan_id"]), ("aborted", 0))
        self.assertNotIn("handoff", state)
        self.device.close_for_handoff.assert_not_called()

    def test_cancel_during_drain_retains_history_without_launching_confirmation(self):
        cancel = self.cancellation()

        def stop(gate):
            cancel()
            self.wait_for_signal(gate)

        with patch.object(early.Handoff, "wait", stop), self.assertRaises(SystemExit) as exc:
            self.run_scan()
        self.assertEqual(exc.exception.code, protocol.EXIT_CANCELLED)
        self.assertEqual(self.device.open_trade_window.call_count, 1)
        self.assertIn("cancelled", self.file.with_suffix(".choice.jsonl").read_text())
        saved = self.finish()
        self.assertEqual(saved["coverage"]["verified"], 9)
        self.assertFalse(saved["profitable"])
        self.assertFalse(planner.path(self.root, SESSION, 1).exists())

    def test_cancel_wins_race_with_ready(self):
        cancel = self.cancellation()
        wait = self.wait_for_signal

        def both(gate):
            cancel()  # drain() has already verified that ready is signalled.
            wait(gate)

        self.wait_for_signal = both
        with self.assertRaises(SystemExit) as exc:
            self.run_scan()
        self.assertEqual(exc.exception.code, protocol.EXIT_CANCELLED)
        self.assertEqual(self.device.open_trade_window.call_count, 1)
        self.assertEqual(protocol.read(self.root/"run_state.json")["last_scan_id"], 0)
        self.assertFalse(planner.path(self.root, SESSION, 1).exists())

    def test_tampered_terms_rejected(self):
        def changed():
            path = self.file.with_suffix(".choice.json")
            value = protocol.read(path)
            value["item"]["terms"][0]["offered"] += 1
            protocol.write(path, value)
        self.delivery = changed
        with self.assertRaises(ValueError):
            self.run_scan()
        self.assertEqual(self.device.open_trade_window.call_count, 1)

    def test_fresh_check_can_lose(self):
        def moved():
            self.prices[fixtures.C, fixtures.A] = (8, 10)
        self.delivery = moved
        self.run_scan()
        result = self.finish()
        self.assertFalse(result["profitable"])
        self.assertFalse(engine.OPPORTUNITY_LOG_FILE.exists())
        self.assertEqual(result["plan"]["selected"], self.pick["item"]["candidate"])


class Shortcuts(unittest.TestCase):
    def test_cancel_is_bound_to_child_not_the_next_manual_launch(self):
        import win32event
        old = win32event.CreateEvent(None, True, False, None)
        new = win32event.CreateEvent(None, True, False, None)
        self.addCleanup(old.Close)
        self.addCleanup(new.Close)
        panel = SimpleNamespace(cancel_event=old, scan_process=object(), desk=Mock(), update_display=Mock())
        pending = SimpleQueue()
        key = gui.cancel_handler(panel, pending)
        with patch.object(gui, "preview_foreground", return_value=False):
            self.assertTrue(key(False))
            self.assertTrue(key(True))
        with patch.object(gui, "preview_foreground", return_value=True):
            self.assertFalse(key(False))
            self.assertFalse(key(True))
        panel.cancel_event = new
        gui.ArbitrageOverlay.cancel_scan(panel, pending.get_nowait()[1])
        self.assertEqual(win32event.WaitForSingleObject(new, 0), win32event.WAIT_TIMEOUT)
        gui.ArbitrageOverlay.cancel_scan(panel, new)
        self.assertTrue(panel.desk.cancelling)
        self.assertEqual(win32event.WaitForSingleObject(new, 0), win32event.WAIT_OBJECT_0)

    def test_locked_pause_response_or_cleanup_cannot_trigger_input_or_mask_cancel(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        root = Path(self.enterContext(TemporaryDirectory()))
        state = dict(session=SESSION, last_scan_id=1)
        path = scan_pause.marker(root, SESSION, 1)
        path.parent.mkdir(parents=True, exist_ok=True)
        device = Mock()
        decision = dict(token="fixture", cancel=True)
        with patch.object(scan_pause.uuid, "uuid4", return_value=SimpleNamespace(hex="fixture")), \
                patch.object(protocol, "read", side_effect=[PermissionError(), decision]), \
                patch.object(Path, "unlink", side_effect=PermissionError()), \
                patch.object(scan_pause.time, "sleep") as tick, self.assertRaises(SystemExit) as end:
            # No actual files are needed to check transition ownership.
            with patch.object(protocol, "write"):
                scan_pause.wait_for_request(root, state, 1, device)
        self.assertEqual(end.exception.code, protocol.EXIT_CANCELLED)
        tick.assert_called_once_with(0.15)

    def test_unfocused_resume_cannot_survive_a_locked_response_file(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        root = Path(self.enterContext(TemporaryDirectory()))
        state = dict(session=SESSION, last_scan_id=1)
        device = Mock()
        device.game_is_focused.side_effect = [False, True, True]
        ids = [SimpleNamespace(hex=name) for name in ("old", "new")]
        stale = dict(token="old")
        with patch.object(scan_pause.uuid, "uuid4", side_effect=ids), \
                patch.object(protocol, "read", side_effect=[stale, stale, dict(token="new", cancel=True)]), \
                patch.object(protocol, "write") as write, patch.object(Path, "unlink", side_effect=PermissionError), \
                patch.object(scan_pause.time, "sleep"), self.assertRaises(SystemExit) as end:
            scan_pause.wait_for_request(root, state, 1, device)
        self.assertEqual(end.exception.code, protocol.EXIT_CANCELLED)
        self.assertEqual([call.args[1]["token"] for call in write.call_args_list], ["old", "new"])

    def test_hook_holds_displayed_snapshot_not_reordered_or_missing_row(self):
        screen = SimpleNamespace(preview_keys={"items": ["first", "second"]})
        original = deepcopy(screen.preview_keys)
        pending = SimpleQueue()
        key = gui.preview_handler(screen, 1, pending)
        with patch.object(gui, "preview_foreground", return_value=True):
            self.assertFalse(key(False))
            screen.preview_keys = {"items": ["second", "first"]}
            self.assertFalse(key(False))
            screen.preview_keys = None
            self.assertFalse(key(True))
            self.assertTrue(key(False))
            self.assertTrue(key(True))
        snapshot, row, _ = pending.get_nowait()
        self.assertEqual((snapshot, row), (original, 1))
        self.assertTrue(pending.empty())

    def test_wrong_foreground_and_nonexistent_slot_pass_through(self):
        panel = SimpleNamespace(preview_keys={"items": [1]})
        pending = SimpleQueue()
        with patch.object(gui, "preview_foreground", return_value=False):
            key = gui.preview_handler(panel, 0, pending)
            self.assertTrue(key(False))
            self.assertTrue(key(True))
        with patch.object(gui, "preview_foreground", return_value=True):
            self.assertTrue(gui.preview_handler(panel, 1, pending)(False))
        self.assertTrue(pending.empty())

    def test_escape_only_on_confirmed_exchange(self):
        with (patch.object(nav, "require_game_focus"), patch.object(nav, "_screen", return_value=Mock()),
              patch.object(nav, "_search_point", return_value=None), patch.object(nav, "_all_state", return_value=None),
              patch.object(nav.labels, "picker_side", return_value="want") as side,
              patch.object(nav, "_layout_in", return_value="centered") as layout,
              patch.object(nav, "_owns_target", return_value=True) as owner,
              patch.object(nav, "close_trade_window") as close):
            with self.assertRaises(scan_pause.FocusLost):
                nav.close_for_handoff()
            side.return_value = None
            owner.return_value = False
            with self.assertRaises(scan_pause.FocusLost):
                nav.close_for_handoff()
            owner.return_value = True
            nav.close_for_handoff()
            with self.assertRaises(scan_pause.FocusLost):
                nav.verify_closed_exchange()
            layout.return_value = None
            nav.verify_closed_exchange()
            with self.assertRaises(scan_pause.FocusLost):
                nav.close_for_handoff()
            close.assert_called_once()

    def test_never_blind_escape_or_open(self):
        with (patch.object(nav, "require_game_focus"), patch.object(nav, "_screen", return_value=Mock()),
              patch.object(nav, "_all_state", return_value=True), patch.object(nav, "close_trade_window") as close):
            with self.assertRaises(scan_pause.FocusLost):
                nav.close_for_handoff()
            with self.assertRaises(scan_pause.FocusLost):
                nav.verify_closed_exchange()
            close.assert_not_called()
