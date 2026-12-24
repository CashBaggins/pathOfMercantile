"""Passive Augments fixtures. The optional replay takes local, private controls."""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image

import currency_tab as ct
import dedicated_tabs as tabs
from stack_stencils import STENCILS


def grid():
    """Draw the edges without currency art and with brighter landmarks."""
    a = np.full((940, 847, 3), 27, np.uint8)
    for box, ref in tabs.LAYOUT["runes"]:
        block = ct.crop(a, box, ct.TAB)
        scaled = cv2.resize(np.uint8(ref), block.shape[1::-1], interpolation=cv2.INTER_NEAREST)
        block[:] = cv2.convertScaleAbs(scaled, beta=20)[:, :, None]
    for x, y in tabs.RUNES:
        x, y = x+34-ct.TAB[0], y+34-ct.TAB[1]
        a[y-18:y+19, [x-37, x+38]] = 158
        a[[y-37, y+38], x-18:x+19] = 183
    return a


def paint(tile, digit, x, y):
    stencil = STENCILS[digit]
    h, w = stencil.shape
    region = tile[y-1:y+h-1, x-1:x+w-1]
    region[stencil >= 0] = stencil[stencil >= 0, None]


class Augments(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reader = ct.Reader()

    def test_geometry_and_landmarks_are_both_required(self):
        page = grid()
        self.assertEqual(tabs.inspect(page), ("runes", 1, None))
        for box, ref in tabs.LAYOUT["runes"]:
            hidden = page.copy()
            self.assertFalse(tabs._matches(ct.crop(page, box, ct.TAB), ref))
            ct.crop(hidden, box, ct.TAB)[:] = 0
            self.assertIsNone(tabs.detect(hidden))
        for x, y in tabs.RUNES:
            broken = page.copy()
            cx, cy = x+34-ct.TAB[0], y+34-ct.TAB[1]
            broken[cy, cx-37] = 27
            panel, _, hint = tabs.inspect(broken)
            self.assertIsNone(panel)
            self.assertEqual(json.loads(json.dumps(hint))["native"], len(tabs.RUNES)-1)
        self.assertIsNone(tabs.detect(np.zeros_like(page)))

    def reflected(self, name, digit):
        # Synthetic rising band across the count margin, no game pixels
        # from the actual quantity or the reflection.
        t = np.full((68, 68, 3), 55, np.uint8)
        t[:26, :, 1] = 130 + np.arange(26, dtype=np.uint8)[:, None]
        t[26:61, 9:62] = self.reader.icons[name]
        greater = name.startswith("Greater ")
        x0, crest = (17, 35) if greater else (13, 33)
        for x in range(x0, x0+13):
            mid = crest-x
            t[mid:mid+3, x] = 255
        paint(t, digit, 8 if greater else 7, 7)
        return t

    def test_require_original_count_body_and_intact_arc(self):
        for name, digit in (("Iron Rune", "1"), ("Greater Body Rune", "2"),
                            ("Greater Iron Rune", "5"), ("Greater Mind Rune", "3")):
            pos = next(p for p, k in tabs.RUNE_TRIPLETS.items() if k == name)
            def read(t):
                return tabs.read_slot(self.reader, "runes", pos, t)[:3]
            tile = self.reflected(name, digit)
            original = tile.copy()
            self.assertIsNone(self.reader.count(tile, name, panel="runes"))
            self.assertEqual(read(tile), (name, int(digit), None), name)
            np.testing.assert_array_equal(tile, original)
            self.assertIsNone(tabs.read_slot(self.reader, "runes", next(iter(tabs.RUNES)), tile)[1])
            end = 12 if digit == "1" else 16
            for x in range(end, end+5):
                for d in "0123456789":
                    suffix = tile.copy()
                    paint(suffix, d, x, 7)
                    self.assertIsNone(tabs._rune_count(self.reader, name, suffix)[0])
                    partial = tile.copy()
                    partial[:, x-1:x+1] = suffix[:, x-1:x+1]
                    if not np.array_equal(partial, tile):
                        self.assertIsNone(tabs._rune_count(self.reader, name, partial)[0])
                for color in (0, 32, 127, 243, 255):
                    masked = tile.copy()
                    masked[7:22, x:x+6] = color
                    self.assertIsNone(tabs._rune_count(self.reader, name, masked)[0])
            for color in (0, 243):
                fragment = tile.copy()
                fragment[9, end+1] = color
                self.assertIsNone(tabs._rune_count(self.reader, name, fragment)[0])
            fade = tile.copy()
            fade[(tile == 243).all(axis=2)] = 228
            self.assertIsNone(tabs._rune_count(self.reader, name, fade)[0])
            shifted = np.roll(tile, 4, axis=1)
            self.assertIsNone(tabs._rune_count(self.reader, name, shifted)[0])

    @unittest.skipUnless(os.getenv("POM_AUGMENTS"), "optional private 1440p Augments replay")
    def test_paired_native_and_transition(self):
        folder = Path(os.environ["POM_AUGMENTS"])
        counts = json.loads((folder/"review.json").read_text())["counts"]
        truth = {name: q for name, q in zip(tabs.RUNE_TRIPLETS.values(), counts) if q}
        pack = np.full((ct.PACK[3]-ct.PACK[1], ct.PACK[2]-ct.PACK[0], 3), 28, np.uint8)
        ct.crop(pack, ct.ANCHORS[4], ct.PACK)[:] = self.reader.anchors[4]
        for file, clear in (("0003.png", False), ("0004.png", True)):
            with Image.open(folder/file) as image:
                page = np.array(image)
            self.assertEqual(tabs.detect(page), "runes")
            # Diagnostics omit the header and bag. Supply only these two
            # guards here. All content inside the grid is original.
            ct.crop(page, ct.ANCHORS[0], ct.TAB)[:] = self.reader.anchors[0]
            with patch.dict(ct.VACANCIES, bag=[tabs._stamp(np.full((60, 60, 3), 28, np.uint8))]):
                reading = self.reader.read(page, pack)
                self.assertEqual(self.reader.read(page, pack), reading)
            self.assertEqual(reading.panel, "runes")
            self.assertTrue(all(truth.get(k) == v and v > 0 for k, v in reading.stash.items()))
            if clear:
                self.assertFalse(reading.warnings)
                self.assertEqual(reading.stash, truth)
            else:
                self.assertTrue(reading.warnings)
