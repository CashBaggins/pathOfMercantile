"""Action history, interruptions and offline end-to-end scanner regressions."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import call, Mock, patch

import numpy as np
from PIL import Image
from pyscreeze import Box

import game_data_get as scanner
import game_gui_navigator as nav
import test_book_capture as books
import test_exchange_labels as text
import test_exchange_navigation as screens

HAVE, WANT = nav.labels.HAVE, nav.labels.WANT
PRIVATE = os.getenv("POM_SCAN28_PICKER")


def obscure(frame):
    frame = frame.copy()
    for area in ((690, 120, 1350, 237), (1520, 1220, 1600, 1288)):
        frame.paste((40, 40, 40), area)
    return frame


class Evidence(unittest.TestCase):
    setUp = screens.FocusTests.setUp

    def test_verified_click_establishes_side_until_interruption(self):
        initial = screens.picker("Chaos Orb", side=None)
        self.screen.side_effect = [initial, obscure(initial), screens.exchange(1514, "Chaos Orb", WANT)]
        with patch.object(nav, "_find_and_click", return_value=True):
            nav.select_currency("Chaos Orb", WANT)
        self.down.assert_called_once()
        self.typewrite.assert_not_called()
        self.lost.set()
        self.screen.side_effect = [initial]
        with self.assertRaisesRegex(nav.FocusLost, "interruption"):
            nav._open_all_currencies(WANT)

    def test_focus_interruption_requires_independent_picker_before_click(self):
        before = screens.picker("Chaos Orb", side=WANT)
        self.move.side_effect = lambda *a, **kw: self.lost.set()
        self.screen.return_value = obscure(before)
        with self.assertRaises(nav.FocusLost):
            nav._select_result("Chaos Orb", WANT, nav.Picker(before, (1393, 1253), True, WANT))
        self.down.assert_not_called()

    def test_visible_result_does_not_need_a_clear_button(self):
        before = screens.picker("Chaos Orb", side=WANT)
        before.paste("black", (1520, 1220, 1600, 1288))
        self.screen.side_effect = [before, obscure(before), screens.exchange(1514, "Chaos Orb", WANT)]
        with patch.object(nav, "_find_and_click"):
            nav.select_currency("Chaos Orb", WANT)
        self.down.assert_called_once()
        self.typewrite.assert_not_called()

    def test_typed_search_can_settle_with_the_heading_covered(self):
        blank = screens.picker(side=WANT)
        target = obscure(screens.picker("Chaos Orb", side=WANT))
        self.screen.side_effect = [blank, blank, obscure(blank), target, target,
                                   screens.exchange(1514, "Chaos Orb", WANT)]
        with patch.object(nav, "_find_and_click"):
            nav.select_currency("Chaos Orb", WANT)
        self.down.assert_called_once()
        self.assertEqual("".join(c.args[0] for c in self.typewrite.call_args_list), "Chaos Orb")

    def test_missing_search_field_is_only_critical_when_using_it(self):
        self.screen.side_effect = [screens.picker(side=WANT)] + [obscure(screens.picker(side=WANT))] * 2
        with patch.object(nav, "_find_and_click"), self.assertRaisesRegex(nav.FocusLost, "search field"):
            nav.select_currency("Chaos Orb", WANT)
        self.click.assert_not_called()
        self.typewrite.assert_not_called()

    def test_wrong_side_then_occlusion_does_not_restore_inferred_side(self):
        self.screen.side_effect = [screens.picker(side=HAVE), screens.picker(side=None)]
        with self.assertRaises(nav.FocusLost):
            nav._open_all_currencies(WANT)
        self.click.assert_not_called()
        self.down.assert_not_called()

    def test_wrong_control_after_opening_or_filter_transition(self):
        self.screen.side_effect = [screens.picker(side=WANT, light=100)] * 2 + [
            screens.picker("Chaos Orb", side=HAVE)] * 3
        with patch.object(nav, "_find_and_click"), self.assertRaises(nav.ActionFailedException):
            nav.select_currency("Chaos Orb", WANT)
        self.down.assert_not_called()
        self.typewrite.assert_not_called()

    def test_positive_centered_want_without_have_never_toggles_inventory(self):
        frame = Image.new("RGB", (2560, 1440))
        with Image.open("templates/want_banner.png") as banner:
            frame.paste(banner, (848, 245))
        self.screen.return_value = frame
        with patch.object(nav.pyautogui, "press") as press:
            nav._center_exchange()
        press.assert_not_called()

    def test_setup_or_hover_failure_keeps_exact_checkpoint(self):
        groups = [dict(base_currency="Chaos Orb", target_currencies=["Divine Orb"])]
        saved = [("Chaos Orb", "Exalted Orb")]
        error = nav.ActionFailedException("Missing anchor")
        with (patch.object(nav, "open_trade_window") as opening,
              patch.object(nav, "select_currency"), patch.object(nav, "capture_market_data", side_effect=error)):
            opening.side_effect = error
            with self.assertRaisesRegex(nav.FocusLost, "open or center"):
                scanner.capture_cycle(28, groups, saved)
            opening.side_effect = None
            with self.assertRaises(nav.BookUnverified):
                scanner.capture_cycle(28, groups, saved)
        self.assertEqual(saved, [("Chaos Orb", "Exalted Orb")])

    @unittest.skipUnless(PRIVATE, "Optional recorded picker transitions")
    def test_three_recorded_transitions_known_row_vs_covered_controls(self):
        # OBS is downscaled. Test continuity from the logged match rather
        # than presenting resampled video as a native identification.
        for ts, start, end, col, y in [(3993, 20, 25, 1334, 328), (4063, 35, 40, 1334, 265),
                                       (4128, 67, 75, 1037, 265)]:
            def view(index):
                frame = Image.new("RGB", (2560, 1440))
                with Image.open(Path(PRIVATE) / f"{ts}-{index}.png") as clip:
                    frame.paste(clip.resize((947, 260)), (715, 128))
                return frame

            before = view(start)
            self.assertEqual(nav.labels.picker_side(before), WANT)
            self.screen.return_value = view(end)
            old = nav.Picker(before, (1393, 1253), True, WANT)
            live = nav._continuation(old)
            self.assertTrue(nav.labels.stationary(old.frame, live.frame, col, y, 23))
            if ts == 4128:
                self.assertIsNone(nav.labels.picker_side(live.frame))
                self.assertIsNone(nav._all_state(live.frame))


def exchange(have=None, want=None):
    frame = screens.exchange(1514)
    with Image.open("templates/want_banner.png") as banner:
        frame.paste(banner, (848, 245))
    for side, name in ((HAVE, have), (WANT, want)):
        if not name:
            continue
        if name in text.TARGETS:
            text.cell(frame, name, nav.labels.SLOTS[side], 219)
        else:
            mask = nav.books._native(name, books.REFS[name])
            pixels = np.where(mask > 0, np.rint(135 + mask / 2.4), 64).astype(np.uint8)
            frame.paste(Image.fromarray(pixels), (nav.books.SLOTS[side]+2, 320-len(mask)//2))
    return frame


def phases(name, side, returned, number):
    yield exchange()  # the selected slot banner
    if number % 2:
        owned = screens.picker(side=side, light=100)
        yield owned
        yield owned
    if number % 3 or name == "Omen of Whittling":
        yield screens.picker(side=side)
        yield screens.picker(side=side)
    if name in text.TARGETS:
        result = text.opened(name, side, number % 3)
    else:
        result = screens.picker(side=side)
        with Image.open(books.REFS[name]) as cell:
            _, margin = nav.books._row_ink(name, np.asarray(cell.convert("L")))
            x = nav.labels.COLUMNS[number % 3] * 4 // 3 + 3 - margin
            result.paste(cell, (x, 237))
    yield result
    yield obscure(result)
    yield returned


def observations(groups):
    yield screens.exchange(1070)
    yield exchange()
    number = 0
    for group in groups:
        have = group["base_currency"]
        yield from phases(have, HAVE, exchange(have), number)
        for want in group["target_currencies"]:
            number += 1
            returned = exchange(have, want)
            yield from phases(want, WANT, returned, number)
            book = returned.copy()
            book.paste(books.fixture(), nav.books.BOOK)
            yield book


class WholeScan(unittest.TestCase):
    def exercise(self, pairs, scan_id=28):
        groups = []
        for have, want in pairs:
            if not groups or have != groups[-1]["base_currency"]:
                groups.append(dict(base_currency=have, target_currencies=[]))
            groups[-1]["target_currencies"].append(want)
        # Replace the entire device and button modules. Only in-memory
        # template comparisons and temporary publication files are real.
        device = Mock(locate=nav.pyautogui.locate, ImageNotFoundException=nav.pyautogui.ImageNotFoundException)
        device.screenshot.side_effect = observations(groups)
        positions = {HAVE: (1514, 245), WANT: (848, 245),
                     "pre_screenshot_hover_target": (1181, 218)}
        def locate(path, **kwargs):
            key = next(k for k, v in nav.config["navigation"].items()
                       if isinstance(v, dict) and v.get("template") == path)
            with Image.open(path) as template:
                return Box(*positions.get(key, (1000, 400)), *template.size)

        device.locateOnScreen.side_effect = locate
        point = [0, 0]
        def move(x, y, **kwargs):
            point[:] = x, y
        device.moveTo.side_effect = move
        device.moveRel.side_effect = lambda x, y, **kw: move(point[0]+x, point[1]+y)
        device.position.side_effect = lambda: tuple(point)
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(nav, "pyautogui", device))
        buttons = self.enterContext(patch.object(nav, "buttons"))
        self.enterContext(patch.object(nav, "human_like_delay"))
        self.enterContext(patch.object(nav, "get_settings", return_value=SimpleNamespace(
            profile=None, active_share=root)))
        saved = []
        scanner.capture_cycle(scan_id, groups, saved)
        self.assertEqual(saved, list(map(tuple, pairs)))
        self.assertEqual(device.press.call_args_list, [call("i"), call("esc")])
        self.assertEqual(buttons.held.call_count, 1 + 2*(len(groups) + len(pairs)))
        self.assertEqual(len(list((root / "pending").glob("*.png"))), len(pairs))
        for i, pair in enumerate(pairs):
            meta = json.loads((root / "pending" / f"scan_{scan_id:06d}_{i:03}.json").read_text())
            self.assertEqual([meta["currency_have"], meta["currency_want"]], list(pair))

    def test_two_bases_and_mixed_selector_types(self):
        self.exercise([("Divine Orb", "Exalted Orb"), ("Divine Orb", "Auric Gold"),
                       ("Exalted Orb", "Omen of Whittling")])

    @unittest.skipUnless(PRIVATE, "Optional private discovery plan")
    def test_complete_plan_on_simulated_picker_and_books(self):
        self.exercise(json.loads((Path(PRIVATE) / "pairs.json").read_text()))
