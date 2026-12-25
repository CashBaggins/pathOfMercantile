"""No desktop input. Public art controls and an optional private native regression."""
import hashlib
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np

import bag_units as units
import currency_tab as ct
import currency_validation
import inventory_evidence
import paired_cells
import stash_coverage
import test_partial_runtime as runtime


def synthetic(reader, name):
    tile = np.zeros((68, 68, 3), np.uint8)
    thumb = units.references()[0][name]
    tile[1:67, 1:67] = thumb.repeat(2, 0).repeat(2, 1)[:, :, None]
    tile[25:60, 8:61] = reader.icons[name]
    return tile


class SingleUnits(unittest.TestCase):
    def setUp(self):
        self.reader = ct.Reader()
        self.art, self.aliases = units.references()

    def check(self, tile, pos=0):
        return self.reader.read_slot(tile, ct.BAG[pos], None, bag=True)[:3]

    def test_catalog_competition_and_count_band_veto(self):
        self.assertEqual(set(self.art), {n for n, cap in ct.stack_marks.LIMITS.items() if cap == 1})
        held = set()
        for name in self.art:
            with self.subTest(name=name):
                tile = synthetic(self.reader, name)
                result = self.check(tile)
                if name in self.aliases:
                    self.assertEqual(result, (name, None, units.SHARED))
                elif result[1] is None:
                    held.add(name)
                else:
                    self.assertEqual(result, (name, 1, None))
                # Only the upper pixels change. The cached lower icon stays valid.
                for value in (44, 255):
                    altered = tile.copy()
                    altered[4:19, 5:18] = value
                    self.assertIsNone(self.check(altered)[1])
        self.assertLessEqual(len(held), 7)
        self.assertTrue(held)
        self.assertTrue(self.aliases)

    def test_bag_only_limits_and_obstruction(self):
        name = sorted(self.aliases)[0]
        tile = synthetic(self.reader, name)
        self.assertEqual(self.check(tile), (name, None, units.SHARED))
        with patch.object(units, "verify", side_effect=AssertionError):
            self.assertIsNone(self.reader.read_slot(tile, ct.FLEX[0], None, bag=False)[1])
            stack = np.zeros_like(tile)
            stack[25:60, 8:61] = self.reader.icons[runtime.E]
            self.assertEqual(self.check(stack), (runtime.E, None, "digits"))
        self.assertIsNone(units.verify(self.reader, tile, name, .91))
        with patch.object(self.reader, "_rank_icons", return_value=(name, .99, .98)):
            self.assertIsNone(units.verify(self.reader, tile, name, .99))
        with patch.object(units, "references", return_value=({}, frozenset())):
            self.assertEqual(self.check(tile, 2)[2], "unit calibration")
        tile[:22] = 10
        self.assertEqual(self.check(tile)[2], "unverified unit")

    def test_validation_keeps_catalog_and_printed_limit_checks(self):
        self.assertEqual(currency_validation.synthetic(self.reader), [])

    def test_hidden_tab_and_ownership(self):
        name = sorted(self.aliases)[0]
        prior = dict(portable=[name])
        partial = ct.Reading({runtime.E: 2}, {runtime.E: 0}, (), panel="essence",
                             bag_aliases=(name,))
        updated, stash, bag, coverage, _ = stash_coverage.reconcile(partial, {name: 1}, prior, None)
        self.assertEqual(updated, {runtime.E: 2, name: 1})
        self.assertNotIn(name, stash)
        self.assertNotIn(name, bag)
        self.assertNotIn(name, stash_coverage.funding_counts(updated, coverage))
        self.assertIsNone(stash_coverage.observed(coverage["views"], "essence", name))
        contradictory = ct.Reading({name: 0}, {name: 0}, (), bag_aliases=(name,))
        self.assertTrue(contradictory.scope_issue())


@unittest.skipUnless(os.name == "nt", "mocked Windows desktop")
class GuardedWallet(unittest.TestCase):
    def setUp(self):
        self.app = runtime.Integrated()
        self.app.setUp()
        self.addCleanup(self.app.doCleanups)

    def exercise(self, tile, name, pos, prior):
        a = self.app
        a.wallet.write_text(json.dumps({runtime.D: 2, runtime.E: 18, **prior}))
        a.start()
        x, y = pos
        a.fake.rgb[y:y+68, x:x+68] = tile
        a.fake.draw(ct.FIXED[runtime.E], runtime.E, "25")
        a.tick(3)
        self.assertEqual(a.ui.reader_status, "Checked · 1 held")
        self.assertFalse(a.sync.pending)
        self.assertIsNone(a.source.bag)
        self.assertEqual(a.sync.coverage["bag_aliases"], [name])
        self.assertNotIn(name, a.sync.audit["bag"])
        self.assertNotIn(name, a.sync.audit["stash"])
        self.assertTrue(a.sync.last_read)
        self.assertEqual(json.loads(a.wallet.read_bytes()), {runtime.D: 2, runtime.E: 25, **prior})
        a.tick(2)
        a.fake.draw(ct.FIXED[runtime.E], runtime.E, "26")
        a.tick(3)
        funds = json.loads(a.wallet.read_bytes())
        self.assertEqual(funds, {runtime.D: 2, runtime.E: 26, **prior})
        self.assertNotIn(name, stash_coverage.funding_counts(funds, a.sync.coverage))
        persisted = stash_coverage.latest(a.root)
        self.assertEqual(persisted["bag_aliases"], [name])
        self.assertNotIn(name, stash_coverage.funding_counts(funds, persisted))
        self.assertEqual(a.ui.reader_status, "Checked · 1 held")
        a.fake.draw(ct.BAG[3], runtime.D, "1")
        reader = inventory_evidence.Reader()
        self.assertIsNone(reader.read_bag(ct.crop(a.fake.rgb, ct.PACK), at="now"))
        self.assertEqual(reader.sightings, {runtime.D: 1})
        rows = reader.observation[2]
        idx = ct.BAG.index(pos)
        self.assertEqual(inventory_evidence._coverage(reader, rows, None)["mask"][idx], "s")
        self.assertEqual(paired_cells._decision(rows[idx][1], None)["kind"], "ambiguous")
        a.results()

    def test_shared_item_preserves_previous_holding(self):
        name = sorted(units.references()[1])[0]
        self.exercise(synthetic(self.app.fake.reader, name), name, ct.BAG[9], {name: 2})

    @unittest.skipUnless(os.getenv("BAG_UNIT_CASE"), "private challenge optional")
    def test_native_guarded_publication(self):
        path = Path(os.environ["BAG_UNIT_CASE"])
        meta = json.loads(path.with_name("record.json").read_bytes())
        raw = path.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), meta["rgb"])
        tile = np.frombuffer(raw, dtype=np.uint8).reshape(68, 68, 3)
        self.exercise(tile, meta["baseline"][0], tuple(meta["xy"]), {})
