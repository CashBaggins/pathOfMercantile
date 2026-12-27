"""Generated ink controls. No game frames or account-specific data."""
import unittest
from unittest.mock import patch

import cv2 as cv
import numpy as np

import currency_tab as ct
import dedicated_tabs as tabs
from order_cards import native
from order_cards.reader import Icons
import stack_stencils as st


def paint(tile, text, x, baseline, *, dim=False):
    for digit in text:
        s = st.STENCILS[digit]
        y = baseline - (2 if digit in "68" else 0)
        h, w = s.shape
        patch = tile[y-1:y-1+h, x-1:x-1+w]
        if dim:
            patch[s == 0] = [5, 5, 49]
            patch[s == 243] = [70, 70, 84]
            patch[s == 255] = [130, 130, 140]
        else:
            patch[s >= 0] = s[s >= 0, None]
        x += w
    return x - 2


def texture():
    return np.random.default_rng(2).integers(8, 90, (68, 68, 3), np.uint8)


class StackPrint(unittest.TestCase):
    def test_glint_contiguous_with_full_ink(self):
        for digit in "123456789":
            for x in (9, 10):
                t = texture()
                end = paint(t, digit, x, 10)
                t[12:18, end+1:end+6] = 255
                before = t.copy()
                self.assertEqual(tabs._crystal_print(t), (int(digit), None))
                np.testing.assert_array_equal(t, before)
                t[14, end+4] = 243
                self.assertEqual(tabs._crystal_print(t), (None, "digits"))

    def test_incomplete_and_ambiguous_crystals_stay_held(self):
        for value in ("0", "01", "12", "70", "31", "111"):
            t = texture()
            paint(t, value, 9, 10)
            t[12:16, 27:29] = 255
            self.assertIsNone(tabs._crystal_print(t)[0])
        for x in (8, 12, 19):
            t = texture()
            paint(t, "1", 9, 10)
            t[8:25, x:x+5] = 255
            self.assertIsNone(tabs._crystal_print(t)[0])

    def test_dim_ink_is_held_and_cannot_override_limits(self):
        reader = ct.Reader()
        name = "Divine Orb"
        t = texture()
        t[:26, :6] = [6, 6, 48]
        for value in ("1", "10", "11"):
            dim = t.copy()
            paint(dim, value, 7, 5, dim=True)
            with patch.object(reader, "identify", return_value=(name, .96)):
                dim[40, 25] = 161
                got = reader.read_slot(dim, ct.BAG[0], None, bag=True)
                self.assertEqual(got[:3], (name, None, "digits"))
                self.assertIsNone(reader._dimmed_sighting(dim, name, .6))
                self.assertIsNone(reader._dimmed_sighting(dim, None, .99))
                x, y = ct.BAG[0]
                x -= ct.PACK[0]
                y -= ct.PACK[1]
                pack = np.zeros((ct.PACK[3]-ct.PACK[1], ct.PACK[2]-ct.PACK[0], 3), np.uint8)
                pack[y:y+68, x:x+68] = dim
                # Limit this artificial pack to the one tested cell.
                with patch.object(reader, "matches", return_value=True), patch.object(ct, "BAG", ct.BAG[:1]):
                    self.assertIsNone(reader.read_bag(pack))
                    self.assertFalse(reader.cells)
                    expected = {name: int(value)} if int(value) <= ct.stack_marks.LIMITS[name] else {}
                    self.assertEqual(reader.sightings, expected)
                    with patch.object(reader, "_dimmed_sighting", side_effect=AssertionError):
                        self.assertTrue(reader._scan(pack).warnings)

    def test_dim_complete_strokes_and_occlusion(self):
        for n in range(1, 41):
            t = texture()
            t[:26, :6] = [6, 6, 48]
            paint(t, str(n), 7, 6, dim=True)
            self.assertEqual(st.dimmed_hint(t), n, n)
            t[4:23, 8:12] = 0
            self.assertIsNone(st.dimmed_hint(t))
        t = texture()
        t[:26, :6] = [6, 6, 48]
        paint(t, "14", 7, 5, dim=True)
        t[4:24, 20:27] = 26
        self.assertIsNone(st.dimmed_hint(t))

    def test_ritual_global_lead_and_independent_colour(self):
        reader = ct.Reader()
        name = next(k for k in sorted(tabs.GROUPS["ritual"]) if k in reader.index.palettes)
        t = texture()
        t[26:61, 8:61] = reader.icons[name]
        self.assertIsNone(tabs._ritual_palette(reader, t, (name, .99, .985)))
        self.assertIsNone(tabs._ritual_palette(reader, t, (name, .89, .7)))
        t[26:61, 8:61] = reader.icons[reader.index.palettes[name][0]]
        self.assertIsNone(tabs._ritual_palette(reader, t, (name, .96, .9)))


class CardPrint(unittest.TestCase):
    @staticmethod
    def term(marks, residue=False, prior=None):
        mask = np.full((27, 66), int(residue), np.uint8)
        with patch.object(native, "_print", return_value=(marks.copy(), mask)):
            return native.resolve_term(np.zeros((136, 440, 3), np.uint8), 155, (prior, .95))[0]

    def test_reduced_fragment_does_not_validate_itself(self):
        marks = [(26, 5, 9, 15, "2"), (36, 5, 6, 15, "1")]
        self.assertEqual(self.term(marks), 21)
        self.assertIsNone(self.term(marks, prior=2))
        self.assertIsNone(self.term(marks[:1], prior=2))
        self.assertIsNone(self.term(marks[1:], prior=1))
        self.assertEqual(self.term([], residue=True, prior=21), 21)
        self.assertEqual(self.term([(29, 5, 9, 15, "2")], prior=2), 2)

    def test_complete_groups_only(self):
        marks = [(10, 5, 6, 15, "1"), (18, 18, 3, 5, ","), (23, 5, 12, 15, "0"),
                 (37, 5, 9, 17, "7"), (48, 5, 9, 17, "3")]
        self.assertEqual(self.term(marks), 1073)
        self.assertIsNone(self.term(marks, True))
        for change in ([], [(18, 9, 3, 5, ",")], [marks[1]] * 2):
            self.assertIsNone(self.term(marks[:1] + change + marks[2:]))
        self.assertIsNone(self.term(marks[:-1]))
        self.assertIsNone(self.term(marks[1:]))
        self.assertIsNone(self.term([(10, 5, 6, 15, "0")] + marks[1:]))

    def test_matching_shape_needs_visible_matching_colour(self):
        rgb = np.random.default_rng(7).integers(12, 230, (35, 53, 3), np.uint8)
        # Smooth irregular patches give a stable spatial colour signal.
        rgb = cv.GaussianBlur(rgb, (5, 5), 1)
        name = "Essence of Ice"
        rival = rgb[:, ::-1].copy()
        icons = Icons({name: rgb, "Essence of Flames": rival, "Other": 255 - rgb})
        tile = np.zeros((136, 440, 3), np.uint8)
        for left in (16, 358):
            p = tile[58:93, left+8:left+61]
            p[:] = rgb[:, :, ::-1]
            self.assertEqual(icons.native_crystal(tile, left)[0], name)
            p[:] = cv.cvtColor(rgb, cv.COLOR_RGB2GRAY)[:, :, None]
            self.assertIsNone(icons.native_crystal(tile, left)[0])
            p[:17] = rival[:17, :, ::-1]
            self.assertIsNone(icons.native_crystal(tile, left)[0])
            twin = Icons({name: rgb, "Other": rgb})
            p[:] = rgb[:, :, ::-1]
            self.assertIsNone(twin.native_crystal(tile, left)[0])
