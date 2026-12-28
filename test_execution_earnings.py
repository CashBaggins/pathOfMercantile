"""Offline projection through the published journal and gameplay report."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import execution_lifecycle as lifecycle
import execution_performance as model
from execution_shadow import Shadow
from session_review import trading_results
from test_execution_outcome import demo, overlay, check
from test_execution_performance import evaluate, fixtures
from test_execution_replay import t


class Earnings(TestCase):
    def test_mark_once_then_replace_without_double_counting(self):
        provisional = evaluate(demo(retry=True))
        settled = evaluate(fixtures.complete())
        settled["attempt_id"] = provisional["attempt_id"]
        views = {provisional["attempt_id"]: provisional}
        first = model.cohort(views)
        self.assertEqual(first["trading_earnings"]["marked_div"], 3)
        self.assertEqual(first["trading_earnings"]["net_gold"], 150)
        self.assertEqual(first["trading_earnings"]["corroborated_count"], 1)
        self.assertEqual(first["priced_settlements"], 0)
        self.assertIsNone(first["settled_mark_div"])
        self.assertIsNone(first["opportunities"][0]["marked_div"])
        self.assertTrue(provisional["route"]["outstanding"])
        views[settled["attempt_id"]] = settled
        final = model.cohort(views)
        self.assertEqual(final["trading_earnings"]["marked_div"], 2.5)
        self.assertEqual(final["trading_earnings"]["corroborated_count"], 0)
        self.assertEqual(final["trading_earnings"]["settled_count"], 1)

    def test_partial_totals_and_losses_use_signed_delta_at_original_prices(self):
        v = evaluate(demo())
        check(v)["wallet_delta"] = {"A": -1, "B": 1}
        trades = {v["attempt_id"]: v}
        self.assertEqual(model.cohort(trades)["trading_earnings"]["marked_div"], -0.75)
        del v["performance"]["decision"]["rates"]["A"]
        total = model.cohort(trades)["trading_earnings"]
        self.assertIsNone(total["marked_div"])
        self.assertIsNone(total["div_per_million"])
        self.assertEqual(total["unpriced"], 1)

    def test_unresolved_and_revoked_do_not_credit(self):
        v = evaluate(demo())
        lifecycle.dispute(v, "source catch-up pending")
        for view in [v, evaluate(overlay()), evaluate(fixtures.complete(), 7)]:
            self.assertIsNone(model.cohort({"v": view})["trading_earnings"]["marked_div"])

    def test_report_joins_only_its_own_session_and_preserves_ledger(self):
        case = demo(retry=True)
        with TemporaryDirectory() as tmp, Shadow(Path(tmp), now=t(0)) as worker:
            case["forecast"]["rates"] = {"A": 1, "B": .25}
            aid = worker.j.start(worker.scope, case["forecast"])
            v = evaluate(dict(case, attempt_id=aid))
            worker.render({aid: v})
            result = trading_results(Path(tmp), "g")
            self.assertEqual(result["corroborated_div"], 3)
            self.assertEqual(result["rows"][0]["attempt_id"], aid)
            self.assertIsNone(trading_results(Path(tmp), "other"))
            self.assertIn("3.0000 Div included", (worker.root / "Journal.md").read_text("utf8"))
            self.assertFalse((worker.profile / "live" / "executed_trades.csv").exists())
            lifecycle.dispute(v, "shared execution evidence")
            worker.render({aid: v})
            self.assertIsNone(trading_results(Path(tmp), "g"))

    def test_existing_ledger_match_and_conflicting_claims(self):
        case = demo(retry=True)
        view = evaluate(case)
        alert = case["forecast"]
        with TemporaryDirectory() as tmp, Shadow(Path(tmp), now=t(0)) as worker:
            aid = worker.j.start(worker.scope, alert)
            view["attempt_id"] = aid
            gold = lifecycle.review_evidence(view)["gold"]
            row = dict(ScanID=str(alert["scan_id"]), Session=alert["session"], AlertUTC=alert["timestamp"],
                       Status="Verified", Prediction=json.dumps(alert), ActualNet=json.dumps({"A": 3}),
                       Charged=-sum(min(0, e["net"]) for e in gold), Refunded=sum(max(0, e["net"]) for e in gold))
            for entry, expected in [(row, 3), (dict(row, Charged=9999), None),
                    (dict(row, ScanID="9", Evidence=json.dumps({"gold": [
                        dict(segment="g", observed_utc=gold[0]["at"], net=gold[0]["net"])]})), None)]:
                withheld = set()
                with patch("trade_log.history", return_value=[entry]):
                    worker._log_links({aid: view}, withheld)
                result = model.cohort({aid: view}, withheld=withheld)["trading_earnings"]
                self.assertEqual(result["marked_div"], expected)
