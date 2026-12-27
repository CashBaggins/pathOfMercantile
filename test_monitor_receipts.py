"""Synthetic committed traces, fake scheduler and mocked native surfaces only."""
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import campaign_gold
from monitor_data import read_board
import monitor_receipts as ui


def event(uid="a", when=102, **changes):
    row = dict(
        id=uid,
        player="P",
        session="s",
        kind="device_copy",
        utc=datetime.fromtimestamp(when, timezone.utc).isoformat(),
        item=dict(kind="waystone", name="Twilight Spire", tier=15, text="private"),
    )
    return dict(row, **changes)


def state(*events, watch="P", stop=104):
    return dict(stop=stop, trace=json.dumps(dict(watch=watch, device_v1=events)))


LIVE = dict(id="s", start=100, ended=None)
WORK = (-1024, -200, 0, 360)
SCREEN = dict(Work=WORK, Monitor=(-1024, -200, 0, 400), Flags=0)


class Projection(unittest.TestCase):
    def test_only_committed_current_observations_reach_board(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        (folder / "live").mkdir()
        path = folder / "observations.sqlite3"
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        campaign_gold.initialize(db)
        db.execute("INSERT INTO gold_sessions VALUES ('s',100,104,NULL,NULL)")
        db.execute(
            """INSERT INTO gold_states(session,start,stop,focus,wallet_state,trace,area)
                   VALUES('s',100,104,'foreground','hidden',?,'')""",
            (state()["trace"],),
        )
        db.commit()
        db.execute("UPDATE gold_states SET trace=?", (state(event())["trace"],))
        now = datetime.fromtimestamp(104, timezone.utc)
        with patch("monitor_data.wealth.report", side_effect=ValueError), self.assertLogs(
            level="WARNING"
        ):
            self.assertFalse(read_board(path, now, {}, []).receipts[1])
            db.commit()
            scope, rows = read_board(path, now, {}, []).receipts
        self.assertEqual(scope, ("s", "P"))
        self.assertEqual(rows, [ui.Copy(("s", "P", "a"), 102, "waystone", "Twilight Spire", 15)])
        self.assertNotIn("private", repr(rows))

    def test_ignore_intent_diagnostics_wrong_scope_and_invalid_events(self):
        trace = state(
            None,
            event(kind="gap"),
            event(kind="intent"),
            event(session="old"),
            event(player="Q"),
            event(" "),
            event(utc="bad"),
            event(utc=None),
            event(when=99),
            event(when=105),
            event(item={}),
            event(item="private"),
            event(utc="2026-01-01T00:00:00"),
        )
        sources = [
            state(event(), watch="Q"),
            trace,
            dict(stop=104, trace='{"watch":"P",' '"device_probe_v1":[{"kind":"device_copy"}]}'),
        ]
        self.assertEqual(ui.saved_copies(sources, LIVE, 104), (("s", "P"), []))
        for last in [state(watch="Q"), state(watch=""), dict(stop=104, trace="{")]:
            self.assertFalse(ui.saved_copies([state(event()), last], LIVE, 104)[1])
        self.assertFalse(ui.saved_copies([state(event())], dict(LIVE, ended=104), 104)[1])

    def test_board_failure_and_cached_redraw_do_not_replay(self):
        import gold_monitor as monitor

        model = Mock(
            currency_feed=None,
            next_read=0,
            error=False,
            stop=None,
            evidence=False,
            full_wallet=None,
            xp_points=[],
        )
        board = monitor.Board(recorded_bar=True, receipts=ui.saved_copies([state(event())], LIVE, 104))
        for fn in ("statement", "activity", "detail", "periods", "wallet", "currency", "xp"):
            self.enterContext(patch.object(monitor, "draw_" + fn))
        self.enterContext(patch.object(monitor, "currency_reading", return_value=({}, None)))
        self.enterContext(patch.object(monitor, "time", monotonic=lambda: 1))
        with patch.object(monitor, "read_board", side_effect=[board, sqlite3.OperationalError()]) as read:
            monitor.Monitor.update(model)
            monitor.Monitor.update(model)
            read.assert_called_once()
            model.next_read = 0
            with self.assertLogs(level="WARNING"):
                monitor.Monitor.update(model)
            self.assertTrue(model.error)
            model.receipts.accept.assert_called_once_with(*board.receipts)

    def test_age_from_detection_and_safe_label(self):
        sources = [
            state(event(when=100)),
            state(event("b", 109, item=dict(kind="tablet", name="private\nline", tier=4)), stop=110),
        ]
        _, rows = ui.saved_copies(sources, LIVE, 110)
        self.assertEqual(rows, [ui.Copy(("s", "P", "b"), 109, "tablet", "", None)])

    def test_negative_origin_physical_pixels_and_fallback(self):
        image = ui.render([ui.Copy((), 0, "waystone", "W" * 200, 15)] * ui.PAGE)
        self.assertEqual(image.size, (544, 316))
        self.assertEqual(ui.position(SCREEN, WORK, image.size), (-784, -78))
        for invalid in [dict(Flags=1), dict(Work=(1, 0, 1024, 560)), dict(Monitor=(0, 0, 2560, 1440))]:
            self.assertIsNone(ui.position(dict(SCREEN, **invalid), WORK, image.size))
        self.assertIsNone(ui.position(SCREEN, WORK, (544, 570)))


class Burst(unittest.TestCase):
    def setUp(self):
        self.now = 101
        self.enterContext(patch.object(ui, "time", time=lambda: self.now, monotonic=lambda: self.now))
        self.layer = self.enterContext(patch.object(ui, "Layer"))
        self.root = Mock()
        self.popup = ui.Receipts(self.root, WORK)
        self.now = 104

    def feed(self, *events, watch="P"):
        self.popup.accept(*ui.saved_copies([state(*events, watch=watch, stop=self.now)], LIVE, self.now))

    def frame(self, t):
        self.now = t
        self.root.after.call_args.args[1]()

    def test_dedup_delayed_repeat_and_restart(self):
        self.feed(event("old", 100.5))
        self.layer.assert_not_called()
        self.feed(event(), event())
        self.feed(event())
        self.layer.assert_called_once()
        self.feed(event("late", 101.5))
        self.assertEqual([r.key[-1] for r in self.popup.rows], ["a", "late"])
        self.frame(106.7)
        self.assertAlmostEqual(self.layer.return_value.show.call_args.args[1], 128, delta=1)
        self.frame(107.1)
        self.assertIsNone(self.popup.timer)
        self.feed(event())
        self.assertFalse(self.popup.rows)
        self.popup = ui.Receipts(self.root, WORK)
        self.feed(event("missed", 106.9))
        self.assertFalse(self.popup.rows)
        self.now = 112
        self.feed(event("late", 102))
        self.assertFalse(self.popup.seen)

    def test_rapid_pages_and_root_exit(self):
        self.feed(*(event(str(i), 103.9) for i in range(ui.PAGE + 1)))
        self.assertEqual(len(self.popup.rows), ui.PAGE)
        self.frame(107.1)
        self.assertEqual([r.key[-1] for r in self.popup.rows], [str(ui.PAGE)])
        self.popup._destroy(SimpleNamespace(widget=object()))
        self.assertIsNotNone(self.popup.layer)
        self.popup._destroy(SimpleNamespace(widget=self.root))
        self.root.after_cancel.assert_called_once()
        self.assertEqual(self.layer.return_value.close.call_count, 2)
        self.assertFalse(self.popup.rows or self.popup.pending or self.popup.layer or self.popup.timer)

    def test_stale_queue_expires_and_session_switch_dismisses(self):
        self.feed(*(event(str(i), 101.1) for i in range(ui.PAGE + 1)))
        self.frame(107.3)
        self.assertFalse(self.popup.pending or self.popup.rows or self.popup.layer)
        self.feed(event("new", 107))
        self.assertIsNotNone(self.popup.layer)
        self.popup.accept(("next", "P"), [])
        self.assertIsNone(self.popup.layer)

    def test_scope_change_and_disconnect(self):
        self.feed(event())
        self.feed(watch="Q")
        self.assertIsNone(self.popup.layer)
        self.layer.return_value.show.return_value = False
        self.feed(event(player="Q"), watch="Q")
        self.assertFalse(self.popup.layer or self.popup.timer)
        self.assertEqual(self.layer.return_value.close.call_count, 2)

    def test_failure_does_not_retry_or_propagate(self):
        self.layer.return_value.show.side_effect = OSError("private")
        with self.assertLogs(level="WARNING") as messages:
            self.feed(event())
        self.assertNotIn("private", str(messages.output))
        self.feed(event())
        self.layer.assert_called_once()
        self.assertIsNone(self.popup.timer)


@unittest.skipUnless(sys.platform == "win32", "Windows style constants")
class Window(unittest.TestCase):
    def test_native_contract_without_launching(self):
        import win32con as c

        gui, api = Mock(), Mock()
        api.GetMonitorInfo.return_value = SCREEN
        gui.CreateCompatibleDC.return_value = 1234
        with patch.dict(sys.modules, win32gui=gui, win32api=api), patch("PIL.ImageWin.Dib"):
            layer = ui.Layer(ui.render([ui.Copy((), 0, "tablet", "Tablet", None)]))
            self.assertTrue(layer.show(WORK, 220))
            self.assertTrue(layer.show(WORK, 220))
            gui.UpdateLayeredWindow.assert_called_once()
            args = gui.CreateWindowEx.call_args.args
            flags = c.WS_EX_NOACTIVATE | c.WS_EX_TOPMOST | c.WS_EX_TRANSPARENT | c.WS_EX_LAYERED
            self.assertEqual(args[0] & flags, flags)
            self.assertTrue(args[3] & c.WS_DISABLED)
            self.assertFalse(args[3] & c.WS_VISIBLE)
            self.assertEqual(gui.SetWindowPos.call_args.args[1], c.HWND_TOPMOST)
            self.assertTrue(gui.SetWindowPos.call_args.args[-1] & c.SWP_NOACTIVATE)
            api.MonitorFromPoint.return_value = None
            self.assertFalse(layer.show(WORK, 80))
            self.assertEqual(gui.SetWindowPos.call_count, 2)
            layer.close()
            layer.close()
            gui.DestroyWindow.assert_called_once()
            gui.ReleaseDC.assert_called_once()
            gui.DeleteObject.assert_called_once()
            gui.DeleteDC.assert_called_once()
            self.assertEqual(gui.SelectObject.call_count, 2)
