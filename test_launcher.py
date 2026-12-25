"""Offline Windows lifecycle tests. No real desktop, share, game, reader or keyboard hooks."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

if sys.platform == "win32":
    import win32api
    import win32event
    import desktop_views
    import session
    import desktop_workers
    from launcher import health, lifecycle as life, links, ui, windows


@unittest.skipUnless(sys.platform == "win32", "Windows launcher")
class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.key = "Local\\ShellTest-" + uuid4().hex
        self.enterContext(patch.multiple(session, STOP=self.key, GOLD=self.key + "-g", ASCAN=self.key + "-a",
                                         DISPLAY=self.key + "-d"))

    def test_trade_tracking_needs_a_live_journal_and_current_order_reader(self):
        from execution_shadow import folder
        path = folder(self.home) / "health.json"
        path.parent.mkdir(parents=True)
        now = datetime.now(timezone.utc)

        def check(**changes):
            report = dict(v=1, at=now.isoformat(), state="active",
                          observer_reported=now.timestamp(),
                          observer=dict(session="game", status="waiting_for_exchange"))
            path.write_text(json.dumps(report | changes))
            return health.trade_tracking(self.home, "game")

        self.assertEqual(health.trade_tracking(self.home, "game").label, "Absent")
        self.assertEqual(check().level, "ok")
        self.assertEqual(check(stopped=True).label, "Stopped")
        self.assertEqual(check(at=(now - timedelta(minutes=1)).isoformat()).label, "Stale")
        self.assertEqual(check(observer_reported=now.timestamp()-60).label, "Stale")
        self.assertEqual(check(observer=dict(session="prior", status="away")).label, "Unlinked")
        self.assertEqual(check(observer=dict(session="game", status="failed")).level, "warn")
        self.assertEqual(check(observer=dict(session="game", status="away", finished=True)).level, "warn")
        self.assertEqual(check(state="retrying").level, "warn")
        # A separate producer can recover without the combined journal reader.
        producer = self.home / "live" / "merchant" / "health.json"
        producer.parent.mkdir(parents=True)
        source = dict(state="open", gold="game", t=now.timestamp(),
                      exchange=dict(session="game", status="observing"))
        for changes, expected in (({}, "connected"), ({"gold": "old"}, "unverified"),
                                  ({"state": "closed"}, "stopped"),
                                  ({"t": now.timestamp()-61}, "stale")):
            life.save(producer, source | changes)
            stalled = check(stopped=True)
            self.assertEqual((stalled.label, stalled.level), ("Stopped", "bad"))
            self.assertIn(expected, stalled.detail)
        life.save(producer, source)
        self.assertEqual(check(observer_reported=now.timestamp()-60).label, "Stale")
        self.assertIn("connected", check(state="retrying").detail)
        self.assertIn("Waiting for exchange", check().detail)
        path.write_text("{")
        self.assertEqual(health.trade_tracking(self.home, "game").label, "Unreadable")

    def test_cli_and_single_trackers_are_never_adopted(self):
        with session.desktop_session() as stop:
            life.save(self.home / "owner.json", {"token": "old"})
            self.assertEqual(life.inspect(self.home).phase, "Separate")
            self.assertFalse(life.stop_owned("old"))
            self.assertFalse(session.signaled(stop))
        with session.scanner_lock():
            self.assertEqual(life.inspect(self.home).phase, "Separate")
        self.assertEqual(life.inspect(self.home).phase, "Idle")

    def test_duplicate_and_stale_confirmation(self):
        with session.desktop_session() as stop:
            with self.assertRaises(SystemExit):
                life.supervise(self.home)
            with closing(win32event.CreateMutex(None, False, life.marker(self.key[6:]))):
                self.assertFalse(life.stop_owned("previous"))
                self.assertFalse(session.signaled(stop))
                self.assertTrue(life.stop_owned(self.key[6:]))
                self.assertTrue(session.signaled(stop))

    def test_inventory_timing_inherits_and_preserves_explicit_choices(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertNotIn(life.PILOT, life.environment({}))
            self.assertIn("Blocked", life.pilot_status({life.PILOT: "invalid"}))
            for inherited in (None, "0", "1"):
                for saved in (None, False, True):
                    for disabled in (None, "POM_CAPTURE_EVIDENCE", "POM_INVENTORY_PROBE"):
                        env = {} if inherited is None else {life.PILOT: inherited}
                        if disabled:
                            env[disabled] = "0"
                        with self.subTest(env=env, choice=saved), patch.dict(os.environ, env, clear=True):
                            result = life.environment({} if saved is None else {"pilot": saved})
                            value = inherited if saved is None else str(int(saved))
                            self.assertEqual(result.get(life.PILOT), value)
                            expected = "Off" if value == "0" else "Blocked" if disabled else "Eligible"
                            self.assertTrue(life.pilot_status(result).startswith(expected))
                            self.assertEqual(dict(os.environ), env)

    def test_inventory_timing_cannot_claim_a_missing_or_separate_recorder(self):
        app = Mock(components={}, state=life.State("Playing", "a", "Eligible"))
        self.assertEqual(ui.App.current_timing(app), "Recorder unavailable")
        app.state = life.State("Playing", "a", "Eligible", recorder=True)
        self.assertEqual(ui.App.current_timing(app), "Eligible")
        app.components = {"gold": {"separate": True}}
        self.assertEqual(ui.App.current_timing(app), "Managed separately")

    def test_old_tray_command_cannot_launch_or_end_a_different_session(self):
        for previous, current in ((life.State("Playing", "a"), life.State("Idle")),
                                  (life.State("Idle"), life.State("Playing", "b")),
                                  (life.State("Playing", "a"), life.State("Playing", "b")),
                                  (life.State("Waiting", "a"), life.State("Playing", "a"))):
            app = Mock(state=previous, signals={}, rows={"Start Playing": Mock()})
            app.guard = lambda fn, *args: fn(*args)
            app.start_or_end = lambda *args: ui.App.start_or_end(app, *args)
            command = ui.App.tray_menu(app)[2][1]
            app.state = current
            with patch.object(life, "launch") as launch:
                command()
                launch.assert_not_called()
                app.end.assert_not_called()

    def test_hidden_supervisor_failure_is_reported_once_without_restoring_window(self):
        app = Mock(child=Mock(), quitting=None, hide_start=None, noticed={}, supervisor_error=None)
        app.child.poll.return_value = 1
        app.root.state.return_value = "withdrawn"
        app.component_updates = lambda: ui.App.component_updates(app)
        with patch.object(desktop_workers, "report", return_value={}):
            ui.App.tick(app)
            ui.App.tick(app)
        app.tray.warn.assert_called_once()
        app.restore.assert_not_called()
        app.refresh.assert_not_called()
        app.note.assert_not_called()
        self.assertIsNone(app.child)
        self.assertIn("supervisor", app.tray.update.call_args.args[0].lower())

    def test_unavailable_and_stale_archive_do_not_affect_other_checks(self):
        report = self.home / "status.json"
        self.assertEqual(health.archive(report).label, "Unknown")
        now = datetime.now(timezone.utc)
        for delta, more, label in [(0, {}, "Synced"), (0, dict(pending=1), "Pending"),
                                   (1000, {}, "Late"), (0, dict(errors={"sync":"offline"}), "Check")]:
            life.save(report, dict(finished=(now-timedelta(seconds=delta)).isoformat(), **more))
            self.assertEqual(health.archive(report).label, label)

    def test_ready_versus_pending_unavailable_and_disconnected(self):
        self.assertEqual(health.laptop(self.home/"unknown", "league").label, "Offline")
        pulse = self.home/"ocr_status.json"
        self.assertEqual(health.laptop(self.home, "league").label, "Offline")
        life.save(pulse, dict(at=time.time(), ready=True, service="w",
                               version=health.scan_protocol.PROTOCOL, league="league"))
        self.assertEqual(health.laptop(self.home, "league").label, "Ready")
        life.save(self.home/"run_state.json", dict(last_scan_id=4))
        self.assertEqual(health.laptop(self.home, "league").label, "Busy")
        self.assertEqual(health.desk_ocr({"block": "Check shared files"}).level, "bad")
        self.assertEqual(health.desk_ocr({"block": "OCR offline"}).level, "bad")
        self.assertEqual(health.desk_ocr({"progress": "Capturing"}).label, "Busy")

    def test_running_is_not_confirmation(self):
        row = dict(state="Watching", last_read=time.time(), session="active", session_ex=0, held=8, priced=8)
        self.assertEqual(health.wallet_signal(row, "active", {}).level, "ok")
        self.assertEqual(health.wallet_signal(row, "new", {}).label, "Waiting")
        self.assertEqual(health.wallet_signal(row, "", {}).label, "Unlinked")
        self.assertEqual(health.wallet_signal(row, "active", dict(audit=True)).level, "warn")
        for changes, label in [(dict(state="Reader retrying"), "Retrying"), (dict(state="Check Bag R1 C9"), "Review"),
                               (dict(state="Feed stale", heartbeat=time.monotonic()-546), "Stale"),
                               (dict(state="Away"), "Paused"), (dict(state="Audit open"), "Paused"),
                               (dict(state="No feed"), "No signal"), (dict(state="Reader offline"), "Unavailable"),
                               (dict(state="Reader stopped"), "Stopped"),
                               (dict(priced=6), "Prices"), (dict(state="ascan offline"), "No signal"),
                               (dict(estimated=True), "Estimate"), (dict(session_ex=None), "Waiting")]:
            self.assertEqual(health.wallet_signal(row | changes, "active", {}).label, label)
        self.assertEqual(health.recorder(self.home)[1], "")
        self.assertFalse((self.home/"observations.sqlite3").exists())
        with closing(sqlite3.connect(self.home/"observations.sqlite3")) as db:
            db.execute("create table gold_sessions(id text, start real, seen real, ended real, last_read real)")
            db.execute("insert into gold_sessions values('new',0,0,null,null)")
            db.commit()
            self.assertEqual(health.recorder(self.home)[0].label, "Stale")
            db.execute("update gold_sessions set seen=?", (time.time(),))
            db.commit()
            self.assertEqual(health.recorder(self.home)[1], "new")

    def test_desk_navigation_only_accepts_show_requests(self):
        league = uuid4().hex
        overlay, wallet = Mock(), Mock()
        wallet.sync = None
        overlay.editor = overlay.scan_process = None
        overlay.desk = SimpleNamespace(block="", progress="", edit=None, posting=None,
                                       attempt_key=None, awaiting_choice=False)
        views = desktop_views.DeskViews(league, wallet)
        self.addCleanup(views.buffer.close)
        views.update(overlay)
        signal = desktop_views.read(league)
        self.assertFalse(desktop_views.show(signal, "scan"))
        self.assertTrue(desktop_views.show(signal, "wallet"))
        views.update(overlay)
        wallet.deiconify.assert_called_once()
        self.assertTrue(wallet.visible)
        self.assertTrue(desktop_views.show(signal, "trades"))
        overlay.scan_process = object()
        views.update(overlay)
        self.assertFalse(desktop_views.show(desktop_views.read(league), "desk"))
        overlay.scan_process = None
        views.update(overlay)
        overlay.open_trades.assert_not_called()
        self.assertTrue(desktop_views.show(signal, "trades"))
        views.update(overlay)
        overlay.open_trades.assert_called_once()
        overlay.trigger_scan.assert_not_called()
        with patch.object(desktop_views.time, "monotonic", return_value=signal["at"]+10):
            self.assertFalse(desktop_views.read(league))

    def test_quit_requires_consent_and_rechecks_capture(self):
        app = Mock(state=life.State("Playing", "mine"), view={}, components={})
        with patch.object(ui.messagebox, "askyesno", return_value=False) as ask, patch.object(life, "stop_owned") as stop:
            ui.App.end(app, True)
            stop.assert_not_called()
            ask.return_value = True
            app.refresh.side_effect = lambda: app.view.update(capture=True)
            ui.App.end(app, True)
            stop.assert_not_called()
            app.view.clear()
            app.refresh.side_effect = None
            ui.App.end(app, True)
            stop.assert_called_once_with("mine")
            self.assertEqual(app.quitting, "mine")

    def test_launcher_view_failure_never_affects_the_desk(self):
        import gui
        desk = Mock()
        desk.views.update.side_effect = OSError("unavailable")
        gui.update_views(desk)
        self.assertIsNone(desk.views)
        gui.update_views(desk)
        desk.trigger_scan.assert_not_called()

    def test_hidden_launcher_does_not_probe_or_claim_anything(self):
        app = Mock(child=None, hide_start=None, quitting=None)
        app.root.state.return_value = "withdrawn"
        ui.App.tick(app)
        app.refresh.assert_not_called()
        app.background.assert_not_called()
        app.root.after.assert_called_once()

    def test_quit_leaves_external_owners_and_unsaved_collectors_alone(self):
        app = Mock(state=life.State("Separate"), jobs=set())
        app.collectors.active.return_value = ["Collect Maps"]
        with patch.object(ui.messagebox, "askyesno", return_value=True), patch.object(life, "stop_owned") as stop:
            ui.App.quit(app)
            app.root.quit.assert_not_called()
            app.collectors.active.return_value = []
            ui.App.quit(app)
            app.root.quit.assert_called_once()
            stop.assert_not_called()

    def test_placement_uses_trading_display(self):
        screens = [dict(Flags=i==0, Work=box, Monitor=box) for i, box in enumerate(
            [(0,0,2560,1440), (2560,0,4480,1080), (4480,0,5504,600)])]
        x, y = windows.position(screens, 757, 400)
        self.assertGreater(x, 3360)
        self.assertLess(x+757, 4480)
        self.assertGreater(y, 0)
        self.assertLess(windows.position(screens[:1], 757, 400)[0], 2560)

    def test_collector_receipts_reject_process_reuse(self):
        tools = links.Collectors(self.home)
        label = "Collect Gear"
        life.save(tools.path, {label: [os.getpid(), 1]})
        self.assertFalse(tools.active())
        life.save(tools.path, {label: [os.getpid(), links.created(os.getpid())]})
        self.assertEqual(tools.active(), [label])
        with patch.object(links, "collector_window", return_value=None), patch.object(subprocess, "Popen") as run:
            tools.open(label)
            run.assert_not_called()

    def fixture(self):
        """Copy the supervisor into a sandbox with three stub children and a fake game."""
        (self.home / "launcher").mkdir()
        for name in ("launcher/__init__.py", "launcher/lifecycle.py", "session.py", "desktop_workers.py"):
            shutil.copyfile(life.ROOT / name, self.home / name)
        # No game lookup, live names, shadow, real scripts, production profile or input.
        with (self.home / "session.py").open("a", encoding="utf8") as script:
            script.write(f"\nDISPLAY = {session.DISPLAY!r}\n")
            script.write(f"\nSTOP, GOLD, ASCAN = {session.STOP!r}, {session.GOLD!r}, {session.ASCAN!r}\n")
            script.write("""
start_shadow = lambda: None
class Game:
    pid = 42
    def attach(self):
        return Path("game").exists()
    def ended(self):
        return not self.attach()
""")
        for script in ("campaign_gold.py", "ascan.py", "gold_monitor.py"):
            (self.home / script).write_text("""
from pathlib import Path
import session, win32event, os
import sys, desktop_workers
stop = session.desktop_stop()
output = Path(__file__).with_suffix('.ticks')
name = {'ascan':session.ASCAN, 'campaign_gold':session.GOLD, 'gold_monitor':session.DISPLAY}[output.stem]
lock = win32event.CreateMutex(None, False, name)
if name == session.GOLD:
    assert "--no-overlay" in sys.argv
    desktop_workers.receipt("fixture-session")
    if "--resume-session" in sys.argv:
        assert sys.argv[-2:] == ["fixture-session", "--recover-interrupted"]
        output.with_suffix(".resumed").write_text(os.environ["POM_INVENTORY_HINT_PILOT"])
with output.open('w') as f:
    f.write(os.environ.get("POM_INVENTORY_HINT_PILOT", "-"))
    while win32event.WaitForSingleObject(stop, 25) != 0:
        if output.with_suffix('.fail').exists() and "--resume-session" not in sys.argv:
            sys.exit(1)
        f.write('.')
        f.flush()
output.with_suffix('.saved').touch()
""", encoding="utf8")

    def until(self, ready):
        deadline = time.monotonic()+10
        while not ready():
            if time.monotonic() >= deadline:
                self.fail("Fixture did not reach expected state")
            time.sleep(.035)

    def test_launcher_crash_reopen_and_game_exit(self):
        self.fixture()
        # Simulate a hard UI crash after all workers are already running.
        owner = r"""
import os, time
from pathlib import Path
from launcher import lifecycle
folder = Path.cwd()
child = lifecycle.launch(folder, {'pilot':True})
(folder/'supervisor.pid').write_text(str(child.pid))
deadline = time.monotonic()+12
while not (folder/'crash').exists() and time.monotonic()<deadline:
    if child.poll() is not None: raise SystemExit(2)
    time.sleep(.025)
os._exit(17)
"""
        game = self.home/"game"
        crash = self.home/"crash"
        ticks = [self.home/(s+".ticks") for s in ("ascan", "campaign_gold", "gold_monitor")]
        with subprocess.Popen([sys.executable, "-B", "-c", owner], cwd=self.home, creationflags=life.HIDDEN) as launcher:
            try:
                self.until(lambda: life.inspect(self.home).phase == "Waiting")
                game.touch()
                self.until(lambda: all(p.exists() and p.stat().st_size > 2 for p in ticks))
                original = life.inspect(self.home)
                self.assertEqual(original.phase, "Playing")
                self.assertTrue(original.scanner and original.recorder)
                # Releasing the session claim precedes Python's final log close.
                # Pin the fixture's actual process through teardown.
                pid = int((self.home/"supervisor.pid").read_text())
                supervisor = self.enterContext(closing(win32api.OpenProcess(session.SYNCHRONIZE, False, pid)))
                crash.touch()
                self.assertEqual(launcher.wait(8), 17)
                before = [p.stat().st_size for p in ticks]
                self.until(lambda: all(p.stat().st_size > size+3 for p, size in zip(ticks, before)))
                self.assertEqual(life.inspect(self.home), original)
                self.assertTrue(all(p.read_text().startswith("1") for p in ticks))
                game.unlink()
                self.assertEqual(win32event.WaitForSingleObject(supervisor, 8000), win32event.WAIT_OBJECT_0)
                self.assertEqual(life.inspect(self.home).phase, "Idle")
                self.assertTrue(all(p.with_suffix('.saved').exists() for p in ticks))
                self.assertFalse(life.stop_owned(original.token))
            finally:
                crash.touch()
                game.unlink(missing_ok=True)
                session.request_stop()

    def test_start_after_game_and_graceful_stop_or_cancel_wait(self):
        self.fixture()
        with patch.object(life, "ROOT", self.home):
            for phase in ("Waiting", "Playing"):
                if phase == "Playing":
                    (self.home/"game").touch()
                with life.launch(self.home, {}) as supervisor:
                    try:
                        self.until(lambda: life.inspect(self.home).phase == phase)
                        if phase == "Playing":
                            self.until(lambda: life.inspect(self.home).scanner)
                        self.assertTrue(life.stop_owned(life.inspect(self.home).token))
                        self.assertEqual(supervisor.wait(8), 0)
                    finally:
                        session.request_stop()
                self.assertEqual(life.inspect(self.home).phase, "Idle")

    def test_real_recorder_failure_and_manual_restore_keep_display_and_desk(self):
        self.fixture()
        game = self.home/"game"
        game.touch()
        ticks = [self.home/(s+".ticks") for s in ("ascan", "gold_monitor")]
        with patch.object(life, "ROOT", self.home), life.launch(self.home, {"pilot": True}) as supervisor:
            try:
                self.until(lambda: all(p.exists() and p.stat().st_size > 2 for p in ticks))
                initial = life.inspect(self.home)
                (self.home/"campaign_gold.fail").touch()
                self.until(lambda: "gold" in desktop_workers.issues())
                row = desktop_workers.issues()["gold"]
                self.assertTrue(row["failed"])
                self.assertEqual(row["reason"], "Exit 1")
                before = [p.stat().st_size for p in ticks]
                self.until(lambda: all(p.stat().st_size > n+12 for p,n in zip(ticks, before)))
                self.assertFalse(life.inspect(self.home).recorder)
                self.assertEqual(life.inspect(self.home).token, initial.token)
                self.assertFalse((self.home/"campaign_gold.resumed").exists())
                self.assertTrue(desktop_workers.request("gold", row["ticket"]))
                resumed = self.home/"campaign_gold.resumed"
                self.until(lambda: resumed.exists() and resumed.read_text() == "1")
                self.assertFalse(desktop_workers.request("gold", row["ticket"]))
                self.assertEqual(life.inspect(self.home), initial)
                self.assertFalse(any(p.with_suffix(".saved").exists() for p in ticks))
                game.unlink()
                self.assertEqual(supervisor.wait(8), 0)
                for script in ("ascan", "gold_monitor", "campaign_gold"):
                    self.assertTrue((self.home/(script+".saved")).exists())
            finally:
                game.unlink(missing_ok=True)
                session.request_stop()


if __name__ == "__main__":
    unittest.main()
