"""Fixed-grid regressions. Optional private native inputs, never a live desktop."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import currency_layout
import currency_tab as ct
import inventory_evidence
import vacancy_proof


def slot(panel, pos, origin):
    x, y = pos
    return ct.crop(panel, (x, y, x+68, y+68), origin)


class Catalog(unittest.TestCase):
    def test_shading_must_preserve_one_whole_reviewed_render(self):
        a = np.full((60, 60, 3), 23, np.uint8)
        a[5::10, 5::10] = 99
        b = a.copy()
        b[8, 13, 1] += 1
        b[33, 21, 0] += 1
        signature, sums = ct.empty_features(a)
        ref = dict(signature=signature, sums=sums.reshape(6, 18).tolist())
        self.assertFalse(ct.matches_silhouette(b, ref))
        ref["variants"] = [ct.empty_features(b)[0]]
        b[-2, 12:32, 1] += 1
        self.assertTrue(ct.matches_silhouette(b, ref))
        mixed = b.copy()
        mixed[8, 13] = a[8, 13]
        self.assertFalse(ct.matches_silhouette(mixed, ref))
        b[-2, 12:32, 1] += 7
        self.assertFalse(ct.matches_silhouette(b, ref))

    def test_distinct_and_complete_fixed_backgrounds(self):
        reader = ct.Reader()
        v = ct.VACANCIES
        originals = {**v["fixed"], **reader.empty_tiers}
        self.assertEqual(set(originals), set(ct.FIXED) | set(ct.TIER_SLOTS))
        self.assertEqual(len(set(originals.values())), len(originals))
        self.assertEqual(set(originals), set(v["silhouettes"]))
        self.assertTrue(set(originals.values()).isdisjoint(v["bag"] + v["gear"] + v["flex"]))
        for name, key in originals.items():
            with self.subTest(name=name):
                self.assertIn(key, vacancy_proof._profiles())
                self.assertEqual(np.shape(v["silhouettes"][name]["sums"]), (6, 18))


@unittest.skipUnless(os.getenv("POM_VACANCY_GRID"), "private native grid and transfer samples")
class NativeGrid(unittest.TestCase):
    def setUp(self):
        self.root = Path(os.environ["POM_VACANCY_GRID"])
        self.reader = inventory_evidence.Reader()

    def image(self, group, number):
        with Image.open(self.root / group / f"{number:04}.png") as image:
            return np.array(image.convert("RGB"))

    def test_all_recesses_positive_and_covered(self):
        page = self.image("layout", 6)
        self.assertTrue(currency_layout.inspect(page, ct.TAB).confirmed)
        for pos in ct.FLEX:
            tile = slot(page, pos, ct.TAB)
            self.assertEqual(self.reader.read_slot(tile, pos, None, bag=False)[:3], (None, 0, None))
        for name, pos in {**ct.FIXED, **ct.TIER_SLOTS}.items():
            with self.subTest(name=name):
                tile = slot(page, pos, ct.TAB).copy()
                def read():
                    return self.reader.read_slot(tile, pos, name, bag=False)
                self.assertEqual(read()[:3], (None, 0, None))
                self.assertTrue(ct.empty_silhouette(tile[4:64, 4:64], name))
                # More than eight changed rim pixels exceeds edge repair.
                # A reviewed interior still proves vacancy on its own.
                tile[60, 7:17, 0] += 1
                with patch.object(vacancy_proof, "edge_match", return_value=False):
                    self.assertEqual(read()[:3], (None, 0, None))
                tile[10:17, 8:12] += 1
                self.assertIsNone(read()[1])
                tile[10:17, 8:12] -= 1
                self.assertEqual(read()[1], 0)
                tile[16:50, 16:50] = 24
                self.assertIsNone(read()[1])

    def test_native_tooltip_does_not_clear_slots(self):
        page = self.image("layout", 5)
        for name in ("Regal Orb", "Greater Regal Orb", "Perfect Regal Orb", "Mirror of Kalandra"):
            pos = {**ct.FIXED, **ct.TIER_SLOTS}[name]
            tile = slot(page, pos, ct.TAB)
            self.assertIsNone(self.reader.read_slot(tile, pos, name, bag=False)[1])

    def test_replenish_withdraw_split_and_recheck_without_conservation(self):
        name = "Orb of Alchemy"
        tab = self.image("layout", 3)
        blank = np.full((68, 68, 3), 28, np.uint8)
        pack = np.full((ct.PACK[3]-ct.PACK[1], ct.PACK[2]-ct.PACK[0], 3), 28, np.uint8)
        ct.crop(pack, ct.ANCHORS[4], ct.PACK)[:] = self.reader.anchors[4]
        # Retained layout evidence has no trusted header. Never use the
        # background sheet itself to publish a personal wallet.
        self.assertIsNone(self.reader.read(self.image("layout", 6), pack))
        self.assertIsNone(self.reader.read(tab, pack))
        ct.crop(tab, ct.ANCHORS[0], ct.TAB)[:] = self.reader.anchors[0]
        self.enterContext(patch.dict(ct.VACANCIES, bag=[vacancy_proof.digest(blank[4:64, 4:64])]))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        wallet = root / "my_currency.json"
        wallet.write_text(json.dumps({name: 15, "Manual": 4}))
        (root / "league.json").write_text('{"league":"Test","start_utc":"2025-01-01T00:00:00Z"}')
        sync = ct.BalanceSync(root)
        fixed = slot(tab, ct.FIXED[name], ct.TAB)
        first, second = [slot(pack, ct.BAG[i], ct.PACK) for i in (0, 47)]

        def observe(kind, expected):
            for _ in range(3):
                view = self.reader.read(tab, pack, at="2026-01-01T00:00:00+00:00")
                sync.observe(view)
            cells = inventory_evidence._paired_tab(view, self.reader.tab_observation)["cells"]
            self.assertEqual(next(row[3] for row in cells if row[2] == name), kind)
            self.assertEqual(sync.pending, kind == "unknown")
            stored = json.loads(wallet.read_bytes())
            self.assertEqual(stored[name], expected)
            self.assertEqual(stored["Manual"], 4)

        # Surrounding panel and ordering are simulated. The separate crops
        # retain the actual pixels, including a same-frame empty and stack.
        first[:] = self.image("evidence", 335)
        observe("stack", 15)
        fixed[:] = self.image("evidence", 336)
        first[:] = blank
        second[:] = self.image("evidence", 339)
        observe("empty", 15)
        second[:] = self.image("evidence", 343)
        fixed[10:17, 8:12] = 35
        observe("unknown", 15)
        fixed[:] = self.image("evidence", 463)
        observe("empty", 10)
        second[:] = blank
        fixed[:] = self.image("evidence", 350)
        observe("stack", 10)
        fixed[:] = self.image("evidence", 336)
        second[:] = self.image("evidence", 629)
        observe("empty", 8)
        second[:] = blank
        observe("empty", 0)
