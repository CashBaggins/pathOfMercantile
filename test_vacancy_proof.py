"""Generated backgrounds only. No desktop, private screenshots or wallet."""
import unittest
from unittest.mock import patch

import numpy as np

import currency_tab as ct
import dedicated_tabs as dt
import inventory_evidence
import paired_cells
import vacancy_proof as vp


def background(seed=1):
    rng = np.random.default_rng(seed)
    return rng.integers(12, 55, (68, 68, 3), dtype=np.uint8)


def core(tile):
    return tile[4:64, 4:64]


class EmptyEdges(unittest.TestCase):
    def setUp(self):
        self.base = background()
        self.key = vp.digest(core(self.base))
        self.edges = {self.key: vp.profile(core(self.base), bag=True)}
        self.enterContext(patch.object(vp, "_profiles", return_value=self.edges))
        self.enterContext(patch.dict(ct.VACANCIES, bag=[self.key]))
        self.reader = inventory_evidence.Reader()

    def read(self, tile, i=0):
        return self.reader.read_slot(tile, ct.BAG[i], None, bag=True)

    def test_local_drift_along_each_edge_preserves_proof_and_raw_pixels(self):
        for i in range(4):
            for sign in (-1, 1):
                for x in (0, 12, 57):
                    tile = self.base.copy()
                    rotated = np.rot90(core(tile), i)
                    if sign > 0:
                        rotated[-1, x:x+3] += np.array([[2, 1, 0], [1, 0, 0], [2, 0, 0]], np.uint8)
                    else:
                        rotated[-1, x:x+3] -= 4
                    raw = tile.copy()
                    self.assertEqual(self.read(tile), (None, 0, None, None))
                    self.assertEqual(self.reader._empty(ct.BAG[0]), ".")
                    self.assertTrue(np.array_equal(tile, raw))

    def test_locality_limits_and_complete_interior(self):
        for region, delta in ((np.s_[0, 0], 5), (np.s_[-1, :9, 0], 1),
                              (np.s_[1, 1], 1), (np.s_[0, ::59, 0], 1),
                              (np.s_[-1, :8], 3), (np.s_[5, 5], 1),
                              (np.s_[6:22, 3:6], 1), (np.s_[21:50, 7:34], 3)):
            tile = self.base.copy()
            core(tile)[region] += delta
            self.assertEqual(self.read(tile)[1:3], (None, "unverified vacancy"))
        # Identical gradients and a permitted rim delta cannot mask interior damage.
        tile = self.base.copy()
        core(tile)[-1, -3:] += 1
        self.assertEqual(self.read(tile)[1], 0)
        core(tile)[15, 8, 0] += 1
        core(tile)[15, 9, 0] -= 1  # even a matching body sum is no proof
        self.assertIsNone(self.read(tile)[1])
        self.assertEqual(self.reader._empty(ct.BAG[0]), "?")
        self.assertEqual(self.read(np.zeros_like(tile))[2], "obscured")

    def test_no_learning_from_new_tiles_no_cross_surface_transfer(self):
        tile = self.base.copy()
        core(tile)[0, 15] += 2
        self.assertIsNone(self.reader.read_slot(tile, ct.FLEX[1], None, bag=False)[1])
        with patch.dict(ct.VACANCIES, flex=[self.key]):
            self.assertEqual(self.reader.read_slot(tile, ct.FLEX[2], None, bag=False)[1], 0)
            self.assertIsNone(self.reader.read_slot(tile, ct.BAG[0], None, bag=False)[1])
        item, pos = next(iter(ct.FIXED.items()))
        with patch.dict(ct.VACANCIES, fixed_variants={item: [self.key]}):
            self.assertEqual(self.reader.read_slot(tile, pos, item, bag=False)[1], 0)
            self.assertIsNone(self.reader.read_slot(tile, ct.FLEX[0], item, bag=False)[1])
        pos = next(iter(dt.OVERFLOW))
        with patch.dict(dt.LAYOUT["essence"], vacant={f"{pos[0]},{pos[1]}": self.key}):
            self.assertEqual(dt.read_slot(self.reader, "essence", pos, tile)[1], 0)
            other = next(x for x in dt.OVERFLOW if x != pos)
            self.assertIsNone(dt.read_slot(self.reader, "essence", other, tile)[1])
        self.edges.clear()
        for _ in range(4):
            self.assertIsNone(self.read(tile)[1])
        self.assertEqual(self.read(self.base)[1], 0)

    def test_gear_is_not_a_background_and_never_gets_tolerance(self):
        with patch.dict(ct.VACANCIES, gear=[self.key], bag=[]):
            self.assertEqual(self.read(self.base)[1], 0)
            self.assertEqual(self.reader._empty(ct.BAG[0]), "g")
            tile = self.base.copy()
            core(tile)[-1, 0] += 1
            self.assertIsNone(self.read(tile)[1])

    def test_spill_requires_falloff_exterior_and_complete_body(self):
        for k in (0, 1, 3):
            for channel in range(3):
                tile = self.base.copy()
                rotated = np.rot90(tile, k)
                x = 12 if k == 3 else 37
                stripe = rotated[60:, x:x+8, channel]
                stripe[:4] += np.array([1, 4, 12, 38], np.uint8)[:, None]
                stripe[4:] = 184
                self.assertEqual(self.read(tile)[1], 0)
                self.assertEqual(self.reader._empty(ct.BAG[0]), ".")
                frame = paired_cells._Frame({})
                frame.add("bag", ct.BAG[0], None, tile, self.read(tile), "vacancy-hit")
                self.assertEqual(next(iter(frame.cells.values()))["kind"], "empty")
                # Same core but absent / achromatic outside. The cache must
                # include every pixel the proof depended on.
                rotated[64:, x:x+8] = 184
                self.assertIsNone(self.read(tile)[1])
                rotated[64:, x:x+8] = 30
                stripe[4:] = 184
                tile[11, 7, 0] += 1
                self.assertIsNone(self.read(tile)[1])
                tile[11, 7, 0] -= 1
                stripe[2] -= 12
                self.assertIsNone(self.read(tile)[1])

    def test_never_explain_away_a_count_as_spill(self):
        for k, x in ((1, 12), (2, 35), (3, 50)):
            tile = self.base.copy()
            band = np.rot90(tile, k)[60:, x:x+7, 0]
            band[:4] += np.array([1, 3, 10, 35], np.uint8)[:, None]
            band[4:] = 215
            self.assertIsNone(self.read(tile)[1])

    def test_unrelated_highlight_cannot_backlight_the_border(self):
        tile = self.base.copy()
        tile[60:64, 32:41, 0] += np.array([0, 2, 7, 21], np.uint8)[:, None]
        tile[64:, 32:41] = [49, 38, 29]
        tile[64:, 47:56] = [180, 38, 29]
        self.assertIsNone(self.read(tile)[1])

    def test_consumers_agree_and_vetoes_survive(self):
        tile = self.base.copy()
        core(tile)[0, 25:29] -= 2
        cells = [(pos, self.read(tile, i)) for i, pos in enumerate(ct.BAG)]
        frame = paired_cells._Frame({})
        for pos, result in cells:
            frame.add("bag", pos, None, tile, result, "vacancy-new")
        self.assertTrue(all(c["kind"] == "empty" for c in frame.cells.values()))
        cells[1] = (ct.BAG[1], ("Chaos Orb", 2, None, .98))
        core(tile)[10, 12, 0] -= 1
        cells[0] = (ct.BAG[0], self.read(tile))
        sample = inventory_evidence._coverage(self.reader, cells, None)
        self.assertEqual(sample["mask"], "u+" + "." * (len(ct.BAG)-2))
        self.assertEqual(sample["items"][0][:3], [1, "Chaos Orb", 2])
        veto = inventory_evidence._coverage(self.reader, cells, set())
        self.assertNotIn(".", veto["mask"])
        self.assertFalse(veto["items"])
        with self.assertRaisesRegex(ValueError, "unproven bag vacancy"):
            paired_cells._Frame({}).add("bag", ct.BAG[0], None, tile, cells[2][1], "vacancy-hit")

    def test_dimmer_than_block_peaks_does_not_hide_digits(self):
        a = np.full((60, 60, 3), 31, np.uint8)
        a[::10, ::10] = 90
        for inset in (16, 20):
            signature, sums = ct.empty_features(a, inset=inset)
            ref = dict(signature=signature, sums=sums.reshape(6, 18).tolist())
            for glyph in self.reader.digits.values():
                b = a.copy()
                h, w = glyph.shape
                b[2:2+h, 4:4+w][glyph] += 1
                self.assertFalse(ct.matches_silhouette(b, ref, inset=inset))


class Calibration(unittest.TestCase):
    def test_only_known_backgrounds_are_calibrated(self):
        v, e = ct.VACANCIES, dt.LAYOUT["essence"]
        known = (set(v["bag"]) | set(v["flex"]) | set(v["fixed"].values())
                 | set(ct.Reader().empty_tiers.values())
                 | {k for keys in v["fixed_variants"].values() for k in keys}
                 | set(e["vacant"].values()) | set(e["expanded_vacant"].values()))
        keys = set(vp._profiles())
        self.assertTrue(keys <= known)
        self.assertTrue(keys.issuperset(v["bag"] + v["flex"]))
        self.assertTrue(keys.isdisjoint(v["gear"]))
