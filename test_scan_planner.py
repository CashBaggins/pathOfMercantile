"""Offline manual scan lifecycle. No game capture, real hotkey or live writes."""
from datetime import datetime, timezone
from itertools import combinations, permutations
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import arbitrage_opportunity as arb
import ocr_watchdog as ocr
import replay_exchange
import scan_desk
import scan_planner as planner
import scan_protocol as protocol
from ascan_settings import PROFILE, PRESETS, expected_pairs, read_json


D, E, C, A, V = planner.SHORT
BASE = dict(read_json(PROFILE / PRESETS["alchemy-capped"]), number_of_cycles=3, cycle_wait_seconds=60)
SESSION = "desk-test"


def loop(route, funding=False):
    legs = list(zip(route, route[1:] + route[:1]))
    if funding:
        legs = [(D, route[0]), *legs, (route[0], D)]
    return dict(path=[{"have": c} for c in route], investment=15, gold_cost=3000,
                profit_benchmark=.02, efficiency=6.67,
                orders=[dict(give=a, take=b) for a, b in legs])


class PlanTests(unittest.TestCase):
    def check_plan(self, plan):
        config = planner.effective(plan, BASE)
        pairs = protocol.pairs(config)
        self.assertEqual(pairs, plan["pairs"])
        self.assertEqual(config["number_of_cycles"], 1)
        self.assertNotIn("trade_limits", config)
        self.assertEqual(plan["baseline"]["trade_limits"], BASE["trade_limits"])
        self.assertEqual(len(pairs), len(expected_pairs(config)))
        for (_, last), (current, _) in zip(pairs, pairs[1:]):
            self.assertNotEqual(current, last)
        return expected_pairs(config)

    def test_every_nonempty_market_selection(self):
        for n in range(1, 7):
            for selection in combinations(planner.CROSSES, n):
                pairs = self.check_plan(planner.prepare(BASE, 14, selection))
                self.assertEqual(pairs, set(selection) | {(D, c) for p in selection for c in p})
        for label, count in zip(planner.OPTIONS, (10, 9, 6, 3)):
            crosses = planner.CROSSES[:planner.OPTIONS[label]]
            self.assertEqual(len(planner.markets(crosses)), count)
            if label != "Broad":
                self.assertEqual(planner.markets(crosses), expected_pairs(read_json(PROFILE / PRESETS[label.lower()])))

    def test_historical_plan_keeps_caps(self):
        old = planner.prepare(BASE, 18, planner.CROSSES, legacy=True)
        self.assertEqual(planner.effective(old, BASE)["trade_limits"], BASE["trade_limits"])

    def test_consolidation_and_expanded_discovery(self):
        for source in planner.supported():
            for target in planner.ANCHORS:
                if target != source:
                    pairs = self.check_plan(planner.prepare(BASE, 18, (), source=source, target=target))
                    self.assertIn(planner.book(source, target), pairs)
            pairs = self.check_plan(planner.prepare(BASE, 18, planner.CROSSES, source=source))
            self.assertTrue(planner.markets(planner.CROSSES) <= pairs)

    def test_extra_holding_can_be_rendered_and_added_without_starting_capture(self):
        desk = scan_desk.Desk()
        extra = "Orb of Chance"
        desk.baseline, desk.previous, desk.wallet = BASE, 1, {extra: 1}
        desk.action("portfolio")
        desk.action(("asset", extra))
        self.assertIn(("convert", None), [action for _, action in scan_desk.render(desk)[1]])
        desk.action(("convert", None))
        self.assertEqual(len(desk.request["pairs"]), 13)
        self.assertIn("portfolio", [action for _, action in scan_desk.render(desk)[1]])
        self.assertIsNone(desk.active)

    def test_missing_exchange_coverage_is_visible_and_never_stages_a_quote(self):
        desk = scan_desk.Desk()
        desk.baseline, desk.previous = BASE, 1
        desk.wallet = {f"Unknown {i}": 1 for i in range(12)}
        desk.action("portfolio")
        desk.action("gaps")
        self.assertIn("more", [action for _, action in scan_desk.render(desk)[1]])
        desk.action("more")
        self.assertEqual([action for _, action in scan_desk.render(desk)[1]], ["gaps","back","cancel"])
        self.assertIsNone(desk.start())

    def test_all_directed_cycles_with_exit_last_and_no_unrelated_crosses(self):
        for size in range(3, 6):
            for route in permutations(planner.SHORT, size):
                for funding in ([False, True] if route[0] != D else [False]):
                    target = planner.summarize(loop(route, funding))
                    plan = planner.prepare(BASE, 10, (), target)
                    pairs = self.check_plan(plan)
                    self.assertEqual(pairs, {planner.book(*leg) for leg in target["legs"]}
                                     | {(D, c) for c in route if c != D})
                    self.assertEqual(tuple(plan["pairs"][-1]), planner.book(*target["legs"][-1]))

    def test_rotations_deduplicate_but_refresh_never_substitutes_or_adds_funding(self):
        first, rotated, reverse = loop([E, A, C]), loop([C, E, A]), loop([E, C, A])
        discovery = planner.prepare(BASE, 3, planner.CROSSES)
        winner, result = planner.decision(discovery, [first, rotated, reverse, loop([D, E, V]), loop([D, A, V])])
        self.assertIsNone(winner)
        self.assertEqual(len(result["candidates"]), 3)
        target = result["candidates"][0]
        self.assertNotIn("orders", target)
        refresh = planner.prepare(BASE, 4, (), target)
        winner, result = planner.decision(refresh, [rotated, reverse, loop([E, A, C], True)])
        self.assertIsNone(winner)
        self.assertTrue(result["candidates"])
        resized = dict(first, investment=5, profit_benchmark=.005)
        winner, result = planner.decision(refresh, [reverse, resized])
        self.assertIs(winner, resized)
        self.assertEqual(result["candidates"][0]["investment"], 5)
        self.assertEqual(result["selected"]["investment"], 15)


class ManualScanTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        for folder in ("pending", "completed", "failed", "live"):
            (root / folder).mkdir()
        self.alert = root / "arbitrage_alert.json"
        self.config = root / "trade_config.json"
        self.wallet = root / "my_currency.json"
        self.settings = SimpleNamespace(profile=root, session=SESSION)
        protocol.write(root / "league.json", dict(league="L", start_utc="2026", end_utc=None))
        protocol.write(self.config, BASE)
        protocol.write(self.wallet, {D: 2})
        protocol.write(root / "ocr_status.json", dict(league="L", version=protocol.PROTOCOL, service="ocr",
                                                      at=time.time(), ready=True))
        self.enterContext(patch.multiple(arb, SETTINGS=self.settings, PROFILE=root, SHARED=root,
            ARBITRAGE_ALERT_FILE=self.alert, DATA_FILE=root / "market_data.csv",
            OCR_COMPLETE_FILE=root / "ocr_complete.json", MY_CURRENCY_FILE=self.wallet,
            LAST_PROCESSED_FILE=root / "live" / "last_processed.json",
            OPPORTUNITY_LOG_FILE=root / "opportunities.csv", ROBUST_RATES_LOG_FILE=root / "rates.csv"))
        self.enterContext(patch.object(ocr, "wait_for_file_stable", return_value=True))
        self.enterContext(patch.object(arb.wealth, "record"))
        self.gold = self.enterContext(patch.object(arb.trade_gold, "confirmed",
                              return_value=dict(balance=60000, session="gold")))
        self.prices = {(D, C): (18, 19), (C, A): (12, 13), (D, A): (150, 155),
                       (D, E): (250, 260), (D, V): (200, 220)}

        def read(image):
            meta = protocol.read(image.with_suffix(".json"))
            book = self.prices.get((meta["currency_have"], meta["currency_want"]), (.01, 100))
            return {side: [(r, 1000)] for side, r in zip(ocr.SIDES, book)}

        self.reader = Mock()
        self.reader.read.side_effect = read
        self.enterContext(patch("exchange_digits.DigitReader", return_value=self.reader))
        self.queue = ocr.Queue(root, self.reader, "ocr")
        self.desk = scan_desk.Desk()
        self.poll()

    def poll(self):
        self.desk.poll(self.root, self.root, protocol.read(self.alert, {}), None, None, False)

    def capture(self):
        request = self.desk.start()
        self.assertIsNone(self.desk.start())
        scan = request["previous"] + 1
        config = planner.bind(self.root, self.root, SESSION, scan, request)
        with protocol.capture(self.root, scan, SESSION, config, "L"):
            for i, (a, b) in enumerate(request["pairs"]):
                lot = f"scan_{scan:06d}_{i:03d}"
                protocol.write(self.root / "pending" / (lot+".json"),
                    dict(scan_id=scan, session=SESSION, league="L", lot_id=lot, currency_have=a,
                         currency_want=b, timestamp_utc=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")))
                (self.root / "pending" / (lot+".png")).write_bytes(b"mock")
        self.queue.poll()
        self.poll()
        self.assertTrue(self.desk.progress)
        self.assertIsNone(self.desk.start())

    def finish(self):
        arb.poll_scan()
        self.poll()
        return protocol.read(self.alert)

    def test_ten_market_discovery_then_focused_refresh_then_loss(self):
        self.assertEqual(len(self.desk.request["pairs"]), 10)
        self.capture()
        first = self.finish()
        self.assertFalse(first["profitable"])
        self.assertIsNone(first["best_loop"])
        self.assertFalse(arb.OPPORTUNITY_LOG_FILE.exists())
        self.assertEqual(first["plan"]["candidates"][0]["route"], [D, C, A])
        self.assertEqual(self.desk.request["mode"], "refresh")
        self.assertEqual(len(self.desk.request["pairs"]), 3)
        self.assertEqual(protocol.read(self.root / "run_state.json")["last_scan_id"], 0)
        self.capture()
        second = self.finish()
        self.assertEqual(protocol.read(planner.path(self.root, SESSION, 0).with_suffix(".result.json")), first)
        self.assertTrue(second["profitable"])
        self.assertEqual(second["best_loop"]["gold_cost"], 46880)
        self.assertTrue(arb.OPPORTUNITY_LOG_FILE.exists())
        with patch("alert_panel.render", wraps=scan_desk.alert_panel.render) as render:
            scan_desk.render(self.desk)
            render.assert_called_once()
            scan_desk.render(self.desk, now=time.time()+protocol.QUOTE_TTL)
            self.assertEqual(render.call_count, 2)
        self.prices[(C, A)] = (8, 10)
        self.capture()
        lost = self.finish()
        self.assertFalse(lost["profitable"])
        self.assertIsNone(lost["best_loop"])
        self.assertEqual(self.desk.request["mode"], "discovery")
        self.assertEqual(read_json(self.config), BASE)
        self.assertEqual(read_json(self.wallet), {D: 2})

    def test_edited_target_changed_limits_and_missing_plan(self):
        self.capture()
        self.finish()
        bad = dict(self.desk.request["selected"], investment=2)
        with self.assertRaisesRegex(ValueError, "superseded"):
            planner.bind(self.root, self.root, SESSION, 1, planner.prepare(BASE, 0, (), bad))
        with self.assertRaises(ValueError):
            planner.bind(self.root, self.root, SESSION, 1, dict(self.desk.request, pairs=[]))

        self.capture()
        protocol.write(self.config, dict(BASE, trade_limits=dict(max_gold=1, max_divines=0)))
        self.assertIn("limits changed", self.finish()["problem"])
        protocol.write(self.config, BASE)
        planner.path(self.root, SESSION, 1).unlink()
        arb.run_analysis(1)
        self.assertFalse(protocol.read(self.alert)["profitable"])

    def test_recovery_is_history_only_and_offline_blocks_capture(self):
        self.capture()
        marker = self.root / "ocr_complete.json"
        protocol.write(marker, dict(protocol.read(marker), status="recovered"))
        self.assertFalse(self.finish()["profitable"])
        self.assertIn("Recovered 10/10", self.desk.note)
        self.assertFalse(self.desk.ideas)
        self.assertEqual(self.desk.request["mode"], "discovery")
        (self.root / "ocr_status.json").unlink()
        self.poll()
        self.assertIn("offline", self.desk.block)
        self.assertIsNone(self.desk.start())

    def test_replay_custom_plan_preserves_checklist_and_limits(self):
        self.desk.action("markets")
        self.desk.action("Starter")
        self.desk.action((A, V))
        self.desk.action("apply")
        self.capture()
        first = self.finish()
        protocol.write(self.wallet, {D: 12})
        with patch.object(replay_exchange, "DigitReader", return_value=self.reader):
            result = replay_exchange.replay(0, self.root / "completed", self.root)
        self.assertIsNone(result["trade_limits"])
        self.assertEqual(result["plan"], first["plan"])
        self.assertEqual(read_json(self.root / "replays/scan_000000/my_currency.json"), {D: 2})
        self.assertEqual(set(map(tuple, result["pairs"])), planner.markets([(C, E), (A, V)]))
        self.assertEqual(read_json(self.alert), first)

    def test_consolidation_is_not_a_trade_or_alert(self):
        self.desk.action("portfolio")
        self.desk.action(("asset", D))
        self.desk.action(("convert", C))
        self.capture()
        result = self.finish()
        self.assertEqual(result["plan"]["sales"][0]["received"], 36)
        self.assertFalse(result["profitable"])
        self.assertFalse(arb.OPPORTUNITY_LOG_FILE.exists())
        self.assertTrue(scan_desk.render(self.desk)[1])
        self.desk.action("discover")
        self.assertEqual(self.desk.request["mode"], "discovery")

    def test_explicit_skip_is_separate_from_saved_quote(self):
        self.capture()
        discovery = self.finish()
        file = planner.path(self.root, SESSION, 0).with_suffix(".decision.json")
        planner.record_skip(self.root, discovery)
        self.assertFalse(file.exists())
        self.capture()
        quote = self.finish()
        planner.record_skip(self.root, quote)
        file = planner.path(self.root, SESSION, 1)
        self.assertEqual(read_json(file.with_suffix(".decision.json"))["alert"], quote["timestamp"])
        self.assertEqual(read_json(file.with_suffix(".result.json")), quote)

    def test_portfolio_budgets_and_old_discovery(self):
        self.gold.return_value = dict(balance=163555, session="gold")
        self.prices.update({(D,E):(324,326),(D,C):(23.55,23.67),(C,E):(14.24,14.25)})
        self.desk.action("markets")
        self.desk.action("Starter")
        self.desk.action("apply")
        self.capture()
        with patch("time.time", return_value=time.time()+252):
            protocol.write(self.root/"ocr_status.json", dict(league="L",version=protocol.PROTOCOL,
                           service="ocr",at=time.time(),ready=True))
            result = self.finish()
        self.assertEqual(result["gold_cap"], 163555)
        self.assertEqual(result["plan"]["candidates"][0]["investment"], 2)
        self.assertGreater(result["plan"]["candidates"][0]["gold"], 50000)
        self.assertFalse(result["profitable"])
        self.assertTrue(self.gold.call_args.kwargs["manual_age"])
        self.desk.action("detail")
        self.assertIn("detail",[h for _,h in scan_desk.render(self.desk)[1]])

    def test_fee_and_balance_checks_are_independent_of_legacy_limits(self):
        self.capture()
        with patch.object(arb, "load_gold_costs", return_value={}):
            self.assertIn("Missing exchange fee", self.finish()["problem"])
        self.gold.side_effect = [dict(balance=160000,session="gold"),dict(balance=155000,session="gold")]
        arb.run_analysis(0)
        self.assertIn("changed",read_json(self.alert)["problem"])

    @unittest.skipUnless(sys.platform == "win32", "Windows desktop overlay")
    def test_only_hotkey_passes_displayed_plan_to_capture(self):
        import gui
        self.enterContext(patch.multiple(gui, PROFILE=self.root, BASE_SHARED_DIR=self.root,
                                         SETTINGS=self.settings, ARBITRAGE_ALERT_FILE=self.alert))
        root = gui.tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        with patch.object(gui.ArbitrageOverlay, "update_loop"):
            w = gui.ArbitrageOverlay(root)
            w.withdraw()
        with patch.object(gui.subprocess, "Popen") as launch:
            w.sync_desk()
            w.markets_button.invoke()
            w.trigger_scan()
            w.desk_action("shared")
            w.desk_action("apply")
            self.assertEqual(len(w.desk.request["pairs"]), 6)
            w.desk_action("markets")
            w.desk_action("Broad")
            w.desk_action("apply")
            launch.assert_not_called()
            launch.return_value.poll.return_value = None
            w.trigger_scan()
            w.trigger_scan()
            launch.assert_called_once()
            self.assertEqual(json.loads(launch.call_args.kwargs["env"]["POM_SCAN_REQUEST"]), w.desk.active)
            self.assertEqual(len(w.desk.active["pairs"]), 10)
            self.assertFalse((self.root / "run_state.json").exists())
