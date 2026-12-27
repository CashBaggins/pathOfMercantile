"""Currency and bag recognition. Optional private examples are never training data."""
import csv
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

import currency_tab as ct
import stash_coverage


BOOK = "Expedition Logbook"
EX, CHAOS = "Exalted Orb", "Chaos Orb"


class FlexRecognition(unittest.TestCase):
    def setUp(self):
        # Vacancy results are cached per reader. Keep the synthetic blank
        # used by the paired test out of the other tests' caches.
        self.reader = ct.Reader()

    def tile(self, name, value=1):
        tile = np.full((68, 68, 3), 28, dtype=np.uint8)
        tile[26:61, 8:61] = self.reader.icons[name]
        x = 7
        for digit in str(value) if value else ():
            glyph = self.reader.digits[digit]
            h, w = glyph.shape
            tile[6:6+h, x:x+w][glyph] = 255
            x += w + 2
        return tile

    def slot(self, tile, pos):
        return self.reader.read_slot(tile, pos, None, bag=pos in ct.BAG)[:3]

    def test_flex_has_no_fixed_item_or_bag_capacity_assumption(self):
        for i, pos in enumerate(ct.FLEX):
            for item in (BOOK, EX, "Adaptive Alloy", "Diluted Liquid Guilt", "Olroth's Saga"):
                n = ct.stack_marks.LIMITS[item] + 1
                with self.subTest(slot=i+1, item=item):
                    self.assertEqual(self.slot(self.tile(item, n), pos), (item, n, None))
                    self.assertEqual(self.slot(self.tile(item, None), pos), (item, None, "digits"))
                    self.assertEqual(self.slot(self.tile(item, n), ct.BAG[i]),
                                     (item, None, f"over limit {n}/{n-1}"))

    def test_identity_must_survive_competition_and_obstruction(self):
        tile = self.tile(BOOK)
        tile[25:55, 19:48] = 28
        self.assertEqual(self.slot(tile, ct.FLEX[-1]), (None, 1, "icon"))
        # Use a detached reader so the temporary competitor never affects a cached test.
        reader = ct.Reader()
        reader.icons["unresolved twin"] = reader.icons[BOOK].copy()
        self.assertIsNone(reader.identify(self.tile(BOOK), None)[0])

    @unittest.skipUnless(os.getenv("POM_FLEX_INCIDENT"), "optional private incident")
    def test_reviewed_native_placement_and_same_pixels_at_other_origins(self):
        root = Path(os.environ["POM_FLEX_INCIDENT"])
        manifest = {}
        for row in (root / "SHA256SUMS.txt").read_text(encoding="utf-8-sig").splitlines():
            digest, filename = row.split()
            manifest[filename] = digest
        metadata = (root / "tiles.json").read_bytes()
        self.assertEqual(sha256(metadata).hexdigest(), manifest["tiles.json"])
        seen = set()
        for row in json.loads(metadata):
            data = (root / row["crop"]).read_bytes()
            digest = sha256(data).hexdigest()
            self.assertEqual(digest, row["rgb"])
            self.assertEqual(digest, manifest[row["crop"]])
            self.assertEqual((row["source"], tuple(row["xy"])), ("tab", ct.FLEX[4]))
            self.assertEqual(row["baseline"][:3], [None, 1, "icon"])
            seen.add(digest)
            tile = np.frombuffer(data, np.uint8).reshape(68, 68, 3)
            self.assertEqual(self.slot(tile, tuple(row["xy"])), (BOOK, 1, None))
        self.assertEqual(len(seen), 1)
        # Only the original placement above is a native observation.
        for pos in ct.FLEX + ct.BAG:
            self.assertEqual(self.slot(tile, pos), (BOOK, 1, None))
        damaged = tile.copy()
        damaged[:26] = 28
        self.assertEqual(self.slot(damaged, ct.FLEX[4]), (BOOK, None, "digits"))
        damaged[26:] = 28
        self.assertEqual(self.slot(damaged, ct.FLEX[4]), (None, None, "unverified vacancy"))

    def test_an_unknown_can_be_overflow_and_a_clear_pair_counts_the_stack_once(self):
        # Simulated pairs. The actual receipts cannot establish hidden amounts.
        root = Path(self.enterContext(TemporaryDirectory()))
        wallet = root / "my_currency.json"
        (root / "observations.sqlite3").touch()
        wallet.write_text(json.dumps({EX: 16, CHAOS: 38}))
        (root / "league.json").write_text('{"league":"Test","start_utc":"2025-01-01T00:00:00Z"}')
        sync = ct.BalanceSync(root)
        frame = np.full((1440, 2560, 3), 28, np.uint8)
        blank = ct.vacancy_proof.digest(frame[:60, :60])
        self.enterContext(patch.dict(ct.VACANCIES, bag=[blank], flex=[blank],
                                     fixed=dict.fromkeys({**ct.FIXED, **ct.TIER_SLOTS}, blank)))
        for box, ref in zip(ct.ANCHORS, self.reader.anchors):
            ct.crop(frame, box)[:] = ref

        def put(pos, t):
            x, y = pos
            frame[y:y+68, x:x+68] = t

        def check():
            for _ in range(4):
                view = self.reader.from_image(frame)
                sync.observe(view)
            saved = json.loads(wallet.read_bytes())
            funds = stash_coverage.funding_counts(saved, stash_coverage.latest(root))
            return view, (saved[EX], saved[CHAOS]), funds

        put(ct.FIXED[EX], self.tile(EX, 20))
        put(ct.FIXED[CHAOS], self.tile(CHAOS, 41))
        extra = ct.FLEX[4]
        # The same count over a covered body can be any of the three.
        def cover(item):
            tile = self.tile(item)
            tile[26:] = 28
            return tile

        hidden = cover(EX)
        for item in (BOOK, CHAOS):
            np.testing.assert_array_equal(hidden, cover(item))
        put(extra, hidden)
        view, totals, funds = check()
        self.assertTrue(view.scope.unrestricted)
        self.assertEqual((view.stash[EX], view.stash[CHAOS]), (20, 41))
        self.assertEqual(totals, (16, 38))
        self.assertTrue({EX, CHAOS}.isdisjoint(funds))

        put(extra, self.tile(BOOK, None))
        view, totals, funds = check()
        self.assertEqual(view.scope.blocked, (BOOK,))
        self.assertFalse(view.scope.unrestricted)
        self.assertEqual(totals, (20, 41))
        self.assertNotIn(BOOK, funds)
        for item, expected in ((BOOK, 20), (EX, 21), (CHAOS, 20)):
            for pos in (extra, ct.BAG[4], ct.FLEX[-1]):
                for place in (extra, ct.BAG[4], ct.FLEX[-1]):
                    put(place, self.tile(item) if place == pos else 28)
                view, totals, _ = check()
                self.assertFalse(view.warnings)
                self.assertEqual(totals, (expected, 42 if item == CHAOS else 41))
                self.assertEqual(view.bag[item], int(pos in ct.BAG))
        with ct.wealth.ledger(root).open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual((int(rows[-1][EX]), int(rows[-1][CHAOS])), (20, 42))
