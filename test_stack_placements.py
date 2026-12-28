"""Native count print vs independently registered art. Synthetic pixels only."""
import unittest
from unittest.mock import patch

import numpy as np

import currency_tab as ct
import stack_proof as proof
from stack_proof_review import propose
from test_stack_guard import paint


class InventoryPrintTests(unittest.TestCase):
    name = "Orb of Transmutation"

    @classmethod
    def setUpClass(cls):
        cls.reader = ct.Reader()

    def setUp(self):
        self.art = np.random.default_rng(81).integers(10, 145, (68, 68, 3), dtype=np.uint8)

    def controls(self):
        return [("bag", self.name, n, paint(self.art, str(n), x=x, line=y))
                for n, x, y in [(1, 7, 5), (4, 8, 6)]]

    def count(self, tile):
        return self.reader.read_count(tile, self.name, panel="bag")[0]

    def retry(self, tile):
        return proof.recover(tile, "bag", self.name, [], ct.covered_suffix, ct.trailing_outline)

    def test_joined_glint_and_two_reviewed_placements(self):
        self.art[26:61, 8:61] = self.reader.icons[self.name]
        self.art[6, 17] = 255
        controls = self.controls()
        bank = propose(controls)
        entry = bank["bag"][self.name][proof.body(self.art)]
        self.assertIsNone(entry["line"])
        self.assertEqual(entry["placements"], [[7, 5], [8, 6]])
        for digits in ("21", "27"):
            tile = paint(self.art, digits, x=8, line=6)
            self.assertIsNone(self.count(tile))
            with patch.object(proof, "profiles", return_value=bank):
                for position in (ct.BAG[0], ct.BAG[-1]):
                    actual = self.reader.read_slot(tile, position, None, bag=True)
                    self.assertEqual(actual[:3], (self.name, int(digits), None))
                self.assertIsNone(self.count(paint(self.art, "47", x=8, line=6)))  # bag cap
                x0, y0, last = proof.stack_guard._print(tile)[-1]
                row, col = np.argwhere(proof.STENCILS[last] == 243)[0]
                stroke = x0-1+col, y0-1+row
                for x, y in [(31, 9), stroke, (49, 66), (8, 1), (35, 44)]:
                    damaged = tile.copy()
                    damaged[y, x] ^= 65
                    with self.subTest(digits=digits, x=x, y=y):
                        self.assertIsNone(self.retry(damaged))
        with patch.object(proof, "profiles", return_value=bank):
            self.assertIsNone(self.retry(paint(self.art, "27", x=7, line=6)))
            self.assertIsNone(self.retry(paint(self.art, "27", x=8, line=5)))
            entry.pop("placements")  # legacy mixed-baseline record
            self.assertIsNone(self.count(tile))

    def test_same_amount_or_inconsistent_badge_cannot_license_retry(self):
        controls = self.controls()
        self.assertFalse(propose([controls[0]]*3))
        controls[1][-1][66, 56] ^= 1
        with patch.object(proof, "profiles", return_value=propose(controls)):
            self.assertIsNone(self.retry(paint(self.art, "14", x=8, line=6)))

    def test_aligned_body_requires_original_digits_and_untouched_suffix(self):
        self.art[1:16, 30:35] = 255
        tile = paint(self.art, "20", x=8, line=6)
        tile[:, 1:] = tile[:, :-1].copy()
        self.assertIsNone(self.count(tile))
        bank = propose(self.controls())
        with patch.object(proof, "profiles", return_value=bank):
            self.assertEqual(self.count(tile), 20)
            self.assertIsNone(self.retry(tile))  # missing segmented digits
            # A fully hidden final zero leaves a legal-looking prefix.
            masked = tile.copy()
            masked[5:21, 18:31] = 45
            self.assertEqual(proof.stack_guard.text(masked)[0], "2")
            self.assertTrue(proof.conflicting_suffix(masked, "bag", self.name, 17))
            self.assertIsNone(self.count(masked))
            for x, y in [(67, 66), (52, 22), (18, 27), (40, 61)]:
                damaged = tile.copy()
                damaged[y, x] ^= 1
                with self.subTest(x=x, y=y):
                    self.assertIsNone(self.count(damaged))
            bad = paint(tile, "1", x=32, line=6)
            for start in range(31, 37):
                clipped = bad.copy()
                clipped[4:23, start:40] = 45
                self.assertIsNone(self.count(clipped))
            self.assertIsNone(self.count(bad))
            self.assertEqual(self.count(tile), 20)
