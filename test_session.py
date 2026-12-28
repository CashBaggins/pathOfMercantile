"""Desktop lifecycle tests. All game windows, capture and user input are simulated."""
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

if sys.platform == "win32":
    import win32event
    import session


@unittest.skipUnless(sys.platform == "win32", "Windows desktop lifecycle")
class SessionTests(unittest.TestCase):
    def setUp(self):
        self.prefix = "Local\\MercantileTest-" + uuid4().hex
        self.enterContext(patch.multiple(session, STOP=self.prefix, ASCAN=self.prefix + "-a",
                                         GOLD=self.prefix + "-g", DISPLAY=self.prefix + "-d"))
        self.enterContext(patch.dict(os.environ, POM_DESKTOP_GAME="", POM_ASCAN_STOP="", POM_ASCAN_OWNER=""))
        self.shadow = self.enterContext(patch.object(session, "start_shadow"))
        # Earlier suites may have cached handles before this test installed its own environment.
        session.scan_stop.cache_clear()
        session.scan_owner.cache_clear()
        self.addCleanup(session.scan_stop.cache_clear)
        self.addCleanup(session.scan_owner.cache_clear)

    def event(self):
        return self.enterContext(closing(win32event.CreateEvent(None, True, False, session.STOP)))

    def test_launch_before_game_and_stop_while_waiting(self):
        with (patch.object(session.win32gui, "FindWindow", return_value=0),
              patch.object(session.time, "sleep", side_effect=lambda _: session.request_stop()),
              patch.object(session, "start_pair") as launch):
            session.start()
            launch.assert_not_called()

    def test_repeat_launch_cannot_close_or_duplicate_the_first(self):
        with session.scanner_lock():
            self.assertTrue(session.running(session.ASCAN))
            with self.assertRaises(ValueError):
                with session.scanner_lock():
                    self.fail("second scanner entered")
            with self.assertRaises(SystemExit):
                session.start()
        self.assertFalse(session.running(session.ASCAN))
        event = self.event()
        with self.assertRaises(SystemExit):
            session.start()
        self.assertFalse(session.signaled(event))

    def test_one_process_even_if_window_disappears(self):
        with (patch.object(session.win32gui, "FindWindow", side_effect=[0, 42]) as find,
              patch.object(session.win32process, "GetWindowThreadProcessId", return_value=(1, 123)),
              patch.object(session.win32api, "OpenProcess", return_value=17) as opened,
              patch.object(session, "signaled", side_effect=[False, False, True])):
            game = session.Game()
            self.assertFalse(game.ended())
            self.assertFalse(game.ended())
            self.assertFalse(game.ended())
            self.assertTrue(game.ended())
        self.assertEqual(find.call_count, 2)
        opened.assert_called_once_with(session.SYNCHRONIZE, False, 123)

    def test_real_process_exit_signals_both_helpers(self):
        # Exercise actual Windows process and event handles without a game, GUI,
        # production named objects, input hooks or the laptop.
        worker = """
from pathlib import Path
import sys, session, win32event
session.STOP = sys.argv[1]
stop = session.desktop_stop()
Path(sys.argv[2]).touch()
if win32event.WaitForSingleObject(stop, 10000) != 0:
    raise SystemExit(7)
Path(sys.argv[2] + '.closed').touch()
"""
        fake_game = """
from pathlib import Path
import sys, time
deadline = time.monotonic() + 6
while not all(Path(p).exists() for p in sys.argv[1:]):
    if time.monotonic() >= deadline: sys.exit(8)
    time.sleep(.02)
sys.exit(17)
"""
        stop = self.event()
        popen = subprocess.Popen
        with tempfile.TemporaryDirectory() as temp:
            marks = [str(Path(temp) / name) for name in ("campaign_gold.py", "ascan.py", "gold_monitor.py")]
            def launch(command, **options):
                self.assertEqual(options["env"]["POM_DESKTOP_GAME"], str(source.pid))
                return popen([sys.executable, "-B", "-c", worker, session.STOP, str(Path(temp) / command[2])],
                             cwd=options["cwd"], env=options["env"], creationflags=subprocess.CREATE_NO_WINDOW)
            with (popen([sys.executable, "-B", "-c", fake_game, *marks],
                        creationflags=subprocess.CREATE_NO_WINDOW) as source,
                  patch.object(session.win32gui, "FindWindow", return_value=42),
                  patch.object(session.win32process, "GetWindowThreadProcessId", return_value=(1, source.pid)),
                  patch.object(session.subprocess, "Popen", side_effect=launch)):
                game = session.Game()
                self.assertTrue(game.attach())
                session.start_pair(game, stop)
                self.shadow.assert_called_once_with()
                self.shadow.return_value.close.assert_called_once_with()
                self.assertEqual(source.wait(), 17)
                self.assertTrue(all(Path(p + ".closed").exists() for p in marks))

    def test_failed_second_launch_keeps_first_and_display_until_game_exit(self):
        stop = self.event()
        gold, display = Mock(), Mock()
        gold.poll.return_value = display.poll.return_value = None
        gold.wait.return_value = display.wait.return_value = 0
        game = Mock(pid=20, ended=Mock(side_effect=[False]*4 + [True]))
        with (patch.object(session.subprocess, "Popen", side_effect=[gold, OSError("failed"), display]),
              patch.object(session.time, "sleep", side_effect=lambda _: self.assertFalse(session.signaled(stop)))):
            session.start_pair(game, stop)
        self.assertTrue(session.signaled(stop))
        display.wait.assert_called_once()
        gold.wait.assert_called_once()
        gold.terminate.assert_not_called()

    def test_cli_one_journal_survives_both_producer_recoveries_and_exits_last(self):
        import desktop_workers
        game = Mock(pid=42)
        game.attach.return_value = True
        game.ended.return_value = False
        journal = self.shadow.return_value
        children = {}
        launched = []

        def launch(command, **options):
            role = command[2]
            launched.append(role)
            if role == "campaign_gold.py":
                with patch.dict(os.environ, options["env"]):
                    desktop_workers.receipt("same-session")
                if launched.count(role) > 1:
                    self.assertEqual(command[-2:], ["same-session", "--recover-interrupted"])
            child = children[role] = Mock()
            child.poll.return_value = None
            child.wait.return_value = 0
            return child

        def step():
            for name, script in (("gold", "campaign_gold.py"), ("ascan", "ascan.py")):
                children[script].poll.return_value = 1
                yield
                self.assertIn(name, desktop_workers.issues())
                with patch("builtins.input", return_value="YES"):
                    session.recover(name)
                yield
                self.assertFalse(desktop_workers.issues())
            game.ended.return_value = True
            yield

        sequence = step()

        def tick(_):
            self.shadow.assert_called_once()
            journal.close.assert_not_called()
            next(sequence)

        def drained():
            for child in children.values():
                child.wait.assert_called_once()
        journal.close.side_effect = drained
        with (patch.object(session, "Game", return_value=game),
              patch.object(session.time, "sleep", side_effect=tick),
              patch.object(session.subprocess, "Popen", side_effect=launch)):
            session.start()
        journal.close.assert_called_once()
        self.assertEqual(launched, ["campaign_gold.py", "ascan.py", "gold_monitor.py",
                                    "campaign_gold.py", "ascan.py"])
        with session.desktop_session() as fresh:
            self.assertFalse(session.signaled(fresh))
            self.assertFalse(desktop_workers.issues())

    def test_resume_requires_running_game_and_forwards_id_only_to_gold(self):
        with patch.object(session.win32gui, "FindWindow", return_value=0):
            with self.assertRaises(SystemExit):
                session.start("existing")
        game = Mock(pid=20, ended=Mock(side_effect=[False, False, False, True]))
        with (patch.object(session, "Game", return_value=game),
              patch.object(session.subprocess, "Popen") as launch):
            session.start("existing")
        gold, scanner, display = launch.call_args_list
        self.assertEqual(gold.args[0][2:], ["campaign_gold.py", "--watch", "--no-overlay", "--resume-session", "existing"])
        self.assertEqual(display.args[0][2:], ["gold_monitor.py", "--owner", str(os.getpid())])
        self.assertEqual(scanner.args[0][2:], ["ascan.py", "--live"])

    def test_gui_ends_on_game_exit_or_manual_stop(self):
        import gui
        close, root = Mock(), Mock()
        with patch.object(session, "Game") as game:
            game.return_value.pid = 92
            game.return_value.ended.side_effect = [False, True]
            gui.watch_game(root, close)
            close.assert_not_called()
            root.after.call_args.args[1]()
            close.assert_called_once()
        stop = self.event()
        os.environ["POM_DESKTOP_GAME"] = "92"
        session.request_stop()
        self.assertTrue(session.signaled(stop))
        with patch.object(session, "Game"):
            gui.watch_game(root, close)
        self.assertEqual(close.call_count, 2)

    def test_laptop_share_retry_is_interruptible(self):
        import ascan
        os.environ["POM_DESKTOP_GAME"] = "92"
        event = self.event()
        def missing():
            win32event.SetEvent(event)
            raise FileNotFoundError(2, "offline", str(ascan.SHARED / "league.json"))
        with (patch.object(ascan, "check_live", side_effect=missing),
              patch.object(ascan.subprocess, "Popen") as launch):
            ascan.live()
        launch.assert_not_called()

    def test_combined_stop_persists_session_end_and_next_launch_starts_fresh(self):
        import campaign_gold as gold
        import ascan

        def first_observation(*_):
            # End the test at an observed tick. Accelerated and passive timing
            # need not use the same sleep implementation.
            session.request_stop()
            return 0

        with (tempfile.TemporaryDirectory() as temp,
              patch.object(gold, "DB", Path(temp) / "observations.sqlite3"),
              # A detached publisher would outlive this temporary profile.
              patch.object(gold.review_jobs, "launch") as publish,
              patch("merchant_capture.bridge.Bridge") as bridge,
              patch("character_history.Collector"),
              patch("inventory_hint.windows"),
              patch.object(gold, "STOP_EVENT", self.prefix + "-gold"),
              patch.object(sys, "argv", ["campaign_gold.py", "--watch", "--no-overlay"]),
              patch.object(gold, "get_settings", return_value=SimpleNamespace(client_log=Path(temp) / "missing")),
              patch.object(ascan, "league_clock"),
              patch("mss.mss"),
              patch.object(session.win32gui, "FindWindow", side_effect=first_observation)):
            os.environ["POM_DESKTOP_GAME"] = "42"
            for flag in ("1", "0"):
                os.environ["POM_INVENTORY_HINT_PILOT"] = flag
                with closing(win32event.CreateEvent(None, True, False, session.STOP)):
                    gold.main()
            with closing(sqlite3.connect(gold.DB)) as db:
                rows = db.execute("SELECT id,start,ended FROM gold_sessions").fetchall()
            self.assertEqual(len(rows), 2)
            self.assertCountEqual([call.args for call in publish.call_args_list],
                                  [(gold.DB, row[0]) for row in rows])
            self.assertEqual({call.args for call in bridge.call_args_list},
                             {(Path(temp), row[0]) for row in rows})
            self.assertEqual(bridge.return_value.start.return_value.close.call_count, 2)
            self.assertNotEqual(rows[0][0], rows[1][0])
            self.assertTrue(all(end is not None and end >= start for _, start, end in rows))

    def test_ascan_shutdown_notifies_owned_watcher_before_wait(self):
        import ascan
        worker = Mock()
        def launch(*args, **kwargs):
            self.assertEqual(kwargs["env"]["POM_ASCAN_OWNER"], str(os.getpid()))
            stop = self.enterContext(closing(win32event.OpenEvent(
                session.SYNCHRONIZE, False, kwargs["env"]["POM_ASCAN_STOP"])))
            self.assertFalse(session.signaled(stop))
            worker.wait.side_effect = lambda **opts: self.assertTrue(session.signaled(stop))
            return worker
        with (tempfile.TemporaryDirectory() as temp,
              patch.object(ascan, "PROFILE", Path(temp) / "league" / "test"),
              patch.object(ascan, "check_live"),
              patch.object(ascan.subprocess, "Popen", side_effect=launch),
              patch.object(ascan.subprocess, "run")):
            ascan.PROFILE.mkdir(parents=True)
            ascan.live()
        worker.wait.assert_called_once()
        worker.terminate.assert_not_called()

    def test_ascan_parent_exit_also_releases_waiting_worker(self):
        # No GUI or hook. The owner exits without signalling its private event.
        with subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(.25)"],
                              creationflags=subprocess.CREATE_NO_WINDOW) as owner:
            os.environ.update(POM_ASCAN_OWNER=str(owner.pid), POM_ASCAN_STOP=self.prefix)
            stop = self.event()
            self.assertTrue(session.wait_or_stop(4))
            self.assertFalse(session.signaled(stop))
            self.assertTrue(session.scan_stopping())

    def test_analysis_failure_leaves_wallet_and_only_blocks_new_scans(self):
        import ascan
        import gui
        with (tempfile.TemporaryDirectory() as temp,
              patch.object(ascan, "PROFILE", Path(temp) / "league" / "test"),
              patch.object(ascan, "check_live"),
              patch.object(ascan.subprocess, "Popen", side_effect=OSError("unavailable")),
              patch.object(ascan.subprocess, "run") as wallet):
            ascan.PROFILE.mkdir(parents=True)
            ascan.live()
            self.assertEqual(wallet.call_args.kwargs["env"]["POM_ANALYSIS_PID"], "unavailable")
        with subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(.35)"],
                              creationflags=subprocess.CREATE_NO_WINDOW) as watcher:
            os.environ["POM_ANALYSIS_PID"] = str(watcher.pid)
            self.assertFalse(session.analysis_unavailable())
            watcher.wait()
            self.assertTrue(session.analysis_unavailable())
            self.assertFalse(session.scan_stopping())
            ui = Mock(scan_process=None, editor=None, desk=Mock(spec=gui.scan_desk.Desk),
                      link="", received=None, log_request=None)
            gui.ArbitrageOverlay.trigger_scan(ui)
            ui.desk.start.assert_not_called()
            ui.scan_status.config.assert_called_once()

    def test_already_missing_scan_owner_cannot_leave_a_running_child(self):
        os.environ["POM_ASCAN_STOP"] = self.prefix
        self.assertTrue(session.scan_stopping())

    def test_no_input_to_a_relaunched_game_or_after_cancellation(self):
        import game_gui_navigator as nav
        stop = self.event()
        os.environ.update(POM_ASCAN_STOP=session.STOP, POM_DESKTOP_GAME="123")
        with (patch.object(session.win32gui, "GetForegroundWindow", return_value=1),
              patch.object(session.win32gui, "GetWindowText", return_value="Path of Exile 2"),
              patch.object(session.win32process, "GetWindowThreadProcessId", return_value=(1, 99)),
              patch.object(nav, "get_settings", return_value=SimpleNamespace(profile=True))):
            with self.assertRaises(SystemExit):
                nav.require_game_focus()
            win32event.SetEvent(stop)
            self.assertTrue(session.wait_or_stop(5))
            with self.assertRaises(SystemExit):
                nav.game_is_focused()

    def test_cancel_in_capture_releases_alt(self):
        import game_gui_navigator as nav
        with (patch.object(nav, "pyautogui") as inputs,
              patch.object(nav, "retry_action"),
              patch.object(nav, "human_like_delay", side_effect=SystemExit),
              patch.object(nav, "require_game_focus")):
            with self.assertRaises(SystemExit):
                nav.capture_market_data(1, 0, "A", "B")
            inputs.keyDown.assert_called_once_with("alt")
            inputs.keyUp.assert_called_once_with("alt")
            inputs.screenshot.assert_not_called()
