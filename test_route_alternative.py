"""Offline tests using invented quantities, order books and desk snapshots."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import arbitrage_opportunity as engine
import execution_planning as planning
import portfolio
import route_alternative as alt
import scan_planner as planner
from test_portfolio import D, E, V, C, pair, route

X = "Example"


def funded(bridge=False):
    b = {
        D: {
            X: pair([(6, 50)], [(8, 100)]),
            C: pair([(20, 100)], [(24, 100)]),
            E: pair([(200, 100)], [(240, 100)]),
        },
        E: {X: pair([(1 / 30, 10)], [(1 / 28, 500)])},
        C: {X: pair([(1 / 3.5, 50)], [(1 / 3.2, 100), (1 / 3.1, 500)]), E: pair([(11, 500)], [(12, 100)])},
    }
    rates = {D: 1, E: 1 / 240, C: 1 / 22, X: 0.13}
    if bridge:
        b[D][V] = pair([(34, 50)], [(60, 100)])
        b[C][V] = pair([(2, 45)], [(2.5, 50)])
        b[E][V] = pair([(1 / 5, 60)], [(1 / 4.5, 50), (1 / 4.3, 500)])
        rates[V] = 1 / 55
    fees = {E: 3, C: 2, D: 5, X: 10, V: 1}
    wallet = {E: 139, V: 6} if bridge else {E: 130, C: 2}
    legs = [[V, C], [C, E]] if bridge else [[C, E]]
    sel = dict(route=[E, X, C], legs=legs + [[E, X], [X, C]], funding=len(legs), preference="profit")
    i = dict(
        wallet=wallet,
        fees=fees,
        gold={"balance": 1000},
        pending=[],
        request=dict(
            mode="refresh",
            pairs=[[x, y] for x in b for y in b[x]],
            previous=0,
            policy=planner.POLICY,
            selected=sel,
            discovery_ref=dict(session="desk-test", scan_id=0, timestamp="earlier", index=2),
        ),
        execution_model=2,
    )
    r = engine.portfolio_result(b, rates, fees, [route(E, X, C)], i)
    r.update(session="desk-test", scan_id=1, timestamp="t")
    return b, i, r


def discovery():
    b = {
        D: {V: pair([(10, 50)], [(11, 500)]), E: pair([(48, 1200)], [(50, 10)])},
        E: {V: pair([(1 / 6, 20)], [(1 / 5.6, 28), (1 / 5.6, 28), (1 / 5.4, 300)])},
    }
    i = dict(
        wallet={D: 1},
        fees={D: 5, V: 2, E: 3},
        gold={"balance": 1000},
        pending=[],
        request=dict(
            mode="discovery",
            pairs=[[x, y] for x in b for y in b[x]],
            previous=0,
            policy=planner.POLICY,
            selected=None,
        ),
        execution_model=2,
    )
    r = engine.portfolio_result(b, {D: 1, V: 0.09, E: 0.02}, i["fees"], [route(D, V, E)], i)
    r.update(session="desk-test", scan_id=1, timestamp="t")
    return b, i, r


def units(option):
    return [(o["offered"], o["requested"]) for o in option["terms"]]


class SameRoute(unittest.TestCase):
    def test_concession_crosses_depth_boundary_without_replacing_choice(self):
        books, inputs, result = discovery()
        before = deepcopy((books, inputs, result))
        pair = alt.compare(books, inputs, result)
        self.assertEqual(pair["kind"], "same_route")
        self.assertTrue(pair["comparison_only"] and pair["requires_focused_check"])
        self.assertEqual(pair["discovery_ref"], dict(session="desk-test", scan_id=1, timestamp="t", index=0))
        self.assertEqual(pair, json.loads(json.dumps(pair, allow_nan=False)))
        a, b = pair["original"], pair["alternative"]
        self.assertEqual(a["candidate"], result["plan"]["candidates"][0])
        self.assertEqual(a["terms"], result["plan"]["previews"][0])
        self.assertEqual(units(b), [(1, 10), (10, 54), (50, 1)])
        for option, stock in ((a, 56), (b, 356)):
            p = option["detail"]["depth"][1]
            self.assertEqual((p["stock"], p["whole_without_best"]), (stock, 54))
            self.assertTrue(option["detail"]["comparison_only"])
        self.assertEqual(pair["change"]["exposed_posts"], -1)
        self.assertAlmostEqual(b["candidate"]["profit"], 0.08)
        self.assertEqual(b["detail"]["gross_gold"], 187)
        self.assertAlmostEqual(b["detail"]["div_per_million"], 0.08 * 1e6 / 187)
        a["terms"].clear()
        b["candidate"]["route"].clear()
        self.assertEqual(before, (books, inputs, result))

    def test_within_shape_resize_requires_review(self):
        pair = alt.compare(*discovery())
        a, b = pair["original"], pair["alternative"]
        self.assertEqual(alt.choice_key(a["candidate"]), alt.choice_key(b["candidate"]))
        self.assertTrue(alt.same_terms(b, b["candidate"], b["terms"]))
        self.assertFalse(alt.same_terms(b, a["candidate"], a["terms"]))
        for key, value in [("investment", 2), ("preference", "profit"), ("funding", 1), ("route", [D, E, V])]:
            self.assertFalse(alt.same_terms(b, dict(b["candidate"], **{key: value}), b["terms"]))
        changed = deepcopy(b["terms"])
        changed[-1]["fee"] += 1
        self.assertFalse(alt.same_terms(b, b["candidate"], changed))
        changed = deepcopy(b["terms"])
        changed[0]["offered"] = True
        self.assertFalse(alt.same_terms(b, b["candidate"], changed))

    def test_one_unit_less_drops_funding_and_keeps_settlement_currency(self):
        books, inputs, result = funded()
        before = deepcopy(result)
        comp = alt.compare(books, inputs, result)
        self.assertEqual(before, result)
        self.assertEqual(comp["discovery_ref"], inputs["request"]["discovery_ref"])
        self.assertEqual(comp["source_ref"]["index"], 0)
        a, b = comp["original"], comp["alternative"]
        self.assertEqual(units(a), [(2, 22), (150, 5), (5, 16)])
        self.assertEqual(units(b), [(120, 4), (4, 12)])
        self.assertEqual(b["candidate"]["route"], a["candidate"]["route"])
        self.assertEqual(b["candidate"]["funding"], 0)
        self.assertEqual(b["detail"]["required"], {E: 120})
        self.assertEqual(b["detail"]["delta"], {E: -120, C: 12})
        self.assertEqual(comp["change"]["postings"], -1)
        self.assertEqual(comp["change"]["gross_gold"], -84)
        self.assertLess(comp["change"]["trading_div"], 0)
        self.assertGreater(comp["change"]["div_per_million"], 0)
        self.assertEqual(b["detail"]["retained"], {})

    def test_direct_bridge_and_counterfactual_dependencies(self):
        books, inputs, result = funded(True)
        comparison = alt.compare(books, inputs, result)
        a, b = comparison["original"], comparison["alternative"]
        self.assertEqual(units(a), [(3, 1), (1, 11), (150, 5), (5, 16)])
        self.assertEqual(units(b), [(3, 11), (150, 5), (5, 16)])
        self.assertEqual(b["candidate"]["legs"][0], [V, E])
        self.assertEqual(b["detail"]["required"], {V: 3, E: 139})
        self.assertEqual(b["detail"]["funding_gold"], 33)
        self.assertEqual(b["detail"]["gross_gold"], 115)
        self.assertIn(planner.book(V, C), planner.dependencies(b["candidate"]))
        self.assertEqual(b["detail"]["delta"], {E: -139, V: -3, C: 16})
        self.assertLessEqual(
            b["detail"]["trading_div"], b["detail"]["portfolio_div"] - b["detail"]["sale_premium_div"] + 1e-12
        )

    def test_shared_depth_is_reserved_once_and_all_best_ties_removed(self):
        books, inputs, result = discovery()
        market = alt._market(books, inputs, result)
        orders = [market.order(V, E, (5, 28)), market.order(V, E, (6, 32))]
        a, b = alt._depth(market, orders)
        self.assertEqual(a["stock"], 56)
        self.assertEqual(b["stock"], 356 - 28)
        self.assertEqual(b["whole_without_best"], 32)
        self.assertEqual(alt._depth(market, [orders[0]] * 3)[-1]["stock"], 0)

    def test_no_comparison_without_better_structure_or_full_depth(self):
        for second in (None, 1 / 5):
            books, inputs, result = discovery()
            ladder = books[E][V]["competing_trades"]
            ladder.pop()
            if second:
                ladder.append((second, 300))
            self.assertIsNone(alt.compare(books, inputs, result))
        books, inputs, result = discovery()
        books[E][V]["competing_trades"] = [(1 / 5.6, 55), (1 / 5.4, 300)]
        self.assertIsNone(alt.compare(books, inputs, result))

    def test_invalid_snapshot_is_optional_and_fail_closed(self):
        books, inputs, result = discovery()
        for update in [
            dict(session=""),
            dict(scan_id=4),
            dict(waiting_balance=True),
            dict(problem="failed"),
            dict(gold_cap=4),
            dict(sizing_wallet_id="other"),
            dict(replay=True),
        ]:
            self.assertIsNone(alt.compare(books, inputs, dict(result, **update)))
        for update in [
            dict(pending=[result["plan"]["previews"][0]]),
            dict(held=[D]),
            dict(wallet={D: 0}),
            dict(fees={D: 5, V: 2}),
            dict(fees={D: 5, V: 2, E: 4}),
        ]:
            self.assertIsNone(alt.compare(books, dict(inputs, **update), result))
        for index in (-1, True, 1, 2.0):
            self.assertIsNone(alt.compare(books, inputs, result, index))
        result["plan"]["previews"][0][1]["requested"] = 55
        self.assertIsNone(alt.compare(books, inputs, result))

    def test_missing_direct_sale_cannot_improve_partial_discovery(self):
        books, inputs, result = discovery()
        pairs = inputs["request"]["pairs"]
        pairs.append([D, C])
        report = dict(
            scan_id=1,
            session="desk-test",
            status="partial",
            markets=[dict(pair=p, status="verified" if p != [D, C] else "failed") for p in pairs],
        )
        inputs["coverage"] = result["coverage"] = report
        self.assertIsNotNone(alt.compare(books, inputs, result))
        result["plan"]["candidates"][0]["comparisons"] = [[D, C]]
        self.assertIsNone(alt.compare(books, inputs, result))

    def test_large_inventory_does_not_enumerate_stakes(self):
        books, inputs, result = discovery()
        inputs["wallet"][D] = 10**9
        with patch.object(portfolio.Exchange, "stakes", side_effect=AssertionError), patch.object(
            planning.PostedExchange, "search", side_effect=AssertionError
        ):
            self.assertIsNotNone(alt.compare(books, inputs, result))

    def test_failed_focus_with_other_previews_does_not_offer_a_substitute(self):
        books, inputs, result = discovery()
        selected = deepcopy(result["plan"]["candidates"][0])
        inputs["request"].update(mode="refresh", selected=selected)
        result["plan"].update(mode="refresh", selected=selected)
        self.assertIsNone(alt.compare(books, inputs, result))
        self.assertFalse(alt.same_terms({}, None, []))
        books, inputs, result = funded()
        result["plan"]["selected"] = dict(result["plan"]["selected"], preference="efficiency")
        inputs["request"]["selected"] = result["plan"]["selected"]
        self.assertIsNone(alt.compare(books, inputs, result))

    def test_keeps_inventory_value_out_of_liquid_quote(self):
        books, inputs, result = discovery()
        books[D][V]["available_trades"] = [(11, 55)]
        books[E][V]["competing_trades"][-1] = (1 / 5.1, 300)
        result.update(
            engine.portfolio_result(books, result["rates"], inputs["fees"], [route(D, V, E)], inputs)
        )
        comparison = alt.compare(books, inputs, result)
        detail = comparison["alternative"]["detail"]
        self.assertEqual(detail["retained"], {V: 1})
        self.assertEqual(detail["delta"], {V: 1, E: 1})
        self.assertAlmostEqual(detail["trading_div"], 0.02)
        self.assertAlmostEqual(detail["portfolio_div"], 0.11)
        self.assertEqual(detail["liquidation"]["orders"][0]["requested"], 5)

    def test_wallet_mark_above_attributed_return_is_separate(self):
        books, inputs, result = funded()
        rates = dict(result["rates"])
        rates[E] = 1 / 300
        result.update(engine.portfolio_result(books, rates, inputs["fees"], [route(E, X, C)], inputs))
        detail = alt.compare(books, inputs, result)["alternative"]["detail"]
        self.assertAlmostEqual(detail["sale_premium_div"], 10 / 22 - 120 / 300)
        self.assertAlmostEqual(detail["portfolio_div"], 12 / 22 - 120 / 300)
        self.assertAlmostEqual(detail["trading_div"], 12 / 300)

    def test_nonwinning_index_and_parent_identity_are_preserved(self):
        books, inputs, result = discovery()
        plan = result["plan"]
        plan["candidates"].insert(0, dict(plan["candidates"][0], preference="profit"))
        plan["previews"].insert(0, deepcopy(plan["previews"][0]))
        given = deepcopy(result)
        comp = alt.compare(books, inputs, result, index=1)
        self.assertEqual(comp["source_ref"]["index"], 1)
        self.assertEqual(comp["original"]["candidate"], plan["candidates"][1])
        self.assertEqual(given, result)
        result["plan"]["candidates"][1]["portfolio_change"] += 1
        self.assertIsNone(alt.compare(books, inputs, result, index=1))
