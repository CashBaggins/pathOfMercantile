"""Offline search and focused refresh tests using synthetic two-sided depth."""
from itertools import permutations
import math
import unittest
from unittest.mock import patch

import pandas as pd

import arbitrage_opportunity as arb
import market_search
import scan_planner as planner


D, E, C, A, V = planner.SHORT
X = "Orb of Annulment"
SUPPLIERS = ("Orb of Chance", X, "Perfect Chaos Orb", "Omen of Light")


def graph_for(books):
    rows = [dict(currency_have=x, currency_want=y, trade_type=side, ratio=rate, row_num=1, stock=stock)
            for (x, y), (ask, bid, stock) in books.items()
            for side, rate in (("available_trades", ask), ("competing_trades", bid))]
    return arb.build_market_and_graph(pd.DataFrame(rows))


def analyze(books, wallet, selected=None, *, gold=160000, version=arb.SEARCH_VERSION):
    draft = None if selected else market_search.document("Craft", books)
    request = planner.prepare({}, 1, (), selected, draft=draft)
    planner.effective(request, {})
    captured = {planner.book(x, y) for x, y in request["pairs"]}
    # These fixtures are keyed by logical market. Preserve both directions' exact depth.
    graph, depth, currencies = graph_for({p: v for p, v in books.items() if planner.book(*p) in captured})
    rates = arb.build_robust_benchmark_rates(depth, currencies, D)
    fees = {k: 200 for k in currencies}
    inputs = dict(wallet=wallet, pending=[], gold={"balance": gold}, request=request, search_version=version)
    paths = arb.candidate_paths(graph, currencies, portfolio_scan=True, search_version=version)
    return arb.portfolio_result(depth, rates, fees, paths, inputs)


class CoverageTests(unittest.TestCase):
    def test_sparse_crafting_basket_matches_brute_force_with_rotations(self):
        assets = (*SUPPLIERS, A, V, E, C)
        books = {(D, k): (1, 1.1, 20) for k in assets}
        books.update({(a, b): (1.2, 1.3, 50) for a, b in zip(assets, assets[1:])})
        graph, _, currencies = graph_for(books)
        expected = set()
        for size in (3, 4):
            for route in permutations(currencies, size):
                edges = [graph.get(x, {}).get(y) for x, y in zip(route, route[1:] + route[:1])]
                if all(edges) and math.fsum(e["weight"] for e in edges) < -1e-12:
                    expected.add(route)
        with patch.object(arb, "find_candidate_paths_with_bellman_ford", return_value=[]):
            new = arb.candidate_paths(graph, currencies, portfolio_scan=True)
            self.assertFalse(arb.candidate_paths(graph, currencies, portfolio_scan=True, search_version=1))
            self.assertFalse(arb.candidate_paths(graph, currencies))
        self.assertEqual({len(p) for p in new}, {3, 4})
        self.assertEqual(len(new), len(expected))
        self.assertEqual({tuple(e["have"] for e in p) for p in new}, expected)

    def test_long_discovery_survives_a_smaller_focused_basket(self):
        route = (D, E, C, X, A)
        books = {(D, k): (.1, 10, 100) for k in (*route[1:], V, SUPPLIERS[0])}
        books.update({(a, b): (1, 1.1, 100) for a, b in zip(route, route[1:])})
        books[D, A] = (.4, .5, 100)
        graph, _, _ = graph_for(books)
        loop = [graph[x][y] for x, y in zip(route, route[1:] + route[:1])]
        with patch.object(arb, "find_candidate_paths_with_bellman_ford", return_value=[loop]):
            found = analyze(books, {D: 1})
        choice = next(c for c in found["plan"]["candidates"] if c["route"] == list(route))
        refresh = analyze(books, {D: 1}, choice)
        self.assertTrue(refresh["profitable"])
        self.assertEqual(refresh["best_loop"]["surplus"], {D: 1})
        self.assertFalse(analyze(books, {D: 1}, choice, gold=1)["profitable"])
        books[D, A] = (.4, 1.1, 100)
        self.assertFalse(analyze(books, {D: 1}, choice)["profitable"])

    def test_reprice_pooled_funding_with_changed_source_priority(self):
        books = {(D, C): (10, 11, 200), (D, E): (99, 100, 500), (C, E): (12, 13, 1000)}
        for asset in SUPPLIERS:
            books[D, asset] = (3.8, 5, 49)
            books[E, asset] = (1/26, 1/25, 25)
        wallet = dict.fromkeys(SUPPLIERS, 1)
        discovery = analyze(books, wallet)
        choice = discovery["plan"]["candidates"][0]
        self.assertEqual(choice["funding"], 5)
        # Make an unrelated quote attractive and change the order of the supply curves.
        books[D, SUPPLIERS[0]] = (4.9, 5, 49)
        books[D, choice["legs"][3][0]] = (3.8, 6, 49)
        result = analyze(books, wallet, choice)
        self.assertTrue(result["profitable"])
        self.assertEqual(result["best_loop"]["orders"], discovery["plan"]["previews"][0])
        wallet[SUPPLIERS[1]] = 0
        self.assertFalse(analyze(books, wallet, choice)["profitable"])

    def test_selected_direct_sales_keep_their_order_even_if_the_source_sort_changes(self):
        sellers = sorted(SUPPLIERS[:3], reverse=True)
        books = {(D, C): (10, 11, 200), (D, E): (99, 100, 500), (C, E): (12, 13, 1000)}
        books.update({(D, x): (.9, 1, 1) for x in sellers})
        wallet = dict.fromkeys(sellers, 1)
        selection = dict(route=[D, C, E], funding=3,
                         legs=[[x, D] for x in sellers] + [[D, C], [C, E], [E, D]])
        match = analyze(books, wallet, selection)["best_loop"]
        self.assertEqual([o["give"] for o in match["orders"][:3]], sellers)
        self.assertEqual(match["investment"], 3)
        self.assertFalse(analyze(books, dict(wallet, **{sellers[0]: 0}), selection)["profitable"])

    def test_preserve_direct_sale_comparison_and_recalculate_premium(self):
        books = {(D, E): (100, 105, 1000), (D, C): (24, 25, 100), (D, X): (2.8, 3, 100),
                 (E, X): (1/35, 1/34, 4), (C, X): (.1, 1/9.5, 100), (C, E): (3, 3.6, 11)}
        wallet = {D: 1, E: 40}
        discovery = analyze(books, wallet)
        choice = discovery["plan"]["candidates"][0]
        self.assertEqual(choice["comparisons"], [[C, E]])
        self.assertEqual(choice["surplus"], {E: -40, C: 13})
        self.assertGreater(choice["sale_premium"], 0)
        refresh = analyze(books, wallet, choice)["best_loop"]
        self.assertEqual(refresh["orders"], discovery["plan"]["previews"][0])
        self.assertAlmostEqual(refresh["profit_benchmark"], choice["profit"])
        self.assertAlmostEqual(refresh["profit_benchmark"], .08)
        with self.assertRaisesRegex(ValueError, "Missing refresh depth"):
            analyze({edge: data for edge, data in books.items() if edge != (C, E)}, wallet, choice)
        # Original portfolio replays have no extra comparison books.
        prior = analyze(books, wallet, version=1)["plan"]["candidates"][0]
        self.assertNotIn("comparisons", prior)
        old = analyze(books, wallet, prior, version=1)["best_loop"]
        self.assertGreater(old["profit_benchmark"], choice["profit"])
        # The comparison must be read again. A better direct sale cuts trading profit.
        books[C, E] = (3, 3.3, 12)
        refreshed = analyze(books, wallet, choice)["best_loop"]
        self.assertLess(refreshed["profit_benchmark"], choice["profit"])
        self.assertEqual(refresh["orders"], refreshed["orders"])
