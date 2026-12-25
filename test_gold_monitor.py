import ast
import itertools
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, MagicMock

import campaign_gold as gold
import gold_monitor as monitor
from wallet_reader import read_group
from gold_monitor import change_label, scale_for, snapshot, status
from gold_sessions import Period, Session, link_legacy, periods


class PeriodWidgetTests(unittest.TestCase):
    def test_joined_seven_comma_in_187276(self):
        # Mask of just the two touching glyphs from the inventory.
        masks = [0x1ff0, 0x1ff0, 0x7e0, 0xe0, 0xc0, 0x1c0, 0x180, 0x180,
                 0x380, 0x300, 0x700, 0x602, 0xe07, 0xc07, 0xc07, 0x1806, 0xc]
        rows = [bytes(255 if bit == "1" else 0 for bit in f"{num:013b}") for num in masks]
        self.assertEqual(read_group(rows), "7,")
        self.assertIsNone(read_group(rows[:-1]))

    def test_no_blank_columns_between_wallet_characters(self):
        # Binary column masks from the 1440p wallet, one number per scanline.
        # Vary the ordering and include repeated digits. Keep the actual baselines.
        samples = {
            "0": (12, 6, [504,1020,1934,1798,3591,3591,3591,3591,3591,1543,1543,1806,926,508,48]),
            "1": (6, 6, [60, 63, 62] + [56] * 11),
            "2": (9, 6, [126,247,227,480,224,224,224,112,48,24,12,6,511,511]),
            "3": (10, 6, [252,494,454,448,448,224,112,496,448,960,960,448,448,224,120,63]),
            "4": (11, 5, [128,192,224,240,216,216,204,236,230,230,227,2047,1023,224,224,224,224]),
            "5": (9, 6, [254,254,7,7,3,63,126,240,224,480,480,224,224,112,60,31]),
            "6": (11, 4, [1008,2040,28,12,14,14,510,1023,1927,1799,1799,1806,1806,782,924,504,96]),
            "7": (9, 6, [511,511,252,224,96,112,48,48,56,24,28,12,14,6,6,3]),
            "8": (11, 4, [248,508,902,902,398,414,252,248,508,966,902,1927,775,903,462,252,48]),
            "9": (11, 6, [248,460,902,902,1799,1799,1799,1807,2046,2044,768,896,896,448,255,126,16]),
            ",": (4, 17, [4,14,14,14,6,3]),
        }
        masks = {}
        for char, (width, top, ink) in samples.items():
            rows = [0] * top + ink + [0] * (26 - top - len(ink))
            masks[char] = [bytes(255 if row & (1 << x) else 0 for x in range(width)) for row in rows]
        for amount in ("188,943", "187,276"):
            self.assertEqual(read_group([b"".join(row) for row in zip(*(masks[c] for c in amount))]), amount)
        for length in (2, 3):
            for chars in itertools.product(masks, repeat=length):
                if chars.count(",") <= 1:
                    rows = [b"".join(row) for row in zip(*(masks[ch] for ch in chars))]
                    self.assertEqual(read_group(rows), "".join(chars))

    def test_unreadable_wallet_status(self):
        now = datetime.now()
        live = dict(ended=None, seen=now.timestamp(), focus="foreground", wallet_state="unreadable")
        self.assertEqual(status(live, now), ("Unreadable", monitor.AMBER))

    def test_distinct_from_arbot_function_keys(self):
        # Read the actual bindings without importing or launching the scanner.
        tree = ast.parse(Path(__file__).with_name("gui.py").read_text(encoding="utf-8-sig"))
        bindings = [
            call.args[1] for call in ast.walk(tree)
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
            and call.func.id == "install_shortcuts"
        ]
        self.assertTrue(bindings)
        for mapping in bindings:
            keys = {ast.literal_eval(k).upper() for k in mapping.keys}
            self.assertNotIn(monitor.RANGE_KEY, keys)
            self.assertNotIn(monitor.DETAIL_KEY, keys)

    def test_net_label(self):
        self.assertEqual(monitor.net_label(Period()), "—")
        self.assertEqual(monitor.net_label(Period(readings=1)), "0")
        self.assertEqual(monitor.net_label(Period(readings=3, up=6200, down=-101)), "6,099")
        self.assertEqual(monitor.net_label(Period(readings=3, up=25, down=-1025)), "(1,000)")

    def test_toggles_redraw_cached_snapshot_without_changing_rate_basis(self):
        m = monitor.Monitor.__new__(monitor.Monitor)
        m.view, m.elapsed = monitor.SHORT, False
        m.intervals = False
        m.wallet, m.performance, m.detail = MagicMock(), MagicMock(w=1008,h=145), MagicMock(w=761,h=211)
        report = {name: monitor.Row(name) for name in monitor.SHORT + monitor.LONG}
        report["Today"].gold = -30000
        m.data = monitor.Board(periods=report)
        m.toggle_range()
        self.assertEqual(m.view, monitor.LONG)
        self.assertFalse(m.elapsed)
        labels = [a.args[2] for a in m.performance.text.call_args_list]
        self.assertIn("3 days",labels)
        self.assertIn("(30.0)",labels)
        m.wallet.text.assert_not_called()
        m.toggle_detail()
        self.assertTrue(m.intervals)
        self.assertIn("INTERVAL (MIN)", [a.args[2] for a in m.detail.text.call_args_list])
        m.toggle_time()
        m.toggle_range()
        self.assertEqual(m.view, monitor.SHORT)
        self.assertTrue(m.elapsed)
        self.assertIs(m.data.periods, report)


class GoldMonitorTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "current" / "observations.sqlite3"
        self.path.parent.mkdir()
        self.writer = sqlite3.connect(self.path)
        self.addCleanup(self.writer.close)
        gold.initialize(self.writer)
        self.ledger = gold.Ledger(self.writer)
        self.now = datetime(2026, 12, 18, 16)
        self.zone = SimpleNamespace(code="G4_town", scene="Kingsmarch", level=53)
        self.session = Session(self.writer, self.now.timestamp())
        self.ledger.segment = self.session.id

    def record(self, amount, revision=1, count=3):
        stamp = self.now.astimezone(timezone.utc).isoformat()
        with redirect_stdout(StringIO()):
            for _ in range(count):
                self.ledger.sample(amount, ("G4_town", "Kingsmarch", revision), stamp)
        self.now += timedelta(seconds=1)

    def test_open_writer_and_focus_breaks(self):
        self.assertEqual(snapshot(self.path, self.now)[0], [])
        self.record(180029)
        rows, _, periods_now = snapshot(self.path, self.now)
        self.assertEqual((len(rows), rows[0]["balance"], periods_now["Today"].changes), (1, 180029, 0))
        self.record(999, count=2)
        self.ledger.interrupt()
        self.ledger.interrupt()
        self.record(999, count=1)
        self.record(180429, 2)
        self.record(None)
        self.record(179950, 2)
        self.record(179940, 2)
        rows, _, stats = snapshot(self.path, self.now)
        day = stats["Today"]
        self.assertEqual((day.net, day.changes, day.up, day.down), (-89, 3, 400, -489))
        self.assertEqual(day.interrupted, 400)
        self.assertEqual([row["net"] for row in rows], [-10, -479, 400, None])
        self.assertEqual(change_label(rows[2]), ("Mixed areas", "Resumed"))
        self.assertEqual(change_label(rows[1]), ("Kingsmarch", "After gap"))
        self.assertEqual(change_label(rows[0]), ("Kingsmarch", "Visible"))
        self.assertEqual(stats["Session"].net, day.net)
        rows, _, stats = snapshot(self.path, self.now + timedelta(days=1))
        self.assertEqual((stats["Today"].net, stats["Today"].readings, len(rows)), (0, 0, 4))

    def test_zero_net_and_history_limit(self):
        for value in (100, 101, 102, 103, 104, 100):
            self.record(value)
        for _ in range(4):
            self.record(None)
            self.record(100)
        rows, _, stats = snapshot(self.path, self.now)
        self.assertEqual((stats["Session"].net, stats["Session"].changes, len(rows)), (0, 5, 6))
        self.assertEqual([r["net"] for r in rows], [0, -4, 1, 1, 1, 1])

    def test_both_views_cover_every_period(self):
        _, _, report = snapshot(self.path, self.now)
        self.assertEqual(set(monitor.SHORT + monitor.LONG) | {'Lifetime'}, set(report))
        self.assertEqual((monitor.SHORT[0], monitor.LONG[0]), ("Session", "Today"))
        self.assertEqual((len(monitor.SHORT), len(monitor.LONG)), (5, 5))

    def test_known_legacy_range_only(self):
        self.record(180029)
        self.ledger.reset()
        self.record(180125)
        self.ledger.reset()
        self.record(999999)
        for _ in range(2):
            link_legacy(self.writer, self.session.id, 1, 2)
        report = periods(self.writer, self.now)
        self.assertEqual(report["Session"].net, 96)
        self.assertEqual(report["League"].net, 96)
        self.assertEqual(self.writer.execute("SELECT count(net) FROM wallet").fetchone()[0], 0)

    def test_resume_preserves_linked_opening_and_last_balance(self):
        self.record(180029)
        self.ledger.reset()
        self.record(186128)
        link_legacy(self.writer, self.session.id, 1, 2)
        self.session.finish()
        restored = Session(self.writer, self.now.timestamp(), self.session.id)
        restored.update(self.now.timestamp(), "foreground", "visible", self.zone, True)
        self.ledger = gold.Ledger(self.writer, restored.id)
        self.record(187276, count=6)
        rows, live, report = snapshot(self.path, self.now)
        self.assertEqual((live["id"], live["ended"]), (self.session.id, None))
        self.assertEqual((len(rows), rows[0]["net"], rows[0]["visibility"]), (3, 1148, "interrupted"))
        self.assertEqual((report["Session"].opening, report["Session"].net), (180029, 7247))
        self.assertEqual(report["Today"].net, 7247)

    def test_cannot_resume_open_or_superseded_session(self):
        with self.assertRaises(ValueError):
            Session(self.writer, self.now.timestamp(), self.session.id)
        self.session.finish()
        Session(self.writer, self.now.timestamp() + 1).finish()
        with self.assertRaises(ValueError):
            Session(self.writer, self.now.timestamp() + 2, self.session.id)

    def test_rolling_clips_and_restart(self):
        start = self.now
        self.record(100)
        for minute in (1, 45, 80, 115, 135):
            self.now = start + timedelta(minutes=minute)
            self.record(100 + minute)
        self.now = start + timedelta(minutes=140)
        self.session.finish()
        second = Session(self.writer, self.now.timestamp())
        self.ledger.reset()
        self.ledger.segment = second.id
        self.record(9999)
        self.record(9997)
        r = periods(self.writer, self.now)
        self.assertEqual(
            [r[k].net for k in ("Session", "30 min", "1 hour", "2 hours", "League")],
            [-2, 53, 53, 132, 133],
        )
        self.assertEqual((r["30 min"].opening, r["30 min"].closing), (180, 9997))

    def test_time_coverage_and_heartbeat(self):
        t = self.now.timestamp()
        for i in range(9):
            self.session.update(
                t + i,
                "foreground" if i < 5 else "background",
                "visible" if i < 5 else "unknown",
                self.zone,
                i < 5,
            )
        self.session.update(t + 16, "foreground", "hidden", self.zone)
        self.session.update(t + 18, "foreground", "visible", self.zone, True)
        rows, live, stats = snapshot(self.path, self.now + timedelta(seconds=18))
        s = stats["Session"]
        self.assertEqual((s.foreground, s.background, s.unobserved, s.elapsed), (7, 3, 8, 18))
        self.assertEqual(s.areas, {"town": 7})
        self.assertEqual(live["last_read"], t + 18)
        self.assertEqual(status(live, self.now + timedelta(seconds=18))[0], "Reading")
        self.assertEqual(status(live, self.now + timedelta(seconds=25))[0], "No signal")
        self.session.finish()
        late = periods(self.writer, self.now + timedelta(seconds=1803))
        self.assertEqual(late["30 min"].foreground, 4)
        self.assertEqual(late["1 hour"].foreground, 7)

    def test_lifetime_sums_without_cross_league_deltas(self):
        other = self.path.parent.parent / "old" / "observations.sqlite3"
        other.parent.mkdir()
        self.record(100)
        self.record(110)
        prior = sqlite3.connect(other)
        self.addCleanup(prior.close)
        self.writer.backup(prior)
        self.record(115)
        _, _, r = snapshot(self.path, self.now)
        self.assertEqual((r["League"].net, r["Lifetime"].net), (15, 25))

    def test_reserve_scale(self):
        self.assertEqual([scale_for(n) for n in (0, 180029, 1000000, 1000001)], [1, 1, 1, 2])

    def test_uncertain_time_excluded_from_focus_rate_only(self):
        t = self.now.timestamp()
        self.record(100)
        self.record(196)
        for i in range(10, 21):
            self.session.update(t + i, "foreground", "hidden", self.zone)
        self.now = datetime.fromtimestamp(t + 20)
        p = periods(self.writer, self.now)["Session"]
        self.assertEqual((p.untimed, p.net, p.per_hour(), p.per_hour(True)), (96, 96, None, 17280))
        self.record(196)
        self.record(206)
        p = periods(self.writer, self.now)["Session"]
        self.assertEqual((p.net, p.per_hour()), (106, 3600))

    def test_local_midnight(self):
        self.now = datetime(2026, 12, 18, 23, 59, 58)
        self.record(101)
        self.record(151)
        self.record(157)
        report = periods(self.writer, self.now)
        self.assertEqual(report["Today"].net, 6)
        self.assertEqual(report["24 hours"].net, 56)

    @unittest.skipUnless(gold.os.name == "nt", "Windows watch loop")
    def test_observe_foreground_background_foreground_and_exit(self):
        # Only simulated frames. Never attach to the real game in tests.
        focus = [10]
        balances = [180029] * 3 + [None] * 2 + [180125] * 3
        tick = [0]
        grab = MagicMock()

        def fake_crop(_):
            self.assertEqual(focus[0], 10)
            return SimpleNamespace(rgb=bytes([tick[0]]) * 150 * 60 * 3)

        grab.grab.side_effect = fake_crop

        def sleep(delay):
            tick[0] += 1
            if tick[0] < len(balances):
                focus[0] = 10 if balances[tick[0]] is not None else 20

        for stub in (
            # This fixture only supplies the six wallet strips. The guarded
            # inventory path runs separately in test_inventory_probe.
            # Keep synthetic balances and blank pixels out of real capture rings.
            patch.object(gold, "PROFILE", self.path.parent),
            patch("ascan_settings.read_json", return_value={}),
            patch("capture_evidence.Evidence"),
            patch("session.desktop_stop", return_value=None),
            patch("inventory_feed.Recorder", return_value=None),
            patch("currency_status.CurrencyFeed", return_value=None),
        ):
            self.enterContext(stub)
        with (
            patch.dict("os.environ", POM_INVENTORY_PROBE="0", POM_DESKTOP_GAME="42"),
            patch("win32gui.FindWindow", return_value=10),
            patch("win32process.GetWindowThreadProcessId", return_value=(3, 42)),
            patch("win32api.OpenProcess", return_value=77),
            patch(
                "win32event.WaitForSingleObject",
                side_effect=lambda *_: 0 if tick[0] >= len(balances) else 258,
            ),
            patch("win32gui.GetForegroundWindow", side_effect=lambda: focus[0]),
            patch("win32gui.GetClientRect", return_value=(0, 0, 2560, 1440)),
            patch("win32gui.ClientToScreen", return_value=(1700, 1140)),
            patch("win32gui.WindowFromPoint", return_value=10),
            patch("mss.mss") as capture,
            patch.object(gold.time, "sleep", side_effect=sleep),
            patch.object(
                gold, "get_settings", return_value=SimpleNamespace(client_log=self.path.parent / "missing")
            ),
            patch.object(gold, "read_balance", side_effect=lambda _: balances[tick[0]]),
            patch("ascan.league_clock"),
            redirect_stdout(StringIO()),
        ):
            capture.return_value.__enter__.return_value = grab
            gold.observe(self.writer, self.session)
        self.assertEqual(grab.grab.call_count, 6)
        self.assertEqual(
            self.writer.execute("SELECT net,visibility FROM wallet ORDER BY rowid").fetchall(),
            [(None, "initial"), (96, "interrupted")],
        )


if __name__ == "__main__":
    unittest.main()
