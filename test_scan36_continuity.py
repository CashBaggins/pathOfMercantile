"""Filtered lookup failures on a simulated desktop. No desktop input."""
from threading import Event
from unittest.mock import call, patch

from PIL import Image

import game_gui_navigator as nav
import scan_pause
import test_scan28_navigation as sim


OMEN = "Omen of Sanctification"


class PickerDiagnostics(sim.OfflineScan):
    def setUp(self):
        self.device, self.buttons, self.root = self.desktop()
        nav.get_settings().profile = self.root
        self.enterContext(patch.object(nav, "game_is_focused", return_value=True))
        self.owned = self.enterContext(patch.object(nav, "_owns_target", return_value=True))
        self.frame = sim.screens.picker(side=sim.WANT)
        self.picker = nav.Picker(self.frame, nav._search_point(self.frame), True, sim.WANT)

    def test_only_final_grid_saved_without_new_screen_or_result_click(self):
        last = self.frame.copy()
        last.putpixel((1010, 240), (23, 24, 25))
        self.device.screenshot.side_effect = [self.frame, self.frame, last]
        with patch.object(nav.time, "sleep"), self.assertRaises(nav.ActionFailedException):
            nav._select_result(OMEN, sim.WANT, self.picker, filtered=True)
        self.assertEqual(self.device.screenshot.call_count, 3)
        self.buttons.held.assert_not_called()
        saved, = self.root.glob("live/navigation/picker-*.png")
        with Image.open(saved) as grid:
            self.assertEqual(grid.size, (900, 950))
            self.assertEqual(grid.getpixel((30, 10)), (23, 24, 25))
        for _ in range(6):
            nav._diagnose_result(self.picker, sim.WANT, OMEN)
        self.assertEqual(len(list(saved.parent.glob("picker-*.png"))), 6)

    def test_no_private_crop_if_picker_or_ownership_uncertain(self):
        nav._diagnose_result(self.picker, sim.HAVE, OMEN)
        self.owned.return_value = False
        nav._diagnose_result(self.picker, sim.WANT, OMEN)
        self.assertFalse((self.root / "live/navigation").exists())
        self.owned.return_value = True
        with patch.object(nav, "_save_strip", side_effect=OSError("disk")) as save:
            nav._diagnose_result(self.picker, sim.WANT, OMEN)
            save.assert_called_once()

    def test_dismiss_only_a_confirmed_picker_then_require_centered_exchange(self):
        for side in (sim.WANT, sim.HAVE):
            frame = sim.screens.picker(side=side)
            picker = self.picker._replace(frame=frame, side=side)
            self.device.moveTo(*picker.search_point)
            self.device.screenshot.side_effect = [frame] * 4 + [sim.exchange()]
            with patch.object(nav.time, "sleep"), self.assertRaises(nav.MissingResult) as exc:
                nav._select_result(OMEN, side, picker, filtered=True)
            self.assertTrue(nav.dismiss_missing_result(exc.exception))
        self.assertEqual(self.device.press.call_args_list, [call("esc"), call("esc")])
        self.buttons.held.assert_not_called()

    def test_unknown_filter_wrong_side_focus_drift_or_covered_picker_stops_input(self):
        miss = nav.MissingResult(OMEN, sim.WANT, self.picker)
        self.device.moveTo(*miss.point)
        for frame in (sim.screens.picker(side=sim.HAVE), sim.screens.picker(side=None),
                      sim.screens.picker(side=sim.WANT, light=100), sim.obscure(self.frame)):
            self.device.screenshot.return_value = frame
            with self.assertRaises(nav.FocusLost):
                nav.dismiss_missing_result(miss)
        self.device.screenshot.return_value = self.frame
        with patch.object(nav, "game_is_focused", return_value=False), self.assertRaises(nav.FocusLost):
            nav.dismiss_missing_result(miss)
        self.owned.return_value = False
        with self.assertRaises(nav.FocusLost):
            nav.dismiss_missing_result(miss)
        self.owned.return_value = True
        self.device.moveTo(0, 0)
        with self.assertRaises(nav.FocusLost):
            nav.dismiss_missing_result(miss)
        self.device.press.assert_not_called()

    def test_a_lost_frame_or_interruption_does_not_establish_three_misses(self):
        for interrupted in (False, True):
            lost = Event()
            if interrupted:
                lost.set()
            self.device.screenshot.side_effect = [
                self.frame if interrupted else OSError("no frame"), self.frame, self.frame]
            with (patch.object(nav, "focus_lost", lost), patch.object(nav.time, "sleep"),
                  self.assertRaises(nav.ActionFailedException) as exc):
                nav._select_result(OMEN, sim.WANT, self.picker, filtered=True)
            self.assertNotIsInstance(exc.exception, nav.MissingResult)
        self.device.press.assert_not_called()

    def test_ambiguous_exit_never_repeats_escape_or_advances_input(self):
        self.device.moveTo(*self.picker.search_point)
        self.device.screenshot.side_effect = [self.frame, self.frame]
        pairs = [["Divine Orb", OMEN], ["Divine Orb", "Chaos Orb"]]
        checkpoint = scan_pause.DiscoveryProgress(pairs)
        miss = nav.MissingResult(OMEN, sim.WANT, self.picker)
        groups = [dict(base_currency="Divine Orb", target_currencies=[OMEN, "Chaos Orb"])]
        with (patch.object(nav, "open_trade_window"),
              patch.object(nav, "select_currency", side_effect=[True, miss]),
              self.assertRaisesRegex(nav.FocusLost, "dismissal unconfirmed")):
            sim.scanner.capture_cycle(36, groups, checkpoint)
        self.assertEqual(checkpoint.missing, {0: OMEN})
        self.assertEqual(len(checkpoint), 0)
        self.device.press.assert_called_once_with("esc")
        self.device.screenshot.side_effect = [self.frame, OSError("unavailable"), sim.exchange()]
        self.assertEqual(nav._exchange_layout(resuming=True), "picker")
        with self.assertRaises(nav.FocusLost):
            nav._exchange_layout(resuming=True)
        self.assertEqual(nav._exchange_layout(resuming=True), "centered")
        self.device.press.assert_called_once_with("esc")

    def test_focused_or_ambiguous_failure_pauses_even_with_a_clear_picker(self):
        groups = [dict(base_currency="Divine Orb", target_currencies=[OMEN])]
        for progress, error in (
                ([], nav.MissingResult(OMEN, sim.WANT, self.picker)),
                (scan_pause.DiscoveryProgress([["Divine Orb", OMEN]]), nav.ActionFailedException("click"))):
            with (patch.object(nav, "open_trade_window"),
                  patch.object(nav, "select_currency", side_effect=[True, error]),
                  self.assertRaises(nav.FocusLost)):
                sim.scanner.capture_cycle(36, groups, progress)
            self.assertEqual(len(progress), 0)
            self.assertFalse(getattr(progress, "missing", {}))
        self.device.press.assert_not_called()

    def test_unavailable_base_skips_group_and_later_target_only(self):
        div, chaos, ex = "Divine Orb", "Chaos Orb", "Exalted Orb"
        checkpoint = scan_pause.DiscoveryProgress([[OMEN, div], [OMEN, ex], [chaos, OMEN], [chaos, ex]])
        groups = [dict(base_currency=OMEN, target_currencies=[div, ex]),
                  dict(base_currency=chaos, target_currencies=[OMEN, ex])]
        with (patch.object(nav, "open_trade_window"),
              patch.object(nav, "dismiss_missing_result", return_value=True) as dismiss,
              patch.object(nav, "select_currency",
                           side_effect=[nav.MissingResult(OMEN, sim.HAVE, self.picker), True, True]) as select,
              patch.object(nav, "capture_market_data") as save):
            sim.scanner.capture_cycle(36, groups, checkpoint)
        self.assertEqual(select.call_args_list, [call(OMEN, sim.HAVE), call(chaos, sim.HAVE), call(ex, sim.WANT)])
        dismiss.assert_called_once()
        save.assert_called_once_with(scan_id=36, screenshot_index=3, currency_want=ex, currency_have=chaos)
        self.assertEqual(checkpoint.missing, {0: OMEN, 1: OMEN, 2: OMEN})
        self.assertEqual(len(checkpoint), 4)
