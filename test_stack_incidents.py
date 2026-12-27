"""Synthetic checks plus optional, private, hash-bound native regressions."""
import csv
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

import currency_tab as ct
import currency_validation as validation
import stack_proof as proof
from stack_proof_review import propose
import stash_coverage
from test_stack_guard import paint


class Witnesses(unittest.TestCase):
    def test_second_view_must_expose_every_column(self):
        art = np.random.default_rng(14).integers(10, 180, (68, 68, 3), np.uint8)
        first, second = paint(art, "1"), paint(art, "12")
        end = proof.stack_guard.text(second)[3]

        def support():
            group = propose([("tab", "Vaal Orb", 1, first), ("tab", "Vaal Orb", 12, second)])
            return group["tab"]["Vaal Orb"][proof.body(first)]["start"]

        self.assertEqual(support(), end+1)
        second[5, end+1, 2] ^= 1
        self.assertEqual(support(), end+2)

    def test_evidence_for_lower_tiers_requires_the_whole_badge_region(self):
        art = np.random.default_rng(81).integers(10, 145, (68, 68, 3), np.uint8)
        name = "Regal Orb"
        controls = [("bag", name, n, paint(art, str(n))) for n in (1, 2)]
        bank = propose(controls)
        current = paint(art, "12")

        def retry():
            return proof.recover(current, "bag", name, [], ct.covered_suffix, ct.trailing_outline)

        with patch.object(proof, "profiles", return_value=bank):
            self.assertEqual(retry(), 12)
            current[66, 55] ^= 1  # outside the previous body seal
            self.assertIsNone(retry())
            current[66, 55] ^= 1
            bank["bag"][name][proof.body(current)].pop("badge")
            self.assertIsNone(retry())

    def test_translated_background_needs_separate_registration_and_clear_print_area(self):
        tile = np.random.default_rng(82).integers(10, 215, (68, 68, 3), np.uint8)
        tail = tile[:28, 11:65].copy()
        tile[:27, 12:65] = tail[1:, :-1]
        self.assertEqual(proof.registered_strip(tile, 12, tail), (1, -12))
        tile[16, 17] ^= 1
        self.assertIs(proof.registered_strip(tile, 12, tail), False)
        tile[16, 17] ^= 1
        tile[10, 24] = 255
        self.assertIs(proof.registered_strip(tile, 12, tail), False)
        tile[24, 16] ^= 1
        self.assertIsNone(proof.registered_strip(tile, 12, tail))
        tail[25, 4] = 255
        self.assertIs(proof.registered_strip(tile, 12, tail), False)
        tile[24, 32] ^= 1
        self.assertIsNone(proof.registered_strip(tile, 12, tail))
        self.assertIsNone(proof.registered_strip(np.zeros_like(tile), 12, tail))


@unittest.skipUnless(os.getenv("POM_SCAN40_NATIVE"), "requires private native evidence")
class Native(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(os.environ["POM_SCAN40_NATIVE"])
        with (cls.root.parent / "manifest.csv").open(encoding="utf-8") as f:
            cls.manifest = {row["file"]: row["file_sha256"] for row in csv.DictReader(f)}
        cls.reader = ct.Reader()

    def sample(self, number):
        file = f"{number:04}.png"
        _, meta, tile = validation._load(self.root / file, self.manifest[file])
        return meta, tile.copy()

    def test_independent_counts_and_erasures(self):
        for number, name, count in [
                (60, "Chaos Orb", 31), (66, "Chaos Orb", 31),
                (64, "Chaos Orb", 11), (65, "Chaos Orb", 20),
                (133, "Greater Orb of Augmentation", 31), (56, "Chaos Orb", 11),
                (842, "Exalted Orb", 17), (915, "Sanguar Resin", 1), (934, "Sanguar Resin", 1),
                (99, "Greater Glacial Rune", 1)]:
            with self.subTest(number=number):
                meta, tile = self.sample(number)

                def read(frame):
                    return validation._replay(self.reader, meta, frame)

                self.assertEqual(read(tile), (name, count, None))
                _, _, line, end = proof.stack_guard.text(tile)
                for x, y, digit in proof.stack_guard._print(tile):
                    h, w = proof.STENCILS[digit].shape
                    damaged = tile.copy()
                    damaged[y-1:y-1+h, x-1:x-1+w] = 28
                    self.assertIsNone(read(damaged)[1])
                for digit in ("1", "0", "8"):
                    h, w = proof.STENCILS[digit].shape
                    y = line-1-(2 if digit == "8" else 0)
                    changed = paint(tile, digit, end+1, line)
                    changed[y:y+h, end:end+w] = tile[y:y+h, -w:]
                    self.assertIsNone(read(changed)[1])
                # Replace the entire label height including the lower
                # alignment cue. Check every possible inter-digit gap.
                w = proof.STENCILS["1"].shape[1]
                for gap in range(1, 5):
                    changed = paint(tile, "1", end+gap, line)
                    changed[:28, end+gap-1:end+gap-1+w] = tile[:28, -w:][::-1]
                    # If the patch reaches the identity region, a numeric
                    # fragment may remain under an unresolved icon.
                    actual, value, issue = read(changed)
                    self.assertTrue(issue)
                    if actual is not None:
                        self.assertIsNone(value)
                self.assertEqual(read(tile), (name, count, None))
        for number in (34, 148):
            meta, tile = self.sample(number)
            self.assertIsNone(validation._replay(self.reader, meta, tile)[1])

    def test_transfer_partial_and_recovery(self):
        # Real tiles at native positions. Other locations, timing and
        # sequence are simulated. Use actual paired reading and disk saves.
        root = Path(self.enterContext(TemporaryDirectory()))
        wallet = root / "my_currency.json"
        chaos, aug, ex = "Chaos Orb", "Greater Orb of Augmentation", "Exalted Orb"
        wallet.write_text(json.dumps({chaos: 20, aug: 30, ex: 3, "Manual": 7}))
        (root / "league.json").write_text('{"league":"Test","start_utc":"2025-01-01T00:00:00Z"}')
        sync = ct.BalanceSync(root)
        frame = np.full((1440, 2560, 3), 28, np.uint8)
        blank = ct.vacancy_proof.digest(frame[:60, :60])
        self.enterContext(patch.dict(ct.VACANCIES, bag=[blank, *ct.VACANCIES["bag"]], flex=[blank],
                                      fixed=dict.fromkeys({**ct.FIXED, **ct.TIER_SLOTS}, blank)))
        for box, ref in zip(ct.ANCHORS, self.reader.anchors):
            ct.crop(frame, box)[:] = ref

        def place(number, damaged=False):
            meta, tile = self.sample(number)
            if damaged:
                tile[6:22, 15:24] = 35
            x, y = meta["origin"]
            frame[y:y+68, x:x+68] = tile

        def check():
            for _ in range(3):
                sync.observe(self.reader.from_image(frame))
            values = json.loads(wallet.read_bytes())
            self.assertEqual(values["Manual"], 7)
            return values

        place(60)
        place(59)
        place(130)
        self.assertEqual(check()[chaos], 31)
        self.assertFalse(sync.pending)
        place(64)
        place(65)
        self.assertEqual(check()[chaos], 31)
        self.assertFalse(sync.pending)
        place(61)  # bag vacancy
        place(66, damaged=True)
        place(133)
        values = check()
        self.assertEqual((values[chaos], values[aug]), (31, 31))
        self.assertTrue(sync.pending)
        self.assertNotIn(chaos, stash_coverage.funding_counts(values, stash_coverage.latest(root)))
        place(66)
        values = check()
        self.assertFalse(sync.pending)
        self.assertEqual(stash_coverage.funding_counts(values, stash_coverage.latest(root))[chaos], 31)
