"""Offline manual scan lifecycle. No game capture, real hotkey or live writes."""
from datetime import datetime, timedelta, timezone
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
import scan_pause
import market_search
import scan_planner as planner
import scan_protocol as protocol
import trade_log
from wealth import record as record_wealth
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
    def test_crafting_crosses_and_focused_order(self):
        x, y, z = "Perfect Chaos Orb", "Liquid Disgust", "Omen of Light"
        draft = market_search.document("Craft", [(x,y),(y,x),(z,y)], [(z,y)])
        request = planner.prepare(BASE, 9, [], draft=draft)
        self.assertEqual(len(self.check_plan(request)), 5)
        self.assertEqual(set(request["pairs"][3]), {z,y})
        self.assertEqual(request["mode"], "discovery")
        for route in permutations((x, y, z, D, E), 3):
            selected = planner.summarize(loop(list(route)))
            focus = planner.prepare(BASE, 9, [], selected)
            self.check_plan(focus)
            self.assertEqual(set(focus["pairs"][-1]), {route[-1],route[0]})
        request["pairs"].pop()
        with self.assertRaises(ValueError):
            planner.effective(request, BASE)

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
            if label != planner.LEGACY_BASKET:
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
        self.assertNotIn(("convert", None), [action for _, action in scan_desk.render(desk)[1]])
        desk.action(("convert", None))
        self.assertIsNone(desk.request)
        desk.action("cancel")
        desk.action("markets")
        desk.action(planner.LEGACY_BASKET)
        desk.action("apply")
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
        # These historical order-book fixtures deliberately exercise the old ten markets.
        self.assertIsNone(self.desk.request)
        self.desk.action("markets")
        self.desk.action(planner.LEGACY_BASKET)
        self.desk.action("apply")

    def poll(self):
        self.desk.poll(self.root, self.root, protocol.read(self.alert, {}), None, None, False)

    def capture(self):
        # This fixture calls Queue.poll without the laptop's two-second heartbeat thread.
        # Each simulated capture starts with its own live pulse, even on a slow test host.
        pulse = self.root / "ocr_status.json"
        protocol.write(pulse, dict(protocol.read(pulse), at=time.time()))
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
        # The real watchdog keeps pulsing throughout OCR. A slow temporary
        # disk can outlast the initial pulse before this simulated delivery.
        protocol.write(pulse, dict(protocol.read(pulse), at=time.time()))
        self.poll()
        self.assertTrue(self.desk.progress)
        self.assertIsNone(self.desk.start())

    def finish(self):
        arb.poll_scan()
        self.poll()
        return protocol.read(self.alert)

    def test_intelligent_discovery_and_next_answer_leave_focused_plan_intact(self):
        import desk_sequence
        import market_sequence
        from test_desk_sequence import Immediate
        from test_market_sequence import board, T

        # Begin with an unconfigured desk and the real provider's cross-theme basket.
        self.desk = scan_desk.Desk()
        self.poll()
        feed = self.desk.sequence = desk_sequence.Feed(self.root, self.settings)
        inputs = dict(catalog={}, selectors={D, C, E, A, V}, fees=dict.fromkeys((D, C, E, A, V), 10),
                      samples=[], board=board())

        def research(profile, settings, base):
            self.assertEqual(settings.session, SESSION)
            row = market_sequence.sequence(inputs=inputs, session=SESSION, now=T+100, base=base, policy="adaptive",
                                           include=["explore"], prefer=[A, V] if base is None else [V])
            return dict(row, league="L", previous=self.desk.previous, resources={}, notices=[])

        self.enterContext(patch.object(desk_sequence, "Thread", Immediate))
        self.enterContext(patch.object(desk_sequence, "resource_key", return_value="test"))
        worker = self.enterContext(patch.object(desk_sequence, "research", side_effect=research))

        def recommend():
            with patch("desk_sequence.time.time", return_value=T+100):
                feed.poll(self.desk)
                feed.poll(self.desk)
            self.assertEqual(feed.error, "")

        recommend()
        self.assertEqual(len(self.desk.request["pairs"]), 9)
        self.assertFalse((self.root/"run_state.json").exists())
        self.capture()
        self.finish()
        focused = self.desk.request.copy()
        self.assertEqual(focused["mode"], "refresh")
        recommend()
        self.assertEqual(worker.call_count, 2)
        self.assertEqual(feed.report["previous"], 0)
        self.assertEqual(len(protocol.read(feed.last_path)["draft"]["pairs"]), 9)
        self.assertEqual(self.desk.request, focused)
        self.capture()
        self.assertTrue(self.finish()["profitable"])
        recommend()
        self.assertEqual(protocol.read(feed.last_path)["scan"], 0)
        self.assertEqual(protocol.read(self.root/"run_state.json")["last_scan_id"], 1)
        self.assertEqual(protocol.read(self.config), BASE)

    def test_shared_changes_never_replace_edits_or_focused_check(self):
        self.desk.action("markets")
        self.desk.action("Vaal")
        edited = self.desk.edit.copy()
        protocol.write(self.config, read_json(PROFILE / PRESETS["starter"]))
        self.poll()
        self.assertEqual(self.desk.edit, edited)
        self.assertIsNone(self.desk.start())
        self.desk.action("cancel")
        self.assertEqual(len(self.desk.request["pairs"]), 10)
        self.capture()
        self.finish()
        old = self.desk.request
        self.assertEqual(old["mode"], "refresh")
        protocol.write(self.config, BASE)
        self.poll()
        self.assertEqual(self.desk.request, dict(old, baseline=BASE))
        with self.assertRaisesRegex(ValueError, "Checklist"):
            planner.effective(old, BASE)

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
        # Only buy the 155 Alchemy needed to close. Keep five Chaos.
        self.assertEqual(second["best_loop"]["gold_cost"], 34680)
        self.assertEqual(second["best_loop"]["surplus"], {C: 5})
        self.assertEqual(second["execution_model"], 2)
        self.assertTrue(arb.OPPORTUNITY_LOG_FILE.exists())
        self.assertTrue(self.desk.evidence["reports"])
        self.assertEqual(self.desk.evidence["change"]["failed"],0)
        with patch("desk_pages.forecast", wraps=scan_desk.desk_pages.forecast) as render:
            scan_desk.render(self.desk)
            render.assert_called_once()
            self.assertFalse(render.call_args.args[-1])
            scan_desk.render(self.desk, now=time.time()+protocol.QUOTE_TTL)
            self.assertEqual(render.call_count, 2)
            self.assertTrue(render.call_args.args[-1])
        self.prices[(C, A)] = (8, 10)
        self.capture()
        lost = self.finish()
        self.assertFalse(lost["profitable"])
        self.assertIsNone(lost["best_loop"])
        self.assertEqual(self.desk.request["mode"], "discovery")
        self.assertEqual(read_json(self.config), BASE)
        self.assertEqual(read_json(self.wallet), {D: 2})

    def test_no_second_capture_or_ledger_write_when_gold_recovers(self):
        self.capture()
        self.gold.side_effect = ValueError(arb.trade_gold.REFRESH)
        pending = self.finish()
        self.assertTrue(pending["waiting_balance"])
        self.assertFalse(pending["profitable"])
        self.assertEqual(scan_desk.render(self.desk)[0].size,(800,366))
        raw = (self.root/"rates.csv").read_bytes()
        self.assertEqual(self.finish(),pending)
        self.gold.side_effect = None
        resolved = self.finish()
        self.assertNotIn("problem",resolved)
        self.assertEqual(pending["oldest_utc"],resolved["oldest_utc"])
        self.assertEqual(raw,(self.root/"rates.csv").read_bytes())
        arb.wealth.record.assert_called_once()
        self.assertEqual(self.finish(),resolved)

    def test_refresh_after_both_retries_matches_against_original_ledger_once(self):
        self.check_refresh_match({D: 2, C: 0, A: 0}, expect_match=True)

    def test_refresh_after_retries_does_not_treat_new_ledger_columns_as_measured_zero(self):
        self.check_refresh_match({D: 2}, expect_match=False)

    def check_refresh_match(self, opening, *, expect_match):
        self.enterContext(patch.object(arb, "ROBUST_RATES_LOG_FILE", self.root/"live/robust_rates_log.csv"))
        self.enterContext(patch.object(arb.wealth, "latest_reference", return_value=({}, None)))
        arb.wealth.record.side_effect = record_wealth
        protocol.write(self.wallet, opening)
        self.capture()
        self.finish()
        self.capture()
        self.gold.side_effect = ValueError(arb.trade_gold.REFRESH)
        waiting = self.finish()
        stamp = waiting["scan_timestamp"]
        self.assertEqual(waiting["waiting_balance"], 1)
        # Gold recovers but changes during the first retry.
        self.gold.side_effect = [dict(balance=n, session="gold") for n in (61000, 61000, 60000)]
        again = self.finish()
        self.assertEqual((again["waiting_balance"], again["scan_timestamp"]), (2, stamp))
        self.gold.side_effect = None
        # A valid posting can begin more than five minutes after the original scan.
        start = datetime.fromisoformat(stamp) + timedelta(minutes=6)
        with patch.object(arb, "datetime", wraps=datetime) as clock:
            clock.now.return_value = start
            alert = self.finish()
        self.assertTrue(alert["profitable"])
        self.assertEqual(alert["timestamp"], start.isoformat())
        self.assertEqual(alert["scan_timestamp"], stamp)
        self.assertEqual(arb.wealth.record.call_count, 2)  # discovery and refresh
        self.assertEqual(trade_log.reconcile(self.root, alert, requested=True)["Status"], "Pending")

        after = {D: 2, C: 5, A: 0}
        end = start + timedelta(minutes=8)
        audit = dict(at=end.isoformat(), before=opening, beforeAt=stamp,
                     stash=after, bag=dict.fromkeys(after, 0), warnings=[])
        record_wealth(self.root, after, "Inventory", audit=audit, when=end)
        events, balance = [], 60000
        for order, delay in zip(alert["best_loop"]["orders"], (10, 20, 400)):
            posted = start + timedelta(seconds=delay)
            balance -= order["fee"]
            events.append(dict(visibility="visible", net=-order["fee"], balance=balance, segment=1,
                               area="Hideout", context="hideout", observed_utc=posted.isoformat(),
                               previous_utc=(posted-timedelta(seconds=1)).isoformat()))
        with patch.object(trade_log, "gold_events", return_value=events):
            if not expect_match:
                self.assertIsNone(trade_log.automatic_candidate(self.root, alert))
                return
            self.assertEqual(trade_log.automatic_candidate(self.root, alert)["Status"], "Matched")
            saved = trade_log.resume_pending(self.root)
            self.assertEqual(saved["Status"], "Matched")
            self.assertEqual(saved["AlertUTC"], start.isoformat())
            self.assertEqual(trade_log.history(self.root), [saved])

    def test_waiting_result_cannot_survive_recovered_ocr(self):
        self.capture()
        self.gold.side_effect = ValueError(arb.trade_gold.OFFLINE)
        self.assertTrue(self.finish()["waiting_balance"])
        path = self.root/"ocr_complete.json"
        protocol.write(path,dict(protocol.read(path),status="recovered"))
        self.gold.side_effect = None
        failed = self.finish()
        self.assertIn("recovered",failed["problem"])
        self.assertFalse(failed["profitable"])
        self.assertNotIn("waiting_balance",failed)

    def test_manual_resume_retains_checkpoint_and_close_loss_is_success(self):
        request = self.desk.start()
        config = planner.bind(self.root,self.root,SESSION,0,request)
        nav = Mock()
        nav._exchange_layout.return_value = None
        pairs = request["pairs"]
        seen = []

        def cycle(scan,groups,checkpoint):
            self.assertEqual(protocol.pairs(dict(trade_sessions=groups)),pairs[len(seen):])
            for pair in protocol.pairs(dict(trade_sessions=groups)):
                stem = f"scan_000000_{len(seen):03d}"
                protocol.write(self.root/"pending"/(stem+".json"),dict(scan_id=0,session=SESSION,
                               lot_id=stem,league="L",currency_have=pair[0],currency_want=pair[1]))
                (self.root/"pending"/(stem+".png")).write_bytes(b"mock")
                seen.append(pair)
                checkpoint.append(pair)
                if len(seen)==4:
                    raise scan_pause.FocusLost()
            raise scan_pause.FocusLost()  # lost focus before final Escape

        with protocol.capture(self.root,0,SESSION,config,"L"):
            with patch.object(scan_pause,"wait_for_request") as resume:
                scan_pause.run(self.root,self.root,SESSION,0,config,request,cycle,nav)
                resume.assert_called_once()
                self.assertEqual(resume.call_args.args[2],4)
        self.assertEqual(seen,pairs)
        self.assertEqual(protocol.read(self.root/"run_state.json")["phase"],"finished")

    def test_resume_ignores_unrelated_trigger_and_rechecks_identity(self):
        request = self.desk.start()
        config = planner.bind(self.root,self.root,SESSION,0,request)
        with protocol.capture(self.root,0,SESSION,config,"L"):
            state = protocol.read(self.root/"run_state.json")
            scan_pause.revalidate(self.root,self.root,state,config,request,0)
            marker = scan_pause.marker(self.root,SESSION,0)
            protocol.write(marker,dict(token="one"))
            scan_pause.request_resume(marker,"stale")
            self.assertFalse(marker.with_suffix(".accept").exists())
            marker.unlink()
            with self.assertRaisesRegex(ValueError,"Capture mismatch"):
                scan_pause.revalidate(self.root,self.root,state,config,request,1)
            with self.assertRaisesRegex(ValueError,"changed"):
                scan_pause.revalidate(self.root,self.root,dict(state,service="other"),config,request,0)

    @unittest.skipUnless(sys.platform == "win32", "Windows desktop navigator")
    def test_focus_loss_during_screenshot_publishes_no_orphan_pair(self):
        import game_gui_navigator as nav
        desktop = Mock()
        focused = Mock(return_value=True)
        desktop.screenshot.side_effect = lambda **kwargs: setattr(focused,"return_value",False)
        settings = SimpleNamespace(profile=self.root, active_share=self.root, session=SESSION)
        with patch.multiple(nav,pyautogui=desktop,game_is_focused=focused,
                            get_settings=Mock(return_value=settings),human_like_delay=Mock(),
                            retry_action=Mock(return_value=SimpleNamespace(left=0,top=0))), \
             patch("ascan.league_clock",return_value={}):
            with self.assertRaises(scan_pause.FocusLost):
                nav.capture_market_data(0,0,A,D)
            with self.assertRaises(scan_pause.FocusLost):
                nav.focused_tween(.5)
        self.assertEqual(desktop.keyUp.call_count,2)
        self.assertEqual(list((self.root/"pending").iterdir()),[])

    def test_focus_return_does_not_accept_a_pause(self):
        request = self.desk.start()
        config = planner.bind(self.root,self.root,SESSION,0,request)
        marker = scan_pause.marker(self.root,SESSION,0)
        nav = Mock()
        nav.game_is_focused.return_value=True
        with protocol.capture(self.root,0,SESSION,config,"L"):
            state = protocol.read(self.root/"run_state.json")
            def press(_):
                self.desk.poll(self.root,self.root,{},None,None,True)
                self.assertIn("Book unverified" if book else "Paused",self.desk.progress)
                self.assertIsNone(self.desk.start())
                scan_pause.request_resume(*self.desk.pause)
            for book in (False, True):
                with patch.object(scan_pause.time,"sleep",side_effect=press) as waited:
                    scan_pause.wait_for_request(self.root,dict(state,started=0),0,nav,book=book)
                    waited.assert_called_once()
        self.assertFalse(marker.exists())

    def test_cancel_indefinite_pause_without_focus_keeps_evidence(self):
        request = self.desk.start()
        config = planner.bind(self.root,self.root,SESSION,0,request)
        nav = Mock()
        nav.game_is_focused.return_value = False
        def cancel(_):
            self.desk.poll(self.root,self.root,{},None,None,True)
            self.assertIn("cancel_capture", [key for _, key in scan_desk.render(self.desk)[1]])
            self.desk.action("cancel_capture")
        with self.assertRaises(SystemExit) as exc:
            with protocol.capture(self.root,0,SESSION,config,"L"):
                state = protocol.read(self.root/"run_state.json")
                with patch.object(scan_pause.time, "sleep", side_effect=cancel):
                    scan_pause.wait_for_request(self.root,state,0,nav)
        self.assertEqual(exc.exception.code,protocol.EXIT_CANCELLED)
        self.assertEqual(protocol.read(self.root/"run_state.json")["phase"],"aborted")
        self.queue.poll()
        self.assertEqual(protocol.read(self.root/"ocr_complete.json")["status"],"incomplete")
        self.assertFalse(scan_pause.marker(self.root,SESSION,0).exists())

    def test_large_themed_search_can_be_edited_staged_and_bound(self):
        import search_editor
        themed = {c for c in self.desk.supported if c.startswith(("Omen of ", "Perfect "))}
        chosen = planner.markets(planner.CROSSES) | {(E, c) for c in themed}
        editor = Mock(desk=self.desk, chosen=chosen, pins=set(), excluded=set(), blocked=set())
        search_editor.Editor.redraw(editor)
        editor.apply.config.assert_called_with(state="normal")
        self.desk.use_search(market_search.document("Core and crafting", chosen))
        self.poll()
        self.assertFalse(self.desk.block)
        self.assertFalse((self.root/"run_state.json").exists())
        request = self.desk.start()
        config = planner.bind(self.root,self.root,SESSION,0,request)
        self.assertGreater(planner.estimate(config["trade_sessions"]), 180)
        self.assertEqual(set(map(tuple,request["pairs"])), chosen | {(D,c) for c in themed})
        self.assertEqual(protocol.read(self.config), BASE)

    def test_discovery_history_reopens_as_draft_without_ownership(self):
        item = next(k for k in planner.supported() if k not in planner.SHORT)
        doc = market_search.from_suggestion(dict(title="Idea",reason="Check",pairs=[[item,A]],
                                                estimated_seconds=1))
        self.desk.use_search(doc)
        self.assertFalse((self.root/"run_state.json").exists())
        request = self.desk.start()
        self.assertEqual(len(request["pairs"]),3)
        config = planner.bind(self.root,self.root,SESSION,0,request)
        self.assertGreater(planner.estimate(config["trade_sessions"]),1)
        history = market_search.history(self.root)
        self.assertEqual(history[0]["pairs"],doc["pairs"])
        self.assertNotIn("policy",history[0])
        bad = planner.prepare(BASE,-1,[],draft=market_search.document("bad",[(A,"No selector")]))
        with self.assertRaisesRegex(ValueError,"Missing selector or fee"):
            planner.bind(self.root,self.root,SESSION,0,bad)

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

        w.packet = gui.desk_poll.sample(w.poller, self.root, self.root, self.alert, True, True)
        w.received, w.link = time.monotonic(), ""

        def ready(check_only=False):
            feed = w.desk.sequence
            feed.token = object()
            feed.running = True
            base = feed.context.base or market_search.document("Previous", [])
            draft = market_search.document("Candidate", [(C, A)], reason="Liquidity")
            row = dict(draft=draft, added=draft["pairs"], removed=[], seconds=2)
            report = dict(
                schema="market-sequence/1",
                policy="adaptive",
                session=SESSION,
                league="L",
                previous=-1,
                editor=base,
                recommendations=[row],
                saved=[],
                repeat=None,
                pooled=None,
                additions=[],
                markets=[],
                generated=datetime.now(timezone.utc).isoformat(),
                resources={},
                missing_hours=[],
                data_through=None,
            )
            feed.jobs.put((feed.token, "key", report, None))

        self.enterContext(patch.object(w.desk.sequence, "run", side_effect=ready))
        self.enterContext(patch("search_editor.Editor.background"))
        with patch.object(gui.subprocess, "Popen") as launch:
            w.sync_desk()
            self.assertIsNone(w.desk.request)
            w.trigger_scan()
            launch.assert_not_called()
            w.sync_desk()
            seq_button = next(
                t for _, t in w.desk_hits if isinstance(t, tuple) and t[:2] == ("sequence", "use")
            )
            w.desk_action(seq_button)
            self.assertEqual(len(w.desk.request["pairs"]), 3)
            self.assertEqual(w.desk.draft["title"], "Candidate")
            launch.assert_not_called()
            w.sync_desk()
            w.sync_desk()
            w.desk_action(
                next(t for _, t in w.desk_hits if isinstance(t, tuple) and t[:2] == ("sequence", "open"))
            )
            w.trigger_scan()
            launch.assert_not_called()
            w.editor.finish(None, False)

            w.markets_button.invoke()
            editor = w.editor
            self.assertIsNotNone(editor)
            editor.ideas()
            w.sync_desk()
            w.sync_desk()
            self.assertIsNotNone(editor.recommendations)
            editor.recommendations.apply.invoke()
            self.assertIsNone(editor.recommendations)
            self.assertEqual(editor.chosen, {(C, A)})
            self.assertIn("3 markets", editor.time.cget("text"))
            self.assertNotIn("~2s", editor.time.cget("text"))
            self.assertEqual(editor.info.cget("text"), "Liquidity")
            editor.first = C
            editor.asset("pin")
            self.assertEqual(editor.pins, {(C, A)})
            editor.first = V
            editor.asset("exclude")
            rotation = next(k for k in editor.docs if k.startswith("Rotate  /"))
            editor.menu.set(rotation)
            editor.open_doc(None)
            self.assertFalse(any(V in pair for pair in editor.chosen))
            editor.asset("reset")
            editor.menu.set(rotation)
            editor.open_doc(None)
            self.assertIn((C, A), editor.pins)
            self.assertIn((D, V), editor.chosen)
            launch.assert_not_called()
            # Exercise the optional provider without running research or touching a saved preset.
            base = market_search.document("Pinned",[(C,E)],[(C,E)])
            editor.load(base)
            steps = [dict(item=n,extra_seconds=20,estimated_seconds=s) for n,s in [(A,64),(V,84)]]
            def prefix(report,count,crosses=()):
                return market_search.document("Theme",[(C,E),*[(E,x["item"]) for x in report["steps"][:count]],
                                                        *crosses],[(C,E)])
            report = dict(steps=steps, draft=prefix(dict(steps=steps),2), optional_crosses=[dict(pair=[A,V])])
            editor.theme_provider = SimpleNamespace(prefix=prefix)
            editor.answers.put(("Expansion",("Test",base,report),None))
            while not editor.answers.empty():
                editor.check()
            preview=editor.review
            self.assertEqual(preview.options,[[A,V]])
            preview.crosses.selection_set(0)
            preview.price()
            self.assertIn("1 extra",preview.time.cget("text"))
            preview.materials.selection_clear(0,"end")
            preview.materials.selection_set(0)
            preview.resize()
            self.assertEqual(preview.options,[])
            preview.confirm.invoke()
            self.assertEqual(editor.chosen,{(C,E),(E,A)})
            self.assertEqual(editor.pins,{(C,E)})
            launch.assert_not_called()
            editor.load(market_search.document("Custom",[(C,A)]))
            editor.first,editor.second = E,A
            editor.change("add")
            editor.change("pin")
            editor.save()
            editor.use()
            self.assertIsNone(w.editor)
            self.assertEqual(w.desk.request["draft"]["pinned"],[[E,A]])
            w.markets_button.invoke()
            w.trigger_scan()
            w.desk_action("shared")
            w.desk_action("apply")
            self.assertEqual(len(w.desk.request["pairs"]), 6)
            w.desk_action("markets")
            w.desk_action(planner.LEGACY_BASKET)
            w.desk_action("apply")
            launch.assert_not_called()
            launch.return_value.poll.return_value = None
            w.trigger_scan()
            w.trigger_scan()
            launch.assert_called_once()
            self.assertEqual(json.loads(launch.call_args.kwargs["env"]["POM_SCAN_REQUEST"]), w.desk.active)
            self.assertEqual(len(w.desk.active["pairs"]), 10)
            self.assertFalse((self.root / "run_state.json").exists())
