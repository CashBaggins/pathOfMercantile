"""Offline font controls. No order books, screenshots or forecast inputs."""
import unittest

import numpy as np

from exchange_digits import COMPACT_FONTS, DigitReader


def draw(cell, x, y, width, height, mask):
    bits = np.unpackbits(np.frombuffer(bytes.fromhex(mask), np.uint8))
    ink = bits[:width*height].reshape(height, width).astype(bool)
    cell[y:y+height, x:x+width][ink] = 255


def narrow():
    # Native positions measured independently of the OCR output. Use only
    # binary glyphs, on a synthetic background.
    cell = np.full((28, 130), 100, np.uint8)
    for d, x, y in zip("1107467", (38, 65, 72, 84, 93, 108, 120), (7, 7, 7, 7, 7, 5, 7)):
        w, h, _, bits = COMPACT_FONTS["bc"][d]
        draw(cell, x, y, w, h, bits)
    draw(cell, 53, 11, 2, 3, "bc")
    draw(cell, 53, 18, 2, 2, "f0")
    draw(cell, 104, 18, 3, 2, "dc")
    return cell


class CompactRatios(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reader = DigitReader()

    def reject(self, cell):
        with self.assertRaises(ValueError):
            self.reader.cell(cell, "ratio")

    def test_complete_and_other_values(self):
        cell = narrow()
        self.assertEqual(self.reader.cell(cell, "ratio"), "1:1074.67")
        # A different quantity at the same scale must be read from its ink.
        cell[:, 93:103] = 100
        draw(cell, 93, 7, 10, 15, COMPACT_FONTS["bc"]["9"][3])
        self.assertEqual(self.reader.cell(np.roll(cell, -1, axis=0), "ratio"), "1:1079.67")

    def test_every_ink_pixel_is_accounted_for(self):
        original = narrow()
        for y, x in np.argwhere(original == 255):
            broken = original.copy()
            broken[y, x] = 100
            with self.subTest(x=x, y=y):
                self.reject(broken)

    def test_mixed_scale_and_equal_area_damage(self):
        for d, x, y in (("7", 84, 7), ("6", 108, 5)):
            cell = narrow()
            w, h, _, bits = COMPACT_FONTS["fc"][d]
            cell[:, x:x+w] = 100
            draw(cell, x, y, w, h, bits)
            self.reject(cell)
        cell = narrow()
        cell[7, 84] = 100
        cell[9, 91] = 255
        self.assertEqual(np.count_nonzero(cell[:, 84:92] > 205), 44)
        self.reject(cell)

    def test_clipping_occlusion_joined_digits_and_marks(self):
        original = narrow()
        for left, right in ((38, 42), (53, 55), (65, 69), (84, 92),
                            (104, 107), (120, 128), (126, 130)):
            cell = original.copy()
            cell[:, left:right] = 50
            self.reject(cell)
        for x, y, width, height in ((90, 7, 9, 2), (88, 6, 14, 14), (104, 16, 5, 3),
                                    (53, 11, 2, 3), (104, 18, 3, 2)):
            cell = original.copy()
            cell[y:y+height, x:x+width] = 255
            self.reject(cell)

    def test_masks_and_signatures_agree(self):
        for scale, digits in COMPACT_FONTS.items():
            for d, (w, h, count, bits) in digits.items():
                with self.subTest(scale=scale, digit=d):
                    mask = np.zeros((h, w), np.uint8)
                    draw(mask, 0, 0, w, h, bits)
                    self.assertEqual(np.count_nonzero(mask), count)
                    self.assertTrue(mask.any(axis=0).all())
                    self.assertTrue(mask.any(axis=1).all())
