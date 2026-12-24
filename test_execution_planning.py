"""Synthetic manual exchange decisions. No customer books or live input."""
from copy import deepcopy
import json
from itertools import product
import unittest

import arbitrage_opportunity as engine
import execution_options as options
import execution_planning as planning
import portfolio
import scan_planner as planner
import trade_log
from test_portfolio import D, C, E, A, route, pair

X = "Material"


def shape(orders):
    return [(o["offered"], o["requested"]) for o in orders]


class PostingTests(unittest.TestCase):
    def test_single_price_and_level_rounding_both_required(self):
        depth = ((2, 1, 3), (5, 3, 7))
        self.assertEqual(options.single_limit(depth, 3), (3, 5))
        self.assertEqual(planning.postable(depth, 3), (3, 4))
        for rows in (depth, ((9, 5, 2), (7, 5, 16)), ((1, 4, 3), (1, 5, 5)), ((5, 1, 3), (3, 1, 32))):
            for budget, used, cap in product(range(19), range(8), (None, 1, 5, 8)):
                feasible = [(0, 0)]
                for offered in range(1, budget + 1):
                    volume = portfolio.fill(rows, offered, used)[1]
                    for take in range(1, min(volume, cap or volume) + 1):
                        eligible = sum(s for n, d, s in rows if n * offered >= d * take)
                        if eligible >= used + take:
                            feasible.append((take, -offered))
                amount, negative = max(feasible)
                self.assertEqual(planning.postable(rows, budget, used, cap), (-negative, amount))

    def test_split_consumes_prior_funding_and_only_splits_unsupported_order(self):
        depth = {(E, X): ((1, 5, 3), (1, 7, 6))}
        orders = [dict(give=E, take=X, offered=a, requested=b, fee=10 * b) for a, b in [(5, 1), (17, 3)]]
        terms, parents = planning.split_sweep(depth, orders)
        self.assertEqual(shape(terms), [(5, 1), (10, 2), (7, 1)])
        self.assertEqual(parents, [0, 1, 1])
        self.assertEqual(portfolio.net(terms), portfolio.net(orders))
        self.assertEqual([d["stock"] for d in options.support(depth, terms)], [3, 2, 6])
        with self.assertRaises(ValueError):
            planning.split_sweep(depth, orders + [orders[1]])

    def test_shared_liquidation_depth_and_fees(self):
        books = {X: {E: pair([(4, 12)], [(5, 60)])}}
        market = planning.PostedExchange(books, {E: 1, X: 4}, {E: 2, X: 5}, {X: 3}, 100)
        previous = [market.order(X, E, (2, 8))]
        sale = planning.liquidation(market, previous, {X: 2}, 8)
        self.assertEqual((sale["gross_gold"], sale["proceeds_div"], sale["unsold"]), (8, 4, {X: 1}))
        self.assertFalse(planning.liquidation(market, previous, {X: 2}, 1)["orders"])


class Decisions(unittest.TestCase):
    def setUp(self):
        self.books = {
            D: {
                C: pair([(9, 500)], [(10, 500)]),
                E: pair([(36, 500)], [(37, 500)]),
                X: pair([(2, 500)], [(2.5, 10)]),
            },
            C: {E: pair([(4, 500)], [(4.1, 500)]), X: pair([(0.25, 50)], [(1 / 3, 500)])},
            E: {X: pair([(0.1, 3), (1 / 11, 7)], [(1 / 8, 500)])},
        }
        self.rates = {D: 1, E: 1 / 36, X: 0.31, C: 1 / 9}
        self.fees = {E: 2, D: 5, X: 25, C: 3}
        self.inputs = dict(
            wallet={E: 49, C: 2},
            pending=[],
            gold={"balance": 5000},
            request=dict(
                mode="discovery",
                pairs=[[x, y] for x in self.books for y in self.books[x]],
                previous=1,
                selected=None,
                policy=planner.POLICY,
            ),
            execution_review_version=1,
        )
        self.paths = [route(E, X, D, C)]

    def analyze(self, selected=None, version=2, **kw):
        inputs = dict(self.inputs, **kw)
        if version:
            inputs["execution_model"] = version
        if selected:
            inputs["request"] = dict(inputs["request"], mode="refresh", selected=selected)
        result = engine.portfolio_result(self.books, self.rates, self.fees, self.paths, inputs)
        return json.loads(json.dumps(result, allow_nan=False))

    def test_historical_sweep_is_reproducible_but_never_published_as_new_winner(self):
        prior = deepcopy(self.inputs)
        old = self.analyze(version=None)
        old_selection = old["plan"]["candidates"][0]
        self.assertEqual(shape(old["plan"]["previews"][0]), [(1, 3), (52, 5), (5, 2), (2, 18)])
        self.assertLess(old["execution_review"]["original_depth"][0][1]["margin"], 0)
        now = self.analyze()
        self.assertEqual(self.inputs, prior)
        self.assertIsNone(now["best_loop"])
        assessment = now["execution_assessment"]
        self.assertEqual(assessment["status"], "refresh_required")
        self.assertTrue(all(r["comparison_only"] for r in assessment["candidates"]))
        self.assertEqual(shape(now["plan"]["previews"][0]), [(2, 8), (55, 5), (5, 2), (2, 18)])
        split = assessment["splits"][0]["split"]
        self.assertEqual(shape(split["terms"]), [(1, 3), (30, 3), (22, 2), (5, 2), (2, 18)])
        self.assertTrue(split["comparison_only"])
        self.assertEqual(split["gross_gold"], old_selection["gold"])
        self.assertEqual(split["required"], {C: 1, E: 49})
        self.assertEqual(self.analyze(version=None), old)
        for idea, preview in zip(now["plan"]["candidates"], now["plan"]["previews"]):
            report = self.analyze(idea)
            self.assertEqual(report["best_loop"]["orders"], preview)
            self.assertEqual(report["execution_assessment"]["status"], "manual_review")
            self.assertFalse(report["execution_assessment"]["candidates"][0]["comparison_only"])
            for profile in report["execution_review"]["original_depth"]:
                self.assertTrue(all(row["margin"] >= 0 for row in profile))
            alert = dict(report, session="fixture", timestamp="demo", scan_id=1)
            predicted = trade_log.prediction(alert)
            self.assertEqual(
                {k: n for k, n in json.loads(predicted["PredictedNet"]).items() if n},
                report["best_loop"]["surplus"],
            )

    def test_deterioration_reports_smaller_route_and_new_shape_requires_new_focus(self):
        selection = self.analyze()["plan"]["candidates"][0]
        self.books[D][X]["competing_trades"] = [(3, 10)]
        old = self.analyze(selection, version=None)
        self.assertTrue(old["profitable"])
        self.assertEqual(old["best_loop"]["surplus"][X], 2)
        result = self.analyze(selection)
        self.assertFalse(result["profitable"])
        self.assertIsNone(result["best_loop"])
        detail = result["execution_assessment"]
        self.assertEqual(detail["status"], "selection_unavailable")
        split = detail["splits"][0]["split"]
        self.assertEqual(split["retained"], {X: 2})
        self.assertGreater(split["marked_trading_div"], 0)
        self.assertLess(split["trading_div"], 0)
        self.assertEqual(shape(split["liquidation"]["orders"]), [(2, 6)])
        self.assertEqual(split["liquidation"]["gross_gold"], 18)
        resize = detail["candidates"][detail["same_route_index"]]
        self.assertEqual(shape(resize["terms"]), [(30, 3), (3, 1), (1, 9), (9, 36)])
        self.assertEqual(resize["delta"], {E: 6})
        self.assertTrue(resize["comparison_only"])
        new = self.analyze(result["plan"]["candidates"][0])
        self.assertEqual(new["best_loop"]["orders"], resize["terms"])
        self.assertFalse(self.analyze(selection, gold={"balance": 1})["profitable"])
        self.assertFalse(
            self.analyze(selection, pending=[[dict(give=E, take=C, offered=49, requested=12)]])[
                "profitable"
            ]
        )

    def test_rounding_stress_reprices_a_tie_without_changing_selection(self):
        self.books[D][X] = pair([(2, 500)], [(2.49, 10)])
        self.books[D][C] = pair([(9.1, 500)], [(10, 500)])
        self.books[C][E] = pair([(4.1, 500)], [(4.2, 500)])
        result = self.analyze(self.analyze()["plan"]["candidates"][0])
        assessment = result["execution_assessment"]
        primary = assessment["candidates"][0]
        stress = assessment["rounding_stress"]
        self.assertEqual(stress["edges"], [[E, X]])
        safer = stress["alternative"]
        self.assertTrue(safer["comparison_only"])
        self.assertEqual(shape(result["best_loop"]["orders"])[1], (55, 5))
        self.assertEqual(shape(safer["terms"])[1], (56, 5))
        self.assertEqual([r["depth"][1]["low"] for r in (primary, safer)], [3, 10])
        self.assertEqual([r["depth"][1]["lot_out"] for r in (primary, safer)], [1, 5])
        self.assertAlmostEqual(primary["trading_div"] - safer["trading_div"], self.rates[E])

    def test_lower_limit_rebuilds_downstream_and_cannot_create_unsupported_orders(self):
        # First price of the second leg disappears. The input is unchanged
        # but the final purchase can no longer use the original sale proceeds.
        self.books = {
            D: {A: pair([(10, 100)], [(11, 100)]), E: pair([(85, 500)], [(90, 10)])},
            E: {A: pair([(1 / 13, 100)], [(1 / 12, 120), (1 / 10, 300)])},
        }
        self.fees[A] = 1
        self.rates = {D: 1, E: 1 / 90, A: 0.1}
        self.inputs["wallet"] = {D: 1}
        self.inputs["request"]["pairs"] = [[D, A], [D, E], [E, A]]
        self.paths = [route(D, A, E)]
        selection = self.analyze()["plan"]["candidates"][0]
        ans = self.analyze(selection)
        stress = next(d for d in ans["execution_assessment"]["best_price_removed"] if d["edge"] == [A, E])
        self.assertEqual(shape(stress["alternative"]["terms"]), [(1, 10), (10, 100), (90, 1)])
        self.assertEqual(stress["alternative"]["delta"], {E: 10})
        self.assertEqual(ans["best_loop"]["surplus"], {E: 30})

    def test_gain_only_possible_with_two_posts_is_never_a_manual_signal(self):
        # Buying five units takes 52 across two prices or 55 at one limit.
        # The return is 54. The smaller single-order sizes can't break even.
        self.books.pop(C)
        self.books[D].pop(C)
        self.books[D][E] = pair([(27, 500)], [(28, 500)])
        self.inputs["request"]["pairs"] = [[D, X], [D, E], [E, X]]
        self.inputs["wallet"] = {E: 52}
        self.paths = [route(E, X, D)]
        self.rates = {D: 1, E: 1 / 27, X: 0.4}
        result = self.analyze()
        self.assertIsNone(result["best_loop"])
        self.assertFalse(result["plan"]["candidates"])
        (split,) = result["execution_assessment"]["splits"]
        self.assertEqual(split["split"]["delta"], {E: 2})
        self.assertTrue(split["split"]["comparison_only"])
        with self.assertRaises(ValueError):
            trade_log.prediction(dict(result, session="s"))

    def test_missing_evidence_wrong_version_or_partial_refresh_fails_closed(self):
        selection = self.analyze()["plan"]["candidates"][0]
        with self.assertRaises(ValueError):
            self.analyze(version=100)
        with self.assertRaises(ValueError):
            self.analyze(selection, coverage={"status": "partial"})
        self.books[E][X]["competing_trades"] = []
        with self.assertRaisesRegex(ValueError, "two-sided"):
            self.analyze(selection)
