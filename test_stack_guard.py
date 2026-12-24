"""Reflection and obstruction controls. No desktop access."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

import currency_tab as ct
import currency_validation as audit
import stack_guard as guard
from stack_guard_review import propose, reviewed
from stack_stencils import STENCILS


ITEM = "Perfect Jeweller's Orb"


def paint(tile, digits, x=7, line=6):
    out = tile.copy()
    for digit in digits:
        stencil = STENCILS[digit]
        h, w = stencil.shape
        y = line-1-(2 if digit in "68" else 0)
        block = out[y:y+h, x-1:x-1+w]
        block[stencil >= 0] = stencil[stencil >= 0, None]
        x += w
    return out


class StackGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reader = ct.Reader()
        cls.icon = np.random.default_rng(851).integers(25, 210, (68, 68, 3), dtype=np.uint8)
        cls.icon[6:19, 14:18] = 255
        cls.one = paint(cls.icon, "1")
        cls.bank = dict(bindings={p: {ITEM: "fixture"} for p in ("tab", "bag")},
                        profiles={"fixture": guard.reference(cls.one)})

    def read(self, tile, panel="bag", name=ITEM):
        return self.reader.read_count(tile, name, panel=panel)[0]

    def test_art_can_cover_other_counts_without_predicting_them(self):
        with patch.object(guard, "references", return_value=self.bank):
            for n in (*range(1, 21), 39, 89, 101, 152, 178):
                t = paint(self.icon, str(n))
                with self.subTest(n=n):
                    self.assertEqual(self.read(t, "tab"), n)
                    self.assertEqual(self.read(t), n if n <= 20 else None)
            for shift in (-1, 1, 2):
                self.assertEqual(self.read(np.roll(self.one, shift, axis=0)), 1)
            self.assertIsNone(self.read(self.one, "ritual"))
            self.assertIsNone(self.read(self.one, name="Unregistered tier"))
            # A repeated band must recheck the artwork below it.
            wrong = self.one.copy()
            wrong[40:54, 20:35] = 15
            self.assertIsNone(self.read(wrong))
            self.assertEqual(self.read(self.one), 1)
        with patch.object(guard, "references", return_value={}):
            self.assertIsNone(self.read(self.one))

    def test_cannot_shorten_a_number_even_after_a_good_read(self):
        with patch.object(guard, "references", return_value=self.bank):
            for d in "0123456789":
                initial = paint(self.icon, "1"+d)
                self.assertEqual(self.read(initial), int("1"+d))
                last = 7+STENCILS["1"].shape[1]
                for side in (slice(last, last+2), slice(last-1, last+12), slice(last+3, last+6)):
                    for cover in (0, 35, 150, 255):
                        damaged = initial.copy()
                        damaged[:28, side] = cover
                        self.assertIsNone(self.read(damaged), (d, side, cover))
            for x, y, value in ((10, 13, 34), (17, 9, 31), (20, 15, 243)):
                damaged = self.one.copy()
                damaged[y, x] = value
                self.assertIsNone(self.read(damaged), (x, y, value))
            self.assertIsNone(self.read(paint(self.icon, "01")))
            self.assertIsNone(self.read(paint(self.one, "1", x=21)))
            self.assertIsNone(self.read(paint(self.one, "7", x=15, line=8)))

    def test_proposals_require_corroboration(self):
        a = ("bag", ITEM, 1, self.one)
        b = ("bag", ITEM, 12, paint(self.icon, "12"))
        self.assertEqual(list(propose([a, a])), [])
        self.assertEqual(list(propose([a, ("tab", *b[1:])])), [])
        self.assertEqual(list(propose([a, ("bag", ITEM, 15, b[3])])), [])
        self.assertEqual(list(propose([b, a]))[0]["profile"], guard.reference(self.one))
        changed = b[3].copy()
        changed[5, 40] = 255
        self.assertEqual(list(propose([a, (*b[:3], changed)])), [])

    def test_guard_conflict_profile_bounds_and_cache_eviction(self):
        bank = guard.references()
        for names in bank["bindings"].values():
            for name, code in names.items():
                self.assertIn(name, self.reader.tracked)
                ref = bank["profiles"][code]
                self.assertEqual(len(ref["suffix"]), 50-ref["start"])
        with patch.object(guard, "references", return_value=self.bank):
            self.assertIsNone(guard.verify(self.one, "tab", ITEM, [], 7,
                                           ct.covered_suffix, ct.trailing_outline))
            for i in range(135):
                tile = self.one.copy()
                tile[0, 0] = i
                self.assertEqual(self.read(tile), 1)
            self.assertLessEqual(len(self.reader._segments), 128)

    def test_review_ignores_reserved_data_conflicts_and_other_holds(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            labels = {f"cal-{i}.png": dict(role="calibration", item=ITEM, value=1, sha256="d"*64)
                      for i in range(4)}
            labels["reserved.png"] = dict(labels["cal-0.png"], role="regression")
            (root / "labels.json").write_text(json.dumps(labels))
            with patch.object(audit, "_load", return_value=(None, {"source": "bag"}, self.one)) as load, \
                    patch.object(audit, "_replay", side_effect=[
                        (ITEM, None, "digits"), (ITEM, 2, None), (ITEM, None, "icon"), ("Other", None, "digits")
                    ]):
                samples = list(reviewed(root))
                self.assertEqual([s[:3] for s in samples], [("bag", ITEM, 1)])
                self.assertEqual(load.call_count, 4)

    @unittest.skipUnless(os.environ.get("POM_JEWELLER"), "optional native bag and tab pair")
    def test_native_held_pair(self):
        seen = set()
        for path in Path(os.environ["POM_JEWELLER"]).glob("*.png"):
            _, meta, tile = audit._load(path)
            self.assertEqual(meta["item"], ITEM)
            self.assertEqual(meta["reason"], "digits")
            seen.add(meta["source"])
            with patch.object(guard, "references", return_value={}):
                self.assertEqual(audit._replay(self.reader, meta, tile), (ITEM, None, "digits"))
            self.assertEqual(audit._replay(self.reader, meta, tile), (ITEM, 1, None))
            _, _, line, end = guard.text(tile)
            for d in "0123456789":
                for gap in (1, 2, 3, 4):
                    changed = paint(tile, d, end+gap, line)
                    self.assertEqual(self.read(changed, meta["source"]), 10+int(d))
                    changed[:28, end+gap:end+gap+3] = 28
                    self.assertIsNone(self.read(changed, meta["source"]))
        self.assertEqual(seen, {"bag", "tab"})

    @unittest.skipUnless(os.environ.get("POM_REFLECTIONS"), "optional native reflective stacks")
    def test_other_native_stacks_and_erased_suffix(self):
        seen = set()
        for path in Path(os.environ["POM_REFLECTIONS"]).glob("*.png"):
            _, meta, tile = audit._load(path)
            panel, name = meta["source"], meta["item"]
            self.assertEqual(audit._replay(self.reader, meta, tile), (name, 1, None))
            seen.add((panel, "Rune" in name))
            _, _, line, end = guard.text(tile)
            for gap in (1, 2, 3, 4):
                x = end+gap
                two = paint(tile, "0", x, line)
                self.assertEqual(self.read(two, panel, name), 10)
                for cover in (0, 28, 180):
                    hidden = two.copy()
                    hidden[:28, x-1:x-1+STENCILS["0"].shape[1]] = cover
                    self.assertIsNone(self.read(hidden, panel, name))
        self.assertEqual(seen, {("bag", True), ("bag", False), ("essence", False)})
