"""Offline tests. No game input, network, or access to user balances."""
import sqlite3
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from queue import SimpleQueue
from types import SimpleNamespace
from unittest.mock import Mock, patch

import price_history as history


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        history.initialize(self.db, "test")
        self.start = datetime(2026, 12, 11, 19, tzinfo=timezone.utc)
        self.now = self.start + timedelta(days=2)
        self.data = {"item": {"name": "Gnawed Rib"}, "core": {"primary": "divine"},
                     "pairs": [{"id": "exalted", "history": [
                         {"timestamp": f"2026-12-{day}T00:00:00Z", "rate": day, "volumePrimaryValue": 0}
                         for day in (10, 11, 13, 14)]}]}

    def save(self):
        history.save_item(self.db, "Gnawed Rib", self.data, "test", self.start, self.now, self.now)

    def test_window_missing_days_revisions_and_resume(self):
        self.save()
        self.assertFalse(history.due(self.db, "Gnawed Rib", self.now))
        self.assertTrue(history.due(self.db, "Gnawed Rib", self.now + timedelta(hours=1)))
        self.assertTrue(history.due(self.db, "Chaos Orb", self.now))
        self.assertEqual(self.db.execute("SELECT day FROM daily ORDER BY day").fetchall(),
                         [("2026-12-11",), ("2026-12-13",)])
        self.db.execute("DELETE FROM daily WHERE day='2026-12-11'")
        self.assertTrue(history.due(self.db, "Gnawed Rib", self.now))
        self.data["pairs"][0]["history"][2]["rate"] = 42
        self.save()
        self.save()
        self.assertEqual(self.db.execute("SELECT rate FROM daily ORDER BY day").fetchall(), [(11,), (42,)])

    def test_league_and_item_mismatch(self):
        with self.assertRaises(ValueError):
            history.initialize(self.db, "other")
        self.data["item"]["name"] = "Wrong"
        with self.assertRaises(ValueError):
            self.save()
        self.assertTrue(history.due(self.db, "Gnawed Rib", self.now))

    def test_empty_response_does_not_mark_item_complete(self):
        self.data["pairs"] = []
        with self.assertRaises(ValueError):
            self.save()
        self.assertTrue(history.due(self.db, "Gnawed Rib", self.now))

    def test_retry_after(self):
        session = Mock()
        session.get.side_effect = [Mock(status_code=429, headers={"Retry-After": "4"}),
                                   Mock(status_code=200, url="url")]
        with patch.object(history.time, "sleep") as sleep:
            history.fetch(session, "url")
            sleep.assert_called_once_with(4)

    def test_current_backfill_rejects_mismatched_book_without_losing_next_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp) / "market_data.csv"
            book.write_text("timestamp_utc,scan_id,lot_id,currency_have,currency_want,trade_type,row_num,ratio,stock\n" +
                            "".join(f"2026-12-12 00:00:00,{scan},scan_{scan:06d}_001,Divine Orb,Chaos Orb,"
                                    f"{side}_trades,1,20,3\n"
                                    for scan in (1, 2) for side in ("available", "competing")))
            with patch("arbitrage_opportunity.check_captures", side_effect=[ValueError("lost decimal"), None]):
                history.import_scans(self.db, book, self.start, self.now, league="test")
            self.assertEqual(self.db.execute("SELECT scan_id FROM scans").fetchall(), [(2,)])

    def test_scan_precedence_depth_and_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, book = Path(tmp) / "rates.csv", Path(tmp) / "market.csv"
            log.write_text("timestamp,scan_id,currency,value_in_benchmark,benchmark_currency\n"
                           "2026-12-12T01:00:00Z,2,Chaos Orb,0.1,Divine Orb\n"
                           "2026-12-12T02:00:00Z,3,Chaos Orb,0.2,Divine Orb\n")
            book.write_text("timestamp_utc,scan_id,currency_have,currency_want,trade_type,row_num,ratio,stock\n"
                            "2026-12-11 18:00:00,1,Divine Orb,Chaos Orb,competing_trades,1,5,5\n"
                            "2026-12-12 00:00:00,2,Divine Orb,Chaos Orb,competing_trades,1,10,1\n"
                            "2026-12-12 00:00:00,2,Divine Orb,Chaos Orb,competing_trades,2,20,3\n"
                            "2026-12-12 00:00:00,2,Divine Orb,Chaos Orb,competing_trades,6,99,999\n"
                            "2026-12-12 00:00:00,2,Divine Orb,Chaos Orb,available_trades,1,99,999\n")
            for _ in range(2):
                history.import_scans(self.db, book, self.start, self.now)
                history.import_log(self.db, log, self.start, self.now)
            self.assertEqual(self.db.execute(
                "SELECT scan_id,source,divine_per_unit FROM benchmarks ORDER BY scan_id").fetchall(),
                [(2, "OCR", 0.0625), (3, "log", 0.2)])


class LiveTests(unittest.TestCase):
    def test_windows_checkout_newlines_do_not_require_replacing_laptop_code(self):
        import ascan
        with tempfile.TemporaryDirectory() as tmp, patch.object(ascan, "league_clock", return_value={"league_day": 1}):
            shared = Path(tmp) / "leagues" / "offline"
            ascan.prepare(shared)
            (shared / "my_currency.json").write_text('{"Divine Orb":1}')
            for name in ("scan_protocol.py", "ocr_watchdog.py", "exchange_digits.py"):
                file = shared / name
                source = file.read_bytes()
                alternate = source.replace(b"\r\n", b"\n") if b"\r\n" in source else source.replace(b"\n", b"\r\n")
                file.write_bytes(alternate)
                ascan.prepare(shared)
                ascan.check_live(shared, shared)
                self.assertEqual(file.read_bytes(), alternate)
                file.write_bytes(alternate + b" ")
                with self.assertRaisesRegex(ValueError, "differs"):
                    ascan.check_live(shared, shared)
                with self.assertRaisesRegex(ValueError, "differs"):
                    ascan.prepare(shared)
                file.write_bytes(alternate)

    def test_redirected_watcher_can_print_routes_on_windows(self):
        import ascan
        import subprocess
        with (patch.object(ascan, "check_live"),
              patch.object(ascan, "PROFILE", Path("test/leagues/example")),
              patch.object(Path, "mkdir"),
              patch.dict(ascan.os.environ, PYTHONIOENCODING="cp1252"),
              patch.object(ascan.subprocess, "Popen") as watcher,
              patch.object(ascan.subprocess, "run") as overlay):
            ascan.live()
            env = watcher.call_args.kwargs["env"]
            self.assertEqual(overlay.call_args.kwargs["env"],
                             dict(env, POM_ANALYSIS_PID=str(watcher.return_value.pid)))
        route = "Divine Orb → Chaos Orb → Orb of Alchemy"
        output = subprocess.check_output([sys.executable, "-B", "-c", f"print({route!a})"], env=env)
        self.assertEqual(output.decode("utf-8").strip(), route)

    def test_mismatched_profile_and_missing_counter(self):
        import ascan
        with tempfile.TemporaryDirectory() as tmp:
            shared = Path(tmp)
            for name in ("pending", "completed", "failed"):
                (shared / name).mkdir()
            league = shared / "league.json"
            league.write_text(json.dumps({"league": "other"}))
            with self.assertRaisesRegex(ValueError, "League mismatch"):
                ascan.check_live(ascan.PROFILE, shared)
            league.write_bytes((ascan.PROFILE / "league.json").read_bytes())
            (shared / "trade_config.json").write_bytes((ascan.PROFILE / "trade_config.json").read_bytes())
            (shared / "ocr_watchdog.py").write_bytes((ascan.ROOT / "ocr_watchdog.py").read_bytes())
            (shared / "market_data.csv").touch()
            (shared / "my_currency.json").write_text('{"Divine Orb":1}')
            with patch.object(ascan, "league_clock", return_value={"league_day":1}):
                with self.assertRaisesRegex(ValueError, "counter"):
                    ascan.check_live(shared, shared)

    def test_live_pair_depth(self):
        import arbitrage_opportunity as arb
        pairs = {("Divine Orb", "Chaos Orb")}
        frame = arb.pd.DataFrame([
            dict(currency_have="Divine Orb", currency_want="Chaos Orb", lot_id="lot1",
                 trade_type=side, row_num=1, ratio=10, stock=25, timestamp_utc="2025-10-12 00:00:00")
            for side in ("available_trades", "competing_trades")])
        self.assertEqual(arb.validated_books(frame, pairs)[1], "2025-10-12T00:00:00+00:00")
        for bad in (frame.iloc[:1], frame.assign(stock=0), frame.assign(ratio=float("inf")),
                    frame.assign(row_num=2), arb.pd.concat([frame,frame])):
            with self.assertRaises(ValueError):
                arb.validated_books(bad, pairs)

    def test_session_and_scan_must_match(self):
        from ascan_settings import matches_run
        record = {"session":"current", "scan_id":0}
        state = {"session":"current", "last_scan_id":0}
        self.assertTrue(matches_run(record, state, "current"))
        self.assertFalse(matches_run(record, state, "restarted"))
        self.assertFalse(matches_run(record, dict(state, last_scan_id=1), "current"))
        self.assertFalse(matches_run({}, {}, None))


@unittest.skipUnless(sys.platform == "win32", "Windows overlay")
class WindowPlacementTests(unittest.TestCase):
    def test_right_display_uses_work_area_and_skips_further_prompter(self):
        import gui
        main = dict(Flags=1, Monitor=(0, 0, 2560, 1440), Work=(0, 0, 2560, 1400))
        left = dict(Flags=0, Monitor=(-1920, 0, 0, 1080), Work=(-1920, 0, 0, 1040))
        right = dict(Flags=0, Monitor=(2560, -100, 4480, 980), Work=(2560, -60, 4480, 980))
        small = dict(Flags=0, Monitor=(4480, 0, 5504, 600), Work=(4480, 0, 5504, 560))
        self.assertEqual(gui.overlay_work_area([small, left, main, right]), right["Work"])
        self.assertEqual(gui.overlay_work_area([main, left]), main["Work"])

    def test_visible_edges_touch_despite_different_invisible_resize_borders(self):
        import gui
        alert, wallet = Mock(), Mock()
        with (patch.object(gui.win32gui, "GetAncestor", side_effect=[11, 12]),
              patch.object(gui.win32gui, "GetWindowRect",
                           side_effect=[(0, 0, 816, 339), (10, 30, 820, 625)]),
              patch.object(gui, "visible_frame",
                           side_effect=[(7, 0, 809, 332), (14, 32, 816, 619)]),
              patch.object(gui.win32gui, "SetWindowPos") as move):
            gui.stack_windows(alert, wallet, (2560, -60, 4480, 980))
        self.assertEqual(move.call_count, 2)
        first, second = [call.args for call in move.call_args_list]
        self.assertEqual(first[:6], (11, 0, 2553, -60, 816, 339))
        self.assertEqual(second[:6], (12, 0, 2556, 270, 810, 595))
        self.assertTrue(first[-1] & gui.win32con.SWP_NOACTIVATE)

    def test_short_work_area_reserves_taskbar_space(self):
        import gui
        with (patch.object(gui.win32gui, "GetAncestor", side_effect=[11, 12]),
              patch.object(gui.win32gui, "GetWindowRect",
                           side_effect=[(0, 0, 802, 330), (0, 0, 802, 582)]),
              patch.object(gui, "visible_frame", side_effect=lambda hwnd, rect: rect),
              patch.object(gui.win32gui, "SetWindowPos") as move):
            gui.stack_windows(Mock(), Mock(), (1366, 0, 2732, 728))
        self.assertEqual(move.call_args.args[2:6], (1366, 330, 802, 398))


@unittest.skipUnless(sys.platform == "win32", "Windows overlay")
class ShortcutTests(unittest.TestCase):
    def test_scan_once_quit_twice_with_no_repeat_or_quit_during_capture(self):
        import gui
        root, close = Mock(), Mock()
        window = Mock(scan_process=None, quit_until=0)
        keys = {}
        with (patch.object(gui, "Shortcuts", keys.update),
              patch.object(gui, "overlay_shortcut_active", return_value=True),
              patch.object(gui.time, "monotonic") as clock):
            clock.return_value = 100
            gui.install_shortcuts(root, {
                "f8": ("Scan", window.trigger_scan),
                "f9": ("Quit", lambda: gui.ArbitrageOverlay.request_quit(window, close)),
            })
            dispatch = root.after.call_args.args[1]
            def press(key):
                for state in ("down", "down", "up"):
                    self.assertFalse(keys[key](state == "up"))
                    dispatch()

            press("f8")
            window.trigger_scan.assert_called_once()
            press("f9")
            close.assert_not_called()
            clock.return_value = 104
            window.after.call_args.args[1]()
            press("f9")
            close.assert_not_called()
            press("f9")
            close.assert_called_once()
            window.scan_process = Mock()
            press("f9")
            press("f9")
            close.assert_called_once()

    def test_previous_profit_clears_on_new_scan(self):
        import gui
        window = Mock(alert_record={}, current_alert_data=None)
        state = {"session":"active", "last_scan_id":1}
        alert = {"session":"active", "scan_id":1, "timestamp":"2026-12-18T19:00:00Z",
                 "best_loop":{"profit_benchmark":1}, "profitable":True}
        settings = SimpleNamespace(profile=True, session="active")
        with patch.object(gui, "SETTINGS", settings):
            cursor = gui.desk_poll.Cursor()
            def deliver(run):
                packet = gui.desk_poll.Snapshot(run, alert, None, (0, 0))
                gui.ArbitrageOverlay.apply_alert(window, cursor.accept(packet, settings.session), packet)
            deliver(state)
            self.assertTrue(window.current_alert_data)
            deliver(dict(state, last_scan_id=2))
            self.assertIsNone(window.current_alert_data)
            window.log_trade_button.config.assert_called_with(state=gui.tk.DISABLED)

    def test_first_wallet_without_log(self):
        import gui
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rates = root / "rates.csv"
            rates.write_text("timestamp,scan_id,currency,value_in_benchmark\n2026-12-18T18:00:00Z,1,Divine Orb,1\n")
            window = Mock()
            with patch.multiple(gui, ROBUST_RATES_LOG_FILE=rates, WEALTH_LOG_FILE=root / "absent.csv",
                                read_json=Mock(return_value={"Divine Orb":1,"Gnawed Rib":1})):
                gui.WealthTrackerWindow.update_wealth_display(window)
                self.assertIn("1/2 priced | 1.000 Div", window.draw_text_list.call_args.args[0])

    def test_live_scan_no_prompt_no_overlap_and_retry(self):
        import gui
        desk = gui.scan_desk.Desk()
        desk.start = Mock(return_value={"mode": "discovery", "pairs": [["Divine Orb", "Chaos Orb"]]})
        window = Mock(scan_process=None, desk=desk, editor=None, log_request=None, link="", received=None)
        window.poll_capture.side_effect = lambda: gui.ArbitrageOverlay.poll_capture(window)
        with (patch.object(gui, "SETTINGS", SimpleNamespace(profile=Path("test"))),
              patch.object(gui.messagebox, "askyesno") as prompt,
              patch.object(gui.subprocess, "Popen") as launch):
            launch.return_value.poll.side_effect = [None, 1, 0]
            gui.ArbitrageOverlay.trigger_scan(window)
            gui.ArbitrageOverlay.trigger_scan(window)
            launch.assert_called_once()
            self.assertEqual(launch.call_args.args[0], [sys.executable, str(gui.GAME_SCANNER_SCRIPT)])
            self.assertEqual(json.loads(launch.call_args.kwargs["env"]["POM_SCAN_REQUEST"]), desk.start.return_value)
            window.after.call_args.args[1]()
            self.assertIsNone(window.scan_process)
            gui.ArbitrageOverlay.trigger_scan(window)
            self.assertEqual(launch.call_count, 2)
            self.assertIsNone(window.scan_process)
            prompt.assert_not_called()

    def test_profile_without_desk_cannot_start_shared_checklist(self):
        import gui
        window = Mock(scan_process=None, desk=None, log_request=None, link="", received=None)
        with (patch.object(gui, "SETTINGS", SimpleNamespace(profile=Path("test"))),
              patch.object(gui.subprocess, "Popen") as launch):
            gui.ArbitrageOverlay.trigger_scan(window)
            launch.assert_not_called()

    def test_standalone_can_decline(self):
        import gui
        with (patch.object(gui, "SETTINGS", SimpleNamespace(profile=None)),
              patch.object(gui.messagebox, "askyesno", return_value=False) as prompt,
              patch.object(gui.subprocess, "Popen") as launch):
            gui.ArbitrageOverlay.trigger_scan(Mock(scan_process=None, log_request=None, link="", received=None))
            prompt.assert_called_once()
            launch.assert_not_called()

    def test_scope_and_key_release(self):
        import gui
        from win32con import VK_CONTROL, VK_SHIFT, VK_MENU
        keys = set()
        pending = SimpleQueue()
        handler = gui.shortcut_handler("scan", pending)
        down, up = False, True
        with (patch.object(gui.win32api, "GetAsyncKeyState", lambda k: 0x8000 if k in keys else 0),
              patch.object(gui.win32gui, "GetForegroundWindow", return_value=10),
              patch.object(gui.win32gui, "GetWindowText", return_value="Path of Exile 2") as title,
              patch.object(gui.win32process, "GetWindowThreadProcessId", return_value=(1, -1))):
            self.assertTrue(handler(down))
            self.assertTrue(handler(up))
            keys.update([VK_CONTROL, VK_SHIFT, VK_MENU])
            self.assertTrue(handler(down))
            self.assertTrue(handler(up))
            keys.remove(VK_MENU)
            title.return_value = "VS Code"
            self.assertTrue(handler(down))
            self.assertTrue(handler(up))
            self.assertTrue(pending.empty())
            title.return_value = "Path of Exile 2"
            self.assertFalse(handler(down))
            self.assertFalse(handler(down))
            keys.clear()
            self.assertFalse(handler(up))
            self.assertEqual(pending.get_nowait(), "scan")
            self.assertTrue(pending.empty())
            self.assertTrue(handler(down))
            self.assertTrue(handler(up))
