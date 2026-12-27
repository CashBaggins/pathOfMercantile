"""Native palette controls and synthetic challenges to the full-size reader."""
import csv
from hashlib import sha256
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import currency_tab as ct
import inventory_probe
import stash_coverage


IRE, GUILT, GREED = ("Diluted Liquid " + word for word in ("Ire", "Guilt", "Greed"))


class PaletteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reader = ct.Reader()

    def tile(self, name, count=True, saturation=1):
        base, tier = ct.stack_marks.TIERS.get(name, (name, 1))
        t = np.full((68, 68, 3), 28, np.uint8)
        art = self.reader.icons[base].astype(float)
        t[26:61, 8:61] = art*saturation + art.mean(axis=2, keepdims=True)*(1-saturation)
        if tier > 1:
            t[42:62, 45:65] = 0
            for i in range(tier):
                x = 59 - 6*i
                t[45:59, x:x+3] = 255
        if count:
            ink = self.reader.digits["1"]
            t[10:23, 10:15][ink] = 255
        return t

    def test_close_rgb_margin_can_recover_without_changing_the_raw_ranking(self):
        tile = self.tile(IRE, saturation=.85)
        ranks = []
        self.assertEqual(self.reader.identify(tile, None, competition=ranks)[0], IRE)
        self.assertEqual(ranks[0], IRE)
        self.assertLess(ranks[1] - ranks[2], .018)
        self.assertEqual(tuple(ranks), self.reader._rank_icons(tile[20:67, 2:67], None, 1, False))
        for pos in (ct.BAG[-1], ct.FLEX[3]):
            for count in (True, False, True):
                actual = self.reader.read_slot(self.tile(IRE, count, .85), pos, None, bag=pos in ct.BAG)
                self.assertEqual(actual[:3], (IRE, 1, None) if count else (IRE, None, "digits"))

    def test_changing_colours_must_not_follow_position_or_a_previous_match(self):
        for n in self.reader.icons:
            if "Liquid " in n and n != "Liquid Verisium":
                for pos in (ct.BAG[8], ct.FLEX[2]):
                    result = self.reader.read_slot(self.tile(n), pos, None, bag=pos in ct.BAG)
                    self.assertEqual(result[:3], (n, 1, None))

    def test_reject_conflicting_colour_covered_and_unfamiliar_artwork(self):
        for prefix in ("", "Ancient "):
            a, b = self.tile(prefix+GREED), self.tile(prefix+IRE)
            # Cut across thirds of the template, excluding blank tile margins.
            for axis, start, width in ((0, 26, 35), (1, 8, 53)):
                for cut in (start + width//3, start + width//2, start + 2*width//3):
                    hybrid = a.copy()
                    mask = np.indices(a.shape[:2])[axis] >= cut
                    hybrid[mask] = b[mask]
                    self.assertIsNone(self.reader.identify(hybrid, None)[0])
            self.assertIsNone(self.reader.identify(self.tile(prefix+GUILT, saturation=0), None)[0])
        t = self.tile(GUILT)
        t[30:48, 18:41] = 45
        self.assertIsNone(self.reader.identify(t, None)[0])
        t[24:] = 55
        self.assertEqual(self.reader.read_slot(t, ct.FLEX[4], None, bag=False)[:3], (None, 1, "icon"))

    def test_large_rgb_margin_cannot_outvote_a_different_visible_half(self):
        for top in ("Liquid Disgust", "Ancient Liquid Disgust"):
            hybrid = self.tile(top)
            hybrid[43:] = self.tile("Liquid Paranoia")[43:]
            self.assertIsNone(self.reader.identify(hybrid, None)[0])

    def test_duplicate_template_is_never_a_winner(self):
        reader = ct.Reader()
        reader.icons[GREED] = reader.icons[IRE]
        reader.index = ct.IconIndex(reader.icons)
        self.assertIsNone(reader.identify(self.tile(IRE), None)[0])

    @unittest.skipUnless(os.getenv("POM_PALETTE_CASES"), "private native crops")
    def test_native_colours_and_passive_probe(self):
        root = Path(os.environ["POM_PALETTE_CASES"])
        probe = inventory_probe.Decoder(self.reader)
        expected = {"0218.png": GUILT, "0219.png": GUILT, "0410.png": GUILT,
                    "control-008.png": GREED, "control-ire.png": IRE}
        for manifest in ("manifest.csv", "controls.csv"):
            with (root.parent / manifest).open(encoding="utf8") as f:
                for row in csv.DictReader(f):
                    name = expected.pop(row["file"])
                    raw = (root / row["file"]).read_bytes()
                    self.assertEqual(sha256(raw).hexdigest(), row["file_sha256"])
                    tile = np.array(Image.open(io.BytesIO(raw)).convert("RGB"))
                    self.assertEqual(sha256(tile.tobytes()).hexdigest(), row["rgb_sha256"])
                    pos = int(row["x"]), int(row["y"])
                    bag = row["source"] == "bag"
                    self.assertEqual(self.reader.read_slot(tile, pos, None, bag=bag)[:3], (name, 1, None))
                    if bag:
                        self.assertEqual(probe._read(tile, pos)[:3], (name, 1, None))
        self.assertFalse(expected)

    def test_paired_save_counts_transfer_once_and_isolates_unreadable_amounts(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        wallet = root / "my_currency.json"
        c, g, v = "Chaos Orb", "Greater Orb of Augmentation", "Vaal Orb"
        wallet.write_text(json.dumps({c: 28, g: 30, v: 7, "Manual": 8}))
        (root / "league.json").write_text('{"league":"Test","start_utc":"2025-01-01T00:00:00Z"}')
        sync = ct.BalanceSync(root)
        frame = np.full((1440, 2560, 3), 28, np.uint8)
        blank = ct.vacancy_proof.digest(frame[:60, :60])
        self.enterContext(patch.dict(ct.VACANCIES, bag=[blank], flex=[blank],
                                      fixed=dict.fromkeys({**ct.FIXED, **ct.TIER_SLOTS}, blank)))
        for box, ref in zip(ct.ANCHORS, self.reader.anchors):
            ct.crop(frame, box)[:] = ref

        def put(position, tile):
            x, y = position
            frame[y:y+68, x:x+68] = tile

        def check():
            for _ in range(4):
                view = self.reader.from_image(frame)
                sync.observe(view)
            saved = json.loads(wallet.read_bytes())
            self.assertEqual(saved["Manual"], 8)
            coverage = stash_coverage.latest(root)
            return view, saved, stash_coverage.funding_counts(saved, coverage)

        pos = ct.FLEX[4]
        put(ct.FIXED[c], self.tile(c, False))
        put(ct.TIER_SLOTS[g], self.tile(g, False))
        put(ct.FIXED[v], self.tile(v))
        put(pos, self.tile(IRE, saturation=.85))
        view, saved, funds = check()
        self.assertEqual(len(view.warnings), 2)
        self.assertEqual(view.stash[IRE], 1)
        self.assertEqual((saved[c], saved[g], saved[v], funds[v]), (28, 30, 1, 1))
        self.assertTrue({IRE, c, g}.isdisjoint(funds))
        put(ct.FIXED[c], self.tile(c))
        put(ct.TIER_SLOTS[g], self.tile(g))
        for bag in (False, True, False):
            put(ct.BAG[12], self.tile(IRE, saturation=.85) if bag else 28)
            put(pos, 28 if bag else self.tile(IRE, saturation=.85))
            view, saved, funds = check()
            self.assertFalse(view.warnings)
            self.assertEqual((saved[IRE], funds[IRE]), (1, 1))
        for tile in (self.tile(IRE, False, .85), 28):
            put(pos, tile)
            _, saved, funds = check()
            self.assertEqual(saved[IRE], 1)
            self.assertNotIn(IRE, funds)
            self.assertEqual(funds[v], 1)
        put(pos, self.tile(GUILT, saturation=0))
        view, saved, funds = check()
        self.assertTrue(view.scope.unrestricted)
        self.assertEqual(saved[IRE], 1)
        self.assertNotIn(v, funds)
