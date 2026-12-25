"""Offline picker regressions. No live desktop or game operations."""
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import game_gui_navigator as nav
import test_exchange_labels as newer
import test_exchange_navigation as fixtures

WANT = nav.labels.WANT
EX = "Exalted Orb"
PRIVATE = os.environ.get("POM_SCAN27_PICKER")


def result(name=EX, origin=(1006, 725)):
    frame = fixtures.picker(side=WANT)
    with Image.open(nav.config["currency_name_templates"][name]) as cell:
        frame.paste(cell, origin)
    return frame


def page(frame):
    return nav.Picker(frame, (1393, 1253), True)


class PickerTests(unittest.TestCase):
    setUp = fixtures.FocusTests.setUp

    def test_hover_rule_does_not_require_a_second_identification(self):
        before = result()
        hover = before.copy()
        hover.paste("white", (1270, 728, 1271, 758))
        hover.paste("white", (985, 726, 1271, 727))
        self.screen.return_value = hover
        with patch.object(nav.books, "native_row", wraps=nav.books.native_row) as check:
            self.assertTrue(nav._find_and_click_currency(EX, page(before), side=WANT))
        check.assert_called_once()
        self.down.assert_called_once()
        self.typewrite.assert_not_called()

    def test_column_interiors_for_both_random_extremes_and_new_labels(self):
        for i, col in enumerate(nav.labels.COLUMNS):
            for high in (False, True):
                with self.subTest(col=col, high=high):
                    x = col * 4 // 3
                    frame = newer.opened(newer.PERFECT, WANT, i)
                    self.screen.return_value = frame
                    with (patch("numpy.random.normal", return_value=9999 if high else -9999),
                          patch.object(nav.labels, "_row", wraps=nav.labels._row) as identify):
                        self.assertTrue(nav._find_and_click_currency(newer.PERFECT, page(frame), side=WANT))
                    identify.assert_called_once()
                    px, py = self.move.call_args.args
                    self.assertTrue(x-53 < px <= x-43)
                    self.assertTrue(538 < py < 580)
                    self.assertGreater(self.move.call_args.kwargs["duration"], nav.pyautogui.MINIMUM_DURATION)
                    if high:
                        self.assertGreater(px, low[0])
                        self.assertGreater(py, low[1])
                    else:
                        low = px, py

    def test_off_grid_or_displaced_pointer_pauses_without_redirecting(self):
        with self.assertRaisesRegex(nav.FocusLost, "calibrated"):
            nav._select_result(EX, WANT, page(result(origin=(1020, 725))))
        self.move.assert_not_called()
        with patch.object(nav.pyautogui, "position", return_value=(1, 1)):
            with self.assertRaisesRegex(nav.FocusLost, "Pointer"):
                nav._select_result(EX, WANT, page(result()))
        self.move.assert_called_once()
        self.down.assert_not_called()

    def test_sticky_focus_loss_during_hover_check_blocks_click(self):
        frame = result()
        def interrupt():
            self.lost.set()
            return frame
        self.screen.side_effect = interrupt
        with self.assertRaises(nav.FocusLost):
            nav._select_result(EX, WANT, page(frame))
        self.down.assert_not_called()

    def test_new_search_waits_for_results_without_typing_twice(self):
        frame = result()
        blank = fixtures.picker(side=WANT)
        self.screen.side_effect = [blank, blank, OSError("transition"), frame, frame]
        with patch.object(nav, "_find_and_click"):
            nav.select_currency(EX, WANT)
        self.assertEqual("".join(c.args[0] for c in self.typewrite.call_args_list), EX)
        self.down.assert_called_once()

    def test_focus_interruption_requires_full_identification(self):
        before = result()
        hover = before.copy()
        hover.paste("white", (1270, 728, 1271, 758))
        self.move.side_effect = lambda *a, **kw: self.lost.set()
        self.screen.return_value = hover
        with patch.object(nav.books, "native_row", wraps=nav.books.native_row) as check:
            self.assertTrue(nav._find_and_click_currency(EX, page(before), side=WANT))
            self.assertEqual(check.call_count, 2)
        self.down.assert_called_once()

    def test_unreadable_transition_then_recovery_is_observation_only(self):
        before = result()
        self.screen.side_effect = [Image.new("RGB", before.size), before]
        self.assertTrue(nav._select_result(EX, WANT, page(before)))
        self.move.assert_called_once()
        self.down.assert_called_once()

    def test_relocate_changed_grid_without_retyping_or_clicking_stale_row(self):
        before = result()
        shifted = result(origin=(1303, 500))
        self.screen.side_effect = [shifted] * 3
        self.assertTrue(nav._select_result(EX, WANT, page(before)))
        self.assertEqual(self.move.call_count, 3)
        self.assertEqual(self.move.call_args_list[1].args, page(before).search_point)
        x, y = self.move.call_args.args
        self.assertTrue(1280 < x < 1334 and 500 < y < 556)
        self.click.assert_not_called()
        self.typewrite.assert_not_called()
        self.down.assert_called_once()

    def test_obstruction_never_clicks_and_recovery_is_bounded(self):
        frame = result()
        hidden = frame.copy()
        hidden.paste("black", (1050, 731, 1078, 769))
        self.screen.side_effect = [frame, hidden] * 3
        with self.assertRaises(nav.FocusLost):
            nav._select_result(EX, WANT)
        self.assertEqual(self.screen.call_count, 6)
        self.down.assert_not_called()
        self.click.assert_not_called()

    def test_wrong_returned_slot_never_reclicks_or_advances_checkpoint(self):
        before = result()
        from test_book_capture import fixture, screen
        wrong = screen(fixture(), have="Divine Orb", want="Perfect Exalted Orb")
        self.screen.side_effect = [before, before, wrong, wrong, wrong]
        groups = [{"base_currency": "Divine Orb", "target_currencies": [EX]}]
        saved = [("Divine Orb", "Vaal Orb")]
        select = nav.select_currency
        with (patch.object(nav, "open_trade_window"), patch.object(nav, "_find_and_click", return_value=True),
              patch.object(nav, "select_currency", side_effect=lambda name, side:
                           select(name, side) if side == WANT else None),
              patch.object(nav.pyautogui, "moveRel"), patch.object(nav.pyautogui, "keyDown"),
              patch.object(nav.pyautogui, "keyUp") as release):
            with self.assertRaises(nav.BookUnverified):
                fixtures.scanner.capture_cycle(27, groups, saved)
        self.down.assert_called_once()
        release.assert_called_with("alt")
        self.assertEqual(saved, [("Divine Orb", "Vaal Orb")])

    @unittest.skipUnless(PRIVATE, "Private native picker strips")
    def test_native_name_strips_in_reconstructed_picker(self):
        frames = []
        for name, shape in (("before", (19, 113)), ("hover", (41, 230))):
            frame = result()
            with Image.open(Path(PRIVATE) / (name + ".png")) as strip:
                # Real name lane, synthetic surroundings. Reproduce the old
                # expanding ink rectangle independently of the new code.
                self.assertEqual(nav.books._ink(np.asarray(strip)[3:-3]).shape, shape)
                frame.paste(strip, (1036, 725))
            frames.append(frame)
        self.screen.side_effect = frames
        with patch.object(nav, "_find_and_click"):
            nav.select_currency(EX, WANT)
        self.down.assert_called_once()
        self.typewrite.assert_not_called()

    @unittest.skipUnless(PRIVATE, "Private downscaled recording crops")
    def test_both_recorded_pauses_stationary_vs_blank_or_previous_row(self):
        for second, start in ((2445, 10), (2529, 11)):
            with Image.open(Path(PRIVATE) / f"rows{second}.png") as samples:
                def tile(i):
                    x, y = i % 4 * 259, i // 4 * 83
                    return samples.crop((x, y, x+258, y+82)).resize((344, 109))

                ref = tile(12)
                for i in range(40):
                    with self.subTest(second=second, sample=i):
                        self.assertEqual(nav.labels.stationary(ref, tile(i), 80, 57, 23), i >= start)
