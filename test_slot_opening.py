"""Offline protocol tests. There is no actual keyboard, window or cursor."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from PIL import Image
from pyscreeze import Box
import game_gui_navigator as nav
import test_exchange_navigation as controls
import test_scan28_navigation as scan

HAVE, WANT = nav.labels.HAVE, nav.labels.WANT
PRIVATE = os.getenv("POM_OPENING_EVIDENCE")


def banner(side):
    return Box(1514 if side == HAVE else 848, 245, 198, 40 if side == HAVE else 39)


def hidden(side):
    frame = scan.exchange()
    x, y, w, h = nav._slot_region(side)
    frame.paste("black", (x, y, x + w, y + h))
    return frame


def perturbed(side):
    frame = hidden(side)
    with Image.open(nav.config["navigation"]["pre_screenshot_hover_target"]["template"]) as ratio:
        frame.paste(ratio, (1181, 218))
    return frame


class Opening(TestCase):
    setUp = controls.FocusTests.setUp

    def open(self, side, frames, point=None):
        self.screen.side_effect = frames
        self.screen.reset_mock()
        spot = banner(side)
        nav.pyautogui.locateOnScreen.return_value = spot
        with patch.object(nav, "gaussian_random_point_in_rect", return_value=point or (spot.left + 80, 319)):
            nav._find_and_click(side)
        return self.screen.call_count

    def test_openings_do_not_depend_on_currency_or_exact_banner_after_motion(self):
        for side in (WANT, HAVE):
            for frame in (scan.exchange(), perturbed(side)):
                self.assertEqual(self.open(side, [frame]), 1)
            # Neither a single unrelated banner nor a blank frame is authority.
            self.assertEqual(self.open(side, [hidden(side), scan.exchange()]), 2)
            self.assertEqual(self.open(side, [OSError("busy"), scan.exchange()]), 2)
        self.assertEqual(self.down.call_count, 8)
        self.assertEqual(self.move.call_count, 8)

    def test_no_click_on_missing_or_contradictory_layout(self):
        for side in (WANT, HAVE):
            moved = hidden(side)
            with Image.open(nav.config["navigation"][side]["template"]) as image:
                moved.paste(image, (banner(side).left + 6, 245))
            wrong = perturbed(side)
            other = HAVE if side == WANT else WANT
            with Image.open(nav.config["navigation"][other]["template"]) as image:
                wrong.paste(image, (banner(side).left, 245))
            shifted = hidden(side)
            with Image.open(nav.config["navigation"]["pre_screenshot_hover_target"]["template"]) as ratio:
                shifted.paste(ratio, (1187, 218))
            for frame in (
                shifted,
                controls.exchange(1070),
                controls.picker(side=side),
                moved,
                wrong,
                Image.new("RGB", (1280, 720)),
            ):
                with self.assertRaises(nav.FocusLost):
                    self.open(side, [frame, scan.exchange()])
                self.assertEqual(self.screen.call_count, 1)
            with self.assertRaises(nav.FocusLost):
                self.open(side, [hidden(side)] * 2)
            self.assertEqual(self.screen.call_count, 2)
        self.down.assert_not_called()

    def test_interruption_cannot_inherit_side(self):
        self.move.side_effect = lambda *a, **k: self.lost.set()
        for side in (WANT, HAVE):
            with self.assertRaisesRegex(nav.FocusLost, "independent"):
                self.open(side, [perturbed(side)])
            self.down.assert_not_called()
        self.open(WANT, [scan.exchange()])
        self.down.assert_called_once()

    def test_flicker_while_verifying_or_pointer_drift(self):
        nav.pyautogui.locateOnScreen.return_value = banner(WANT)

        def read():
            self.lost.set()
            return scan.exchange()

        self.screen.side_effect = read
        with self.assertRaises(nav.FocusLost):
            nav._find_and_click(WANT)
        with patch.object(nav.pyautogui, "position", return_value=(0, 0)), self.assertRaises(nav.FocusLost):
            self.open(WANT, [scan.exchange()])
        self.down.assert_not_called()

    def test_no_repeat_after_uncertain_mouse_down(self):
        nav.pyautogui.locateOnScreen.return_value = banner(WANT)
        self.screen.return_value = scan.exchange()
        self.down.return_value.__exit__.side_effect = OSError("release uncertain")
        with self.assertRaisesRegex(nav.FocusLost, "outcome uncertain"):
            nav.select_currency("Chaos Orb", WANT)
        self.down.assert_called_once()
        self.move.assert_called_once()
        self.typewrite.assert_not_called()

    def test_only_reobserve_an_unclear_search_or_tab(self):
        for side in (HAVE, WANT):
            for search in (True, False):
                live = controls.picker(light=155 if search else 100, side=side)
                page = nav.Picker(live, (1393, 1253), search, side)
                self.screen.side_effect = [scan.obscure(live), live]
                nav._picker_click(page.search_point if search else (890, 220), page)
        self.assertEqual(self.click.call_count, 4)
        self.assertEqual(self.move.call_count, 4)

    def test_bounded_diagnostics_and_no_foreign_capture(self):
        with TemporaryDirectory() as path:
            self.settings.return_value.profile = Path(path)
            for i in range(8):
                nav._diagnose_opening(scan.exchange(), WANT, (978, 335))
            files = list(Path(path).rglob("*.png"))
            self.assertEqual(len(files), 6)
            with Image.open(files[0]) as im:
                self.assertEqual(im.size, (222, 64))
            self.owns.return_value = False
            with patch.object(Image.Image, "save") as save:
                nav._diagnose_opening(scan.exchange(), HAVE, (1540, 321))
                save.assert_not_called()

    @skipUnless(PRIVATE, "Optional private recording header crops")
    def test_two_recorded_stable_controls_and_fault_injection(self):
        for n, point in ((31, (978, 335)), (32, (1009, 319))):
            with Image.open(Path(PRIVATE) / f"{n}-20.png") as shot:
                frame = Image.new("RGB", (2560, 1440))
                frame.paste(shot.resize((1280, 347), Image.Resampling.BICUBIC), (640, 128))
            self.assertEqual(self.open(WANT, [frame], point), 1)
            frame.paste("black", (836, 233, 1058, 297))
            self.screen.return_value = frame
            self.screen.side_effect = None
            self.assertFalse(
                nav._banner_matches(nav.config["navigation"][WANT]["template"], banner(WANT), 0.8)
            )
            self.assertEqual(self.open(WANT, [frame], point), 1)
        self.assertEqual(self.down.call_count, 4)


@skipUnless(PRIVATE, "Optional private discovery and refresh requests")
class WholePlans(TestCase):
    def test_discovery_and_focus_through_real_opening_guard(self):
        original = scan.phases
        for n, affected in ((31, 4), (32, 1)):

            def frames(name, side, returned, number):
                seq = original(name, side, returned, number)
                initial = next(seq)
                if side == WANT and number == affected:
                    yield hidden(side)
                    yield perturbed(side)
                else:
                    yield initial
                yield from seq

            pairs = json.loads((Path(PRIVATE) / f"pairs{n}.json").read_text())
            with self.subTest(scan=n), patch.object(scan, "phases", frames):
                case = scan.WholeScan()
                try:
                    case.exercise(pairs, scan_id=n)
                finally:
                    case.doCleanups()
