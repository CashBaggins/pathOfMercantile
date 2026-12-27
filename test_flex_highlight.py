"""Unrelated stacks can survive a positively localized selection tint."""
import csv
from hashlib import sha256
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import cv2
import numpy as np

import currency_tab as ct
import inventory_evidence
import inventory_probe
import wallet_scope


STONE = "Blacksmith's Whetstone"
SCRAP = "Armourer's Scrap"
EX = "Exalted Orb"
CHAOS = "Chaos Orb"


class Highlight(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = ct.Reader()

    def painted(self, name, number=True):
        t = np.full((68, 68, 3), 28, np.uint8)
        ref = self.r.icons[name].astype(np.int16)
        t[26:61, 8:61] = ref
        red, green, blue = cv2.split(ref)
        t[26:61, 8:61][(blue-red > 20) & (red < 50) & (green < 50)] = (109, 109, 10)
        if number:
            t[6:19, 8:13][self.r.digits["1"]] = 255
        return t

    def test_tint_is_only_a_named_hold_and_quantity_cache_is_independent(self):
        for name in (STONE, SCRAP, "Artificer's Shard"):
            t = self.painted(name)
            original = t.copy()
            for pos in (ct.BAG[0], ct.BAG[4], ct.BAG[-1]):
                with self.subTest(name=name, pos=pos):
                    for have_digit in (True, False, True):
                        got = self.r.read_slot(t if have_digit else self.painted(name, False),
                                               pos, None, bag=True)
                        expected = (1, "highlighted") if have_digit else (None, "digits")
                        self.assertEqual(got[:3], (name, *expected))
                        self.assertLess(got[3], .89)
            np.testing.assert_array_equal(original, t)
            self.assertEqual(self.r.read_slot(t, ct.FLEX[4], None, bag=False)[:3], (None, 1, "icon"))

    def test_other_pixels_conflicts_badges_and_unfamiliar_art_stay_unknown(self):
        t = self.painted(STONE)
        variants = []
        for color in ((4, 4, 4), (255, 230, 180), (0, 155, 230)):
            variant = t.copy()
            variant[40:44, 25:29] = color
            variants.append(variant)
        badge = t.copy()
        badge[45:59, 59:62] = 255
        variants.append(badge)
        covered = t.copy()
        covered[26:61] = 28
        variants.append(covered)
        for variant in variants:
            self.assertEqual(self.r.read_slot(variant, ct.BAG[1], None, bag=True)[:3],
                             (None, 1, "icon"))
        region = t[20:67, 2:67]
        for name in (EX, "Weathered Crisis Fragment", "Diluted Liquid Ire", "unregistered"):
            self.assertFalse(self.r._highlighted_body(region, (name, .87, .3)))
        self.assertFalse(self.r._highlighted_body(region, (STONE, .87, .84)))
        with patch.object(self.r, "_rank_icons", return_value=(SCRAP, .99, .45)):
            self.assertFalse(self.r._highlighted_body(region, (STONE, .87, .4)))

    def test_passive_evidence_preserves_identity_without_publishing_count(self):
        decoder = inventory_probe.Decoder(self.r)
        result = decoder._read(self.painted(STONE), ct.BAG[0])
        rows = [(pos, (None, None, None, None)) for pos in ct.BAG]
        rows[0] = ct.BAG[0], result
        view = inventory_evidence._coverage(self.r, rows, None)
        self.assertEqual(view["mask"][0], "h")
        self.assertEqual(view["items"][0][:3], [0, STONE, None])
        self.assertEqual(inventory_evidence._coverage(self.r, rows, set())["items"], [])

    def test_only_visible_unrelated_stacks_can_refresh(self):
        reader = ct.Reader()
        frame = np.full((1440, 2560, 3), 28, np.uint8)
        blank = ct.vacancy_proof.digest(frame[:60, :60])
        self.enterContext(patch.dict(ct.VACANCIES, bag=[blank], flex=[blank],
                                     fixed=dict.fromkeys({**ct.FIXED, **ct.TIER_SLOTS}, blank)))
        for box, ref in zip(ct.ANCHORS, reader.anchors):
            ct.crop(frame, box)[:] = ref

        def put(pos, t):
            x, y = pos
            frame[y:y+68, x:x+68] = t

        for name in (EX, CHAOS):
            t = self.painted(name)
            t[26:61, 8:61] = reader.icons[name]
            put(ct.FIXED[name], t)
        put(ct.BAG[0], self.painted(STONE))
        put(ct.BAG[-1], self.painted(SCRAP))
        saved = {EX: 5, CHAOS: 8, STONE: 12, SCRAP: 7}
        view = reader.from_image(frame)
        self.assertFalse(view.scope.unrestricted)
        self.assertEqual(set(view.scope.blocked), {STONE, SCRAP})
        latest, audit = wallet_scope.project(view, saved, {}, set(), set(),
                                             "2026-01-03T04:05:06+00:00", None)
        self.assertEqual(latest, {EX: 1, CHAOS: 1, STONE: 12, SCRAP: 7})
        self.assertEqual(audit["visible"]["bag"], {})
        self.assertTrue({STONE, SCRAP}.isdisjoint(audit["coverage"]["confirmed"]))
        self.assertTrue({STONE, SCRAP}.isdisjoint(ct.stash_coverage.funding_counts(latest, audit["coverage"])))
        put(ct.FLEX[4], np.full((68, 68, 3), 154, np.uint8))
        self.assertTrue(reader.from_image(frame).scope.unrestricted)

    @unittest.skipUnless(os.getenv("POM_FLEX_HIGHLIGHTS"), "optional private native series")
    def test_native_series(self):
        root = Path(os.environ["POM_FLEX_HIGHLIGHTS"])
        observed = set()
        with (root / "cases.csv").open(encoding="utf-8-sig") as source, np.load(
                root / "tiles.npz", allow_pickle=False) as tiles:
            for row in csv.DictReader(source):
                if row["basis"] != "visible hover series" or row["name"] not in (STONE, SCRAP):
                    continue
                t = tiles[row["h"]]
                self.assertEqual(sha256(t.tobytes()).hexdigest(), row["h"])
                pos = (int(row["x"]), int(row["y"]))
                result = self.r.read_slot(t, pos, None, bag=True)
                # The sequence includes one interleaved clear 19.
                issue = None if row["key"] == "c0298" else "highlighted"
                self.assertEqual(result[:3], (row["name"], int(row["q"]), issue))
                observed.add(row["h"])
        self.assertEqual(len(observed), 30)
