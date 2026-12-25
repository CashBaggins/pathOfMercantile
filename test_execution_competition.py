"""Synthetic exchange observations. All writes use disposable profiles."""
from copy import deepcopy
from fractions import Fraction
import json
import os
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

import execution_competition as comp
from execution_lifecycle import interpret, dispute
from test_execution_replay import t
import test_execution_shadow as shadow
from test_execution_support import interrupted


def book(bids, asks, at=2, *, inverse=False):
    have, want = ("B", "A") if inverse else ("A", "B")
    rows = []
    for side, levels, unit in (
        ("available_trades", asks if inverse else bids, want),
        ("competing_trades", bids if inverse else asks, have),
    ):
        for i, (rate, stock) in enumerate(levels, 1):
            rows.append(
                dict(
                    trade_type=side,
                    ratio=str(float(1 / Fraction(str(rate))) if inverse else rate),
                    stock=str(stock),
                    stock_unit=unit,
                    row_num=str(i),
                )
            )
    return dict(
        kind="book",
        source="scanner",
        precision="second",
        id="proof",
        at=t(at),
        facts=dict(
            session="desk", scan_id=1, metadata=dict(lot_id="lot"), have=have, want=want, rows=rows
        ),
    )


def run_case(*books, when=31, oldest=2, events=()):
    r = shadow.complete()
    r["forecast"].update(
        oldest_utc=t(oldest),
        plan=dict(
            mode="refresh",
            previous=0,
            discovery_ref=dict(session="desk", scan_id=0),
            recheck=dict(timestamp=t(0)),
        ),
    )
    view = interpret(r, t(when))
    before = deepcopy(view)
    data = comp.measure(
        view,
        r["forecast"],
        books,
        [e for e in events if e["kind"] == "context"],
        r["evidence"] + list(events),
    )
    assert view == before
    return view, data


class Exposure(TestCase):
    def test_opposite_orientation_quantities_and_equal_price_levels(self):
        terms = dict(give="A", take="B", offered=10, requested=21)
        for reverse in (False, True):
            reading = book(
                [(2, 800)], [(2.05, 13), (2.05, 2), (2.1, 41), (2.11, 101)], inverse=reverse
            )
            got = comp.depth(terms, reading)
            self.assertEqual((got["better_give"], got["tied_give"]), (15, 41))
            self.assertEqual((got["better_over_offered"], got["tied_over_offered"]), (1.5, 4.1))
            self.assertEqual(got["eligible_take"], 0)
            self.assertFalse(got["whole_limit_cover"])
            self.assertEqual(got["sweep_take"], 20)
            self.assertAlmostEqual(got["spread_take_per_give"], 0.05)

    def test_whole_units_and_pricing_uncertainty(self):
        terms = dict(give="A", take="B", offered=2, requested=4)
        data = comp.depth(terms, book([(2.1, 1), (2, 3)], [(2.2, 100)]))
        self.assertEqual(data["eligible_take"], 4)
        self.assertEqual(data["limit_take"], 3)
        self.assertFalse(data["whole_limit_cover"])
        data = comp.depth(terms, book([(2, 4)], [(2.1, 100)]))
        self.assertTrue(data["whole_limit_cover"])
        self.assertEqual(data["rounding_range_take"], [0, 4])
        # A printed ratio can fall just below the exact order while its rounding band overlaps.
        data = comp.depth(dict(terms, offered=999, requested=1999), book([(1.98, 1)], [(2, 600)]))
        self.assertEqual((data["better_give"], data["better_give_under_rounding"]), (600, 0))

    def test_identity_sides_invalid_and_conflicting_proofs(self):
        good = book([(2.1, 30)], [(2.2, 4)])

        def check(status, *books):
            view, result = run_case(*books)
            self.assertEqual(view["status"], "reconciled")
            self.assertEqual(result["legs"][0]["status"], status)
            self.assertEqual(
                result["posts"][0]["predictor_evidence_id"],
                "proof" if status == "both_sides" else None,
            )
            return result["legs"][0]

        check("both_sides", good, deepcopy(good))
        check("ambiguous", good, dict(good, id="second"))
        check("conflict", good, dict(good, at=t(3)))
        check("missing", dict(good, facts=dict(good["facts"], session="another")))
        check("missing", dict(good, facts=dict(good["facts"], scan_id=0)))
        check("missing", dict(good, source="video"))
        check("unknown_clock", dict(good, precision="unknown"))
        check("invalid", book([(3, 10)], [(2, 300)]))
        check("invalid", book([(2, 2), (2.2, 3)], [(3, 30)]))
        missing = check("one_sided", book([(2.1, 30)], []))
        self.assertIsNone(missing["better_give"])
        self.assertTrue(missing["whole_limit_cover"])
        self.assertIsNone(check("one_sided", book([], [(2, 30)]))["eligible_take"])
        bad = deepcopy(good)
        bad["facts"]["rows"][0]["stock_unit"] = "A"
        check("invalid", bad)

    def test_pre_post_clocks_and_ttl(self):
        for capture, expected in [
            (2, "pre_post"),
            (5, "overlap"),
            (6, "overlap"),
            (7, "after"),
            (4, "outside_scan"),
            (6 - comp.QUOTE_TTL, "age_uncertain"),
            (4 - comp.QUOTE_TTL, "stale"),
        ]:
            _, data = run_case(book([(2, 5)], [(2.1, 8)], capture), oldest=min(2, capture))
            post = data["posts"][0]
            self.assertEqual(post["coverage"], expected)
            self.assertEqual(
                post["predictor_evidence_id"], "proof" if expected == "pre_post" else None
            )
            if capture == 2:
                self.assertEqual(post["age_at_post_s"], [2.7, 4])
                self.assertEqual(data["discovery_ref"]["scan_id"], 0)
                self.assertEqual(data["recheck"]["timestamp"], t(0))

    def test_exact_editor_diagnostics_separate_from_scanner_and_background(self):
        def edit(at, session="g", offered=10):
            return dict(
                at=t(at),
                kind="editor",
                source="editor_feed",
                id=str(at),
                facts=dict(
                    session=session,
                    displayed_rate="2",
                    observed=dict(give="A", take="B", offered=offered, requested=21, fee=42),
                ),
            )

        events = [
            edit(5),
            edit(5.4),
            edit(5.5, session="other"),
            edit(5.6, offered=2),
            edit(5.7),
            edit(6.1),
            edit(7),
            dict(kind="context", facts=dict(start=t(6.5), stop=t(9), focus="background")),
        ]
        _, data = run_case(events=events)
        post = data["posts"][0]
        self.assertEqual(post["coverage"], "missing")
        self.assertEqual(
            {k: x["at"] for k, x in post["editor_samples"].items()},
            dict(before=t(5.4), overlap=t(5.7), after=t(6.1)),
        )
        focus = post["observations"]["focus_s"]
        self.assertEqual(focus["posted_to_terminal_or_last_seen"], dict(background=1.5, unknown=0.5))
        self.assertEqual(focus["terminal_to_first_withdrawal"], dict(background=1, unknown=1))

    def test_pending_partial_cancel_relist_and_dispute(self):
        q = book([(2, 4)], [(2.05, 9)])
        self.assertFalse(run_case(q, when=5)[1]["posts"])
        early, partial = run_case(q, when=7)
        self.assertEqual(early["status"], "partial")
        self.assertIsNone(partial["posts"][0]["observations"]["market_wait_s"][1])
        view, result = run_case(q)
        self.assertEqual(partial["legs"], result["legs"])
        self.assertEqual(partial["posts"][0]["order_id"], result["posts"][0]["order_id"])
        self.assertEqual(
            [p["coverage"] for p in result["posts"]],
            ["pre_post", "repeat_market", "changed_terms", "repeat_market"],
        )
        for post, order in zip(result["posts"], view["orders"]):
            self.assertEqual(post["order_id"], order["order_id"])
            self.assertEqual(post["leg_id"], order["leg_id"])
            self.assertEqual(post["observations"]["market_wait_s"], order["market_wait_s"])
        self.assertEqual(result["posts"][2]["observations"]["card"], "cancelled")
        self.assertEqual(result["posts"][0]["observations"]["first_withdrawal_delay_s"], [0, 3])
        view["competition"] = result
        dispute(view, "competing proof")
        self.assertFalse(result["posts"])
        self.assertTrue(result["disputed"])
        self.assertTrue(result["legs"])

    def test_wallet_and_cards_with_incomplete_gold(self):
        r = interrupted()
        v = interpret(r, t(99))
        data = comp.measure(v, r["forecast"], [])
        self.assertFalse(v["totals"])
        self.assertEqual(len(data["posts"]), 3)
        for p, c in zip(data["posts"], v["collection"]["orders"]):
            self.assertEqual(p["clock"], "panel_transition")
            self.assertEqual(p["order_id"], c["order_id"])
            self.assertEqual(p["posted_proof"], c["posted_proof"])
            self.assertIsNotNone(p["observations"]["market_wait_s"])
            self.assertIsNone(p["predictor_evidence_id"])

    def test_private_shadow_late_cache_restart_and_optional_failure(self):
        f = shadow.PrivateSession()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.plan.update(oldest_utc=t(2))
        f.plan_path.write_text(json.dumps(f.plan))
        f.packets(0, 25)
        with f.worker() as w:
            first = next(iter(w.tick(t(25)).values()))
            self.assertEqual(first["competition"]["posts"][0]["coverage"], "missing")
            cache = w.root / "books.csv"
        cache.write_text(
            "scan_id,lot_id,timestamp_utc,currency_want,currency_have,trade_type,row_num,ratio,stock\n"
            + f"1,L,{t(2)},B,A,available_trades,1,2,99\n"
            + f"1,L,{t(2)},B,A,competing_trades,1,2.05,9\n"
        )
        with f.worker() as w:
            second = next(iter(w.tick(t(37)).values()))
            self.assertEqual(second["competition"]["posts"][0]["coverage"], "pre_post")
            self.assertEqual(second["totals"], first["totals"])
            path = w.root / (second["attempt_id"] + ".json")
            self.assertEqual(json.loads(path.read_bytes())["competition"], second["competition"])
            with patch.object(comp, "measure", side_effect=ValueError("unreadable")):
                bad = w._project(first["attempt_id"], t(37))
            self.assertEqual(bad["performance"], second["performance"])
            self.assertEqual(bad["competition_error"], "unreadable")
        with f.worker() as w:
            third = next(iter(w.tick(t(41), final=True).values()))
            self.assertEqual(third["competition"], second["competition"])
            self.assertEqual(f.ledger.read_bytes(), f.original[1])


class ArchivedExposure(TestCase):
    """Use only the private source fixtures already supported by the shadow suite."""

    @staticmethod
    def project(report, at):
        rows = report["evidence"]
        return comp.measure(
            interpret(report, at),
            report["forecast"],
            [e for e in rows if e["kind"] == "book"],
            [e for e in rows if e["kind"] == "context"],
            rows,
        )

    @skipUnless(os.getenv("EXECUTION_REPLAY_CASE"), "optional long recovery")
    def test_delayed_recovery_separates_market_and_collection(self):
        path = Path(os.environ["EXECUTION_REPLAY_CASE"]).with_name("raw-report.json")
        r = json.loads(path.read_bytes())
        end = max(e["at"] for e in r["evidence"])
        original = dict(r, evidence=[e for e in r["evidence"] if e["source"] != "order_cards"])
        self.assertFalse(self.project(original, end)["posts"])
        result = self.project(r, end)
        slow = result["posts"][1]
        self.assertEqual(slow["coverage"], "pre_post")
        self.assertEqual(result["legs"][1]["better_give"], 0)
        self.assertGreater(slow["observations"]["market_wait_s"][0], 1200)
        self.assertGreater(slow["observations"]["first_withdrawal_delay_s"][0], 600)
        self.assertFalse(any(p["predictor_evidence_id"] for p in result["posts"][2:]))

    @skipUnless(
        all(
            os.getenv(k)
            for k in ("EXECUTION_ROUTE_CASE", "EXECUTION_PICKUP_CASE", "EXECUTION_RECOVERY_CASE")
        ),
        "optional card windows",
    )
    def test_corrected_identity_and_missing_book_are_separate(self):
        from test_execution_collection import case

        self.assertFalse(self.project(*case("EXECUTION_ROUTE_CASE"))["posts"])
        fixed = self.project(*case("EXECUTION_ROUTE_CASE", True))
        self.assertEqual(len(fixed["posts"]), 3)
        self.assertTrue(all(p["coverage"] == "pre_post" for p in fixed["posts"]))
        no_books = self.project(*case("EXECUTION_RECOVERY_CASE"))
        self.assertEqual(len(no_books["posts"]), 4)
        self.assertTrue(all(p["coverage"] == "missing" for p in no_books["posts"]))
