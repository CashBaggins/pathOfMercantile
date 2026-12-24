"""Offline font controls. No order books, screenshots or forecast inputs."""
from hashlib import sha256
import unittest

import numpy as np

from exchange_digits import COMPACT_FONTS, PRICE_GAPS, UNIT_FIRST, DigitReader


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


def render(text, scale, xs, cy, width=130):
    """Synthetic ink with independently measured origins and punctuation."""
    cell = np.full((28, width), 90, np.uint8)
    for char, x in zip(text, xs, strict=True):
        if char == ":":
            if scale == "dd00":
                draw(cell, x, cy, 3, 3, "dd00")
                draw(cell, x, cy+7, 3, 2, "fc")
            elif scale in ("bc", "fc"):
                draw(cell, x, cy, 2, 3, scale)
                draw(cell, x, cy+7, 2, 2, "f0")
            elif scale == "5d00":
                draw(cell, x, cy, 3, 3, "5d00")
                draw(cell, x, cy+6, 3, 2, "7c")
            else:
                draw(cell, x, cy, 2, 2, "f0")
                draw(cell, x, cy+6, 2, 2, "f0")
        elif char == ".":
            if scale in ("dd00", "bc", "fc"):
                draw(cell, x, cy+7, 3, 2, "dc" if scale == "bc" else "fc")
            else:
                draw(cell, x, cy+6, 2, 2, "f0")
        else:
            w, h, _, bits = COMPACT_FONTS[scale][char]
            baseline = cy + (8 if scale in ("f0", "5d00") else 9)
            y = baseline + (2 if char in "34579" else 0) - h
            draw(cell, x, y, w, h, bits)
    return cell


# Digests are of the central text band only, computed before reconstructing
# it from individual glyphs. Changes to the dictionaries must still match.
MEASURED = (
    ("1:733.33", "dd00", (38, 54, 66, 76, 86, 96, 101, 111), 12, "498b9674b8ef3d285392"),
    ("1:378.33", "dd00", (38, 54, 66, 76, 86, 98, 103, 113), 13, "2ad091307bf0365c5153"),
    ("1:66.60", "dd00", (38, 54, 67, 80, 92, 98, 110), 12, "11f2879d35e72d67a612"),
    ("733.33:1", "dd00", (23, 33, 43, 53, 58, 68, 86, 98), 12, "8f3f1fb4928133ad9d93"),
    ("30.90:1", "dd00", (18, 29, 43, 48, 61, 84, 97), 11, "c12139f8f004f1902eb2"),
    ("1139.50:1", "fc", (14, 21, 29, 39, 51, 56, 66, 87, 98), 11, "042c082e9baae7bf0db1"),
    ("1189.89:1", "bc", (15, 22, 29, 40, 52, 56, 67, 87, 99), 10, "84c34597cb5d1dd0cd80"),
    ("1:1004.50", "f0", (36, 51, 60, 68, 80, 91, 102, 106, 115), 10, "d30157883a10a8111418"),
    ("1066.67:1", "f0", (16, 24, 36, 47, 58, 62, 73, 89, 98), 10, "05da8f0f7e2404094a17"),
    ("1499.90:1", "5d00", (19, 24, 35, 46, 57, 61, 72, 89, 100), 11, "7484e987466bfb1ec560"),
    ("1:2666.67", "5d00", (36, 48, 59, 68, 79, 90, 101, 105, 116), 13, "8382c584d925a24703d7"),
    ("1:3406.67", "5d00", (37, 49, 60, 68, 79, 90, 101, 105, 116), 11, "9f3f849c11e4593c184b"),
    ("1:3409.50", "5d00", (37, 49, 60, 68, 79, 90, 101, 105, 114), 12, "217e7744cc9bb3d7dc0c"),
)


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

    def test_measured_origins_and_complete_native_strokes(self):
        for text, scale, xs, cy, digest in MEASURED:
            with self.subTest(text=text):
                cell = render(text, scale, xs, cy)
                self.assertEqual(sha256(np.packbits(cell > 205)).hexdigest()[:20], digest)
                self.assertEqual(self.reader.cell(cell, "ratio"), text)
                # Remove a whole unit, digit, decimal or colon, then individual
                # strokes. No surviving prefix is an alternative quote.
                for x, stop in zip(xs, xs[1:] + (130,)):
                    broken = cell.copy()
                    broken[:, x:stop] = 0
                    self.reject(broken)
                for y, x in np.argwhere(cell > 205):
                    broken = cell.copy()
                    broken[y, x] = 0
                    self.reject(broken)

    def test_wide_price_needs_visible_guard_after_last_digit(self):
        cell = render("1:3601.43", "bc", (39, 54, 66, 76, 88, 100, 107, 111, 122), 11, width=132)
        self.assertEqual(sha256(np.packbits(cell[2:25] > 205)).hexdigest()[:20], "dfd501e237403fef9064")
        self.assertEqual(self.reader.cell(cell, "ratio"), "1:3601.43")
        self.reject(cell[:, :130])
        cell[7:16, 129:] = 255
        self.reject(cell)

    def test_variable_width_and_direction(self):
        # A narrower, unseen combination ends at 117. A three-digit price
        # on the other side must still retain the entire leading digit.
        for text, xs in (("1:313.33", (38,54,66,76,84,94,99,109)),
                         ("319.33:1", (21,31,39,52,57,67,85,97))):
            cell = render(text, "dd00", xs, 12)
            self.assertEqual(self.reader.cell(cell, "ratio"), text)
            self.reject(np.roll(cell, 5, axis=1))
            cell[:, xs[0]:xs[1]] = 0
            self.reject(cell)

    def test_baseline_joins_obstruction_and_translated_fraction(self):
        for text, scale, xs, cy, _ in MEASURED:
            cell = render(text, scale, xs, cy)
            for displacement in (-3, 4):
                moved = cell.copy()
                moved[:, xs[-2]:] = np.roll(moved[:, xs[-2]:], displacement, axis=0)
                self.reject(moved)
            joined = cell.copy()
            joined[cy, xs[2]+1:xs[3]+4] = 255
            self.reject(joined)
            self.reject(np.roll(cell, -6, axis=1))
            cell[:, xs[-1]+3:] = 0
            self.reject(cell)
        for scale, (_, maximum) in PRICE_GAPS.items():
            _, low, high = UNIT_FIRST[scale]
            minimum_width = min(g[0] for g in COMPACT_FONTS[scale].values())
            self.assertLess(high-low, minimum_width)
            self.assertLess(maximum, minimum_width)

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
