"""Synthetic recorder, local wallet, mocked painting. No windows or device access."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
from threading import Event
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import campaign_gold
from currency_status import CurrencyFeed
from desk_poll import Reader
from display_refresh import WalletRefresh
import gold_monitor as ui
from gold_sessions import iso
import monitor_data as md
from observation_snapshot import display_replay, read_snapshot
import wealth


def until(fn):
    limit = time.monotonic() + 5
    while not (answer := fn()):
        if time.monotonic() > limit:
            raise AssertionError("worker did not finish")
        time.sleep(.005)
    return answer


class DisplayTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.folder / "observations.sqlite3"
        (self.folder / "live").mkdir()
        self.wallet = self.folder / "my_currency.json"
        self.wallet.write_text(json.dumps({wealth.DIV: 2}))
        (self.folder / "league.json").write_text("{}")
        self.db = self.enterContext(closing(sqlite3.connect(self.path, timeout=.05)))
        campaign_gold.initialize(self.db)
        with self.db:
            self.db.execute("INSERT INTO gold_sessions VALUES('s',100,131,NULL,130)")
            self.db.execute("INSERT INTO wallet VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                            ("a", "s", iso(130), 250, None, None, "", "", "field", "visible", None, "[]"))
            self.state(100, 125)
            self.state(125, 131, {"xp_bar": [125, 12]})

    def state(self, start, stop, trace=None, focus="foreground", area="MapTest"):
        self.db.execute("""INSERT INTO gold_states(session,start,stop,focus,wallet_state,trace,area,scene)
                        VALUES('s',?,?,?,'visible',?,?,?)""",
                        (start, stop, focus, json.dumps(trace or {}), area, area))
        self.db.execute("UPDATE gold_sessions SET seen=? WHERE id='s'", (stop,))

    def current(self, at=131, prior=None):
        return md.read_current(self.path, datetime.fromtimestamp(at, timezone.utc), [(90, 63)], prior=prior)

    def test_current_parity_and_release_before_projection(self):
        with patch("monitor_data.read_snapshot", side_effect=AssertionError):
            def project(*args):
                with self.db:
                    self.db.execute("UPDATE gold_sessions SET seen=133")
                return original(*args)
            original = md.bar_points
            with patch.object(md, "bar_points", side_effect=project):
                current = self.current()
        self.assertEqual(current.live["seen"], 131)
        full = md.read_board(self.path, datetime.fromtimestamp(131, timezone.utc), {}, [(90, 63)])
        for key in ("latest", "live", "progress", "level", "place", "last_progress"):
            self.assertEqual(getattr(current, key), getattr(full, key), key)
        self.assertEqual(current.progress, 12)
        self.assertEqual(current.latest["balance"], 250)
        self.assertEqual(current.periods, {})

    def test_busy_recovery_focus_login_and_aging(self):
        first = self.current()
        self.db.execute("BEGIN EXCLUSIVE")
        try:
            with self.assertRaises(sqlite3.OperationalError):
                self.current()
        finally:
            self.db.rollback()
        with self.db:
            self.state(131, 132, focus="background")
            self.state(132, 133, area="New")
        recent = self.current(133, first)
        self.assertEqual(recent.place, "New")
        self.assertIsNone(recent.progress)
        self.assertEqual(recent.last_progress, (125, 12))
        with self.db:
            self.state(133, 133, {"events": [{"kind": "login"}]})
        self.assertIsNone(self.current(133, recent).last_progress)
        panel = Mock()
        ui.draw_xp(panel, first, first.progress, now=136)
        self.assertIn("LAST 11s", [call.args[2] for call in panel.text.call_args_list])

    def test_slow_copy_no_lock_and_no_budget_change_for_ordinary_callers(self):
        with self.db:
            self.db.execute("CREATE TABLE padding(blob)")
            self.db.execute("INSERT INTO padding VALUES(zeroblob(5000000))")
        clock = SimpleNamespace(monotonic=Mock(side_effect=range(100)))
        with patch("observation_snapshot.time", clock):
            with self.assertRaises(sqlite3.OperationalError), read_snapshot(self.path):
                pass
            with display_replay(), read_snapshot(self.path) as db:
                self.assertEqual(db.execute("SELECT balance FROM wallet").fetchone()[0], 250)
            with self.assertRaises(sqlite3.OperationalError), read_snapshot(self.path):
                pass

    def test_slow_history_keeps_live_values_and_isolated_session(self):
        old = md.read_board(self.path, datetime.fromtimestamp(131, timezone.utc), {}, [(90, 63)])
        with self.db:
            self.state(131, 140, {"xp_bar": [131, 20]}, area="Fresh")
            self.db.execute("UPDATE wallet SET balance=500")
        current = self.current(140)
        merged = ui.combined(current, old)
        self.assertEqual((merged.place, merged.progress, merged.latest["balance"]), ("Fresh", 20, 500))
        self.assertIs(merged.periods, old.periods)
        self.assertEqual(merged.through, 131)
        panel = Mock()
        with patch.object(ui.time, "time", return_value=140):
            ui.draw_activity(panel, merged, False)
        self.assertTrue(any(c.args[2].startswith("Stats ") for c in panel.text.call_args_list))
        with self.db:
            self.db.execute("INSERT INTO gold_sessions VALUES('new',141,141,NULL,NULL)")
        new = ui.combined(self.current(141, current), old)
        self.assertEqual(new.periods, {})
        self.assertIsNone(new.last_progress)
        self.assertIsNone(new.through)

    def test_pending_replay_does_not_block_live_read_or_accumulate(self):
        gate, entered = Event(), Event()
        def paused(reader):
            with display_replay(), read_snapshot(self.path):
                entered.set()
                gate.wait(5)
            return "complete"
        worker = Reader("History", paused, dated=True)
        self.addCleanup(worker.close)
        self.addCleanup(gate.set)
        self.assertTrue(worker.request())
        self.assertTrue(entered.wait(3))
        for _ in range(30):
            self.assertFalse(worker.request())
        with self.db:
            self.db.execute("UPDATE wallet SET balance=1234")
        self.assertEqual(self.current().latest["balance"], 1234)
        gate.set()
        until(lambda: not worker.answers.empty())
        with patch("desk_poll.time.monotonic", return_value=worker.started + 25):
            self.assertEqual(worker.take().value, "complete")
        worker.close()
        self.assertFalse(worker.request())

    def test_independent_wallet_supersedes_late_projection(self):
        refresh = WalletRefresh(self.folder)
        self.addCleanup(refresh.close)
        pause, started = Event(), Event()
        self.addCleanup(pause.set)
        original = wealth.report
        def slow(folder):
            view = original(folder)
            started.set()
            pause.wait(5)
            return view
        with patch.object(wealth, "report", side_effect=slow) as replay:
            refresh.request()
            saved = until(refresh.poll)
            self.assertTrue(started.wait(3))
            self.assertEqual(saved.mark["TotalDiv"], 2)
            self.assertNotIn("SessionEx", saved.mark)
            self.wallet.write_text(json.dumps({wealth.DIV: 3}))
            for _ in range(30):
                refresh.request(changed=True)
            until(lambda: refresh.poll().mark["TotalDiv"] == 3)
            self.assertEqual(replay.call_count, 1)
            feed = CurrencyFeed("test", buffer=bytearray(CurrencyFeed.SIZE))
            feed.publish(refresh.report, "Checked", iso(131))
            stale = md.Board(live={"id": "s"}, sampled=131,
                             wallet=dict(total=2, session="s", session_div=10))
            reading, _ = ui.currency_reading(feed.read(), stale, None)
            self.assertEqual(reading["total"], 3)
            self.assertIsNone(reading.get("session_div"))
            pause.set()
            def finished():
                self.assertEqual(refresh.poll().mark["TotalDiv"], 3)
                return not refresh.busy
            until(finished)
            self.assertEqual(replay.call_count, 2)
            self.assertEqual(refresh.report.wallet, original(self.folder).wallet)

    def test_monitor_paints_during_slow_history_and_ignores_previous_session(self):
        def panel(owner, name, rect):
            p = Mock(w=rect[2], h=rect[3])
            p.c.bbox.return_value = (50, 2, 60, 12)
            return p
        with (patch.object(ui, "Panel", side_effect=panel),
              patch.object(ui, "Milestones"), patch.object(ui, "RangeShortcut"),
              patch.object(ui, "CurrencyFeed"), patch.object(ui, "BarSampler"),
              patch.object(ui.tkfont, "families", return_value=[]),
              patch.object(ui.Monitor, "tick")):
            m = ui.Monitor(Mock(), (0, 0, 1024, 600), path=self.path)
        self.addCleanup(m.recent.close)
        self.addCleanup(m.replay.close)
        m.currency_feed.read.return_value = dict(state="Checked", session="s", total=3, valuation_at=135)
        m.levels.read.return_value = [(90, 63)]
        m.bar.poll.return_value = None
        pause, entered = Event(), Event()
        self.addCleanup(pause.set)
        first = self.current()
        def blocked(*args, **kwargs):
            entered.set()
            pause.wait(5)
            return md.Board(live=first.live, newest="s", through=131, recorded_bar=True,
                            periods={"Session": md.Row("obsolete", gold=12345)})
        def cycle():
            self.assertTrue(m.recent.request(m.path, m.levels, (), m.current))
            until(lambda: not m.recent.answers.empty())
            m.update()
        with patch.object(ui, "read_board", side_effect=blocked):
            cycle()
            self.assertTrue(entered.wait(3))
            with self.db:
                self.db.execute("UPDATE wallet SET balance=987")
                self.state(131, 136, {"xp_bar": [131, 36]}, area="Next")
            cycle()
            self.assertEqual((m.data.place, m.data.latest["balance"], m.data.last_progress),
                             ("Next", 987, (131, 36)))
            self.assertIn("987", [call.args[2] for call in m.wallet.text.call_args_list])
            self.assertIn("3.00 Div", [call.args[2] for call in m.currency.text.call_args_list])
            self.assertIn("Next", [call.args[2] for call in m.activity.text.call_args_list])
            with self.db:
                self.db.execute("INSERT INTO gold_sessions VALUES('other',140,140,NULL,NULL)")
            cycle()
            self.assertEqual(m.data.live["id"], "other")
            pause.set()
            until(lambda: not m.replay.answers.empty())
            m.next_read = time.monotonic() + 1
            m.update()
            self.assertEqual(m.data.periods, {})
            self.assertIsNone(m.data.last_progress)

    def test_saved_value_and_independent_feedback_under_exclusive_lock(self):
        refresh = WalletRefresh(self.folder)
        self.addCleanup(refresh.close)
        self.db.execute("BEGIN EXCLUSIVE")
        try:
            refresh.request()
            view = until(refresh.poll)
            self.assertEqual(view.mark["TotalDiv"], 2)
            self.assertIsNone(view.mark.get("SessionEx"))
            self.assertIsNone(view.mark.get("SessionID"))
        finally:
            self.db.rollback()
        until(lambda: (refresh.poll() and not refresh.busy))
        refresh.request()
        until(lambda: refresh.poll().mark.get("SessionID") == "s")
        until(lambda: not (refresh.poll() and refresh.busy))

    def test_no_price_and_no_synthetic_flat_performance(self):
        feed = dict(total=None, session="s", valuation_at=200, missing=["unknown"], state="Checked")
        board = md.Board(live={"id": "s"}, sampled=100, wallet={"session": "s", "total": 2, "missing": []})
        reading, prior = ui.currency_reading(feed, board, None)
        self.assertIsNone(reading.get("session_div"))
        self.assertEqual(reading["missing"], ["unknown"])
        self.assertTrue(reading.get("retained"))
        self.assertEqual(reading["total"], 2)
        p = Mock(w=1008, h=145)
        ui.draw_periods(p, board, False, ui.SHORT)
        self.assertNotIn("0.00", [call.args[2] for call in p.text.call_args_list])
