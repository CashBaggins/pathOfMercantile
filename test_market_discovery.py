"""Offline research and GUI contract tests. Synthetic digests and recorded-book shapes."""
import math
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import market_discovery as desk
import market_coverage
import market_evidence as evidence
import market_signals as signals
import market_validation as validation
from archive_wire import save
from market_store import HOUR, save_once, series, stamp

D, E, C = evidence.ANCHORS
A, V = desk.ALCH, desk.VAAL
N = "Orb of Annulment"
ITEMS = {D, E, C, A, V, N}
FEES = dict.fromkeys(ITEMS, 10)
d, e, c = signals.HUBS
T = 1800000000
CONFIG = dict(league="Fixture", start_utc=stamp(T - 48 * HOUR))
LABELS = {d: D, e: E, c: C, "x": A, "y": V, "n": N}


def hour():
    return [
        [d, e, 100, 10000],
        [d, c, 100, 1000],
        [e, c, 10000, 1000],
        ["x", e, 100, 3000],
        ["x", c, 100, 200],
        ["x", d, 100, 20],
        ["y", e, 100, 1000],
        ["y", c, 100, 100],
        ["y", d, 100, 10],
        ["n", e, 100, 2000],
        ["n", c, 100, 300],
        ["n", d, 100, 30],
        ["x", "y", 100, 300],
    ]


def board():
    pairs = hour()
    rows = [
        dict(item=x, name=LABELS[x], a=a, b=b, **signals.metrics([point] * 24))
        for (x, a, b), point in signals.gaps(signals.project(pairs))
    ]
    return dict(
        CONFIG,
        rows=rows,
        network=signals.relationships([pairs] * 24, LABELS),
        slot=T,
        seen=stamp(T + 1),
        kind="forecasts",
        realm="poe2",
        version=1,
    )


def example():
    return dict(route=[E, V, C, A], units=55, gold=18440)


def sample(witness=True):
    return dict(
        scan=7,
        session="desk-a",
        completed=T,
        pairs=list(desk.basket([A, V])),
        signals=[dict(route=[E, V, C, A], gap=0.2, witness=example() if witness else None)],
    )


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.profile = Path(temp.name)
        self.live = self.profile / "live"
        self.folder = series(self.profile / "automation" / "markets", CONFIG)
        self.at = datetime.fromisoformat(stamp(T + 60))
        self.settings = SimpleNamespace(league_share=self.profile / "offline", archive_share=self.profile)
        save(self.profile / "league.json", CONFIG)
        save(self.live / "last_processed.json", dict(last_processed_id=7))

    def test_bridge_same_hour_and_direction(self):
        network = board()["network"]
        entry = next(r for r in signals.bridges(network) if r["route"] == [c, "x", e, "y"])
        self.assertAlmostEqual(math.exp(entry["gap24"]), 1.5)
        self.assertEqual(entry["hours"], 24)
        self.assertTrue(network["leaders"])
        self.assertFalse(list(signals.bridges(network, {"x"})))
        # No E/C direct trade is needed for this four-leg hypothesis.
        no_direct = [row for row in hour() if row[:2] != [e, c]]
        net = signals.relationships([no_direct] * 24, LABELS)
        self.assertTrue(any(r["route"] == entry["route"] for r in signals.bridges(net)))
        # Separate medians would invent a relationship here.
        sparse = [[row for row in hour() if row[0] != x] for x in ["x", "y"] * 12]
        self.assertFalse(list(signals.bridges(signals.relationships(sparse, LABELS), {"x", "y"})))

    def test_direct_cross_reversals_and_ambiguous_names(self):
        mixed = [hour() if i % 2 else hour()[:-1] + [["y", "x", 300, 100]] for i in range(24)]
        net = signals.relationships(mixed, LABELS)
        row = next(r for r in net["crosses"] if r["route"] == [d, "x", "y"])
        self.assertAlmostEqual(math.exp(row["gap24"]), 1.5)
        self.assertEqual(row["hours"], 24)
        obj = board()
        obj["network"]["names"]["another-id"] = A
        self.assertFalse(any(A in r["route"] for r in desk.structures(obj, ITEMS)))

    def test_discovery_pins_and_exclusions(self):
        ranked = list(desk.rank(board(), ITEMS, {A: 20, N: 1}, FEES, 10, []))
        drafts = desk.drafts(ranked, ITEMS, [], [], pinned=[N], excluded=[V], pin_pairs=[(N, A)])
        self.assertEqual(drafts[0]["kind"], "recommended")
        self.assertEqual(desk.seconds(desk.basket([A, N])), 89)
        for item in drafts:
            pairs = evidence.books(item["pairs"])
            self.assertIn(tuple(sorted((A, N))), pairs)
            self.assertEqual(len(pairs), len(item["pairs"]))
            self.assertTrue(desk.basket([N]) <= pairs)
            self.assertNotIn(V, set().union(*pairs))
            self.assertNotIn("orders", item)
        without = desk.drafts(ranked, ITEMS, [], [], exclude_pairs=[(A, C)])
        self.assertTrue(all(tuple(sorted((A, C))) not in evidence.books(r["pairs"]) for r in without))
        with self.assertRaises(ValueError):
            desk.drafts(ranked, ITEMS, [], [], pin_pairs=[(A, N)], exclude_pairs=[(N, A)])

    def test_recent_failure_and_changed_quotes(self):
        older = sample()
        fresh = dict(sample(False), scan=8)
        older["quotes"] = [dict(pair=[C, E], rate=15, stock=20)]
        fresh["quotes"] = [dict(pair=[C, E], rate=12, stock=100)]
        self.assertAlmostEqual(desk.changes([fresh, older])[0]["rate_change"], -0.2)
        obj = board()

        def factor(samples):
            return next(
                row["factors"]["recent"]
                for row in desk.rank(obj, ITEMS, {}, FEES, None, samples)
                if evidence.key(row["route"]) == evidence.key(example()["route"])
            )

        self.assertGreater(factor([older]), 0)
        self.assertLess(factor([fresh, older]), 0)
        self.assertGreater(factor([dict(fresh, signals=[]), older]), 0)

    def test_stale_worker_and_wrong_league(self):
        save_once(self.folder, board())
        path = self.folder / "status.json"
        for beat, league in [(T - 1000, "Fixture"), (T + 1, "Other"), (T + 100, "Fixture")]:
            save(path, dict(heartbeat=stamp(beat), forecast=T, league=league))
            with self.assertRaises(ValueError):
                desk.research(self.folder, CONFIG, self.at)
        save(path, dict(heartbeat=stamp(T), forecast=T, league="Fixture"))
        self.assertEqual(desk.research(self.folder, CONFIG, self.at)["slot"], T)
        with self.assertRaises(ValueError):
            desk.research(self.folder, dict(CONFIG, start_utc=stamp(T - 30 * HOUR)), self.at)

    def test_v1_fallback_preserves_old_forecast(self):
        old = board()
        del old["network"]
        save_once(self.folder, old)
        file = self.folder / "forecasts" / f"{T}.json.gz"
        original = file.read_bytes()
        save(self.folder / "catalog.json", LABELS)
        save(self.folder / "status.json", dict(heartbeat=stamp(T), forecast=T, league="Fixture"))
        for i in range(1, 25):
            save_once(
                self.folder,
                dict(
                    CONFIG,
                    version=1,
                    realm="poe2",
                    kind="hours",
                    slot=T - i * HOUR,
                    pairs=hour(),
                    seen=stamp(T),
                ),
            )
        result = desk.research(self.folder, CONFIG, self.at)
        self.assertTrue(result["derived"])
        self.assertTrue(result["network"]["leaders"])
        self.assertEqual(file.read_bytes(), original)

    def test_manual_watch_and_reconsideration(self):
        name = desk.track(self.profile, ["New material"], "My idea")
        watches = desk.watchlist(self.live, [sample()], {}, 100, ITEMS, [], True)
        self.assertEqual(len(watches), 2)
        self.assertIn("selector", watches[0]["issues"][0])
        self.assertEqual(len(watches[1]["issues"]), 2)
        desk.forget(self.profile, name)
        self.assertEqual(desk.watchlist(self.live, [], {E: 55}, 20000, ITEMS, [], False)[0]["issues"], [])
        updated = desk.watchlist(self.live, [dict(sample(False), scan=9)], {E: 55}, 20000, ITEMS, [], True)
        self.assertIn("unconfirmed", updated[0]["issues"][0])
        self.assertEqual(updated[0]["first_scan"], 7)
        expired = desk.watchlist(self.live, [], {E: 55}, 20000, ITEMS, [], False)
        self.assertEqual(expired[0]["issues"], updated[0]["issues"])
        recovered = desk.watchlist(self.live, [dict(sample(), scan=10)], {E: 55}, 20000, ITEMS, [], True)
        self.assertEqual(recovered[0]["issues"], [])
        with self.assertRaises(ValueError):
            desk.forget(self.profile, "../profile")

    def test_research_watch_reopens_when_wallet_grows(self):
        def watches(capital):
            ranked = list(desk.rank(board(), ITEMS, {}, FEES, capital, []))
            return desk.watchlist(self.live, [], {}, None, ITEMS, ranked, True)

        small = watches(0.01)
        self.assertTrue(small)
        self.assertTrue(all(r["issues"] for r in small))
        self.assertTrue(all(not r["issues"] for r in watches(2)))

    def test_reversed_manual_idea_keeps_original_cost_units(self):
        route = [A, C, V, E]
        desk.track(self.profile, route, "Try in reverse")
        watches = desk.watchlist(self.live, [sample()], {A: 55}, None, ITEMS, [], True)
        self.assertEqual(len(watches), 1)
        self.assertEqual(watches[0]["route"], route)
        self.assertEqual(watches[0]["observed_route"], example()["route"])
        result = desk.drafts([], ITEMS, [], watches)
        self.assertEqual(result[0]["kind"], "watch")
        self.assertIn("55 Exalted Orb", result[0]["reason"])
        self.assertIn("Gold unknown", result[0]["reason"])

    @patch("market_discovery.trade_gold.confirmed", side_effect=ValueError("Offline"))
    @patch("market_discovery.wealth.recent", return_value=([], None))
    @patch("market_discovery.stash_coverage.latest", return_value={})
    @patch("market_discovery.trade_log.history", return_value=[])
    def test_offline_gold_and_empty_owned_wallet(self, *_):
        save(self.profile / "my_currency.json", {D: 0})
        available, rates, balances = desk.resources(self.profile)
        self.assertEqual(available, {})
        self.assertEqual(rates[D], 1)
        self.assertIsNone(balances["gold"])
        self.assertEqual(balances["capital"], 0)

    @patch("market_discovery.now")
    @patch("scan_planner.supported", return_value=ITEMS)
    @patch("market_discovery.resources", return_value=({A: 1}, {A: 0.1}, dict(capital=1, gold=None)))
    def test_offline_fallback_no_operations_and_prebind_history(self, resources, supported, clock):
        clock.return_value = self.at

        def run(record):
            return desk.suggest(profile=self.profile, settings=self.settings, record=record)

        offline = run(False)
        self.assertTrue(offline["notices"])
        self.assertFalse((self.live / "discovery").exists())
        save_once(self.folder, board())
        save(self.folder / "status.json", dict(heartbeat=stamp(T), forecast=T, league="Fixture"))
        actual = run(True)
        self.assertTrue(actual["suggestions"])
        saved = self.live / "discovery" / "forecasts"
        self.assertIsNone(validation.before(saved, CONFIG, 7, T + 59))
        self.assertIsNone(validation.before(saved, CONFIG, 8, T + 61))
        self.assertIsNone(validation.before(saved, CONFIG, 7, T + 3 * HOUR))
        self.assertEqual(validation.before(saved, CONFIG, 7, T + 62)["previous"], 7)
        self.assertFalse(self.settings.league_share.exists())
        self.assertFalse((self.live / "plans").exists())
        path = next(saved.glob("*.json"))
        save(path, dict(actual, previous=9))
        with self.assertRaises(ValueError):
            validation.before(saved, CONFIG, 7, T + 62)

    def test_integer_witness_and_exhausted_exit(self):
        route = [E, V, C, A]
        depth = {
            k: (v,)
            for k, v in zip(evidence.edges(route), [(1, 5, 60), (4, 11, 8), (938, 100, 75), (195, 100, 82)])
        }
        self.assertIsNotNone(evidence.probe(depth, route, FEES))
        depth[A, E] = ((1, 1, 1),)
        self.assertIsNone(evidence.probe(depth, route, FEES))

    def test_selector_gaps_are_not_a_research_filter(self):
        dataset = board()
        dataset["network"] = signals.relationships(
            [hour() + [["single", c, 1, 2], ["a", "b", 1, 2]]] * 24,
            {**LABELS, "single": "Single", "a": "Craft A", "b": "Craft B"},
        )
        pool = dict(Essences=["Single", A, "Missing"], Delirium=[V])

        def by_name(available):
            return {
                r["name"]: r
                for r in market_coverage.prioritize(
                    dataset, pool, {A: 2}, available, FEES, {A: 1}, {A: 0.25}, 5
                )
            }

        first, next_ = by_name(set()), by_name(ITEMS)
        self.assertEqual(first[A]["score"], next_[A]["score"])
        self.assertEqual(first[A]["missing"], ["selector"])
        self.assertEqual(next_[A]["missing"], [])
        self.assertEqual(first[A]["units"], 2)
        self.assertEqual(first[A]["unit_share"], 0.05)
        self.assertEqual(first["Single"]["hours"], 24)
        self.assertIn("C", first["Single"]["anchors"])
        self.assertEqual(first["Single"]["overlap"], 0)
        self.assertEqual(first["Craft A"]["hours"], 24)
        self.assertEqual(first["Missing"]["hours"], 0)
        self.assertIsNone(first["Missing"]["units"])
        self.assertEqual(first["Missing"]["missing"], ["selector", "fee"])

    def test_full_essence_and_emotion_catalog_including_unobserved_variants(self):
        from ascan_settings import ROOT, read_json

        catalog = read_json(ROOT / "currency_extras.json")
        rows = market_coverage.prioritize(board(), catalog, {}, set(), {})
        for group in ("Essences", "Delirium"):
            self.assertEqual({r["name"] for r in rows if r["group"] == group}, set(catalog[group]))

    def test_funding_replay_preserves_missing_and_measured_zero(self):
        from test_portfolio import FEES as fees, triangle

        captured = triangle()
        graph = {}
        for a, targets in captured.items():
            for b, book in targets.items():
                graph.setdefault(a, {})[b] = dict(
                    have=a, want=b, weight=-math.log(book["available_trades"][0][0])
                )
                graph.setdefault(b, {})[a] = dict(
                    have=b, want=a, weight=math.log(book["competing_trades"][0][0])
                )
        inputs = dict(wallet={D: 2}, gold={"balance": 100000}, fees=fees, pending=[])
        snapshot = dict(suggestions=[dict(kind="recommended", pairs=list(desk.basket([A])))])
        result = validation.compare(snapshot, dict(pairs=list(desk.CORE)), inputs, graph, captured)
        self.assertIsNotNone(result[0]["leader"])
        self.assertTrue(result[-1]["missing"])
        self.assertNotIn("opportunities", result[-1])
        for update in [
            dict(held=[D]),
            dict(gold=dict(balance=0)),
            dict(pending=[[dict(give=D, take=C, offered=2, requested=47)]]),
        ]:
            result = validation.compare(
                snapshot, dict(pairs=list(desk.CORE)), dict(inputs, **update), graph, captured
            )
            self.assertEqual(result[0]["opportunities"], 0)

    def test_refresh_and_journal_link_requires_same_session(self):
        target = dict(route=[D, C, E], investment=2)
        request = dict(mode="refresh", previous=7, selected=target)
        plan = dict(session="desk-a", scan_id=7)
        save(self.live / "desk-a-7.result.json", dict(plan=dict(candidates=[target])))
        save(self.live / "desk-a-8.json", dict(request=request))
        self.assertIsNone(validation.followup(plan, self.live, [])["survived"])
        save(
            self.live / "desk-a-8.result.json",
            dict(session="desk-a", scan_id=8, plan=request, best_loop=None),
        )
        result = validation.followup(plan, self.live, [dict(Session="other", ScanID="8")])
        self.assertIsNone(result["survived"])  # ambiguous legacy null
        self.assertEqual(result["journal"], [])
        terminal = dict(best_loop=None, profitable=False, plan=dict(candidates=[]))
        self.assertIs(evidence.confirmation(terminal), False)
        for change in [dict(cancelled=True), dict(phase="aborted"), dict(problem="Retrying"),
                       dict(plan=dict(candidates=[target]))]:
            self.assertIsNone(evidence.confirmation({**terminal, **change}))
        for field in ("recheck", "discovery_ref"):
            save(self.live / "desk-a-8.json", dict(request={**request, field: {"scan_id": 4}}))
            self.assertIsNone(validation.followup(plan, self.live, []))


if __name__ == "__main__":
    unittest.main()
