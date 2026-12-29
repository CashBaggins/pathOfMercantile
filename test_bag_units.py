"""No desktop input. Public art controls and an optional private native regression."""
import hashlib
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import cv2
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


def expanded(reader, name, dx, dy):
    # Forward rendering, independent of the inverse mapping in the reader.
    tile = cv2.resize(synthetic(reader, name), (68+dx, 68+dy), interpolation=cv2.INTER_CUBIC)
    return tile[dy:, dx:].copy()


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

    def test_grid_stretch_and_unmodified_count_band(self):
        for name in ("Ancient Crisis Fragment", "Weathered Crisis Fragment", "Amanamu's Gaze"):
            expected = (name, None, units.SHARED) if name in self.aliases else (name, 1, None)
            for dx, dy in ((0, 1), (1, 0), (1, 1)):
                with self.subTest(name=name, dx=dx, dy=dy):
                    tile = expanded(self.reader, name, dx, dy)
                    self.assertEqual(self.check(tile), expected)
                    # Clipping a trailing edge can leave the icon digest intact.
                    cropped = self.check(tile[:-1, :-1])
                    self.assertIsNone(cropped[1])
                    self.assertNotEqual(cropped[2], units.SHARED)
                    # Same lower artwork in the cache. A changed upper part
                    # must still invalidate the single-unit inference.
                    for value in (42, 255):
                        covered = tile.copy()
                        covered[4:19, 6:17] = value
                        result = self.check(covered)
                        self.assertIsNone(result[1])
                        self.assertNotEqual(result[2], units.SHARED)
                    self.assertEqual(self.check(tile), expected)

    def test_bright_shared_art_requires_the_whole_unmarked_object(self):
        name = "An Audience with the King"
        self.assertIn(name, self.aliases)
        for i, (dx, dy) in enumerate(((0, 1), (1, 0), (1, 1))):
            with self.subTest(dx=dx, dy=dy):
                tile = cv2.convertScaleAbs(expanded(self.reader, name, dx, dy), alpha=1.9)
                self.assertEqual(self.check(tile, i), (name, None, units.SHARED))
                # Same registered body in the cache, different count area.
                marked = tile.copy()
                marked[5:19, 8:15] = 255
                self.assertNotEqual(self.check(marked, i)[2], units.SHARED)
                self.assertEqual(self.check(tile, i), (name, None, units.SHARED))
                region = tile[20:67, 2:67]
                ranks = self.reader._rank_icons(region, None, 1, True)
                for rival in (("Breachstone", .98, .50), (name, .94, .93)):
                    with patch.object(self.reader, "_rank_icons", return_value=rival):
                        self.assertIsNone(units.expanded_fit(self.reader, region, ranks))
                # The recovery cannot be used to confirm a tradeable unit.
                with patch.object(units, "references", return_value=(self.art, frozenset())):
                    self.assertIsNone(units.expanded_fit(self.reader, region, ranks))

    def test_registration_needs_two_distinct_matching_winners(self):
        name = "Ancient Crisis Fragment"
        tile = expanded(self.reader, name, 1, 1)
        region = tile[20:67, 2:67]
        ranking = self.reader._rank_icons(region, None, 1, True)
        self.assertIsNotNone(units.expanded_fit(self.reader, region, ranking))
        for rival in ((name, .96, .94), ("Breachstone", .98, .7), (name, .94, .6)):
            with patch.object(self.reader, "_rank_icons", return_value=rival):
                self.assertIsNone(units.expanded_fit(self.reader, region, ranking))
        for candidate in ((name, .89, .83), (runtime.E, .88, .5), (name, .72, .45)):
            self.assertIsNone(units.expanded_fit(self.reader, region, candidate))
        with patch.object(units, "expanded_fit", side_effect=AssertionError):
            self.assertIsNone(self.reader.read_slot(tile, ct.FLEX[0], None, bag=False)[1])

    def test_near_threshold_competitor_below_normal_search_cutoff(self):
        name = "Ancient Crisis Fragment"
        other = "Faded Crisis Fragment"
        candidates = [(name, .99), (other, .86)]
        with patch.object(self.reader, "_candidates", return_value=candidates), patch.object(
                cv2, "minMaxLoc", side_effect=[(0, .90, None, None), (0, .85, None, None)]):
            ranking = self.reader._rank_icons(self.reader.icons[name], None, 1, True)
        self.assertEqual(ranking, (name, .90, .85))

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

    def test_bright_shared_art_leaves_unrelated_updates_available(self):
        name = "An Audience with the King"
        tile = cv2.convertScaleAbs(expanded(self.app.fake.reader, name, 0, 1), alpha=1.9)
        self.exercise(tile, name, ct.BAG[4], {})

    def test_move_between_positions_and_restore_after_cover(self):
        a = self.app
        name = "Ancient Crisis Fragment"
        a.wallet.write_text(json.dumps({runtime.D: 2, runtime.E: 18, name: 2}))
        a.start()
        x, y = ct.BAG[11]
        initial = a.fake.rgb[y:y+68, x:x+68]
        initial[:] = synthetic(a.fake.reader, name)
        a.tick(3)
        first = a.sync.last_read
        self.assertTrue(first)
        initial[:] = 28
        x, y = ct.BAG[58]
        moved = a.fake.rgb[y:y+68, x:x+68]
        moved[:] = expanded(a.fake.reader, name, 1, 1)
        a.tick(3)
        self.assertGreater(a.sync.last_read, first)
        self.assertEqual(a.ui.reader_status, "Checked · 1 held")
        self.assertNotIn(name, stash_coverage.funding_counts(
            json.loads(a.wallet.read_bytes()), stash_coverage.latest(a.root)))
        # The same icon with an unreadable top cannot certify an alias.
        last = a.sync.last_read
        moved[4:19, 6:17] = 255
        a.fake.draw(ct.FIXED[runtime.E], runtime.E, "25")
        a.tick(3)
        self.assertTrue(a.sync.pending)
        self.assertEqual(a.sync.last_read, last)
        self.assertEqual(json.loads(a.wallet.read_bytes())[runtime.E], 18)
        moved[:] = expanded(a.fake.reader, name, 1, 1)
        a.tick(3)
        self.assertFalse(a.sync.pending)
        self.assertEqual(json.loads(a.wallet.read_bytes()), {runtime.D: 2, runtime.E: 25, name: 2})
        self.assertEqual(a.sync.coverage["bag_aliases"], [name])
        a.results()

    @unittest.skipUnless(os.getenv("BAG_POSITION_CASES"), "private native position challenge")
    def test_native_moved_guarded_publication(self):
        from PIL import Image
        from inventory_probe import Decoder
        probe = Decoder(inventory_evidence.Reader())
        name = "Weathered Crisis Fragment"
        for file in ("0385.png", "0386.png"):
            with Image.open(Path(os.environ["BAG_POSITION_CASES"]) / file) as im:
                pos = tuple(json.loads(im.info["observation"])["origin"])
                tile = np.asarray(im.convert("RGB"))
            self.assertEqual(pos, ct.BAG[58])
            self.assertEqual(probe._read(tile, pos)[:3], (name, None, units.SHARED))
        self.exercise(tile, name, pos, {name: 2})

    @unittest.skipUnless(os.getenv("BAG_UNIT_CASE"), "private challenge optional")
    def test_native_guarded_publication(self):
        path = Path(os.environ["BAG_UNIT_CASE"])
        meta = json.loads(path.with_name("record.json").read_bytes())
        raw = path.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), meta["rgb"])
        tile = np.frombuffer(raw, dtype=np.uint8).reshape(68, 68, 3)
        self.exercise(tile, meta["baseline"][0], tuple(meta["xy"]), {})
