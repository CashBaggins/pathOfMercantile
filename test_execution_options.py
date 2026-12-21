"""Synthetic order books and replay evidence only."""
from copy import deepcopy
import json
import unittest

import arbitrage_opportunity as arb
import execution_costs as costs
import execution_options as options
import execution_replay
import portfolio
import scan_planner
from test_execution_replay import example
from test_portfolio import D, E, C, A, FEES, pair, route


def exchange(wallet=None, gold=200000):
    # The first four C can buy 48 E. The remaining six can each buy ten.
    books = {
        D: {C: pair([(10, 1000)], [(12, 100)]), E: pair([(88, 1000)], [(90, 100)])},
        C: {E: pair([(12, 48), (10, 400)], [(13, 200)])},
        A: {E: pair([(5, 100)], [])},
    }
    rates = {D: 1.0, C: 0.1, E: 0.01, A: 0.05}
    return books, rates, options.LimitExchange(books, rates, FEES, wallet or {D: 2}, gold)


class LimitSizing(unittest.TestCase):
    def test_exact_integer_bound_against_all_small_postings(self):
        for rows in [((3, 2, 3), (3, 2, 2), (4, 3, 5)), ((1, 3, 2), (1, 4, 8)), ((2, 1, 1),)]:
            for n in range(12):
                for used in range(12):
                    for cap in (None, 1, 4, 7):
                        feasible = [
                            (b, -a)
                            for a in range(1, n + 1)
                            for b in range(1, (cap or 10) + 1)
                            if sum(s for x, y, s in rows if x * a >= b * y) >= b + used
                        ]
                        got, neg_paid = max(feasible, default=(0, 0))
                        self.assertEqual(options.single_limit(rows, n, used, cap), (-neg_paid, got))

    def test_sweep_is_not_one_limit_and_shared_stock_is_reserved(self):
        _, _, market = exchange()
        rows = market.depth[C, E]
        self.assertEqual(portfolio.fill(rows, 10), (10, 108))
        self.assertEqual(market.fill(rows, 10), (10, 100))
        terms = [market.order(C, E, (2, 24)), market.order(C, E, (3, 36))]
        checks = options.support(market.depth, terms)
        self.assertEqual(checks[1]["margin"], -12)
        self.assertEqual(checks[1]["max_request"], 30)
        self.assertEqual(checks[1]["request_without_top"], 30)
        self.assertEqual(options.support(market.depth, [market.order(C, E, (10, 108))])[0]["stock"], 48)

    def test_equal_price_shock_and_reverse_units(self):
        _, _, market = exchange()
        market.depth[C, E] = ((2, 1, 9), (2, 1, 10), (1, 1, 3))
        (check,) = options.support(market.depth, [market.order(C, E, (5, 5))])
        self.assertEqual((check["stock"], check["without_top"]), (22, 3))
        self.assertEqual(options.single_limit(market.depth[E, D], 179), (90, 1))

    def test_one_lost_price_exposes_float_and_does_not_spend_it(self):
        _, _, market = exchange()
        market.depth[C, E] = ((10, 1, 110), (8, 1, 300))
        terms = [market.order(D, C, (1, 10)), market.order(C, E, (10, 100)), market.order(E, D, (90, 1))]
        first, middle, last = options.price_exposure(market, terms)
        self.assertFalse(first["covered"])
        self.assertFalse(last["covered"])
        self.assertEqual(middle["requested"], 80)
        self.assertEqual(middle["extra_units"], {E: 10})
        self.assertEqual(middle["delta"], {E: -10})
        self.assertFalse(middle["available"])
        self.assertEqual(terms[1]["requested"], 100)
        self.assertEqual(len(market.depth[C, E]), 2)

    def test_refresh_is_advisory_and_replay_is_opt_in(self):
        books, rates, _ = exchange()
        path = route(D, C, E)
        pairs = [[D, E], [D, C], [C, E]]
        request = dict(mode="discovery", pairs=pairs, previous=0, policy=scan_planner.POLICY)
        args = dict(wallet={D: 3}, held=[], gold=dict(balance=200000), pending=[], request=request)

        def analyze(**extra):
            return arb.portfolio_result(books, rates, FEES, [path], dict(args, **extra))

        discovery = analyze(execution_review_version=1)
        self.assertIsNone(discovery["best_loop"])
        self.assertLess(discovery["execution_review"]["original_depth"][0][1]["margin"], 0)
        request.update(mode="refresh", selected=discovery["plan"]["candidates"][0])
        old = analyze()
        compared = analyze(execution_review_version=1)
        review = compared.pop("execution_review")
        self.assertEqual(old, compared)
        self.assertTrue(review["modeled_only"])
        self.assertEqual(old["best_loop"]["orders"][1]["requested"], 108)
        self.assertEqual(review["alternatives"][0]["terms"][1]["requested"], 100)
        self.assertEqual(review["alternatives"][-1]["delta"], {E: 30})
        self.assertEqual(review["alternatives"][-1]["capital_div"], 3.0)
        json.dumps(review, allow_nan=False)
        for blocked in [
            dict(held=[D]),
            dict(pending=[[dict(give=D, take=C, offered=3, requested=30)]]),
            dict(gold=dict(balance=1)),
        ]:
            out = analyze(execution_review_version=1, **blocked)
            self.assertIsNone(out["best_loop"])
            self.assertNotIn("alternatives", out["execution_review"])

    def test_funded_frontier_reserves_capital_and_respects_selected_legs(self):
        _, _, market = exchange({D: 1, E: 100})
        original = deepcopy(market.wallet)
        paths = [route(D, C, E)]
        selected = dict(route=[D, C, E], legs=[[E, D], [D, C], [C, E], [E, D]], funding=1)
        rows = options.frontier(market, paths, selected)
        self.assertTrue(rows)
        for r in rows:
            self.assertEqual(r["funding_orders"], 1)
            self.assertEqual(r["funding_gold"], FEES[D])
            self.assertEqual(options.external(r["orders"]), {D: 1, E: 90})
            self.assertTrue(all(p["margin"] >= 0 for p in options.support(market.depth, r["orders"])))
            self.assertLessEqual(r["profit_benchmark"], r["trading_surplus"])
        self.assertEqual(original, market.wallet)
        self.assertFalse(options.frontier(market, paths, dict(selected, legs=selected["legs"][1:])))

    def test_balanced_can_recover_a_middle_size_before_leader_compression(self):
        _, _, market = exchange({D: 3})
        market.depth[C, E] = ((12, 1, 120), (11, 1, 100), (21, 2, 95))
        curve = options.frontier(market, [route(D, C, E)])
        choices = options.highlights(curve, market)
        self.assertEqual([r["objectives"] for r in choices], [["efficiency"], ["balanced"], ["profit"]])
        self.assertEqual([r["capital_div"] for r in choices], [1, 2, 3])
        self.assertEqual([r["delta"][E] for r in choices], [30, 40, 45])


class Recovery(unittest.TestCase):
    def test_editor_compares_both_quantities_even_with_same_rate(self):
        _, _, market = exchange()
        expected = market.order(C, E, (1, 12))
        observed = market.order(C, E, (2, 24))
        self.assertEqual(
            options.editor_check(expected, observed, "11.90"),
            dict(changed=["offered", "requested", "fee"], above_display=True),
        )
        self.assertIsNone(options.editor_check(expected, observed)["above_display"])
        missing = options.editor_check(expected, dict(observed, offered=None), "11.90")
        self.assertIsNone(missing["above_display"])
        self.assertIn("offered", missing["changed"])

    def test_reprice_remainder_and_close_without_recharging_sunk_costs(self):
        _, _, market = exchange({C: 10})

        def compare(state="collected", sunk=500):
            return options.exit_options(
                market,
                {C: 10, D: -1},
                sunk,
                C,
                E,
                state=state,
                sizes=[9, 10, 11],
                requests=[108],
                close=(D, 1),
            )["scenarios"]

        self.assertFalse(compare("listed"))
        self.assertFalse(compare("terminal"))
        rows = compare()
        self.assertEqual([o["delta"] for o in rows if o["covered"]], [{C: 1}, {E: 10}])
        self.assertTrue(any(not o["covered"] for o in rows))
        self.assertTrue(all(o["total_gold"] == o["additional_gold"] + 500 for o in rows))
        self.assertEqual(
            [o["additional_div"] for o in rows], [o["additional_div"] for o in compare(sunk=2)]
        )
        market.gold = 90 * FEES[E] + FEES[D] - 1
        self.assertFalse(compare())

    def test_partial_position_and_bridge_are_mutually_exclusive(self):
        _, _, market = exchange({C: 2})
        market.depth[C, A] = ((3, 1, 6),)
        rows = options.exit_options(market, {}, 0, C, E, state="collected", sizes=[2])["scenarios"]
        self.assertEqual([r["delta"] for r in rows], [{}, {C: -2, E: 24}, {C: -2, E: 30}])
        self.assertEqual(rows[-1]["additional_gold"], 6 * FEES[A] + 30 * FEES[E])

    def test_partial_math_is_a_probe_only(self):
        p = costs.lot_probe(10, 22, 1, 3)
        self.assertFalse(p["all_feasible"])
        self.assertTrue(p["exact_lot_fits"])
        self.assertEqual((p["exact_rate_lot"], p["lot_output"]), (5, 11))
        self.assertEqual((p["forced_residual"], p["residual_if_exact_only"]), (1, 4))
        q = costs.lot_probe(10, 22, 6, 14)
        self.assertFalse(q["exact_lot_fits"])
        self.assertGreater(q["maximum_feasible"], 0)

    def test_cancellation_can_overlap_replacement(self):
        replay = execution_replay.reconstruct(example())
        rates = {"A": 1.0, "B": 0.5}
        result = costs.settlement(replay, rates)
        self.assertTrue(result["requires_review"])
        self.assertEqual(result["outside_units"], {"A": 10, "B": 15})
        self.assertEqual((result["gross"], result["credits"], result["net_gold"]), (102, 20, 82))
        self.assertEqual(result["mistake_fees"], 0)
        tagged = costs.settlement(replay, rates, mistakes=[replay["orders"][2]["order_id"]])
        self.assertEqual((tagged["mistake_fees"], tagged["other_fees"]), (9, 73))
        self.assertEqual(tagged["portfolio_change"], 3.0)
        self.assertEqual(tagged["postings"][0]["pickup_delay_s"], 2.0)
        self.assertAlmostEqual(tagged["div_per_million"], 3e6 / 82)
        for field, value in [("status", "review"), ("totals", {})]:
            with self.assertRaises(ValueError):
                costs.settlement(dict(replay, **{field: value}), rates)
        del replay["orders"][0]["credit_proof"]
        with self.assertRaises(ValueError):
            costs.settlement(replay, rates)
