"""Reader coverage and physical placements are independent dimensions."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import numpy as np
from PIL import Image, PngImagePlugin

import flex_catalog as fc


class Coverage(unittest.TestCase):
    def test_observed_exclusion_reopens_and_shared_names_stay_ambiguous(self):
        reader = SimpleNamespace(tracked=["Chaos Orb", "Shared"], icons={"Chaos Orb", "Shared"})
        exceptions = dict(shared_art={"Shared": ["Variant A", "Variant B"]},
                          outside_grid={"Old exception": "unverified", "Big": "multi-cell"})
        rows = [dict(item="Old exception", surface="flex", slot=str(i))
                for i in (14, 1, 2, 2)]
        rows.extend([dict(item="Other", surface="", slot=""),
                     dict(item="Chaos Orb", surface="bag", slot="60")])
        m = {r["item"]: r for r in fc.matrix(reader, exceptions, {"Big"}, {"New", "Variant B"},
                                              fc.placements(rows))}
        self.assertEqual(m["Old exception"]["coverage"], "recheck exclusion")
        self.assertEqual(m["Old exception"]["flex_observed"], "1 2 14")
        self.assertEqual(m["Big"]["coverage"], "excluded")
        self.assertEqual(m["New"]["coverage"], "missing")
        self.assertEqual(m["Other"]["coverage"], "missing")
        self.assertEqual(m["Variant B"]["reader_label"], "Shared")
        self.assertEqual(m["Variant B"]["coverage"], "shared")
        self.assertFalse(m["Shared"]["quoted"])
        self.assertEqual(m["Chaos Orb"]["flex_observed"], "")
        self.assertEqual(m["Chaos Orb"]["bag_observed"], "60")

    def test_route_is_neither_a_template_nor_an_observed_placement(self):
        reader = SimpleNamespace(tracked=(), icons={})
        rows = fc.matrix(reader, dict(shared_art={}, outside_grid={}), (), {"Future Idol"}, {})
        row = next(r for r in rows if r["item"] == "Future Idol")
        self.assertEqual(row["wallet_route"], "idols")
        self.assertEqual(row["coverage"], "missing")
        self.assertEqual(row["flex_observed"], "")

    def test_invalid_or_unlocated_claim(self):
        for surface, slot in (("tab", "5"), ("flex", "15"), ("bag", "0"), ("bag", "61"),
                              ("bag", ""), ("", "1")):
            with self.subTest(surface=surface, slot=slot), self.assertRaises(ValueError):
                fc.placements([dict(item="Test", surface=surface, slot=slot)])

    def test_review_art_never_changes_recognition_or_authorizes_a_quantity(self):
        reader = fc.Reader()
        self.assertTrue(fc.REVIEW.keys().isdisjoint(reader.tracked))
        rows = fc.matrix(reader, dict(shared_art={}, outside_grid={}), (), (), {})
        pending = {x["item"]: x["coverage"] for x in rows if x["review_only"]}
        self.assertEqual(pending, dict.fromkeys(fc.REVIEW, "missing"))
        folder = Path(self.enterContext(TemporaryDirectory()))
        t = np.full((68, 68, 3), 28, np.uint8)
        t[26:61, 8:61] = reader.icons["Divine Orb"]
        t[6:19, 8:13][reader.digits["1"]] = 255
        patches = {"Hypothetical twin": reader.icons["Divine Orb"], "Rival": reader.icons["Chaos Orb"]}
        paths = []
        for i, pos in enumerate((fc.FLEX[0], fc.BAG[-1], fc.FIXED["Divine Orb"])):
            header = PngImagePlugin.PngInfo()
            header.add_text("observation", json.dumps(dict(origin=pos, source="bag" if i == 1 else "tab")))
            paths.append(folder / f"{i}.png")
            Image.fromarray(t).save(paths[-1], pnginfo=header)
        first, second = fc.review_crops(reader, paths, patches)
        for row in (first, second):
            self.assertEqual(row["reader_item"], "Divine Orb")
            self.assertEqual(row["reader_count"], 1)
            self.assertEqual(row["nearest_art_only"], "Hypothetical twin")
            self.assertEqual(row["next_art"], "Rival")
            self.assertNotIn("Hypothetical twin", reader.icons)
        self.assertEqual(first["rgb_sha256"], second["rgb_sha256"])

    def test_corrupt_assets_stop_review(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        ref = next(iter(fc.REVIEW.values()))
        (folder / ref["url"].split("/")[-1]).write_bytes(b"wrong reference")
        with self.assertRaisesRegex(ValueError, "registry"):
            fc.review_art(folder)

    @unittest.skipUnless(os.getenv("POM_FLEX_ART"), "optional public reference cache")
    def test_review_only_sprites_are_distinct_and_unregistered(self):
        patches = fc.review_art(Path(os.environ["POM_FLEX_ART"]))
        self.assertEqual(len(patches), 8)
        self.assertEqual(len(set(p.tobytes() for p in patches.values())), len(patches))
        self.assertTrue(all(p.shape == (35, 53, 3) for p in patches.values()))
