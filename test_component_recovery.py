"""Isolated Windows session claims, mock process exits and disposable ledgers."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

if sys.platform != "win32":
    raise unittest.SkipTest("Desktop lifecycle requires Windows")

import win32event
import campaign_gold
import desktop_workers as workers
from gold_sessions import Session
from launcher import health, lifecycle, ui
import session


class ComponentTests(unittest.TestCase):
    def setUp(self):
        prefix = "Local\\ComponentTest-" + uuid4().hex
        self.enterContext(patch.multiple(session, STOP=prefix, GOLD=prefix+"g",
                                         ASCAN=prefix+"a", DISPLAY=prefix+"d"))
        self.enterContext(patch.dict(os.environ, POM_INVENTORY_HINT_PILOT="1"))
        self.stop = self.enterContext(session.desktop_session())
        self.game = Mock(pid=42)
        self.game.ended.return_value = False
        self.launch = self.enterContext(patch("subprocess.Popen"))
        self.launch.side_effect = lambda *a, **kw: Mock(poll=Mock(return_value=None), wait=Mock(return_value=0))
        self.run = workers.Workers(self.game, self.stop, None)
        self.addCleanup(self.run.close)
        for role in workers.LABELS:
            self.run.start(role)

    def leave(self, role, code):
        self.run.children[role].poll.return_value = code
        self.run.poll()
        return workers.issues()[role]

    def test_both_producers_can_exit_and_manual_recovery_targets_one(self):
        monitor = self.run.children["display"]
        with patch.dict(os.environ, self.launch.call_args_list[0].kwargs["env"]):
            workers.receipt("confirmed")
        failure = self.leave("gold", 1)
        stopped = self.leave("ascan", 0)
        self.assertEqual(health.departed(failure).label, "Failed")
        self.assertEqual(health.departed(stopped).label, "Stopped")
        for _ in range(10):
            self.run.poll()
        self.assertEqual(self.launch.call_count, 3)
        self.assertFalse(session.signaled(self.stop))
        self.assertFalse(workers.request("ascan", failure["ticket"]))
        os.environ["POM_INVENTORY_HINT_PILOT"] = "0"
        self.assertTrue(workers.request("gold", failure["ticket"]))
        self.run.poll()
        self.assertFalse(workers.request("gold", failure["ticket"]))
        self.assertEqual(self.launch.call_count, 4)
        self.assertEqual(self.launch.call_args.kwargs["env"]["POM_INVENTORY_HINT_PILOT"], "1")
        self.assertEqual(self.launch.call_args.args[0][-3:],
                         ["--resume-session", "confirmed", "--recover-interrupted"])
        self.assertIs(self.run.children["display"], monitor)
        self.assertEqual(set(workers.issues()), {"ascan"})

    def test_unconfirmed_recorder_cannot_fall_back_to_fresh_session(self):
        self.run.resume_id = "requested-but-never-claimed"
        self.assertNotIn("ticket", self.leave("gold", 1))
        with self.assertRaises(SystemExit):
            session.recover("gold")
        self.assertEqual(self.launch.call_count, 3)

    def test_only_a_failed_initial_launch_can_offer_start_from_scratch(self):
        del self.run.children["gold"]
        self.launch.side_effect = OSError("unavailable")
        self.run.start("gold")
        row = workers.issues()["gold"]
        self.assertTrue(row["initial"])
        self.assertIn("ticket", row)
        self.assertFalse(session.signaled(self.stop))

    def test_separate_owner_invalidates_old_request_does_not_get_adopted(self):
        row = self.leave("ascan", 1)
        self.assertTrue(workers.request("ascan", row["ticket"]))
        with session.scanner_lock():
            self.run.poll()
            self.assertTrue(workers.report()["ascan"]["separate"])
            self.assertNotIn("ascan", workers.issues())
            self.assertFalse(workers.request("ascan", row["ticket"]))
            self.assertEqual(self.launch.call_count, 3)
        self.run.poll()
        self.assertEqual(health.departed(workers.issues()["ascan"]).label, "Unavailable")
        self.assertFalse(workers.request("ascan", row["ticket"]))
        with patch("builtins.input", return_value="no"):
            session.recover("ascan")
        self.run.poll()
        self.assertEqual(self.launch.call_count, 3)
        with patch("builtins.input", return_value="YES"):
            session.recover("ascan")
        self.run.poll()
        self.assertEqual(self.launch.call_count, 4)

    def test_game_exit_beats_queued_recovery(self):
        row = self.leave("display", 1)
        self.assertTrue(workers.request("display", row["ticket"]))
        self.game.ended.return_value = True
        self.run.poll()
        self.assertEqual(self.launch.call_count, 3)

    def test_display_keeps_independent_wallet_during_recorder_and_board_failure(self):
        import gold_monitor as monitor
        self.leave("gold", 1)
        board = Mock(live={"id": "active"}, wallet={"total": 1, "session_div": 42},
                     periods={}, warning="", recorded_bar=True)
        view = Mock(stop=self.stop, next_read=0, data=board, evidence=False,
                    full_wallet=None, error=False)
        from desk_poll import Reply
        view.current = None
        view.history = monitor.Board(live=board.live, wallet=board.wallet, recorded_bar=True)
        failed = Reply(0, None, ("OperationalError", None), "read")
        view.recent.take.return_value = view.replay.take.return_value = failed
        view.xp_points = []
        view.currency_feed.read.return_value = dict(total=7, session="active", state="Watching")
        with (patch.object(monitor, "BarSampler"),
              patch.object(monitor, "draw_wallet") as gold, patch.object(monitor, "draw_currency") as wallet,
              patch.object(monitor, "draw_statement"), patch.object(monitor, "draw_activity"),
              patch.object(monitor, "draw_detail"), patch.object(monitor, "draw_periods"),
              patch.object(monitor, "draw_xp")):
            monitor.Monitor.update(view)
            self.assertTrue(gold.call_args.args[-1]["failed"])
            self.assertEqual(wallet.call_args.args[1], view.currency_feed.read.return_value)
            self.leave("ascan", 1)
            monitor.Monitor.update(view)
            self.assertEqual(wallet.call_args.args[1]["state"], "ascan failed")
            win32event.SetEvent(self.stop)
            view.owner = None
            monitor.Monitor.tick(view)
            view.root.destroy.assert_called_once()

    def test_tray_is_passive_and_recovery_rechecks_ownership(self):
        app = Mock(components={}, noticed={}, child=None, supervisor_error=None,
                   state=lifecycle.State("Playing", "one"))
        self.leave("display", 1)
        ui.App.component_updates(app)
        ui.App.component_updates(app)
        app.tray.warn.assert_called_once()
        app.restore.assert_not_called()
        app.root.deiconify.assert_not_called()
        with patch.object(ui.messagebox, "askyesno", return_value=False) as ask:
            ui.App.recover(app, "display")
            self.run.poll()
            self.assertEqual(self.launch.call_count, 3)
            ask.return_value = True
            app.refresh.side_effect = lambda: setattr(app, "state", lifecycle.State("Playing", "two"))
            ui.App.recover(app, "display")
            self.run.poll()
            self.assertEqual(self.launch.call_count, 3)
            app.recover_buttons = {"display": Mock()}
            ui.App.recover(app, "display")
            self.run.poll()
            self.assertEqual(self.launch.call_count, 4)

    def test_cli_cannot_restore_under_shutdown(self):
        self.leave("display", 0)
        win32event.SetEvent(self.stop)
        with patch("builtins.input", return_value="YES"), self.assertRaises(SystemExit):
            session.recover("display")
        self.run.poll()
        self.assertEqual(self.launch.call_count, 3)

    def test_cli_never_certifies_a_departed_recorder_from_cached_heartbeat(self):
        self.leave("gold", 1)
        with (session.scanner_lock(), patch.object(health, "recorder") as prior,
              patch.object(health, "trade_tracking", return_value=health.Signal("Stopped")) as check,
              patch("builtins.print")):
            session.status()
            prior.assert_not_called()
            self.assertEqual(check.call_args.args[1], "")

    def test_cli_without_supervisor_or_trackers_has_no_reader(self):
        with (patch.object(session, "STOP", session.STOP + "-empty"),
              patch.object(health, "trade_tracking") as check, patch("builtins.print")):
            session.status()
            check.assert_not_called()


class RecorderTests(unittest.TestCase):
    def test_interrupted_latest_only_preserves_baseline_and_gap(self):
        with closing(sqlite3.connect(":memory:")) as db:
            campaign_gold.initialize(db)
            zone = SimpleNamespace(code="Map", scene="Zone", level=1)
            first = Session(db, 100)
            first.update(101, "foreground", "visible", zone, True)
            with self.assertRaises(ValueError):
                Session(db, 237, first.id)
            with self.assertRaises(ValueError):
                Session(db, 237, "other-id", interrupted=True)
            with self.assertRaises(ValueError):
                Session(db, 99, first.id, interrupted=True)
            resumed = Session(db, 237, first.id, interrupted=True)
            resumed.update(237, "foreground", "hidden", zone)
            resumed.finish()
            self.assertEqual(db.execute("SELECT id,start,last_read FROM gold_sessions").fetchall(),
                             [(first.id, 100, 101)])
            self.assertEqual(db.execute("SELECT stop-start FROM gold_states WHERE focus='unobserved' "
                                        "AND start>=101").fetchall(), [(136,)])
            newer = Session(db, 250)
            newer.finish()
            with self.assertRaises(ValueError):
                Session(db, 260, first.id, interrupted=True)

    def test_read_lock_is_unavailable_not_a_crash(self):
        with TemporaryDirectory() as folder:
            profile = Path(folder)
            with closing(sqlite3.connect(profile/"observations.sqlite3")) as db:
                campaign_gold.initialize(db)
                active = Session(db, time.time())
                health_file = profile / "observations.sqlite3.health.json"
                db.execute("BEGIN EXCLUSIVE")
                self.assertEqual(health.recorder(profile)[0].label, "Unverified")
                lifecycle.save(health_file, dict(v=1, at=time.time(), session=None, state="starting"))
                self.assertEqual(health.recorder(profile)[0].label, "Starting")
                lifecycle.save(health_file, dict(v=1, at=time.time()-90, session=None, state="starting"))
                self.assertEqual(health.recorder(profile)[0].label, "Unverified")
                db.rollback()
                self.assertEqual(health.recorder(profile)[1], active.id)
                for state, expected in [("buffering", "Buffering"), ("gap", "Gap"),
                                        ("memory only", "In memory"), ("ack pending", "Saving")]:
                    lifecycle.save(health_file, dict(v=1, at=time.time(), session=active.id, state=state))
                    self.assertEqual(health.recorder(profile)[0].label, expected)
                for key, stamp in (("other", time.time()), (active.id, time.time()-90)):
                    lifecycle.save(health_file, dict(v=1, at=stamp, session=key, state="gap"))
                    self.assertEqual(health.recorder(profile)[1], active.id)
                self.assertIsNone(health.last_save(profile))
                for state, expected in (("deferred", "Deferred"), ("undurable shutdown", "Check save")):
                    lifecycle.save(health_file, dict(v=1, at=time.time()-90, session=active.id, state=state))
                    self.assertEqual(health.last_save(profile).label, expected)
                    self.assertEqual(health.recorder(profile)[1], active.id)
                lifecycle.save(health_file, dict(v=1, at=time.time(), session="old", state="deferred"))
                self.assertIsNone(health.last_save(profile))
