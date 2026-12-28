"""Native canvas tests. All times, books, wallet movements and actions are local fixtures."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import ImageDraw

import desk_decision as decision
import desk_observer
import desk_quotes
import scan_desk
from scan_protocol import QUOTE_TTL
from test_desk_integration import T, replay
from test_scan_planner import BASE, E, D, C


class Decision(TestCase):
    def setUp(self):
        self.d = d = scan_desk.Desk()
        d.record, books, inputs, prior = replay()
        self.original = deepcopy(d.record)
        prior["rates"][E] = 0.005
        d.evidence = desk_quotes.analyze(d.record, books, inputs, prior)
        d.baseline, d.previous, d.choice, d.block = BASE, 2, 0, ""
        d.ideas = d.record["plan"]["candidates"]
        d.prepare()
        self.orders = d.record["best_loop"]["orders"]
        self.report = d.evidence["reports"][0]

    def paint(self, now=T):
        seen = []
        draw = ImageDraw.ImageDraw.text

        def capture(canvas, xy, value, *args, **kwargs):
            seen.append(value)
            return draw(canvas, xy, value, *args, **kwargs)

        with patch.object(ImageDraw.ImageDraw, "text", capture):
            img, hits = scan_desk.render(self.d, now)
        self.assertEqual(img.size, (800, 440 if desk_observer.showing_orders(self.d) else 366))
        self.assertFalse([s for s in seen if "…" in s], seen)
        for i, ((x, y, r, b), key) in enumerate(hits):
            self.assertTrue(0 <= x < r < 800 and 0 <= y < b < img.height, key)
            for (u, v, w, h), other in hits[:i]:
                self.assertTrue(r < u or w < x or b < v or h < y, (key, other))
        self.actions = [k for _, k in hits]
        return " ".join(" ".join(seen).split())

    def test_same_selection_uses_separate_scan_marks(self):
        text = self.paint()
        for value in (
            "Discovery 1",
            "Recheck 2",
            "0.216667",
            "43.33",
            "0.153333",
            "46.00",
            "Down 29%",
            "53,200",
            "2.882",
            "Price uncertain",
            "was 362",
            "6 Ex lower quote",
        ):
            self.assertIn(value, text)
        self.assertEqual(self.d.record, self.original)
        self.d.evidence["change"] = {}
        self.d.record["rates"][E] = None
        text = self.paint()
        self.assertIn("No prior match", text)
        self.assertNotIn("Down", text)
        self.assertNotIn("46.00", text)

    def test_depth_and_editor_are_independent(self):
        self.d.evidence["models"] = []
        leg = self.report["legs"][1]
        leg.update(assessment="below_limit_needed", sweep=346)
        self.report["depth"][1].update(stock=125, margin=-221)
        self.report["failed"] = 1
        text = self.paint()
        for value in (
            "Unsupported order",
            "346 across price levels",
            "Only 125 at this price",
            "221 short",
            "Do not post",
            "Editor unavailable",
        ):
            self.assertIn(value, text)
        self.assertNotIn(("page", "sizes"), self.actions)
        self.assertIn(("check_entry", 0), self.actions)
        with patch.object(
            desk_observer,
            "compare",
            return_value=dict(step=1, actual=dict(self.orders[1], requested=1), changed=["requested"]),
        ):
            text = self.paint()
            self.assertIn("STOP", text)
            self.assertIn("Unsupported order", text)
            self.assertIn("Planned", text)
        leg.update(assessment="sweep_short", sweep=90)
        self.assertIn("Only 90 of 346", self.paint())
        self.assertNotIn("across price levels", self.paint())

    def test_visible_cover_requires_fresh_complete_evidence(self):
        for leg in self.report["legs"]:
            leg.update(assessment="visible_cover")
        self.assertIn("Visible stock covers orders", self.paint())
        self.assertIn("Stale quote", self.paint(T + QUOTE_TTL))
        self.assertIn("Theoretical quote", self.paint(T - 60))
        self.report["failed"] = None
        self.assertIn("Theoretical quote", self.paint())
        self.d.evidence = {}
        self.assertIn("Theoretical quote", self.paint())
        self.assertNotIn("covers orders", self.paint())

    def test_long_route_paginated_terms_and_residuals(self):
        d = self.d
        a, b = "Concentrated Liquid Suffering", "Greater Essence of Opulence"
        self.orders[:] = [
            dict(give=a, take=b, offered=14_521_099, requested=98_765_432, fee=23_450_000) for _ in range(7)
        ]
        d.evidence = {"change": {"prior": [dict(o, requested=97_654_321) for o in self.orders]}}
        d.record["best_loop"].update(
            profit_benchmark=1234.987654,
            gold_cost=150_000_000,
            efficiency=12345.678,
            funding_orders=2,
            surplus={a: -123456789, b: 987654321, C: 1298, D: 789, E: 78},
        )
        text = self.paint()
        for value in (
            a,
            b,
            "1 prep",
            "1,234.987654",
            "150,000,000",
            "12,345.678",
            "98,765,432",
            "97,654,321",
            "See Changes",
        ):
            self.assertIn(value, text)
        for i in (3, 6):
            self.assertIn(("offset", i), self.actions)
            d.action(("offset", i))
            self.assertIn(b, self.paint())
            self.assertIn(("leg", i), self.actions)
        d.action(("page", "changes"))
        self.assertIsNone(d.start())
        self.assertIn("Spend 123,456,789", self.paint())
        d.action(("page", "main"))
        self.paint()
        self.assertIn(("leg", 6), self.actions)

    def test_lost_opportunity_and_return_to_discovery(self):
        d = self.d
        d.action("discover")
        self.assertIsNone(d.choice)
        d.action(0)
        self.assertEqual(d.request["mode"], "refresh")
        d.record.update(profitable=False, best_loop=None)
        d.ideas, d.choice = [], None
        d.prepare()
        self.assertIn("no longer qualifies", self.paint())
        d.crosses = {(C, E)}
        d.prepare()
        self.assertIn("Selected route lost", self.paint())
        self.assertIsNone(d.active)

    def test_completed_is_distinct_from_posted_and_estimated(self):
        receipt = dict(status="reconciled", totals=dict(net={E: 11}, net_gold=4000))
        with patch.object(desk_observer, "activity", return_value=receipt):
            text = self.paint()
        self.assertIn("Wallet matched", text)
        self.assertIn("Observed net 11 Ex", text)
        self.assertNotIn("NET IF FILLED", text)
        self.assertNotIn(("check_entry", 0), self.actions)
        with patch.object(desk_observer, "activity", return_value=dict(status="awaiting_wallet")):
            text = self.paint()
        self.assertIn("check settlement", text)
        self.assertNotIn("Wallet matched", text)

    def test_comparisons_and_more_do_not_stage_an_order(self):
        d = self.d
        request = deepcopy(d.request)
        d.evidence["models"] *= 2
        self.paint()
        d.action(("page", "sizes"))
        self.paint()
        self.assertIn(("offset", 4), self.actions)
        d.action(("offset", 4))
        self.paint()
        self.assertIn(("model", 5), self.actions)
        d.action(("model", 5))
        self.assertIn("Model only", self.paint())
        self.assertFalse(any(isinstance(a, tuple) and a[0] == "mark" for a in self.actions))
        self.assertIsNone(d.start())
        d.action("recheck")
        self.assertEqual(d.request, request)
        self.assertIsNone(d.active)
        self.assertEqual(d.record, self.original)

    def test_discovery_stock_warning_and_manual_return(self):
        d = self.d
        first = self.report["legs"][self.report["inspect_first"][0]]
        first.update(assessment="below_limit_needed")
        self.report["depth"][first["index"]].update(stock=1, margin=1 - first["requested"])
        d.record.update(profitable=False, best_loop=None)
        d.record["plan"].update(mode="discovery", selected=None, previews=[self.orders])
        text = self.paint()
        self.assertIn("Discovery results", text)
        self.assertIn("Estimate only", text)
        self.assertIn("Only 1 at this price", text)
        self.assertEqual(d.request["mode"], "refresh")
        self.assertIsNone(d.active)

    def test_all_registered_names_and_funding_amounts_fit(self):
        for name in self.d.supported:
            text = f"987,654,321 {name} (was 123,456,789)"
            parts = list(decision.split_lines(text, 202))
            self.assertLessEqual(len(parts), 2, name)
            self.assertTrue(all(decision.fits(part, 202) for part in parts))
        orders = [dict(give=C, take=E), dict(give=E, take="A"), dict(give="A", take=D), dict(give=D, take=C)]
        self.assertEqual(
            decision.net_lines({E: -12, C: 2, "A": 3}, orders),
            ["Spend   12 Ex", "Receive   2 Chaos", "Retain   3 A"],
        )

    def test_staged_comparison_preserves_displayed_request(self):
        import gui

        d = self.d
        ui = SimpleNamespace(
            desk=d,
            editor=None,
            scan_process=None,
            link="",
            received=None,
            log_request=None,
            poller=Mock(),
            quit_until=0,
            update_display=Mock(),
            update_actions=Mock(),
            scan_status=Mock(),
            poll_capture=Mock(),
        )
        expected = deepcopy(d.request)
        with patch.object(gui, "SETTINGS", SimpleNamespace(profile="fixture")), patch.object(
            gui.subprocess, "Popen"
        ) as launch:
            d.action(("page", "changes"))
            gui.ArbitrageOverlay.trigger_scan(ui)
            launch.assert_not_called()
            d.action(("model", 0))
            gui.ArbitrageOverlay.trigger_scan(ui)
            launch.assert_not_called()
            d.action("recheck")
            launch.assert_not_called()
            gui.ArbitrageOverlay.trigger_scan(ui)
            launch.assert_called_once()
            import json

            self.assertEqual(json.loads(launch.call_args.kwargs["env"]["POM_SCAN_REQUEST"]), expected)
        self.assertEqual(d.active, expected)

    def test_footer_without_creating_windows(self):
        import gui

        d = self.d
        ui = SimpleNamespace(
            desk=d,
            editor=None,
            scan_process=None,
            link="",
            received=None,
            log_request=None,
            poller=Mock(),
            quit_until=0,
            dismissed_timestamp=None,
            saved_trade=None,
            current_alert_data=d.record["best_loop"],
        )
        for name in (
            "history_button",
            "log_trade_button",
            "mode_button",
            "markets_button",
            "dismiss_button",
            "scan_status",
        ):
            setattr(ui, name, Mock())
        with patch.object(gui, "SETTINGS", SimpleNamespace(profile="fixture")):
            gui.ArbitrageOverlay.update_actions(ui)
            ui.markets_button.pack.assert_not_called()
            ui.mode_button.config.assert_called_with(text="Discovery")
            ui.scan_status.config.assert_called_with(text="Ctrl+Shift+F8 to recheck")
            ui.log_trade_button.pack.assert_called_once()
            d.action("discover")
            gui.ArbitrageOverlay.update_actions(ui)
            ui.markets_button.pack.assert_called_once()
            ui.mode_button.config.assert_called_with(text="Review quote")
            ui.log_trade_button.pack.assert_called_once()
        self.assertIsNone(d.active)

    def test_small_and_unavailable_are_distinct(self):
        self.assertEqual(decision.figure(-0.01, 3), "(0.010)")
        self.assertEqual(decision.equivalent(0.001, 0), "—")
        self.assertEqual(decision.equivalent(0, 0.01), "0.000")
        self.assertEqual(decision.equivalent(0.000001, 0.01), "<0.001")
        self.assertEqual(decision.movement(0.4, 0.036), "Down 91%")
        self.assertEqual(decision.movement(1, 1.00001), "Up <1%")
        self.assertEqual(decision.movement(None, 1), "—")
