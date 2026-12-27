"""Reader coverage and physical placements are independent dimensions."""
import unittest
from types import SimpleNamespace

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
        row, = fc.matrix(reader, dict(shared_art={}, outside_grid={}), (), {"Future Idol"}, {})
        self.assertEqual(row["wallet_route"], "idols")
        self.assertEqual(row["coverage"], "missing")
        self.assertEqual(row["flex_observed"], "")

    def test_invalid_or_unlocated_claim(self):
        for surface, slot in (("tab", "5"), ("flex", "15"), ("bag", "0"), ("bag", "61"),
                              ("bag", ""), ("", "1")):
            with self.subTest(surface=surface, slot=slot), self.assertRaises(ValueError):
                fc.placements([dict(item="Test", surface=surface, slot=slot)])
