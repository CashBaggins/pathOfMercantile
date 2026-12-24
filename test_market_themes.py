"""Synthetic, offline tests for standalone research and the search-document boundary."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import market_search
import market_themes as themes
import scan_planner as desk
from test_market_discovery import A, C, CONFIG, D, E, FEES, ITEMS, V, board, sample


def plan(**kwargs):
    return themes.build([], selectors=ITEMS, fees=FEES, catalog={}, extra=[A, V], **kwargs)


def tested(item, n, gold=None):
    route = [D, E, item]
    signals = [dict(route=route, witness=dict(gold=gold))] if gold else []
    return dict(scan=n, completed=n, pairs=[[D, item], [E, item], [D, E]], signals=signals)


class ThemeTests(unittest.TestCase):
    def test_requested_cross_is_preserved_without_duplicate_marks(self):
        names = set(desk.ANCHORS) | themes.RECIPES["craft"]
        pair = (themes.ANNUL, themes.PERFECT_EX)
        options = dict(selectors=names, fees=dict.fromkeys(names, 1), catalog={}, pairs=[pair[::-1]])
        for theme, size in (("rare", 13), ("craft", 22)):
            result = themes.build(theme, **options)
            self.assertEqual(len(result["draft"]["pairs"]), size)
            self.assertIn(list(pair), result["base"]["pairs"])
        blocked = market_search.document("Blocked", [], exclude_pairs=[pair])
        with self.assertRaises(ValueError):
            themes.build("craft", base=blocked, **options)

    def test_linear_breadth_can_exceed_old_timer(self):
        names = {f"Omen of Test {i}" for i in range(32)}
        all_names = ITEMS | names
        p = themes.build("omens", selectors=all_names, fees=dict.fromkeys(all_names, 1), catalog={})
        self.assertEqual(len(p["steps"]), len(names))
        self.assertEqual(len(p["draft"]["pairs"]), 3 + 3 * len(names))
        self.assertGreater(p["estimated_seconds"], 180)
        self.assertFalse(p["optional_crosses"])
        self.assertEqual(
            themes.seconds(themes.CORE) + sum(s["extra_seconds"] for s in p["steps"]),
            p["estimated_seconds"],
        )

    def test_mixed_exact_tiers_and_unsupported_only(self):
        rare = "Perfect Essence of Test"
        other = "Liquid Verisium"
        emotion = "Ancient Diluted Liquid Guilt"
        gem = "Perfect Iron Rune"
        perfect = "Perfect Chaos Orb"
        catalog = {
            "Essences": [rare],
            "Verisium": [other],
            "Delirium": [emotion],
            "Runes": [gem],
        }
        kw = dict(
            catalog=catalog,
            selectors=ITEMS | {perfect, emotion, other, gem},
            fees=dict.fromkeys(ITEMS | {perfect, emotion, other, rare, gem}, 1),
        )
        empty = themes.build("essences", **kw)
        self.assertIsNone(empty["draft"])
        self.assertIsNone(empty["estimated_seconds"])
        self.assertEqual(empty["research_only"][0]["missing"], ["selector"])
        p = themes.build(["perfect", "emotions", "essences", "perfect"], **kw)
        self.assertEqual({s["item"] for s in p["steps"]}, {perfect, emotion})
        self.assertEqual([r["name"] for r in p["research_only"]], [rare])
        kw["selectors"].add(rare)
        self.assertEqual(themes.build("essences", **kw)["steps"][0]["item"], rare)

    def test_ambiguous_and_invalid_fee_are_held(self):
        b = board()
        b["network"]["names"]["other"] = A
        p = themes.build(
            [],
            catalog={},
            selectors=ITEMS,
            fees={**FEES, V: True},
            extra=[A, V, "unknown"],
            board=b,
        )
        self.assertIsNone(p["draft"])
        self.assertEqual(
            {r["name"]: r["missing"] for r in p["research_only"]},
            {A: ["identity"], V: ["fee"], "unknown": ["unknown"]},
        )

    def test_expansion_preserves_library_constraints_and_desk_cost(self):
        n = "Orb of Annulment"
        doc = market_search.document(
            "Original",
            [(A, E), (E, n)],
            [(A, E)],
            "keep this",
            excluded=[V],
            exclude_pairs=[(C, A)],
        )
        before = json.dumps(doc)
        p = plan(base=doc)
        self.assertEqual(json.dumps(doc), before)
        self.assertIn(V, p["skipped"])
        # This material is already fully covered under the exclusions.
        self.assertIsNone(p["draft"])
        self.assertIn([D, n], p["base"]["pairs"])
        doc = market_search.document("Pinned", [(n, E)], [(n, E)], exclude_pairs=[(C, A)])
        p = plan(base=doc, prefer=[V])
        self.assertEqual(p["steps"][0]["item"], V)
        for count, row in enumerate(p["steps"], 1):
            draft = themes.prefix(json.loads(json.dumps(p)), count)
            self.assertEqual(draft, market_search.document(**draft))
            self.assertEqual(market_search.preferences(draft), market_search.preferences(doc))
            self.assertNotIn([C, A], draft["pairs"])
            request = desk.prepare({}, 0, [], draft=draft)
            scope = desk.normalize(request["pairs"])
            self.assertEqual(scope, desk.normalize(draft["pairs"]))
            self.assertEqual(
                row["estimated_seconds"],
                themes.seconds(scope, desk.normalize(doc["pinned"])),
            )
        with self.assertRaises(ValueError):
            themes.prefix(p, -1)

    def test_exclusions_block_required_marks_and_crosses(self):
        doc = market_search.document("No mark", [], exclude_pairs=[(V, D)])
        p = plan(base=doc)
        self.assertNotIn(V, set().union(*p["draft"]["pairs"]))
        doc = market_search.document("No cross", [], exclude_pairs=[(A, V)])
        self.assertFalse(plan(base=doc, board=board())["optional_crosses"])
        with self.assertRaises(ValueError):
            plan(base=market_search.document("Missing", [(E, "Unknown")]))
        with self.assertRaises(ValueError):
            plan(base=market_search.document("No marks", [], excluded=[D]))

    def test_bridge_is_free_but_direct_market_is_optional(self):
        p = plan(board=board(), prefer=[A])
        self.assertEqual([s["active_paths"] for s in p["steps"]], [3, 6])
        self.assertEqual(len(p["draft"]["pairs"]), 9)
        self.assertEqual(len(p["optional_crosses"]), 1)
        cross = p["optional_crosses"][0]
        self.assertEqual(cross["pair"], desk.book(V, A))
        self.assertNotIn(list(cross["pair"]), p["draft"]["pairs"])
        self.assertGreater(cross["extra_seconds"], 0)
        with self.assertRaisesRegex(ValueError, "within this expansion"):
            themes.prefix(p, 1, crosses=[cross["pair"]])
        extended = themes.prefix(json.loads(json.dumps(p)), crosses=[(V, A)])
        self.assertEqual(len(extended["pairs"]), 10)
        self.assertEqual(len(p["draft"]["pairs"]), 9)

    def test_lean_chooses_evidence_and_can_be_overridden(self):
        b = board()
        b["rows"] = [
            r
            for r in b["rows"]
            if r["a"] == themes.discovery.HUBS[0] and r["b"] == themes.discovery.HUBS[2]
        ]
        p = plan(board=b, style="lean", prefer=[V])
        self.assertIn([C, V], p["draft"]["pairs"])
        self.assertEqual(len(p["draft"]["pairs"]), 7)
        for style, anchor in (("ex", E), ("chaos", C)):
            self.assertIn([anchor, V], plan(style=style)["draft"]["pairs"])

    def test_history_scope_and_resource_flags(self):
        # A later unrelated or unmarked capture cannot disprove a prior example.
        unmarked = tested(V, 10)
        unmarked["pairs"] = [[E, V]]
        p = plan(
            samples=[tested(A, 9), tested(V, 7, 800), unmarked],
            gold=500,
            capital=1,
            marks={V: 2},
        )
        v = next(x for x in p["steps"] if x["item"] == V)
        self.assertTrue(v["check_gold"] and v["check_capital"])
        self.assertEqual(v["history"]["latest"], 7)
        self.assertLess(v["factors"]["gold"], 0)
        x = plan(
            samples=[tested(V, 7, 800), tested(V, 9)],
            wallet={V: 1},
            marks={V: 2},
            capital=1,
        )
        self.assertIsNone(x["gold"])
        v = next(y for y in x["steps"] if y["item"] == V)
        self.assertIsNone(v["check_gold"])
        self.assertFalse(v["check_capital"])
        self.assertIsNone(v["history"]["example_gold"])
        self.assertLess(v["factors"]["recent"], 0)

    def test_untested_material_has_known_fee_but_no_implied_funding(self):
        step = plan(gold=0)["steps"][0]
        self.assertTrue(step["check_gold"])
        self.assertIsNone(step["check_capital"])
        self.assertIsNone(step["history"]["example_gold"])

    def test_revisit_explore_and_manual_order(self):
        x = tested(V, 1, 20)
        x["signals"] *= 3
        history = [x, tested(V, 2, 10), tested(V, 3)]
        result = plan(samples=history, strategy="revisit")["steps"][0]
        self.assertEqual((result["item"], result["standalone_scans"]), (V, 2))
        self.assertEqual(plan(samples=history, strategy="explore")["steps"][0]["item"], A)
        self.assertEqual(plan(samples=history, strategy="explore", prefer=[V])["steps"][0]["item"], V)
        self.assertEqual(
            plan(samples=[sample()], strategy="revisit")["steps"][0]["standalone_scans"],
            0,
        )
        with self.assertRaises(ValueError):
            plan(prefer=["Unrequested"])

    def test_stale_research_and_new_scan(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "league.json").write_text(json.dumps(CONFIG))
            settings = SimpleNamespace(archive_share=root, league_share=root)
            with (
                patch.object(themes.discovery, "research", side_effect=ValueError("stale")),
                patch.object(themes.discovery, "resources", return_value=({}, {}, {})),
                patch.object(themes.discovery, "outcomes", return_value=({}, {})),
                patch.object(themes.evidence, "history", return_value=[]),
                patch.object(themes.discovery, "read", return_value={}) as cursor,
            ):
                p = themes.suggest("perfect", profile=root, settings=settings)
                self.assertIsNone(p["data_through"])
                self.assertIn("stale", p["notices"][0])
                self.assertFalse((root / "live").exists())
                cursor.side_effect = [{}, {"last_processed_id": 12}]
                with self.assertRaisesRegex(ValueError, "new scan"):
                    themes.suggest("mixed", profile=root, settings=settings)
