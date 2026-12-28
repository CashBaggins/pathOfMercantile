"""Native, offline checks of the supported order contract. No windows or input."""
from copy import deepcopy
from pathlib import Path
import json
import tempfile
from unittest import TestCase
from unittest.mock import patch

from PIL import ImageDraw
import pandas as pd

import desk_assessment
import desk_observer
import desk_quotes
import scan_desk
import scan_planner
import test_execution_planning as fixture
from test_desk_integration import AT, CLOCK, T
from test_scan_planner import BASE
import trade_log


class SupportedDesk(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "live").mkdir()
        (self.root / "pending").mkdir()
        self.write("my_currency.json", {})
        self.write("trade_config.json", BASE)
        self.write("league.json", {"league": "demo"})
        self.enterContext(patch("scan_protocol.service_id", return_value="offline-test"))
        self.enterContext(patch("desk_journal.read", return_value=([], {})))
        self.fx = fixture.Decisions()
        self.fx.setUp()
        self.d = scan_desk.Desk()
        self.first = self.fx.analyze()
        self.pick = self.first["plan"]["candidates"][0]
        self.refresh = self.fx.analyze(self.pick)

    def write(self, name, data):
        (self.root / name).write_text(json.dumps(data), encoding="utf-8")

    def issued(self, record, scan):
        record = deepcopy(record)
        record["plan"]["previous"] = scan - 1
        record.update(session="desk-fixture", scan_id=scan, timestamp=AT, oldest_utc=CLOCK)
        return record

    def poll(self, record, scan):
        self.write("run_state.json", {"last_scan_id": scan})
        self.write("ocr_complete.json", {"latest_complete_scan": scan})
        self.write("live/last_processed.json", {"last_processed_id": scan})
        record = self.issued(record, scan)
        self.d.poll(self.root, self.root, record, None, False, False)
        self.assertFalse(self.d.block)
        self.assertFalse(self.d.progress)
        return record

    def paint(self, now=T):
        lines = []
        raw = ImageDraw.ImageDraw.text

        def capture(canvas, pos, string, *args, **kw):
            self.assertNotIn("…", string)
            lines.append(string)
            return raw(canvas, pos, string, *args, **kw)

        with patch.object(ImageDraw.ImageDraw, "text", capture):
            image, hits = scan_desk.render(self.d, now)
        self.assertEqual(image.size, (800, 440 if desk_observer.showing_orders(self.d) or self.d.view in ("route", "prices", "marks") else 366))
        for i, ((x, y, r, b), key) in enumerate(hits):
            self.assertTrue(0 <= x < r < 800 and 0 <= y < b < image.height, key)
            for (u, v, w, h), other in hits[:i]:
                self.assertTrue(r < u or w < x or b < v or h < y, (key, other))
        self.actions = [key for _, key in hits]
        return " ".join(" ".join(lines).split())

    def assert_preview(self, record):
        self.assertFalse(desk_observer.showing_orders(self.d))
        self.assertIsNone(desk_observer.attempt(self.root, record))
        self.assertIsNone(desk_observer.editor_key(self.d))
        with self.assertRaises(ValueError):
            trade_log.prediction(record)

    def test_choose_failed_refresh_replacement_then_new_independent_check(self):
        d = self.d
        self.assert_preview(self.poll(self.first, 1))
        self.assertIn("Focused recheck required", self.paint())
        request = d.start()  # Pure request boundary. No scanner process.
        self.assertEqual(request["selected"], self.pick)
        self.fx.books[fixture.D][fixture.X]["competing_trades"] = [(3, 10)]
        lost = self.fx.analyze(request["selected"])
        self.assertEqual(lost["execution_assessment"]["same_route_index"], 0)
        self.assert_preview(self.poll(lost, 2))
        self.assertIn("Same route", self.paint())
        self.assertIn(0, self.actions)
        self.assertTrue(d.awaiting_choice)
        self.assertIsNone(d.request)
        self.assertIsNone(d.start())
        d.action("discover")
        d.action("candidates")
        self.assertTrue(d.awaiting_choice)
        self.assertIsNone(d.request)
        for page in ("Split", "Inventory", "Risks", "Summary"):
            d.action(("review", page))
            self.paint()
            self.assertIsNone(d.start())
            self.assert_preview(d.record)
            d.action(("page", "main"))
        d.action(0)
        self.assertFalse(d.awaiting_choice)
        self.assertIsNone(d.active)
        self.poll(lost, 2)
        self.assertIn("Recheck staged", self.paint())
        req = d.start()
        selected = lost["plan"]["candidates"][0]
        self.assertEqual((req["mode"], req["previous"], req["selected"]), ("refresh", 2, selected))
        self.assertEqual(set(map(tuple, req["pairs"])), scan_planner.dependencies(selected))
        self.assertNotIn("terms", req["selected"])
        self.assertNotEqual(selected["legs"], self.pick["legs"])
        self.assert_preview(d.record)
        self.fx.inputs["request"] = req
        # Supply exactly the requested subset, with no stray discovery books.
        self.fx.books = {
            x: {y: self.fx.books[x][y] for a, y in req["pairs"] if a == x} for x, _ in req["pairs"]
        }
        ready = self.poll(self.fx.analyze(selected), 3)
        self.assertTrue(desk_observer.showing_orders(d))
        self.assertIn("Focused check", self.paint())
        self.assertEqual(
            json.loads(trade_log.prediction(ready)["Prediction"])["best_loop"]["orders"],
            ready["best_loop"]["orders"],
        )

    def test_split_is_read_only_even_when_the_selected_plan_is_official(self):
        z = self.poll(self.refresh, 2)
        d = self.d
        original = deepcopy(d.request)
        expected = deepcopy(z)
        self.paint()
        d.action(("review", "Summary"))
        self.assertIn("Starting funds", self.paint())
        self.assertIn(("review", "Split"), self.actions)
        d.action(("review", "Split"))
        self.assertIn("Comparison only", self.paint())
        self.assertNotIn("recheck", self.actions)
        self.assertFalse(desk_observer.showing_orders(d))
        self.assertIsNone(d.start())
        self.assertEqual(d.request, original)
        self.assertEqual(z, expected)
        self.assertEqual(
            json.loads(trade_log.prediction(z)["Prediction"])["best_loop"]["orders"],
            expected["best_loop"]["orders"],
        )
        split = z["execution_assessment"]["splits"][0]["split"]
        self.assertNotEqual(split["terms"], expected["best_loop"]["orders"])
        z["best_loop"]["orders"] = split["terms"]
        self.assert_preview(z)

    def test_only_engine_scenarios_and_clocks(self):
        prior = self.issued(self.first, 1)
        current = self.issued(self.refresh, 2)
        inputs = dict(self.fx.inputs, execution_model=2, fees=self.fx.fees)
        inputs["request"] = dict(inputs["request"], mode="refresh", selected=self.pick)
        rows = pd.DataFrame(
            [
                dict(currency_have=x, currency_want=y, timestamp_utc=CLOCK)
                for x, y in inputs["request"]["pairs"]
            ]
        )
        snapshot = desk_quotes.snapshot(current, self.fx.books, rows)
        for key in ("inspect", "next_price"):
            self.enterContext(patch.object(desk_quotes, key, side_effect=AssertionError("legacy probe")))
        self.poll(current, 2)
        self.d.evidence = desk_quotes.analyze(current, snapshot, inputs, prior)
        self.assertIn("Unchanged", self.paint())
        self.assertIn(("check_entry", 0), self.actions)
        self.d.action(("review", "Risks"))
        self.assertIn("If rounding worsens", self.paint())
        self.assertIn("Without best price", self.paint())
        self.assertFalse(self.d.evidence["shocks"])
        with self.assertRaises(ValueError):
            desk_quotes.analyze(current, snapshot, dict(inputs, execution_model=1), prior)

    def test_expired_missing_or_conflicting_clock_keeps_original_terms_without_live_checks(self):
        z = self.poll(self.refresh, 2)
        for clock, now in ((CLOCK, T + 130), (None, T), ("bad", T), (AT, T - 1)):
            z["oldest_utc"] = clock
            text = self.paint(now)
            self.assertIn("Past estimate", text)
            self.assertIn("ORIGINAL GIVE", text)
            self.assertIn("ORIGINAL ASK", text)
            self.assertNotIn("REQUEST", text)
            self.assertNotIn(("check_entry", 0), self.actions)
            self.assertFalse(desk_assessment.fresh(z, now))
        self.assertTrue(desk_assessment.official(z))  # Historical matching remains possible.

    def test_wrapped_order_pagination_leaves_all_controls_available(self):
        self.poll(self.refresh, 2)
        self.d.evidence["models"] = self.refresh["execution_review"]["alternatives"]
        # Wrapped orders now fit three per page, with room for the pager.
        prior = deepcopy(self.refresh["best_loop"]["orders"])
        prior[1]["requested"] = 123456789
        self.d.evidence["change"] = {"prior": prior}

        def long_name(key):
            return "Perfect Essence of Battle" if key == fixture.X else scan_planner.label(key)

        with patch("desk_orders.label", long_name):
            self.paint()
        self.assertIn(("offset", 3), self.actions)
        self.assertIn(("page", "sizes"), self.actions)
        self.assertIn(("page", "journal"), self.actions)

    def test_invalid_version_mismatched_alignment_and_replays_fail_closed(self):
        for changes in (
            dict(execution_model=3),
            dict(replay=True),
            dict(coverage={"verified": 1}),
            dict(execution_assessment=None),
            dict(problem="incomplete"),
        ):
            self.assert_preview(self.poll(dict(self.refresh, **changes), 2))
            self.assertIn("Quote unavailable", self.paint())
        for changes in (
            dict(comparison_only=True),
            dict(depth=[]),
            dict(terms=[]),
            dict(supported=False),
            dict(parent_indices=[0]),
            dict(trading_div=-1),
        ):
            broken = deepcopy(self.refresh)
            broken["execution_assessment"]["candidates"][0].update(changes)
            self.assert_preview(self.poll(broken, 2))
            self.assertFalse(self.d.ideas)
        self.d.action("discover")
        self.assertNotIn("Quote unavailable", self.paint())

    def test_empty_or_over_budget_preserves_manual_discovery(self):
        for i, selected in enumerate((None, self.pick), 1):
            z = self.poll(self.fx.analyze(selected, gold={"balance": 1}), i)
            self.assert_preview(z)
            self.assertIn("gold", self.paint())
            self.assertIn("discover", self.actions)
            self.d.action("discover")
            self.assertNotIn("No qualifying alternative", self.paint())
            self.assertIsNone(self.d.active)

    def test_reject_reordered_details_and_unavailable_recheck(self):
        first = deepcopy(self.first)
        first["execution_assessment"]["candidates"].reverse()
        self.assert_preview(self.poll(first, 1))
        self.assertIn("Quote unavailable", self.paint())
        self.assertIsNone(self.d.start())
        reserved = [[dict(give=fixture.E, take=fixture.C, offered=49, requested=12)]]
        self.assert_preview(self.poll(self.fx.analyze(self.pick, pending=reserved), 2))
        self.assertIn("Nothing to post", self.paint())

    def test_selection_by_index_preserves_its_own_amounts_and_comparison(self):
        d = self.d
        z = self.poll(self.first, 1)
        d.action(1)
        request = deepcopy(d.request)
        self.assertEqual(request["selected"], z["plan"]["candidates"][1])
        self.assertNotEqual(request["selected"], self.pick)
        d.action(("review", "Summary"))
        self.assertIsNone(d.start())
        self.assertIn("Trading quote", self.paint())
        d.action("detail")
        self.assertEqual(d.request, request)
        self.assert_preview(z)

    def test_partial_estimate_only_and_return_from_risk_detail(self):
        z = dict(self.first, coverage={"status": "partial", "verified": 5, "requested": 6, "markets": []})
        self.assert_preview(self.poll(z, 1))
        self.assertIn("5/6 verified", self.paint())
        self.d.action("detail")
        self.assertIn("Whole-route stress tests", self.paint())
        self.assertIsNone(self.d.start())
        self.d.action("detail")
        self.assertEqual(self.d.request["mode"], "refresh")
