"""Synthetic order books only. No active session, desktop hooks or shared data required."""
import csv
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import target_balance as tb
import target_snapshot as ts
from scan_planner import DIV as D, EX as E, CHAOS as C

G = "Greater Chaos Orb"
A = "Perfect Orb of Augmentation"
AT = "2026-01-01T02:03:04+00:00"
FEES = {G: 500, A: 180, D: 800, E: 120, C: 160}
RATES = {D: 1, G: 0.125, C: 0.04, E: 0.0025, A: 0.2}


def goal(amount=3, **kw):
    return dict(currency=D, amount=amount, **kw)


def quote(g, wallet, edges, gold=50000, **kw):
    depth = {k: tuple(rows) for k, rows in edges.items()}
    for (x, y), rows in edges.items():
        n, d, _ = rows[0]
        depth.setdefault((y, x), ((d, n, 20),))
    default = dict(
        rates=RATES, held=[], pending=[], fees=FEES, supported=set(FEES), clocks={k: AT for k in depth}
    )
    return tb.compare(g, wallet=wallet, gold=gold, depth=depth, **{**default, **kw})


class TargetTests(unittest.TestCase):
    cash = {D: 1, C: 50, E: 700}
    direct = {(C, D): [(1, 24, 10)]}

    def test_baseline_spend_floor_rounding(self):
        r = quote(goal(spend=2, rules={D: dict(floor=1), C: dict(floor=2)}), self.cash, self.direct)
        self.assertEqual((r["free"], r["need"], r["shortfall"]), (1, 2, 0))
        (a,) = r["plans"]
        self.assertEqual(a["consumed"], {C: 48})
        self.assertEqual(a["after"], {D: 1, C: 2, E: 700})
        self.assertAlmostEqual(a["liquid_div"], 2.83)
        self.assertEqual((a["gold"], a["posts"], a["after_gold"]), (1600, 1, 48400))
        self.assertTrue(a["requires_check"])
        self.assertEqual(r["pairs"], [[D, C]])
        p = quote(goal(rules={C: dict(floor=3)}), self.cash, self.direct)
        self.assertEqual(p["shortfall"], 1)
        self.assertIsNone(p["plans"][0]["after"])
        self.assertIsNone(p["plans"][0]["liquid_div"])

    def test_protections_optional_separate_fallback(self):
        books = {**self.direct, (E, D): [(1, 350, 4)]}
        for optional in (True, False):
            r = quote(
                goal(fallback=optional, rules={C: dict(mode="exclude"), E: dict(mode="if_needed")}),
                self.cash,
                books,
            )
            self.assertEqual(r["plans"], [])
            self.assertEqual(r["shortfall"], 2)
            self.assertEqual(bool(r["fallback"]), optional)
            if optional:
                self.assertEqual(r["fallback"][0]["consumed"], {E: 700})
        r = quote(goal(fallback=True, rules={E: dict(mode="if_needed")}), self.cash, books)
        self.assertEqual(r["fallback"], [])

    def test_acquired_bridge_preserves_all_protected_stock_and_fee(self):
        edges = {(C, E): [(12, 1, 2000)], (E, D): [(1, 300, 4)]}
        g = goal(2, rules={E: dict(mode="exclude")})
        for gold in [36799, 36800]:
            r = quote(g, self.cash, edges, gold)
            self.assertEqual(bool(r["plans"]), gold >= 36800)
        (a,) = r["plans"]
        self.assertEqual(a["after"][E], 700)
        self.assertEqual(a["consumed"], {C: 25})
        self.assertEqual(a["gold"], 36800)
        self.assertIn([D, C], a["pairs"])
        self.assertIn([D, C], r["missing"])

    def test_shared_exit_and_held_top_up_charged_once(self):
        edges = {(C, G): [(1, 3, 2)], (E, G): [(1, 40, 2)], (G, D): [(1, 5, 1)]}
        r = quote(goal(1), {C: 6, E: 80, G: 1}, edges)
        a = r["plans"][0]
        self.assertEqual(a["consumed"], {C: 6, E: 80, G: 1})
        self.assertAlmostEqual(a["cost_div"], 0.24 + 0.2 + 0.125)
        self.assertEqual((a["posts"], a["gold"]), (3, 2800))
        self.assertEqual(len([o for o in a["orders"] if o["take"] == D]), 1)
        self.assertEqual(a["after"][G], 0)
        self.assertTrue(a["material_sales"][G])
        # A direct-sale comparison is not a simultaneous receipt.
        self.assertEqual(a["after"][C], 0)
        for name in [G, C, E]:
            self.assertFalse(
                quote(goal(1, rules={name: dict(mode="exclude")}), {C: 6, E: 80, G: 1}, edges)["plans"]
            )

    def test_no_estimated_receipt_and_no_duplicate_funding(self):
        pending = [[dict(give=G, take=D, offered=15, requested=2)]]
        money = {D: 1, C: 100, G: 15}
        r = quote(goal(), money, self.direct, pending=pending)
        self.assertEqual((r["need"], r["reserved"], r["plans"]), (2, {G: 15}, []))
        self.assertTrue(r["pending_collection"])
        r = quote(goal(awaiting_collection=True), money, self.direct)
        self.assertEqual(r["status"], "unknown")
        self.assertFalse(r["plans"])
        r = quote(
            goal(), {D: 1, C: 80}, self.direct, pending=[[dict(give=C, take=G, offered=40, requested=1)]]
        )
        self.assertEqual(r["shortfall"], 1)

    def test_direct_baseline_and_expensive_fresh_bridge_preserve_opening_ex(self):
        edges = {(C, D): [(1, 21, 100)], (C, E): [(20, 1, 6000)], (E, D): [(1, 400, 9)]}
        opening = {C: 150, D: 2, E: 2000}

        def compare(**kw):
            return quote(goal(5, spend=5, rules={E: dict(mode="exclude")}, **kw), opening, edges, gold=150000)

        r = compare()
        a, b = r["plans"][:2]
        self.assertEqual((a["consumed"], a["gold"], a["after"][E]), ({C: 63}, 2400, 2000))
        self.assertEqual((b["consumed"], b["gold_delta"], b["after"][E]), ({C: 60}, 144000, 2000))
        self.assertEqual(b["after_gold"], 3600)
        self.assertTrue(all(E not in p["consumed"] for p in r["plans"]))
        self.assertEqual(r["pairs"], [[D, C]])
        self.assertEqual(compare(direct_only=True)["plans"], [a])
        self.assertEqual(compare(gold_floor=140000)["plans"], [a])

    def test_exact_two_material_split_and_fallback_never_overrides_hard_rule(self):
        edges = {(C, G): [(1, 4, 8)], (G, D): [(1, 6, 2)], (C, A): [(1, 5, 11)], (A, D): [(1, 4, 3)]}
        start = {C: 87, D: 1, G: 4, A: 1}
        proposal = quote(goal(6, spend=6), start, edges)
        best = proposal["plans"][0]
        self.assertEqual((best["acquired"], best["consumed"], best["gold"]), (5, {G: 4, A: 1, C: 87}, 9980))
        self.assertEqual(best["after"][D], 0)
        self.assertAlmostEqual(best["cost_div"], 87 * 0.04 + 4 * 0.125 + 0.2)
        r = quote(
            goal(6, spend=6, fallback=True, rules={A: dict(mode="exclude"), C: dict(mode="if_needed")}),
            start,
            edges,
        )
        self.assertTrue(all(p["shortfall"] and A not in p["consumed"] for p in r["fallback"]))

    def test_no_shared_funds_or_pool_reuse(self):
        edges = {(C, G): [(1, 2, 20)], (C, A): [(1, 2, 20)], (G, D): [(1, 5, 1)], (A, D): [(1, 5, 1)]}
        self.assertEqual(quote(goal(2), {C: 19}, edges)["shortfall"], 1)
        self.assertEqual(quote(goal(2), {C: 20}, edges)["shortfall"], 0)
        self.assertEqual(quote(goal(3), {C: 90}, edges)["shortfall"], 1)
        self.assertEqual(quote(goal(2), {C: 20}, edges, gold=4999)["shortfall"], 1)

    def test_thin_exit_and_partial_collection(self):
        edges = {(G, D): [(2, 11, 4), (1, 6, 32)], (E, G): [(1, 30, 12)]}
        r = quote(goal(spend=3), {D: 1, G: 4, E: 210}, edges)
        a = r["plans"][0]
        self.assertEqual(a["gold"], 5100)
        self.assertEqual(a["consumed"], {G: 4, E: 210})
        last = a["orders"][-1]
        self.assertEqual((last["stock"], last["without_top"], last["extra_input_without_top"]), (4, 0, 1))
        self.assertEqual(last["best_cushion_pct"], 0)
        self.assertTrue(a["warnings"])
        # Uncollected output doesn't change the target. Only the recorded pickup does.
        pending = [[dict(give=G, take=D, offered=11, requested=2)]]
        r = quote(goal(sunk_gold=5100), {D: 1, G: 11}, edges, pending=pending)
        self.assertEqual((r["need"], r["reserved"], r["plans"]), (2, {G: 11}, []))
        r = quote(goal(sunk_gold=5100, committed={G: 5}), {D: 2, G: 5, C: 24}, self.direct, gold=800)
        self.assertEqual((r["need"], r["plans"][0]["after_gold"], r["sunk_gold"]), (1, 0, 5100))
        self.assertEqual(quote(goal(), {D: 3}, edges)["status"], "met")

    def test_unknown_coverage_and_missing_inputs(self):
        self.assertIsNone(quote(goal(), {D: 3}, self.direct, held=[D])["need"])
        self.assertEqual(quote(goal(uncertain=[C]), self.cash, self.direct)["plans"], [])
        self.assertEqual(quote(goal(), self.cash, self.direct, gold=None)["status"], "unknown")
        self.assertFalse(quote(goal(), self.cash, self.direct, fees={C: 2})["plans"])
        self.assertFalse(quote(goal(), self.cash, self.direct, clocks={})["plans"])
        self.assertEqual(quote(goal(), self.cash, {})["missing"], [[D, C], [D, E]])
        with self.assertRaises(ValueError):
            quote(goal(rules={C: dict(mode="typo")}), self.cash, self.direct)
        with self.assertRaises(ValueError):
            quote(
                goal(committed={C: 2}),
                self.cash,
                self.direct,
                pending=[[dict(give=C, take=D, offered=1, requested=1)]],
            )

    def test_rounded_bridge_output_has_no_extra_credit(self):
        books = {(C, E): [(8, 1, 1000)], (E, D): [(1, 10, 2)]}
        r = quote(goal(1), {C: 2}, books, rates={D: 1})
        (a,) = r["plans"]
        step = a["orders"][0]
        self.assertEqual((step["requested"], step["supported_output"]), (10, 16))
        self.assertIn("Same input supports", " ".join(a["warnings"]))
        self.assertEqual(a["after"].get(E, 0), 0)
        self.assertIsNone(a["cost_div"])
        self.assertEqual(a["gold"], 2000)

    def test_single_limit_rounds_all_levels(self):
        r = quote(goal(2), {C: 7}, {(C, D): [(1, 3, 1), (1, 4, 5)]})
        self.assertEqual(r["shortfall"], 1)
        a = quote(goal(2), {C: 8}, {(C, D): [(1, 3, 1), (1, 4, 5)]})["plans"][0]
        self.assertEqual(a["consumed"], {C: 8})
        self.assertEqual(a["orders"][0]["stock"], 6)

    def test_large_request_is_bounded_and_no_fictitious_oversell(self):
        r = quote(goal(1000000), {C: 50000}, self.direct)
        self.assertTrue(r["limited"])
        self.assertEqual(r["plans"][0]["acquired"], 10)
        r = quote(goal(1), {A: 1}, {(A, D): [(4, 1, 5)]})
        self.assertEqual(r["plans"], [])


class SnapshotTests(unittest.TestCase):
    """Reproduce the on-disk join including an unchanged Currency check."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.profile = Path(tmp.name)
        self.live = self.profile / "live"
        (self.live / "plans").mkdir(parents=True)
        self.wallet = {C: 48, D: 1, E: 1}
        self.save("my_currency.json", self.wallet)
        self.save("league.json", dict(league="example"))
        self.save("live/last_processed.json", dict(last_processed_id=2))
        with (self.live / "wealth_log.csv").open("w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["BalanceRead", "Event", *self.wallet])
            writer.writerow(
                [
                    json.dumps(dict(at=AT, bag={}, stash=self.wallet, coverage=dict(panel="currency"))),
                    "Inventory",
                    *self.wallet.values(),
                ]
            )
        self.base = "live/plans/desk-test-2."
        stamp = dict(session="desk-test", scan_id=2)
        request = dict(pairs=[[D, C]], mode="discovery", previous=1, selected=None)
        self.save(
            self.base + "input.json",
            dict(
                request=request,
                gold=dict(balance=20000),
                pending=[],
                wallet=self.wallet,
                fees={D: 800, C: 160},
            ),
        )
        self.save(
            self.base + "result.json",
            dict(
                **stamp,
                oldest_utc=AT,
                timestamp=AT,
                rates={D: 1, C: 0.04},
                plan=dict(mode="discovery", selected=None),
            ),
        )
        self.book = dict(give=D, take=C, bids=[[23.0, 92]], asks=[[24.0, 4]], utc=AT)
        self.desk = dict(scan=2, session="desk-test", at=AT, books=[self.book])
        self.save(self.base + "desk.json", self.desk)
        rows = [("available_trades", 1, 23.0, 92), ("competing_trades", 1, 24.0, 4)]
        item = dict(
            pair=[D, C],
            status="verified",
            utc="2026-01-01 02:03:04",
            lot_id="scan_000002_001",
            depth=hashlib.sha256(repr(rows).encode()).hexdigest(),
        )
        self.cover = dict(**stamp, status="complete", capture_id="sample", league="example", markets=[item])
        self.save(self.base + "coverage.json", self.cover)
        for stub in [
            patch.object(
                ts.trade_gold, "confirmed", return_value=dict(session="play", balance=5000, confirmed_utc=AT)
            ),
            patch.object(ts.scan_planner, "supported", return_value=set(FEES)),
        ]:
            stub.start()
            self.addCleanup(stub.stop)

    def save(self, key, data):
        (self.profile / key).write_text(json.dumps(data), encoding="utf-8")

    def test_repeat_read_only(self):
        before = {x: x.read_bytes() for x in self.profile.rglob("*") if x.is_file()}
        r = ts.review(self.profile, goal())
        self.assertEqual(r["coverage"], "complete", r["warnings"])
        self.assertEqual(r["plans"][0]["consumed"], {C: 48})
        self.assertIsNone(r["plans"][0]["liquid_div"])
        self.assertEqual(r, ts.review(self.profile, goal()))
        self.assertEqual(before, {x: x.read_bytes() for x in self.profile.rglob("*") if x.is_file()})
        json.dumps(r, allow_nan=False)

    def test_ambiguous_stale_missing_and_tampered_books(self):
        self.save("live/last_processed.json", dict(last_processed_id=3))
        self.assertFalse(ts.review(self.profile, goal())["plans"])
        old = ts.review(self.profile, goal(), scan_id=2)
        self.assertTrue(old["requires_check"])
        self.assertIn("Earlier scan", " ".join(old["warnings"]))
        self.save("live/last_processed.json", dict(last_processed_id=2))
        self.save("live/plans/desk-copy-2.desk.json", self.desk)
        self.assertFalse(ts.review(self.profile, goal())["plans"])
        (self.live / "plans" / "desk-copy-2.desk.json").unlink()
        self.book["asks"][0][1] += 1
        self.save(self.base + "desk.json", self.desk)
        self.assertFalse(ts.review(self.profile, goal())["plans"])

    def test_partial_scan_retains_only_verified_pairs(self):
        coverage = dict(
            self.cover,
            status="partial",
            markets=[*self.cover["markets"], dict(pair=[D, E], lot_id="scan_000002_000", status="failed")],
        )
        self.save(self.base + "coverage.json", coverage)
        for suffix in ("input.json", "result.json"):
            doc = ts.read_json(self.profile / (self.base + suffix))
            doc["coverage"] = coverage
            if "request" in doc:
                doc["request"]["pairs"].insert(0, [D, E])
            self.save(self.base + suffix, doc)
        r = ts.review(self.profile, goal())
        self.assertEqual(r["coverage"], "partial", r["warnings"])
        self.assertEqual(r["plans"][0]["consumed"], {C: 48})
        self.assertEqual(r["missing"], [[D, E]])
        self.save(self.base + "coverage.json", dict(coverage, capture_id="different"))
        self.assertEqual(ts.review(self.profile, goal())["plans"], [])

    def test_unchanged_reading_can_withhold_a_balance(self):
        for k in (C, D):
            paired = AT, "{}", json.dumps(dict(panel="currency", unresolved=[k]))
            with patch.object(ts.stash_coverage, "latest_check", return_value=paired):
                r = ts.review(self.profile, goal())
                self.assertIn(k, r["held"])
                self.assertFalse(r["plans"])
                if k == D:
                    self.assertIsNone(r["need"])

    def test_reject_another_session_and_inconsistent_fees(self):
        self.save(self.base + "coverage.json", dict(self.cover, session="another"))
        self.assertFalse(ts.review(self.profile, goal())["plans"])
        self.save(self.base + "coverage.json", self.cover)
        with patch.object(
            ts,
            "read_json",
            side_effect=lambda p: {D: 1000, C: 160}
            if p.name == "currency_gold_lookup.json"
            else json.loads(p.read_text()),
        ):
            r = ts.review(self.profile, goal())
            self.assertFalse(r["plans"])
            self.assertIn("fees have changed", " ".join(r["warnings"]))

    def test_new_terms_do_not_inherit_a_selection(self):
        first = ts.review(self.profile, goal())
        same = ts.review(self.profile, goal(), previous=first)
        self.assertTrue(same["changes"]["same_capture"])
        self.assertEqual(same["changes"]["comparisons"][0]["same_terms_index"], 0)
        first["plans"][0]["orders"][0]["offered"] += 1
        changed = ts.review(self.profile, goal(), previous=first)
        self.assertIsNone(changed["changes"]["comparisons"][0]["same_terms_index"])
        self.assertTrue(changed["requires_check"])

    def test_wallet_race_and_no_gold(self):
        first = ts._inputs(self.profile)
        with patch.object(ts, "_inputs", side_effect=[first, dict(first, gold=0)]):
            with self.assertRaisesRegex(ValueError, "changed"):
                ts.review(self.profile, goal())
        with patch.object(ts.trade_gold, "confirmed", side_effect=ValueError("offline")):
            r = ts.review(self.profile, goal())
            self.assertIsNone(r["gold"])
            self.assertEqual(r["plans"], [])
        self.save("my_currency.json", {D: 100})
        with self.assertRaisesRegex(ValueError, "disagree"):
            ts.review(self.profile, goal())


if __name__ == "__main__":
    unittest.main()
