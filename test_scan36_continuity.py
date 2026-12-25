"""Filtered lookup failures on a simulated desktop. No desktop input."""
from unittest.mock import patch

from PIL import Image

import game_gui_navigator as nav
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
