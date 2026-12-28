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
from map_device import waystone_stats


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
        from desk_poll import Reply
        model.current = None
        model.recent.take.return_value = None
        model.pending_at_read = model.receipts.history.pending
        model.replay_failed = False
        model.replay.take.side_effect = [
            Reply(0, (board, model.receipts.history, model.step), None, "read"),
            None, Reply(1, None, ("OperationalError", None), "read")]
        monitor.Monitor.update(model)
        monitor.Monitor.update(model)
        self.assertIs(model.data, board)
        with self.assertLogs(level="WARNING"):
            monitor.Monitor.update(model)
        self.assertTrue(model.replay_failed)
        self.assertFalse(model.error)
        model.receipts.accept.assert_called_once_with(*board.receipts)

    def test_age_from_detection_and_safe_label(self):
        sources = [
            state(event(when=100)),
            state(event("b", 109, item=dict(kind="tablet", name="private\nline", tier=4)), stop=110),
        ]
        _, rows = ui.saved_copies(sources, LIVE, 110)
        self.assertEqual(rows, [ui.Copy(("s", "P", "b"), 109, "tablet", "", None)])

    def test_numeric_header_only_preserves_actual_zero_and_independent_fields(self):
        profile = (
            "Item Class: Waystones\nRarity: Rare\nTest\nWaystone (Tier 15)\n--------\n"
            "Monster Level: 79\nRevives Available: 0 (augmented)\n"
            "Pack Size: +12% (augmented)\nItem Rarity: 8%\nMonster Rarity: +30%\n"
            "Monster Effectiveness: -4%\nWaystone Drop Chance: +60% (augmented)\n"
            "--------\nItem Level: 81\n--------\nItem Rarity: +90%\nprivate"
        )
        item = dict(kind="waystone", name="Test", tier=15, rarity="Rare", text=profile)
        _, rows = ui.saved_copies([state(event(item=item, remaining=1))], LIVE, 104)
        (row,) = rows
        self.assertEqual(
            dict(row.stats),
            {
                "Monster Level": 79,
                "Revives Available": 0,
                "Pack Size": 12,
                "Item Rarity": 8,
                "Monster Rarity": 30,
                "Monster Effectiveness": -4,
                "Waystone Drop Chance": 60,
            },
        )
        self.assertIsNone(row.remaining)
        self.assertNotIn("private", repr(row))
        self.assertEqual(ui.render(ui.Setup().declare(rows[0])).size, (824, 221))
        self.assertIn("0 revives", ui._details(row, dict(row.stats)))

    def test_unavailable_malformed_and_conflicting_rolls(self):
        profile = (
            "Item Class: Waystone\nRarity: Magic\nSample\n--------\n"
            "Item Rarity: +5%\nItem Rarity: +9%\nMonster Level: unknown\n"
            "Pack Size: +6% extra\nRevives Available: 1\n--------\nPack Size: +14%"
        )
        item = dict(kind="waystone", text=profile, rarity="untrusted")
        _, rows = ui.saved_copies([state(event(item=item))], LIVE, 104)
        (row,) = rows
        self.assertEqual(row.stats, (("Revives Available", 1),))
        self.assertEqual(ui._details(row, dict(row.stats)), "1 revive")
        self.assertEqual(ui.render(ui.Setup().declare(rows[0])).size, (824, 133))
        self.assertFalse(waystone_stats(dict(item, text=None)))

    def test_tablet_uses_are_independent_of_waystone_bonuses(self):
        tablet = dict(
            kind="tablet",
            name="Sample Tablet",
            rarity="Magic",
            text="Item Class: Waystone\n--------\nPack Size: +10%",
        )
        for value, expected in [(1, 1), (0, 0), (10, 10), (-1, None), (True, None), (None, None)]:
            _, rows = ui.saved_copies([state(event(item=tablet, remaining=value))], LIVE, 104)
            self.assertEqual(rows[0].remaining, expected)
            self.assertFalse(rows[0].stats)
            self.assertEqual(ui.render(ui.Setup().declare(rows[0])).size, (824, 57 if expected == 0 else 149))

    def test_negative_origin_physical_pixels_and_fallback(self):
        row = ui.Copy((), 0, "waystone", "W" * 200, 15, "Rare", (("Pack Size", 22),))
        setup = ui.Setup(row,limit=3)
        for i in range(3):
            setup = setup.declare(ui.Copy((i,), 0, "tablet", "W" * 200, None, remaining=10))
        image = ui.render(setup)
        self.assertEqual(image.size, (824, 403))
        self.assertEqual(ui.position(SCREEN, WORK, image.size), (-924, -122))
        for invalid in [dict(Flags=1), dict(Work=(1, 0, 1024, 560)), dict(Monitor=(0, 0, 2560, 1440))]:
            self.assertIsNone(ui.position(dict(SCREEN, **invalid), WORK, image.size))
        self.assertIsNone(ui.position(SCREEN, WORK, (824, 570)))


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
        self.assertEqual([r.key[-1] for r in self.popup.rows], ["a"])
        self.layer.assert_called_once()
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

    def test_stats_dwell_longer_then_fade(self):
        item = dict(kind="waystone", text="Item Class: Waystones\n--------\nPack Size: +15%")
        self.feed(event(item=item))
        self.frame(107.8)
        self.assertEqual(self.layer.return_value.show.call_args.args[-1], 255)
        self.frame(108.3)
        self.assertAlmostEqual(self.layer.return_value.show.call_args.args[-1], 128, delta=1)
        self.frame(108.7)
        self.assertIsNone(self.popup.layer)

    def test_rapid_waystones_replace_each_other_and_exit(self):
        self.feed(*(event(str(i), 103 + i / 10) for i in range(5)))
        self.assertEqual([r.key[-1] for r in self.popup.rows], ["4"])
        self.feed(event("tablet", 103.7, item=dict(kind="tablet", name="Example")))
        self.assertEqual([r.key[-1] for r in self.popup.rows], ["4", "tablet"])
        self.popup._destroy(SimpleNamespace(widget=object()))
        self.assertIsNotNone(self.popup.layer)
        self.popup._destroy(SimpleNamespace(widget=self.root))
        self.assertEqual(self.root.after_cancel.call_count, 2)
        self.assertEqual(self.layer.return_value.close.call_count, 2)
        self.assertFalse(self.popup.rows or self.popup.layer or self.popup.timer)

    def test_session_switch_dismisses(self):
        self.feed(event("new", 103))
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
            layer = ui.Layer(ui.render(ui.Setup().declare(ui.Copy((), 0, "tablet", "Tablet", None))))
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
