"""Offline discovery boundaries. No real capture, input or live writes."""
import json
import os
from pathlib import Path
import time
import unittest
from unittest.mock import patch

import pandas as pd
import desk_sequence
import market_search
import scan_desk

import arbitrage_opportunity as arb
import discovery_coverage as coverage
import scan_desk
import scan_planner as planner
import scan_protocol as protocol
import test_scan_planner as fixture
from test_scan_planner import A, C, D, E, V, SESSION


class Discovery(unittest.TestCase):
    setUp = fixture.ManualScanTests.setUp
    poll = fixture.ManualScanTests.poll
    capture = fixture.ManualScanTests.capture
    finish = fixture.ManualScanTests.finish

    def exclude(self, *pairs):
        original = self.reader.read.side_effect

        def injected(image):
            meta = protocol.read(image.with_suffix(".json"))
            if (meta["currency_have"], meta["currency_want"]) in pairs:
                raise ValueError("available_trades row 4: Unexplained compact ratio ink at 84")
            return original(image)

        self.reader.read.side_effect = injected
        return original

    def plan(self, suffix, number=0):
        return planner.path(self.root, SESSION, number).with_suffix("." + suffix + ".json")

    def test_one_bad_cross_then_independent_focus(self):
        self.capture()
        original = self.exclude((E, V))
        result = self.finish()
        report = result["coverage"]
        self.assertEqual((report["status"], report["verified"], report["requested"]), ("partial", 9, 10))
        self.assertEqual(protocol.read(self.plan("coverage")), report)
        self.assertNotIn((E, V), coverage.usable_pairs(report))
        self.assertEqual(self.desk.request["mode"], "refresh")
        self.assertIn("reports", self.desk.evidence)
        self.assertFalse(result["profitable"])
        self.assertIsNone(result["best_loop"])
        self.assertFalse(arb.OPPORTUNITY_LOG_FILE.exists())
        self.assertFalse(arb.ROBUST_RATES_LOG_FILE.exists())
        self.assertFalse(self.plan("prices").exists())
        self.assertNotIn("execution_review", result)
        arb.wealth.record.assert_not_called()
        for idea in result["plan"]["candidates"]:
            self.assertLessEqual(planner.dependencies(idea), coverage.usable_pairs(report))
        self.reader.read.side_effect = original
        self.capture()
        answer = self.finish()
        self.assertEqual(answer["plan"]["mode"], "refresh")
        self.assertTrue(answer["profitable"])
        self.assertEqual(answer["scan_id"], 1)
        self.assertTrue(self.plan("prices", 1).exists())
        self.assertTrue(arb.OPPORTUNITY_LOG_FILE.exists())

    def test_repair_stages_fresh_support_and_does_not_mix_prior_depth(self):
        self.capture()
        original = self.exclude((E, V))
        result = self.finish()
        before = self.plan("coverage").read_bytes()
        draft = market_search.history(self.root)[0]
        self.assertIn("Partial 9/10", draft["title"])
        chosen, marks, _ = planner.draft_pairs(draft)
        self.assertEqual(chosen | marks, planner.normalize(m["pair"] for m in result["coverage"]["markets"]))
        self.assertIsNone(desk_sequence.local_last(self.root, "L", 0))
        self.assertIn(("page", "coverage"), dict(scan_desk.render(self.desk)[1]).values())
        self.desk.action(("page", "coverage"))
        self.assertIn("repair", dict(scan_desk.render(self.desk)[1]).values())
        self.assertIsNone(self.desk.start())
        self.desk.action("repair")
        self.poll()
        request = self.desk.request
        self.assertEqual(request["mode"], "discovery")
        self.assertEqual(planner.normalize(request["pairs"]), {(E, V), (D, V), (D, E)})
        self.assertFalse(self.desk.progress)
        self.assertEqual(protocol.read(self.root / "run_state.json")["last_scan_id"], 0)
        self.reader.read.side_effect = original
        self.prices[D, E] = (340, 350)
        self.capture()
        repaired = self.finish()
        self.assertFalse(repaired["profitable"])
        self.assertNotEqual(result["rates"][E], repaired["rates"][E])
        self.assertEqual(set(repaired["rates"]), {D, E, V})
        self.assertEqual(self.plan("coverage").read_bytes(), before)
        fresh = protocol.read(self.plan("coverage", 1))
        self.assertEqual(fresh["status"], "complete")
        self.assertNotEqual(result["coverage"]["capture_id"], fresh["capture_id"])
        self.assertTrue(all(m["lot_id"].startswith("scan_000001_") for m in fresh["markets"]))

    def test_focused_rejection_cannot_become_partial_or_actionable(self):
        self.capture()
        self.finish()
        self.capture()
        self.exclude(tuple(self.desk.active["pairs"][0]))
        result = self.finish()
        self.assertFalse(result["profitable"])
        self.assertIn("Unconfirmed", result["problem"])
        self.assertNotIn("plan", result)
        self.assertFalse(arb.OPPORTUNITY_LOG_FILE.exists())

    def test_missing_benchmark_blocks_both_directions_and_funding(self):
        self.capture()
        self.exclude((D, E), (C, V))
        result = self.finish()
        report = result["coverage"]
        self.assertEqual((report["verified"], report["usable"]), (8, 5))
        self.assertEqual(len([m for m in report["markets"] if m["status"] == "blocked"]), 3)
        self.assertNotIn(E, result["rates"])
        self.assertTrue(result["plan"]["candidates"])
        self.assertTrue(all(E not in pair for pair in self.desk.request["pairs"]))
        for pair in self.desk.evidence["market"].depth:
            self.assertNotIn(E, pair)
            self.assertNotEqual(set(pair), {C, V})

    def test_missing_all_marks_preserves_unusable_evidence_without_sizing(self):
        self.capture()
        self.exclude(*[(D, n) for n in (A, E, C, V)])
        with patch.object(arb, "portfolio_result") as sizing:
            result = self.finish()
        self.assertEqual(result["coverage"]["verified"], 6)
        self.assertEqual(result["coverage"]["usable"], 0)
        self.assertFalse(result["plan"]["candidates"])
        self.assertEqual(self.desk.view, "coverage")
        self.assertIn(("offset", 4), dict(scan_desk.render(self.desk)[1]).values())
        self.desk.action(("offset", 4))
        self.assertIn(("offset", 0), dict(scan_desk.render(self.desk)[1]).values())
        self.desk.action("repair")
        self.assertEqual(len(self.desk.request["pairs"]), 10)
        sizing.assert_not_called()
        arb.wealth.record.assert_not_called()

    def test_corrupt_rows_are_local_but_unknown_lots_are_global(self):
        self.capture()
        df = pd.read_csv(arb.DATA_FILE)
        def first(pair):
            return df[(df.currency_have == pair[0]) & (df.currency_want == pair[1])].index[0]
        df.loc[first((D, E)), "stock"] = 1.5
        df.loc[first((D, V)), "ratio"] = float("nan")
        df.loc[first((C, V)), "row_num"] = 6
        df = pd.concat([df, df.loc[[first((A, V))]]])
        df.to_csv(arb.DATA_FILE, index=False)
        result = self.finish()
        self.assertEqual(result["coverage"]["verified"], 6)
        self.assertTrue(result["plan"]["candidates"])
        df.loc[0, "lot_id"] = "scan_000000_777"
        df.to_csv(arb.DATA_FILE, index=False)
        arb.run_analysis(0)
        self.assertIn("identity", protocol.read(self.alert)["problem"])

    def test_laptop_failed_lot_in_finished_service(self):
        self.capture()
        done = self.root / "ocr_complete.json"
        signal = protocol.read(done)
        state = protocol.read(self.root / "run_state.json")
        n = state["pairs"].index([E, V])
        lot = f"scan_000000_{n:03d}"
        for ext in (".png", ".json"):
            (self.root / "completed" / (lot+ext)).rename(self.root / "failed" / (lot+ext))
        data = pd.read_csv(arb.DATA_FILE)
        data[data.lot_id != lot].to_csv(arb.DATA_FILE, index=False)
        protocol.write(done, dict(signal, status="incomplete", processed=9))
        result = self.finish()
        self.assertEqual(result["coverage"]["verified"], 9)
        self.assertTrue(result["plan"]["candidates"])
        self.assertFalse(result["profitable"])
        for change in (dict(status="recovered"), dict(service="other"), dict(expected=3),
                       dict(processed=10), dict(session="other")):
            protocol.write(done, dict(dict(signal, status="incomplete", processed=9), **change))
            arb.run_analysis(0)
            self.assertIn("problem", protocol.read(self.alert))

    def test_gold_retry_preserves_partial_and_never_promotes_changed_evidence(self):
        self.capture()
        original = self.exclude((E, V))
        self.gold.side_effect = ValueError(arb.trade_gold.REFRESH)
        result = self.finish()
        self.assertTrue(coverage.partial(result))
        self.gold.side_effect = None
        self.reader.read.side_effect = original
        result = self.finish()
        self.assertIn("changed", result["problem"])
        self.assertFalse(arb.ROBUST_RATES_LOG_FILE.exists())
        arb.wealth.record.assert_not_called()


class Dependencies(unittest.TestCase):
    def test_omitted_comparison_cannot_improve_quote_even_with_pooled_funding(self):
        # Multiple sources pool through a bridge, leaving a potential residual.
        w, bridge = "Omen of Whittling", "Greater Chaos Orb"
        prep = [(E, bridge), (V, bridge), (bridge, C)]
        route = [C, D, w]
        edges = [(C, D), (D, w), (w, C)]
        row = dict(path=[dict(have=x) for x in route], investment=2, gold_cost=1,
                   orders=[dict(give=x, take=y) for x, y in prep + edges],
                   funding_orders=len(prep), profit_benchmark=1, efficiency=1)
        needed = planner.dependencies(planner.summarize(row))
        extra = {(E, w), (V, w), (bridge, w)}
        wanted = needed | extra
        req = dict(pairs=sorted(wanted))
        self.assertEqual(coverage.independent(req, [row], wanted), ([row], 0))
        for p in wanted:
            with self.subTest(p=p):
                self.assertEqual(coverage.independent(req, [row], wanted - {p}), ([], 1))
        # Negative control. Losing an unrelated market can't erase this quote.
        self.assertEqual(coverage.independent(dict(pairs=sorted(wanted | {(A, E)})), [row], wanted),
                         ([row], 0))
