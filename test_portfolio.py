"""Synthetic order books only. Never connects to either live machine."""
import unittest
import json
from collections import Counter
from math import nextafter, inf
from unittest.mock import patch

import arbitrage_opportunity as arb
import execution_planning
import portfolio
import scan_planner as planner
import trade_log

D, E, C, A, V = planner.SHORT
FEES = {D: 800, E: 120, C: 160, A: 200, V: 160}
RATES = {D: 1.0, E: 1 / 330, C: 0.042, A: 0.004, V: 0.013}


def pair(buy, sell):
    return {"available_trades": buy, "competing_trades": sell}


def triangle():
    return {
        D: {C: pair([(23.55, 1100)], [(23.67, 800)]), E: pair([(324, 4200)], [(325, 1), (327, 3), (328, 5)])},
        C: {E: pair([(14.24, 783), (14.24, 1210)], [(14.25, 247)])},
    }


def route(*currencies):
    return [dict(have=a, want=b) for a, b in zip(currencies, currencies[1:] + currencies[:1])]


def run(books, wallet, gold, *paths):
    return portfolio.Exchange(books, RATES, FEES, wallet, gold).search(paths)


class ValuationTests(unittest.TestCase):
    def test_sale_is_a_separate_sweep_scoped_to_amount_and_book(self):
        def market(first):
            return execution_planning.PostedExchange(
                {D: {E: pair([(first, first), (2, 4)], [])}}, {D: 1, E: 1}, FEES, {D: 2}, 10000)

        first = market(3)
        depth = first.depth[D, E]
        self.assertEqual(first.fill(depth, 2), (2, 4))
        self.assertEqual(portfolio.fill(depth, 2), (2, 5))
        self.assertEqual(first.direct_premium({D: -2, E: 1}), 3)
        self.assertEqual(first.direct_premium({D: -2, E: 4}), 3)
        self.assertEqual(first._sale_fill.cache_info().hits, 1)
        self.assertEqual(first.direct_premium({D: -1, E: 1}), 2)
        # Account for the unsold remainder once, even beyond available depth.
        self.assertEqual(first.direct_premium({D: -4, E: 1}), 4)
        second = market(4)
        self.assertEqual(second._sale_fill.cache_info().currsize, 0)
        self.assertEqual(second.direct_premium({D: -2, E: 1}), 4)
        self.assertEqual(first.direct_premium({D: -2, E: 1}), 3)

    def test_profit_bounds_preserve_fee_flag_and_existing_cutoff(self):
        m = portfolio.Exchange({}, {D: 1, E: 1, C: 1}, FEES, {C: 2}, 10000)
        fund = [m.order(C, D, (2, 1))]
        cycle = [m.order(D, E, (1, 3)), m.order(E, D, (3, 3))]
        args = route(D, E), [(D, E), (E, D)], 1
        with patch.object(m, "direct_premium", side_effect=AssertionError("unnecessary sale")):
            self.assertIsNone(m.evaluate(*args, fund, cycle, 1))  # Loss consumes gross.
            self.assertIsNone(m.evaluate(*args, [], cycle, 1e-12))
            self.assertIsNone(m.evaluate(*args, fund, cycle[:1] + [m.order(E, D, (3, 2))], 2))
            m.gold = 0
            self.assertIsNone(m.evaluate(*args, fund, cycle, 1))
            self.assertTrue(m.stats["over_budget"])
        m.gold = 10000
        above = nextafter(1e-12, inf)
        self.assertEqual(m.evaluate(*args, [], cycle, above)["profit_benchmark"], above)
        self.assertEqual(m.evaluate(*args, fund, cycle, 2)["profit_benchmark"], 1)
        # Positive upper bounds are insufficient if a direct sale earns as much.
        m.depth[C, D] = ((3, 2, 3),)
        self.assertIsNone(m.evaluate(*args, fund, cycle, 2))


class PortfolioTests(unittest.TestCase):
    def assert_valid(self, books, wallet, row, budget):
        # Independent order and inventory audit using the established buy/sell arithmetic.
        cash = Counter(wallet)
        levels = portfolio.levels(books)
        pool = {k: [[n / d, qty] for n, d, qty in rows] for k, rows in levels.items()}
        for order in row["orders"]:
            x, y = order["give"], order["take"]
            spent, received = order["offered"], order["requested"]
            self.assertLessEqual(spent, cash[x])
            self.assertEqual(FEES[y] * received, order["fee"])
            left = received
            clipped = []
            for level in pool[x, y]:
                qty = min(left, level[1])
                left -= qty
                level[1] -= qty
                if qty:
                    clipped.append((level[0], qty))
            self.assertEqual(left, 0)
            self.assertEqual(arb.simulate_buy_step(spent, clipped), (received, spent))
            cash[x] -= spent
            cash[y] += received
        cash.subtract(wallet)
        self.assertEqual({k: v for k, v in cash.items() if v}, row["surplus"])
        self.assertAlmostEqual(portfolio.mark(cash, RATES), row["portfolio_change"])
        self.assertLessEqual(row["profit_benchmark"], row["portfolio_change"] + 1e-12)
        self.assertLessEqual(row["gold_cost"], budget)
        self.assertEqual(sum(o["fee"] for o in row["orders"]), row["gold_cost"])
        self.assertAlmostEqual(row["profit_benchmark"] * 1e6 / row["gold_cost"], row["efficiency"])

    def test_two_divines_and_funded_third_share_exit_depth(self):
        books, w = triangle(), {D: 2, E: 450}
        rows = run(books, w, 160000, route(D, C, E))
        for row in rows:
            self.assert_valid(books, w, row, 160000)
        self.assertIn((2, 89400, {E: 17}), [(r["investment"], r["gold_cost"], r["surplus"]) for r in rows])
        funded = next(r for r in rows if r["investment"] == 3 and r["surplus"] == {E: 17})
        self.assertEqual(funded["gold_cost"], 133120)
        self.assertEqual(funded["orders"][-1]["offered"], 654)
        self.assertEqual(funded["funding_gold"], 800)
        alert = dict(profitable=True, session="demo", timestamp="demo", scan_id=1, best_loop=funded)
        predicted = trade_log.prediction(alert)
        self.assertEqual(json.loads(predicted["PredictedNet"])[E], 17)
        self.assertEqual(rows[0]["investment"], 2)

    def test_small_profit_is_still_reported(self):
        self.assertEqual(run(triangle(), {D: 1}, 43720, route(D, C, E))[0]["surplus"], {E: 2})
        self.assertFalse(run(triangle(), {D: 1}, 100, route(D, C, E)))
        self.assertFalse(run(triangle(), {}, 9999999, route(D, C, E)))

    def test_multi_asset_top_up_and_partial_sale(self):
        books = triangle()
        books[E] = {A: pair([], [(0.5, 40)]), V: pair([], [(0.2, 100)])}
        w = {D: 1, E: 280, A: 8, V: 7}
        results = run(books, w, 100000, route(D, C, E))
        multi = [r for r in results if r["investment"] == 2 and r["funding_orders"] == 3]
        self.assertTrue(multi)
        for r in multi:
            self.assert_valid(books, w, r, 100000)
            self.assertLessEqual(r["profit_benchmark"], 17 * RATES[E] + 1e-10)
            self.assertLess(abs(r["surplus"].get(A, 0)) + abs(r["surplus"].get(V, 0)), 15)
        self.assertEqual(multi[0]["surplus"], {V: -7, E: 62, A: -5})
        self.assertEqual(multi[0]["funding_gold"], 6200)

    def test_whole_sizes_match_brute_force_and_preserve_intermediate_gain(self):
        books = {
            E: {V: pair([(0.2, 60)], [(0.207, 580)]), A: pair([], [(1 / 1.95, 82)])},
            C: {V: pair([], [(2.75, 8)]), A: pair([(9.38, 75)], [])},
        }
        ex = portfolio.Exchange(books, RATES, FEES, {E: 460}, 160000)
        first = ex.depth[E, V]
        sizes = {portfolio.fill(first, n)[0] for n in range(1, 461)} - {0}
        self.assertEqual(set(ex.stakes(E, V)), sizes)
        result = ex.search([route(E, V, C, A)])[0]
        self.assertEqual((result["investment"], result["surplus"]), (55, {E: 17}))
        self.assert_valid(books, {E: 460}, result, 160000)

    def test_sale_premium_alone_cannot_be_arbitrage(self):
        books = {E: {A: pair([], [(1 / 1.625, 26)])}, C: {E: pair([], [(15, 10)]), A: pair([(9, 99)], [])}}
        rows = run(books, {A: 16}, 160000, route(A, E, C))
        self.assertFalse(any(r["surplus"] == {A: -7, E: 11} for r in rows))

    def test_consolidation_direct_bridge_depth_and_affordability(self):
        books = {
            E: {A: pair([], [(1 / 1.83, 11), (1 / 1.7, 17)]), V: pair([], [(0.2, 100)])},
            A: {V: pair([(1 / 3, 2)], [])},
        }
        ex = portfolio.Exchange(books, RATES, FEES, {A: 9}, 2000)
        sales = ex.consolidation(A, E)
        self.assertEqual(
            [(s["spent"], s["received"], s["gold"]) for s in sales], [(9, 14, 1680), (6, 10, 1520)]
        )
        self.assertEqual(sales[1]["remaining"], 3)
        self.assertTrue(all("profit" not in s for s in sales))
        self.assertEqual(
            portfolio.Exchange(books, RATES, FEES, {A: 9}, 600).consolidation(A, E)[0]["received"], 5
        )

    def test_bad_evidence_and_pending_orders(self):
        for wallet, gold, fees in [
            ({D: -1}, 10, FEES),
            ({D: 1}, -1, FEES),
            ({D: 1}, 100, {}),
            ({D: True}, 1, FEES),
        ]:
            with self.assertRaises(ValueError):
                portfolio.Exchange(triangle(), RATES, fees, wallet, gold)
        w = {D: 2, E: 450}
        orders = run(triangle(), w, 89000, route(D, C, E))[0]["orders"]
        self.assertEqual(portfolio.available(w, [orders]), {D: 1, E: 450})
        self.assertEqual(portfolio.available(w, [orders] * 2), {E: 450})

    def test_different_objectives_keep_distinct_sizes_and_manual_refresh(self):
        books = triangle()
        books[D][C] = pair([(23.83, 143)], [(23.89, 27)])
        books[D][E] = pair([(324, 3564)], [(325, 16)])
        books[C][E] = pair([(15.5, 279), (15, 30), (14.7, 147), (14.62, 468), (14.5, 29)], [(15.9, 970)])
        rows = run(books, {D: 2}, 160000, route(D, C, E))
        _, plan = planner.decision(planner.prepare({}, 0, [(C, E)]), rows)
        self.assertEqual([c["investment"] for c in plan["candidates"]], [1, 2])
        choice = plan["candidates"][1]
        winner, _ = planner.decision(planner.prepare({}, 1, (), choice), rows)
        self.assertEqual(winner["investment"], 2)
        self.assertEqual(winner["surplus"], {E: 54})
        choices = plan["candidates"]
        self.assertIsNone(planner.marginal(choices, 0))
        base, amount, rate = planner.marginal(choices, 1)
        self.assertEqual(base, 0)
        self.assertAlmostEqual(rate * amount / 1e6, choices[1]["profit"] - choices[0]["profit"])

    def test_tied_efficiencies_reproduce_each_selected_size(self):
        books = {D: {C: pair([(20, 180)], []), E: pair([], [(320, 50)])}, C: {E: pair([(17, 1600)], [])}}
        rows = run(books, {D: 2}, 150000, route(D, C, E))
        request = planner.prepare({}, 0, [(C, E)])
        _, plan = planner.decision(request, rows)
        self.assertEqual([c["investment"] for c in plan["candidates"]], [1, 2])
        for choice in plan["candidates"]:
            winner, _ = planner.decision(planner.prepare({}, 1, (), choice), rows)
            self.assertEqual(winner["investment"], choice["investment"])
