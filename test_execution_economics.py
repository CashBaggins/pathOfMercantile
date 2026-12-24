"""Synthetic books, timelines and conditional policy comparisons."""
from copy import deepcopy
import unittest

import execution_economics as econ
from execution_economics import Outcome, Trial
from execution_replay import reconstruct
from test_execution_options import exchange
from test_execution_replay import example
from test_portfolio import D, C, E


class Comparisons(unittest.TestCase):
    def setUp(self):
        _, _, self.market = exchange()
        post = self.market.order
        self.plan = dict(orders=[post(D, C, (1, 10)), post(C, E, (10, 108)), post(E, D, (90, 1))])

    def test_neighbor_limits_keep_losses_and_display_precision(self):
        initial = deepcopy(self.plan)
        table = {o["requested"]: o for o in econ.neighbors(self.market, self.plan, 1, requests=[87, 104])}
        self.assertEqual(initial, self.plan)
        self.assertEqual(table[108]["leg"]["stock"], 48)
        self.assertFalse(table[108]["displayed_cover"])
        self.assertTrue(table[108]["sweep_cover"])
        self.assertIsNone(table[108]["visible_trading_div"])
        self.assertEqual((table[104]["lot_in"], table[104]["lot_out"]), (5, 52))
        self.assertEqual((table[100]["leg"]["low"], table[100]["leg"]["high"]), (48, 448))
        self.assertEqual(table[99]["leg"]["low"], 448)
        self.assertEqual(table[100]["delta"], {E: 10})
        self.assertEqual(table[100]["visible_trading_div"], table[100]["trading_div"])
        self.assertEqual(table[87]["capacity"]["missing"], {E: 3})
        self.assertLess(table[87]["trading_div"], 0)
        self.assertFalse(table[87]["capacity"]["affordable"])
        self.assertIsNone(table[87]["visible_trading_div"])

    def test_unspent_input_and_extra_capital(self):
        rows = list(econ.neighbors(self.market, self.plan, 1, offers=[9, 11], requests=[90]))
        reduced, increased = [r for r in rows if r["offered"] != 10 and r["requested"] == 90]
        self.assertEqual(reduced["delta"], {C: 1})
        self.assertEqual(increased["capacity"]["missing"], {C: 1})
        with self.assertRaises(ValueError):
            list(econ.neighbors(self.market, self.plan, 1, offers=[1.5]))

    def test_smaller_lots_found_between_book_levels_without_explicit_requests(self):
        rows = {r["requested"]: r for r in econ.neighbors(self.market, self.plan, 1)}
        # 108 is the sweep, 100 and 120 are book boundaries. Splitting
        # 10 inputs into five exact lots also suggests asking for 105.
        self.assertEqual((rows[105]["lot_in"], rows[105]["lot_out"]), (2, 21))
        self.assertFalse(rows[105]["displayed_cover"])
        for a in range(1, 31):
            for b in range(1, 31):
                expected = {b // d * d for d in range(1, a + 1) if a % d == 0 and d <= b}
                self.assertEqual(set(econ._lot_limits(a, b)), expected)

    def test_funding_kept_separate_and_shared_stock_depleted(self):
        funding = self.market.order(E, D, (90, 1))
        plan = dict(orders=[funding] + self.plan["orders"], funding_orders=1)
        with self.assertRaises(ValueError):
            list(econ.neighbors(self.market, plan, 0))
        row = next(r for r in econ.neighbors(self.market, plan, 3) if r["requested"] == 1)
        self.assertEqual(row["leg"]["stock"], 99)
        self.assertEqual(row["capacity"]["required"], {E: 90})
        self.assertAlmostEqual(row["funding_div"], 0.10)
        self.assertLess(row["trading_div"], row["portfolio_div"])
        self.assertEqual(row["terms"][0], funding)

    def test_bad_fees_and_gold_reserve(self):
        orders = self.plan["orders"]
        fees = self.market.fees
        budget = sum(o["fee"] for o in orders)
        self.assertTrue(econ.capacity({D: 1}, budget, orders, fees)["affordable"])
        self.assertFalse(econ.capacity({D: 1}, budget, orders, fees, reserve_gold=1)["affordable"])
        orders[0]["fee"] = 1
        with self.assertRaises(ValueError):
            econ.capacity({D: 1}, budget, orders, fees)


class RepeatedEconomics(unittest.TestCase):
    def test_shared_deterioration_is_not_a_win_for_the_lower_quote(self):
        high = Outcome(5, 10, postings=3)
        low = Outcome(4, 9, postings=3)
        fallback = Outcome(1, 19, postings=4)
        shared = econ.paired_cases([(2, high, low), (1, fallback, fallback)])
        unilateral = econ.paired_cases([(2, high, low), (1, fallback, low)])
        self.assertGreater(shared["difference"]["div"], 0)
        self.assertLess(unilateral["difference"]["div"], 0)
        self.assertEqual(unilateral["difference"]["postings"], 1)
        self.assertIsNone(shared["difference"]["active_s"])
        self.assertGreater(econ.paired_cases([(1, Outcome(6, 10), low)])["difference"]["div"], 0)

    def test_unpriced_idle_assets_stay_without_inventing_turnover(self):
        first = Trial("one", 1, 10, {"A": 1}, {"B": 2}, 5, 1)
        result = econ.schedule([first], {"A": 1, "other": 3}, 5, {"A": 1, "B": 0.5})
        self.assertEqual(result["wallet"], {"A": 1, "other": 3, "B": 2})
        self.assertIsNone(result["turnover"])
        with self.assertRaises(ValueError):
            econ.schedule([first], {"A": 1}, 5, {"A": 1})

    def test_no_uncollected_returns_or_refunds_in_spendable_balances(self):
        replay = reconstruct(example())
        rates = {"A": 1.0, "B": 0.5}
        result = econ.resource_history(replay, rates, {"A": 10, "B": 15}, 500)
        states = result["states"]
        self.assertEqual(states[0]["gold"], 458)
        self.assertEqual(states[0]["wallet"], {"B": 15})
        self.assertEqual(states[1]["gold"], 474)
        self.assertEqual(states[-1]["wallet"], {"A": 12, "B": 17})
        self.assertEqual(states[-1]["gold"], 418)
        self.assertEqual(result["capital_div"], 17.5)
        self.assertGreater(result["capital_hours"], 0)
        with self.assertRaises(ValueError):
            econ.resource_history(replay, rates, {"A": 10, "B": 14}, 500)
        with self.assertRaises(ValueError):
            econ.resource_history(dict(replay, status="review"), rates, {"A": 10}, 500)

    def test_repeated_totals_keep_penalties_upside_and_unknown_attention(self):
        rows = [Outcome(0.2, 2000, 1000, postings=3, active_s=50), Outcome(-0.1, 9000, postings=5)]
        s = econ.series(rows)
        self.assertAlmostEqual(s["div_per_million"], 10)
        self.assertEqual(s["postings"], 8)
        self.assertIsNone(s["div_per_active_hour"])
        self.assertEqual(s["downside_div"], -0.1)
        self.assertEqual(s["loss_share"], 0.5)
        self.assertAlmostEqual(econ.series(rows, weights=[0.2, 0.8])["div"], -0.04)
        for bad in ([1], [-1, 1], [0, 0], [1, float("nan")]):
            with self.assertRaises(ValueError):
                econ.series(rows, weights=bad)
        with self.assertRaises(ValueError):
            econ.series([rows[0], None])

    def test_break_even_uses_gold_weighted_rates(self):
        rich, loss, simple = Outcome(5, 10), Outcome(1, 30), Outcome(3, 10)
        cut = econ.break_even(rich, loss, simple)
        self.assertEqual(cut["profit"], dict(condition="above", share=0.5))
        p = cut["div_per_million"]["share"]
        self.assertAlmostEqual(p, 0.8)
        mixed = econ.series([rich, loss], weights=[p, 1 - p])
        self.assertAlmostEqual(mixed["div_per_million"], 3e5)
        self.assertEqual(econ.break_even(loss, rich, simple)["profit"]["condition"], "below")
        for x, condition in ((rich, "all"), (simple, "tie"), (loss, "none")):
            self.assertEqual(econ.break_even(x, x, simple)["profit"]["condition"], condition)
        self.assertIsNone(econ.break_even(rich, Outcome(0, 0), simple)["div_per_million"])

    def test_passive_lock_only_blocks_if_resources_needed(self):
        def plan(key, start, end, asset):
            return Trial(key, start, end, {asset: 2}, {"A": 1}, 10, 3, active_s=1)

        runs = [
            plan("first", 0, 100, "A"),
            plan("wait", 1, 4, "A"),
            plan("other", 3, 33, "B"),
            plan("later", 100, 200, "A"),
            plan("broke", 101, 120, "B"),
        ]
        result = econ.schedule(runs, {"A": 2, "B": 2}, 30, {"A": 1.0, "B": 0.5})
        self.assertEqual(result["taken"], ["first", "other", "later"])
        self.assertEqual(result["blocked"][0]["missing"], {"A": 2})
        self.assertEqual(result["blocked"][1]["gold_short"], 10)
        self.assertEqual(result["wallet"], {"A": 5, "B": 2})
        self.assertEqual(result["totals"]["active_s"], 3)
        self.assertAlmostEqual(result["turnover"], 5 / 3)
        self.assertAlmostEqual(result["totals"]["capital_hours"], 430 / 3600)
        with self.assertRaises(ValueError):
            econ.schedule([runs[0], runs[0]], {"A": 5}, 50, {"A": 1})
        with self.assertRaises(ValueError):
            econ.schedule([Trial("bad", 0, 3, {"A": 1}, {"A": -2}, 5, 1)], {"A": 5}, 50, {"A": 1})
