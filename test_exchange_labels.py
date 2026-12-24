"""Offline picker, selected-field and passive evidence regressions."""
from pathlib import Path
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image

import exchange_labels as labels
import game_gui_navigator as nav
import scan_planner
import selector_evidence
from test_exchange_navigation import exchange, offline_inputs, picker


GREATER = "Greater Chaos Orb"
PERFECT = "Perfect Orb of Augmentation"
SIMILAR = "Perfect Orb of Transmutation"
ECHOES = "Omen of Abyssal Echoes"
TARGETS = {name: labels.reference(name, path)
           for name, path in nav.config["currency_name_templates"].items() if labels.is_label(path)}


def paste(frame, pixels, x, y):
    frame.paste(Image.fromarray(cv2.resize(pixels, None, fx=4/3, fy=4/3,
                                          interpolation=cv2.INTER_CUBIC)), (x*4//3, y*4//3))


def cell(frame, name, x, y, rule=False):
    # Simulate the original foreground, with the same fake icon on every tier.
    left = (x - 1)//3*3
    plate = np.full((42, 177), 64, np.uint8)
    if rule:
        plate[1:3] = 200
    z = TARGETS[name]
    plate[3:40, x-left:x-left+171] = np.where(z > 0, 135+z/2.4, 64)
    paste(frame, plate, left, y)
    frame.paste((248, 180, 77), (left*4//3-48, y*4//3, left*4//3-1, y*4//3+50))


def opened(name, side, column=0, light=155):
    frame = picker(light=light, side=side)
    if name:
        cell(frame, name, labels.COLUMNS[column], 399, True)
    return frame


def closed(have, want):
    frame = exchange(1514)
    for side, name in ((labels.HAVE, have), (labels.WANT, want)):
        if name:
            cell(frame, name, labels.SLOTS[side], 219)
    return frame


class LabelTests(unittest.TestCase):
    def test_registry_fees_and_complete_distinct_names(self):
        self.assertTrue({PERFECT, GREATER, ECHOES, "Armourer's Scrap"} <= TARGETS.keys())
        self.assertFalse(TARGETS.keys() - scan_planner.supported())
        for name, target in TARGETS.items():
            band = np.pad(target, ((3, 3), (2, 2)))
            matches = [other for other, mask in TARGETS.items()
                       if list(labels.matches(band, mask))]
            self.assertEqual(matches, [name])
        with self.assertRaises(ValueError):
            labels.reference(GREATER, nav.config["currency_name_templates"][SIMILAR])

    def test_every_label_both_sides_and_three_columns(self):
        for index, (name, target) in enumerate(TARGETS.items()):
            for side in labels.SLOTS:
                with self.subTest(name=name, side=side):
                    panel = opened(name, side, index % 3)
                    self.assertIsNotNone(labels.locate(panel, target, side))
                    result = closed(name, SIMILAR) if side == labels.HAVE else closed(SIMILAR, name)
                    self.assertTrue(labels.selected(result, target, side))

    def test_wrong_tier_side_suffix_and_extra_lines(self):
        side = labels.WANT
        panel = opened(SIMILAR, side)
        self.assertIsNone(labels.locate(panel, TARGETS[PERFECT], side))
        self.assertIsNone(labels.locate(panel, TARGETS[SIMILAR], labels.HAVE))
        self.assertIsNone(labels.locate(picker(), TARGETS[PERFECT], side))
        for name in (GREATER, ECHOES):
            for x, y in ((155, 10), (9, 1), (10, 31)):
                bad = TARGETS[name].copy()
                bad[y:y+6, x:x+8] = 255
                self.assertFalse(list(labels.matches(bad, TARGETS[name])))
        self.assertFalse(labels.selected(closed(PERFECT, SIMILAR), TARGETS[PERFECT], side))

    def test_popular_repetition_requires_same_point(self):
        side = labels.HAVE
        panel = opened(GREATER, side)
        cell(panel, GREATER, labels.COLUMNS[2], 570, True)
        target = TARGETS[GREATER]
        point = labels.locate(panel, target, side)
        self.assertIsNotNone(point)
        cell(panel, "Greater Exalted Orb", labels.COLUMNS[0], 399, True)
        self.assertIsNone(labels.locate(panel, target, side, previous=point))
        self.assertNotEqual(labels.locate(panel, target, side), point)

    def test_evidence_retains_native_strips_only_with_side_state_and_no_overwrites(self):
        frame = opened(ECHOES, labels.HAVE)
        page = selector_evidence.sample(nav.Picker(frame, (0, 0), True))
        self.assertTrue(page[0].startswith("have-all-"))
        self.assertEqual(page[1].shape, (988, 708))
        self.assertIsNone(selector_evidence.sample(nav.Picker(picker(side=None), (0, 0), True)))
        with TemporaryDirectory() as folder:
            self.assertTrue(selector_evidence.save(Path(folder), page))
            self.assertFalse(selector_evidence.save(Path(folder), page))
            with Image.open(Path(folder)/page[0]) as saved:
                np.testing.assert_array_equal(saved, page[1])


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        offline_inputs(self)
        for key in ("_find_and_click", "require_game_focus", "human_like_delay", "_move_to_selector"):
            self.enterContext(patch.object(nav, key))
        self.enterContext(patch.object(nav.pyautogui, "position",
                                       side_effect=lambda: nav._move_to_selector.call_args.args[0]))
        self.enterContext(patch("time.sleep"))
        self.click = self.enterContext(patch.object(nav.buttons, "click"))
        self.mouseDown = self.enterContext(patch.object(nav.buttons, "held"))
        for key in ("typewrite", "moveTo", "screenshot"):
            setattr(self, key, self.enterContext(patch.object(nav.pyautogui, key)))

    @staticmethod
    def top_row(side=labels.WANT, item="Auric Gold", light=155, shaded=False):
        page = opened(None, side, light=light)
        cell(page, item, labels.COLUMNS[0], 177, True)
        if shaded:
            rect = (690, 110, 1390, 237)
            page.paste(page.crop(rect).point(lambda x: x // 4), rect)
        return page

    def test_tooltip_shades_heading_and_all_on_first_result(self):
        page = self.top_row()
        hovered = self.top_row(shaded=True)
        self.assertIsNone(labels.picker_side(hovered))
        self.screenshot.return_value = hovered
        self.assertTrue(nav._find_and_click_currency(
            "Auric Gold", nav.Picker(page, (1393, 1253), True), side=labels.WANT))
        # The click is inside the icon rather than the text to be rechecked.
        x, y = nav._move_to_selector.call_args.args[0]
        self.assertTrue(984 < x < 1036 and 240 < y < 289)
        self.mouseDown.assert_called_once_with()

    def test_changed_side_tab_name_or_location_stops_the_click(self):
        page = self.top_row()
        for bad in (self.top_row(labels.HAVE), self.top_row(light=100),
                    self.top_row(item=PERFECT, shaded=True), opened("Auric Gold", labels.WANT)):
            self.screenshot.return_value = bad
            with self.assertRaises(nav.FocusLost):
                nav._find_and_click_currency("Auric Gold", nav.Picker(page, (1393, 1253), True),
                                              side=labels.WANT)
        self.mouseDown.assert_not_called()

    def test_hover_can_shade_just_one_control_on_either_side(self):
        for side in labels.SLOTS:
            before = self.top_row(side)
            shaded = self.top_row(side, shaded=True)
            for box in ((690, 187, 925, 236), (1220, 132, 1332, 164)):
                live = before.copy()
                live.paste(shaded.crop(box), box)
                self.screenshot.return_value = live
                self.assertTrue(nav._find_and_click_currency(
                    "Auric Gold", nav.Picker(before, (1393, 1253), True), side=side))

    def test_covered_non_targets_do_not_erase_established_side_or_tab(self):
        page = nav.Picker(self.top_row(), (1393, 1253), True)
        for box, color in (((705, 200, 758, 238), (39, 39, 39)),
                           ((868, 208, 912, 232), (39, 39, 39)),
                           ((1250, 145, 1290, 158), (60, 54, 29))):
            live = self.top_row(shaded=True)
            live.paste(color, box)
            self.screenshot.return_value = live
            self.assertTrue(nav._find_and_click_currency("Auric Gold", page, side=labels.WANT))
        self.assertEqual(self.mouseDown.call_count, 3)

    @unittest.skipUnless(os.environ.get("POM_NAV_FIXTURES"), "Private picker crops")
    def test_recorded_pointer_on_name_vs_icon_and_obscured_controls(self):
        root = Path(os.environ["POM_NAV_FIXTURES"])

        def replay(name, size, origin):
            frame = picker(side=None)  # Only the search icon is outside the video crop.
            with Image.open(root / name) as clip:
                frame.paste(clip.resize(size), origin)
            return frame

        for names, size, origin, visible in (
                (("239.png", "315.png"), (1293, 384), (613, 69), False),
                (("v8.png", "v21.png"), (747, 288), (600, 72), True)):
            before, after = (replay(name, size, origin) for name in names)
            self.screenshot.return_value = before
            page = nav._confirmed_all()
            self.assertIsNotNone(page)
            self.screenshot.return_value = after
            if visible:
                nav._find_and_click_currency("Auric Gold", page, side=labels.WANT)
                self.mouseDown.assert_called_once()
                self.mouseDown.reset_mock()
            else:
                with self.assertRaises(nav.FocusLost):
                    nav._find_and_click_currency("Auric Gold", page, side=labels.WANT)
            for box in ((705, 200, 758, 238), (868, 208, 912, 232), (1220, 132, 1332, 164)):
                obscured = after.copy()
                obscured.paste((39, 39, 39), box)
                self.screenshot.return_value = obscured
                if visible:
                    self.assertTrue(nav._find_and_click_currency("Auric Gold", page, side=labels.WANT))
                else:
                    with self.assertRaises(nav.FocusLost):
                        nav._find_and_click_currency("Auric Gold", page, side=labels.WANT)
            self.assertEqual(self.mouseDown.call_count, 3 if visible else 0)
            self.mouseDown.reset_mock()

    def test_zero_owned_filters_then_confirms_exact_result_before_and_after(self):
        for side in labels.SLOTS:
            self.mouseDown.reset_mock()
            correct = opened(PERFECT, side, 2)
            result = closed(PERFECT, SIMILAR) if side == labels.HAVE else closed(SIMILAR, PERFECT)
            self.screenshot.side_effect = [
                opened(PERFECT, side, light=100), opened(PERFECT, side, light=100),
                opened(SIMILAR, side), opened(SIMILAR, side), correct, correct, result, result]
            nav.select_currency(PERFECT, side)
            self.assertEqual(self.typewrite.call_args.args[0], PERFECT)
            self.mouseDown.assert_called_once()

    def test_changed_result_or_tab_even_while_focused_never_clicks(self):
        side = labels.WANT
        for changed in (opened(SIMILAR, side), opened(PERFECT, side, light=100),
                        opened(PERFECT, labels.HAVE)):
            self.screenshot.side_effect = [opened(PERFECT, side)] + [changed] * 4
            with self.assertRaises(nav.FocusLost):
                nav.select_currency(PERFECT, side)
        self.mouseDown.assert_not_called()

    def test_wrong_heading_never_starts_a_search(self):
        self.screenshot.return_value = opened(SIMILAR, labels.HAVE)
        with self.assertRaisesRegex(nav.ActionFailedException, "requested exchange side"):
            nav.select_currency(PERFECT, labels.WANT)
        self.typewrite.assert_not_called()
        self.click.assert_not_called()
        self.mouseDown.assert_not_called()

    def test_unregistered_currency_never_opens_picker(self):
        with self.assertRaisesRegex(nav.ActionFailedException, "No selector"):
            nav.select_currency("Unknown Essence", labels.WANT)
        nav._find_and_click.assert_not_called()
        self.screenshot.assert_not_called()

    def test_wrong_slot_after_click_and_changed_base_on_capture_stop(self):
        side = labels.WANT
        page = opened(PERFECT, side)
        wrong = closed(PERFECT, SIMILAR)
        self.screenshot.side_effect = [page, page, wrong, wrong, wrong, wrong]
        with self.assertRaisesRegex(nav.ActionFailedException, "verify selected"):
            nav.select_currency(PERFECT, side)
        self.screenshot.side_effect = None
        self.screenshot.return_value = wrong
        # The final gate is the frame itself, even if an earlier check passed.
        with patch.object(nav.pyautogui, "keyDown") as hotkey:
            with self.assertRaises(nav.BookUnverified):
                nav._read_book(GREATER, SIMILAR)
            hotkey.assert_not_called()
