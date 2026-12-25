"""Synthetic evidence only. No live foreground, recording or user database."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

import campaign_gold
from gold_sessions import Session, iso
from grind import classify, measure
from grind_reader import FIELD, TITLE, PlayProbe, native
from monitor_data import play_states, read_board
from monitor_xp import XP
from session_review import timeline


def state(a, b, kind="map", panel=None, focus="foreground", play=None):
    return dict(a=a, b=b, kind=kind, code="MapTest" if kind == "map" else kind,
                panel=panel, focus=focus, play=play)


def change(a, b, amount, status="visible"):
    return dict(a=a, b=b, net=amount, visibility=status)


class Classification(unittest.TestCase):
    def test_brief_return_and_long_town_pause(self):
        trip = [state(0, 60), state(60, 80, "town", "stash"), state(80, 120)]
        p = measure(trip, [], [], [], None)
        self.assertEqual(p.grind.seconds, 120)
        self.assertEqual(p.seconds_by_activity["stash"], 20)
        trip[1:] = [state(60, 360, "hideout", "vendor"), state(360, 420)]
        p = measure(trip, [change(60, 67, 44)], [], [], 67)
        self.assertEqual(p.grind.seconds, 120 + 17 + 12)
        self.assertEqual(p.grind.gold, 44)
        self.assertAlmostEqual(sum(p.seconds_by_activity.values()), 420)

    def test_market_break_and_vendor_lookback(self):
        s = [state(0, 60, "town", "exchange"), state(60, 120, "town"),
             state(120, 126, "town", "vendor"), state(126, 150, "town", "market")]
        p = measure(s, [change(110, 119, 25)], [], [], 120)
        # Receipt at 119 brings the start back to 111, ending at market entry.
        self.assertEqual(p.grind.seconds, 15)
        self.assertEqual(p.seconds_by_activity["market"], 84)
        self.assertEqual(p.grind.gold, 25)
        self.assertIsNone(p.grind.gph)
        self.assertEqual(p.activity, "market")
        self.assertFalse(p.grinding)

    def test_pauses_keep_their_location(self):
        rows = [state(0, 25), state(25, 45, play="tree"), state(45, 61, play="still"),
                state(61, 70, play="paused"), state(70, 90, focus="background"),
                state(90, 100, focus="unobserved"), state(100, 140)]
        p = measure(rows, [], [], [], None)
        self.assertEqual((p.grind.seconds, p.session.seconds), (65, 140))
        self.assertEqual(p.seconds_by_activity["tree"], 20)
        self.assertEqual(p.seconds_by_activity["paused"], 9)
        self.assertEqual(p.seconds_by_activity["uncertain"], 16)
        self.assertEqual(p.share, 65 / 140)
        self.assertTrue(p.grinding)
        self.assertIsNone(p.grind.gph)
        self.assertIsNone(p.session.xph)

    def test_delayed_receipt_outage_and_spending(self):
        rows = [state(0, 60), state(60, 80, focus="background"), state(80, 120),
                state(120, 130, focus="unobserved"), state(130, 155),
                state(155, 180, "town", "market")]
        changes = [change(0, 45, 100), change(45, 90, 20, "interrupted"),
                   change(90, 140, 30, "interrupted"), change(140, 147, -50),
                   change(147, 160, 40)]
        p = measure(rows, changes, [], [], 160)
        self.assertEqual(p.delayed_gold, 20)
        self.assertEqual((p.grind.gold, p.session.gold), (120, 190))
        self.assertEqual(p.grind.gph, 120 * 3600 / 125)
        self.assertEqual(p.session.gph, 3800)

    def test_pooled_xp_and_loss(self):
        rows = [state(0, 60), state(60, 90, play="tree"), state(90, 130)]
        p = measure(rows, [], [(0, 100, 1000, 100, None)],
                    [(111, 115, -200, 4, "MapTest")], 120)
        self.assertEqual(p.grind.xph, 800 * 36)
        self.assertEqual(p.session.xph, 800 * 3600 / 130)
        self.assertEqual(p.xp_covered_seconds, 104)
        self.assertEqual(p.mixed_xp, 1000)
        self.assertTrue(p.xp_estimated)
        self.assertEqual(p.session.gph, 0)

    def test_opening_only_and_ambiguous_gold(self):
        rows = [state(0, 60), state(60, 90, "town", "exchange"), state(90, 130)]
        self.assertIsNone(measure(rows, [], [], [], 3.1, first_gold=3).session.gph)
        self.assertEqual(measure(rows, [], [], [], 4.2, first_gold=3).session.gph, 0)
        changes = [change(10, 42, 10, "interrupted"), change(45, 116, 30, "gap")]
        p = measure(rows, changes, [], [], 116)
        self.assertEqual((p.grind.gold, p.session.gold, p.delayed_gold), (0, 40, 0))

    def test_zero_span_and_corrupt_signals(self):
        raw = [dict(start=0, stop=60, area="MapTest", scene="", focus="foreground",
                    wallet_state="hidden", trace='{"play":')]
        ss = list(play_states(raw, list(timeline(raw, 0, 60)), 60))
        self.assertEqual(next(classify(ss)).activity, "uncertain")
        raw = [dict(raw[0], start=60, panel="vendor", area="Test_town", trace=None)]
        current = list(play_states(raw, [], 60))
        p = measure(current, [], [], [], None)
        self.assertEqual(p.activity, "vendor")
        self.assertIsNone(p.share)
        self.assertIsNone(measure([], [], [], [], None).grind.xph)


class Reader(unittest.TestCase):
    def test_guarded_crops_cadence_and_focus_reset(self):
        seen = []

        def capture(x, y, w, h):
            seen.append((x, y, w, h))
            return SimpleNamespace(bgra=bytes(w * h * 4))

        probe = PlayProbe()
        self.assertEqual(probe.poll(1, 1, capture), "normal")
        probe.poll(1, 1.1, capture)
        self.assertEqual(seen, [native(TITLE), native(FIELD)])
        for t in range(3, 21, 2):
            probe.poll(1, t, capture)
        self.assertEqual(probe.signal, "still")
        self.assertIsNone(probe.poll(None, 21, self.fail))
        self.assertIsNone(probe.previous)
        self.assertEqual(probe.poll(2, 22, capture), "normal")
        self.assertEqual(probe.poll(2, 24, lambda *_: None), "unavailable")

    def test_menu_features(self):
        title = np.zeros((12, 48), dtype=np.uint8)
        field = np.zeros((60, 72), dtype=np.uint8)
        title[3:9] = 225
        title[10] = 75
        probe = PlayProbe()
        self.assertEqual(probe.sample(0, title, field), "tree")
        title[:] = 0
        field[:] = 90
        field[[10, 14, 22, 28, 32, 40, 46, 50, 56]] = 30
        self.assertEqual(probe.sample(3, title, field), "paused")


class Integration(unittest.TestCase):
    def test_watch_starts_probe_and_survives_a_failed_crop(self):
        tick = 0
        context = campaign_gold.Context(Path("unused"))
        context.code, context.scene, context.level = "MapTest", "Test", 68

        def sleep(_):
            nonlocal tick
            tick += 1

        def frame(rect):
            x, y, right, bottom = rect
            size = (right - x) * (bottom - y)
            if right - x == native(TITLE)[2] and tick > 3:
                raise ValueError("synthetic probe failure")
            return SimpleNamespace(rgb=bytes([tick]) * (size * 3), bgra=bytes(size * 4))

        with (
            closing(sqlite3.connect(":memory:")) as db,
            patch.dict("os.environ", POM_DESKTOP_GAME="42", POM_INVENTORY_HINT_PILOT="0"),
            patch("session.desktop_stop", return_value=None),
            patch.multiple(
                "win32gui", FindWindow=lambda *_: 10,
                GetForegroundWindow=lambda: 20 if tick == 3 else 10,
                GetClientRect=lambda _: (0, 0, 2560, 1440),
                ClientToScreen=lambda _, pt: pt, WindowFromPoint=lambda _: 10,
            ),
            patch("win32process.GetWindowThreadProcessId", return_value=(3, 42)),
            patch("win32api.OpenProcess", return_value=77),
            patch("win32event.WaitForSingleObject", side_effect=lambda *_: 0 if tick >= 7 else 258),
            patch("mss.mss") as capture,
            patch("ascan.league_clock"),
            patch("ascan_settings.read_json", return_value={}),
            patch("capture_evidence.Evidence"),
            patch("currency_status.CurrencyFeed", return_value=None),
            patch.object(campaign_gold, "Context", return_value=context),
            patch.object(context, "poll", return_value=("MapTest", "Test", 68)),
            patch.object(campaign_gold, "time", SimpleNamespace(
                sleep=sleep, time=lambda: tick + 1, monotonic=lambda: tick + 1)),
            patch.object(campaign_gold, "read_balance", side_effect=lambda _: 100 if tick < 3 else 150),
            patch("builtins.print") as log,
        ):
            campaign_gold.initialize(db)
            session = Session(db, 0)
            capture.return_value.__enter__.return_value.grab.side_effect = frame
            campaign_gold.observe(db, session)
            rows = db.execute("SELECT focus,trace FROM gold_states ORDER BY start").fetchall()
            signals = [(focus, json.loads(raw).get("play")) for focus, raw in rows if raw]
            self.assertIn(("foreground", "normal"), signals)
            self.assertIn(("background", None), signals)
            self.assertIn("synthetic probe failure", str(log.call_args_list))
            self.assertEqual(db.execute("SELECT net FROM wallet ORDER BY rowid").fetchall(),
                             [(None,), (50,)])

    def test_persisted_trace_and_projection(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "observations.sqlite3"
            start = 1800000000
            zone = SimpleNamespace(code="MapTest", scene="Test", level=68)
            db = sqlite3.connect(path)
            try:
                campaign_gold.initialize(db)
                s = Session(db, start)
                for i in range(131):
                    t = start + i
                    trace = dict(play="tree" if 40 <= i < 60 else "normal",
                                 xp_bar=[t, i / 2] if i % 5 == 0 else None)
                    s.update(t, "foreground", "visible", zone, True, trace=trace)
                for i, net in [(0, None), (75, 500), (90, -200)]:
                    db.execute("INSERT INTO wallet VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                               (str(i), s.id, iso(start+i), 1000 if not i else 1500 if i==75 else 1300,
                                iso(start+75 if i==90 else start), net, zone.code, "Test", "map",
                                "visible", 68, "[]"))
                db.commit()
                def board(i, levels):
                    with patch("monitor_data.wealth.report", side_effect=ValueError("offline")):
                        with self.assertLogs(level="WARNING"):
                            return read_board(path, datetime.fromtimestamp(start+i, timezone.utc),
                                              {}, levels)
                b = board(130, [(start - 50, 70)])
                self.assertEqual(b.pace.session.gold, 500)
                self.assertEqual(b.periods["Session"].gold, 300)
                self.assertEqual(b.pace.grind.seconds, 110)
                self.assertEqual(b.pace.visual_seconds, 130)
                self.assertGreater(b.pace.grind.xp, 0)
                self.assertEqual(b.pace.session.xp, b.periods["Session"].xp)
                self.assertEqual(board(140, []).pace.activity, "stale")
                s.finish()
                b = board(140, [(start, 70), (start + 130, 71)])
                self.assertEqual(b.pace.session.xp, XP[71] - XP[70])
                self.assertFalse(b.pace.xp_estimated)
                self.assertEqual(b.pace.activity, "stopped")
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
