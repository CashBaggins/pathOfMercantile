"""Offline policy comparisons. No live desk, NAS, settings or trade writes."""
import json
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

import market_policy as policy
import market_search as search
import market_sequence as seq
import scan_planner as desk
from market_store import HOUR, stamp
from test_market_discovery import A, V, N, D, E, C, T, board, ITEMS, FEES
from test_market_sequence import observation, refresh


def receipt(**changes):
    prediction = {"best_loop": {"path": [{"have": k} for k in (D, A, E)], "orders": [{}] * 3}}
    return dict(
        dict(
            Status="Verified",
            Session="one",
            ScanID=8,
            AlertUTC=stamp(T),
            UpdatedUTC=stamp(T + 10),
            MarkDiv="0.1",
            ActualGold="200",
            ProfitBenchmark="0.2",
            GoldCost="100",
            Prediction=json.dumps(prediction),
            ActualOrders=json.dumps(
                [{"status": s} for s in ["Filled", "Partial", "Cancelled", "Filled"]]
            ),
        ),
        **changes,
    )


class AdaptiveTests(TestCase):
    def setUp(self):
        self.data = dict(
            selectors=set(ITEMS),
            fees=dict(FEES),
            board=board(),
            samples=[],
            catalog={},
            marks={A: 0.1, V: 0.1, N: 0.1},
            gold=50000,
            capital=10,
        )
        for row in self.data["board"]["rows"]:
            if row["name"] in (A, V, N):
                row.update(flow=40, priority=0.04, share_ratio=1)

    def plan(self, **kwargs):
        return seq.sequence(inputs=self.data, now=T + 100, session="one", policy="adaptive", **kwargs)

    def card(self, name=A):
        return self.plan()["materials"][name]

    def adjust(self, name, **kw):
        for row in self.data["board"]["rows"]:
            if row["name"] == name:
                row.update(kw)

    def test_optional_same_schema_pure_and_serializable(self):
        seen = deepcopy(self.data)
        default = seq.sequence(inputs=self.data, now=T + 100)
        self.assertNotIn("policy", default)
        self.assertEqual(default, seq.sequence(inputs=self.data, now=T + 100, policy="classic"))
        with self.assertRaises(ValueError):
            seq.sequence(inputs=self.data, now=T + 100, policy="surprise")
        result = json.loads(json.dumps(self.plan(), allow_nan=False))
        self.assertEqual(result["schema"], default["schema"])
        self.assertEqual(result["policy"], "adaptive")
        self.assertEqual(self.data, seen)
        for option in result["recommendations"] + [result["lean"]]:
            self.assertEqual(desk.prepare({}, 0, [], draft=option["draft"])["mode"], "discovery")
        self.assertLess(result["lean"]["seconds"], result["recommendations"][0]["seconds"])
        self.assertEqual(len(result["lean"]["omitted"]), 3)
        for r in result["additions"] + result["markets"]:
            seq.extend(result, r["add"])

    def test_no_name_or_raw_success_count_bonus(self):
        self.data["catalog"] = {"Essences": [A], "Delirium": [V]}
        self.data["outcomes"] = {A: 400}
        with patch.dict("market_coverage.USES", {N: "Hypothesis"}):
            cards = self.plan(verified={(D, A, E): 500})["materials"]
        self.assertEqual(len({c["score"] for c in cards.values()}), 1)
        self.data["samples"] = [dict(observation(i, T - i, True), captures=[]) for i in range(1, 11)]
        self.assertEqual(self.card()["score"], cards[A]["score"])
        self.assertEqual(self.card()["policy_history"]["trials"], 10)

    def test_catalog_competes_and_can_choose_any_group(self):
        name = "New experiment"
        self.data["selectors"].add(name)
        self.data["fees"][name] = 10
        self.data["marks"][name] = 0.1
        b = self.data["board"]
        b["network"]["names"]["x"] = name
        for row in b["rows"]:
            if row["name"] == A:
                row.update(name=name, priority=0.4, flow=400, share_ratio=5)
        top = self.plan()["recommendations"][0]
        self.assertEqual(top["kind"], "explore")
        self.assertEqual(top["items"][0], name)
        self.assertEqual(top["role"], "regular")

    def test_path_match_and_reentry(self):
        a = [r for r in self.data["board"]["rows"] if r["name"] == A]
        self.adjust(A, flow=10, share_ratio=0.6)
        a[0].update(priority=0, flow=100000)
        self.assertEqual(self.card()["role"], "exploration")
        self.assertEqual(self.card()["comparison"]["flow"], 10)
        self.assertEqual(self.plan()["exploration"]["items"], [A])
        a[-1].update(share_ratio=2)
        self.assertEqual(self.card()["role"], "regular")
        self.adjust(A, priority=0)
        self.assertFalse(self.card()["score"])
        self.assertNotIn(A, self.plan()["recommendations"][0]["items"])
        self.assertIn(A, self.plan(prefer=[A])["recommendations"][0]["items"])

    def test_fee_capital_and_gold_are_relative_not_static_caps(self):
        regular = self.card()
        self.data["marks"][A] = 0.001
        cheap = self.card()
        self.assertGreater(cheap["comparison"]["fee_per_div"], regular["comparison"]["fee_per_div"])
        self.assertLess(cheap["score"], regular["score"])
        self.data["marks"][A] = 9
        self.assertLess(self.card()["score"], regular["score"])
        self.data["marks"][A] = 11
        self.assertEqual(self.card()["role"], "watch")
        self.data.update(capital=40)
        self.assertEqual(self.card()["role"], "regular")
        self.data.update(gold=0)
        self.assertFalse(self.plan()["recommendations"])
        self.data.update(gold=None, capital=None)
        self.assertIsNone(self.card()["comparison"]["gold_scale_div"])
        self.assertIsNone(self.card()["comparison"]["unit_share"])

    def test_no_failure_from_an_unobserved_or_partial_route(self):
        s = observation()
        s["pairs"] = [desk.book(D, A)]
        s["captures"] = []
        self.data["samples"] = [s]
        self.assertEqual(self.card()["policy_history"]["trials"], 0)
        s = observation()
        self.data["samples"] = [s]
        f = self.card()["policy_history"]["factors"]
        self.assertLess(f["tests"], 1)
        self.assertLess(f["freshness"], 1)
        self.assertGreater(policy._discount([(T - 24 * HOUR, 0)], T), policy._discount([(T, 0)], T))

    def test_focus_only_counts_exact_selection_and_discount_deterioration(self):
        first = observation(hit=True)
        first["candidates"][0].update(profit=0.2, gold=1000)
        second = refresh(first, True)
        second["candidates"] = [dict(second["selected"], profit=0.1, gold=2000)]
        self.data["samples"] = [second, first]
        self.assertEqual(self.card()["policy_history"]["refresh_retention"], [0.25])
        second["survived"] = False
        self.assertEqual(self.card()["policy_history"]["refresh_retention"], [0.0])
        self.assertIsNone(self.plan()["related"])
        second["session"] = "elsewhere"
        self.assertFalse(self.card()["policy_history"]["refresh_retention"])

    def miss(self, units=3):
        first = observation(hit=True)
        selected = first["candidates"][0]
        selected.update(investment=units, funding=0)
        second = refresh(first, False)
        self.data["samples"] = [second, first]
        # A negative hourly log gap represents D -> A -> E -> D.
        for row in self.data["board"]["rows"]:
            if row["name"] == A:
                row.update(gap6=-0.1, gap24=-0.1)
        return first, second

    def multiplier(self):
        return next(c["factors"]["miss"] for c in self.card()["comparisons"] if c["anchors"] == (D, E))

    def test_disappeared_quote_retains_hit_and_only_matching_direction_is_discounted(self):
        first, second = self.miss()
        stats = self.card()["policy_history"]
        self.assertEqual((stats["trials"], stats["sized_rate"], stats["refresh_retention"]), (1, 1, [0.0]))
        self.assertEqual(stats["factors"]["verification"], 1)
        current = self.card()
        self.assertTrue(0.99 < self.multiplier() < 1)
        self.assertTrue(all(c["factors"]["miss"] == 1 for c in current["comparisons"] if c["anchors"] != (D, E)))
        self.adjust(A, gap6=0.1, gap24=0.1)
        self.assertEqual(self.multiplier(), 1)
        self.assertEqual(self.card()["score"], current["score"])  # tied alternative anchors

    def test_miss_influence_fades_without_a_cutoff_and_cannot_stack(self):
        first, second = self.miss()
        reference = self.multiplier()
        for c in first["captures"]:
            c["at"] -= 500
        self.assertTrue(reference < self.multiplier() < 1)
        self.miss(units=100)
        self.assertTrue(reference < self.multiplier() < 1)
        first, second = self.miss()
        self.data["samples"] += [dict(first, scan=3), dict(second, scan=4)]
        self.assertEqual(self.multiplier(), reference)
        self.data["capital"] = None
        self.assertEqual(self.multiplier(), 1)

    def test_no_transfer_for_unobserved_budget_or_funding_failures(self):
        for changes in [dict(session="other"), dict(scan=10), dict(survived=None), dict(over_budget=True),
                        dict(pairs=[], captures=[]), dict(captures=[])]:
            first, second = self.miss()
            second.update(changes)
            self.assertEqual(self.multiplier(), 1)
        first, second = self.miss()
        second["selected"]["funding"] = 1
        self.assertEqual(self.multiplier(), 1)

    def test_matching_best_path_changes_slightly_without_leaking_to_a_cross(self):
        first, second = self.miss()
        for row in self.data["board"]["rows"]:
            if row["name"] == A and (row["a"], row["b"]) != policy.signals.HUBS[:2]:
                row.update(priority=0)
        pair = desk.book(A, V)
        indexed = {pair[0]: [{"needs": {pair}, "hours": 24, "priority": 1}]}
        cards = self.plan()["materials"]
        self.assertEqual(cards[A]["role"], "regular")
        second["survived"] = None
        neutral = self.plan()["materials"]
        ratio = cards[A]["score"] / neutral[A]["score"]
        self.assertTrue(0.99 < ratio < 1)
        for mapping in (neutral, cards):
            mapping[V]["score"] = 1
            mapping[V]["comparisons"] = []
        self.assertAlmostEqual(
            policy.cross_value(pair, set(), indexed, cards, self.data["board"]),
            policy.cross_value(pair, set(), indexed, neutral, self.data["board"]),
        )

    def test_chained_or_referenced_focus_is_not_an_adjacent_trial(self):
        first, second = self.miss()
        for key in ("recheck", "discovery_ref"):
            self.data["samples"] = [dict(second, **{key: {"scan_id": 5}}), first]
            self.assertFalse(self.card()["policy_history"]["refresh_retention"])
            self.assertEqual(self.card()["lost"], 0)
        self.data["samples"] = [dict(second, scan=9), second, first]
        self.assertEqual(self.card()["policy_history"]["refresh_retention"], [0.0])

    def test_later_confirmation_replaces_miss_on_same_route(self):
        first, second = self.miss()
        earlier = [dict(first, scan=3), dict(second, scan=4, completed=T + 70)]
        second.update(survived=True, candidates=[second["selected"]])
        self.data["samples"] += earlier
        self.assertEqual(self.multiplier(), 1)

    def test_verified_receipts_once_with_loss_effort_and_unknown_cost(self):
        rows = [receipt(), receipt(), receipt(Status="Pending"), receipt(UpdatedUTC=stamp(T + 200))]
        self.data["settlements"] = policy.journal(rows, T + 100)
        stats = self.card()["policy_history"]
        self.assertEqual(stats["settlements"], 1)
        self.assertEqual((stats["partial"], stats["cancelled"], stats["extra_posts"]), (1, 1, 1))
        self.assertEqual(stats["div_per_million"], 500)
        self.assertEqual(self.data["settlements"][0]["retention"], 0.25)
        self.assertEqual(self.data["settlements"][0]["effort"], 0.75)
        self.data["settlements"] = policy.journal(
            [receipt(MarkDiv="-.04", ActualOrders="", ActualGold="")], T + 100
        )
        loss = self.card()["policy_history"]
        self.assertIsNone(loss["extra_posts"])
        self.assertIsNone(loss["div_per_million"])
        self.assertLess(loss["factors"]["settlement"], stats["factors"]["settlement"])
        with self.assertRaises(ValueError):
            policy.journal([receipt(), receipt(MarkDiv="0")], T + 100)

    def test_revisit_respects_later_directed_evidence(self):
        self.adjust(A, flow=1)
        self.data["settlements"] = policy.journal([receipt()], T + 100)
        self.assertEqual(self.plan()["revisit"]["items"], [A])
        empty = observation(when=T + 60)
        self.data["samples"] = [empty]
        self.assertIsNone(self.plan()["revisit"])
        empty["signals"][0]["route"].reverse()
        self.assertEqual(self.plan()["revisit"]["items"], [A])

    def test_constraints_retain_edited_scope_and_do_not_force_continuation(self):
        first = observation(hit=True)
        self.data["samples"] = [first]
        self.adjust(A, priority=0)
        p = self.plan()
        self.assertNotIn(A, p["recommendations"][0]["items"])
        self.assertIn(A, p["related"]["items"])
        self.assertIn(A, p["review"]["routes"][0])
        base = search.document(
            "edited", [(E, N), (D, N)], pinned=[(E, N)], excluded=[V], exclude_pairs=[(C, A)]
        )
        edited = self.plan(base=base, keep=True, saved=[base])
        self.assertEqual(edited["saved"][0]["draft"]["pinned"], base["pinned"])
        for opt in edited["recommendations"] + [
            edited[k] for k in ("lean", "related", "exploration", "revisit", "pooled")
        ]:
            if opt:
                scope = desk.normalize(opt["draft"]["pairs"])
                self.assertNotIn(V, set().union(*scope))
                self.assertNotIn(desk.book(C, A), scope)
                self.assertTrue(desk.normalize(base["pairs"]) <= scope)
                self.assertEqual(opt["draft"]["pinned"], base["pinned"])

    def test_fast_growth_without_persistence_stays_in_research(self):
        self.adjust(A, priority=0, gap6=0.2, recent_hours=5, dispersion=0.01, share_ratio=2)
        result = self.plan()
        self.assertIn(A, {x["item"] for x in result["background"]["rising"]})
        self.assertNotIn(A, result["recommendations"][0]["items"])
        self.assertNotIn(A, (result["exploration"] or {}).get("items", []))
        self.adjust(A, priority=0.03)
        self.assertEqual(self.card()["role"], "regular")

    def test_rejected_candidate_does_not_invalidate_an_independent_lead(self):
        first = observation(hit=True)
        first["pairs"] += [desk.book(a, V) for a in (D, E, C)]
        first["candidates"].append(dict(route=[E, V, C], legs=[[E, V], [V, C], [C, E]]))
        self.data["samples"] = [first, refresh(first, False)]
        suggestion = self.plan()["related"]
        self.assertIn(V, suggestion["items"])
        self.assertNotIn(A, suggestion["items"])
        self.assertTrue(
            desk.dependencies(first["candidates"][1]) <= desk.normalize(suggestion["draft"]["pairs"])
        )
        self.data["through"] = 9
        self.assertIsNone(self.plan()["related"])

    def test_partial_hours_and_unavailable_rates_stay_explicit(self):
        self.data["board"].update(observed_hours=23, missing_hours=[T - HOUR * 2])
        for row in self.data["board"]["rows"]:
            row.pop("share_ratio", None)
            row.update(hours=23)
        self.data["marks"].pop(A)
        self.data["board"]["network"]["prices"].pop("x")
        c = self.card()
        self.assertEqual(c["comparison"]["factors"]["coverage"], 1)
        self.assertIsNone(c["comparison"]["fee_per_div"])
        self.assertIsNone(c["share_ratio"])
        self.assertEqual(c["role"], "exploration")
        self.assertEqual(self.plan()["missing_hours"], [stamp(T - HOUR * 2)])

    def test_unavailable_hour_and_unsupported_candidates(self):
        self.data["selectors"].remove(N)
        result = self.plan()
        self.assertNotIn(N, result["materials"])
        self.assertIn(N, result["background"]["unsupported"])
        self.data["board"] = None
        self.assertFalse(self.plan()["recommendations"])
        self.data["samples"] = [observation(hit=True)]
        old = self.plan()
        self.assertEqual(old["recommendations"][0]["role"], "exploration")
        self.assertIsNone(old["data_through"])
        self.assertFalse(old["lean"])
        self.assertFalse(any(x["role"] == "regular" for x in old["markets"]))
