"""Full-resolution picker rows. No screen access or desktop input."""
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image

import book_capture as books
import game_gui_navigator as nav
import test_scan28_navigation as sim


NAME = "Omen of Sanctification"
FILES = nav.config["currency_name_templates"]
REGION = nav.config["navigation"]["currency_search_results_region"]


def cell(name, gray=109):
    pixels = cv2.imread(FILES[name], cv2.IMREAD_GRAYSCALE)
    if gray is not None:
        # Preserve the exact foreground and its antialiasing, changing only
        # the surrounding panel. This is a sensitivity test, not a live row.
        _, dx, _, _, _ = books._native_cell(name, FILES[name])
        body = pixels[4:-4, dx-2:-3]
        exposed = cv2.dilate((pixels > 135).astype("uint8"), None)[4:-4, dx-2:-3] == 0
        body[exposed] = np.clip(body[exposed].astype(int) + gray - np.median(body), 0, 134)
    return Image.fromarray(pixels)


def paste(frame, name, col=0, y=238, gray=109):
    _, dx, _, w, h = books._native_cell(name, FILES[name])
    x = nav.labels.COLUMNS[col] * 4 // 3 + 2 - dx
    frame.paste(cell(name, gray), (x, y))
    return (x, y, w, h)


def locate(frame, name):
    return books.locate_native_name(frame, name, FILES[name], REGION)


class Lettering(unittest.TestCase):
    def test_registered_native_cells_across_positions_and_shading(self):
        for name, path in FILES.items():
            if nav.labels.is_label(path):
                continue
            for col, gray in enumerate((109, 90, 60)):
                with self.subTest(name=name, column=col):
                    frame = Image.new("L", (2560, 1440), 84)
                    expected = paste(frame, name, col, (238, 520, 1040)[col], gray)
                    self.assertEqual(locate(frame, name), expected)

    def test_similar_wrapped_name_fragment_suffix_and_wrong_column(self):
        frame = Image.new("L", (2560, 1440), 79)
        paste(frame, "Omen of Sinistral Annulment")
        paste(frame, "Omen of Dextral Erasure", 1)
        paste(frame, "Perfect Exalted Orb", 2)
        for name in ("Omen of Sinistral Erasure", "Omen of Dextral Annulment", "Exalted Orb", NAME):
            self.assertIsNone(locate(frame, name))
        for offset in (0, 1, 2):
            changed = frame.copy()
            x, y, w, h = paste(changed, NAME, offset, 600)
            if offset == 0:
                changed.paste(80, (x, y+h//2, x+w, y+h))
            elif offset == 1:
                changed.paste(255, (x+181, y+6, x+190, y+20))
            else:
                changed.paste(80, (x, y, x+w, y+h))
                changed.paste(cell(NAME), (x+20, y))
            self.assertIsNone(locate(changed, NAME))


class FilteredSelection(sim.OfflineScan):
    def test_filtered_miss_uses_same_frame_and_existing_click_on_either_side(self):
        device, buttons, _ = self.desktop()
        for side in (sim.HAVE, sim.WANT):
            frame = sim.screens.picker(side=side)
            paste(frame, NAME)
            self.assertFalse(nav._match(FILES[NAME], frame, REGION))
            picker = nav.Picker(frame, nav._search_point(frame), True, side)
            device.screenshot.side_effect = [frame, sim.obscure(frame)]
            self.assertTrue(nav._select_result(NAME, side, picker, filtered=True))
        self.assertEqual(device.screenshot.call_count, 4)
        self.assertEqual(buttons.held.call_count, 2)
        device.press.assert_not_called()

    def test_normal_match_and_unfiltered_miss_do_not_need_fallback(self):
        device, buttons, _ = self.desktop()
        frame = sim.screens.picker(side=sim.WANT)
        picker = nav.Picker(frame, nav._search_point(frame), True, sim.WANT)
        with patch.object(books, "locate_native_name", side_effect=AssertionError):
            self.assertFalse(nav._select_result(NAME, sim.WANT, picker))
            paste(frame, NAME, gray=None)
            device.screenshot.side_effect = [frame, sim.obscure(frame)]
            self.assertTrue(nav._select_result(NAME, sim.WANT, picker, filtered=True))
        buttons.held.assert_called_once()
