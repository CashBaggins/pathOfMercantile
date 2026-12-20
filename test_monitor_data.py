"""Accounting and render contracts for the read-only teleprompter."""
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import gold_monitor as ui
import wealth
from gold_sessions import install, iso
from monitor_data import (
    Board,
    Row,
    area_rows,
    attach_wallet,
    hourly,
    interval_rows,
    minutes,
    read_snapshot,
    total,
    xp_blocks,
)
from monitor_xp import XP, Gauge, Milestones, progress
from session_review import partition_receipts, timeline


def states(*visits):
    rows = []
    start = 0
    for area, seconds, focus in visits:
        rows.append(
            dict(
                start=start, stop=start + seconds, focus=focus, area=area, scene=area, wallet_state="visible"
            )
        )
        start += seconds
    return list(timeline(rows, 0, start))


fg, bg = "foreground", "background"


class AccountingTest(unittest.TestCase):
    def test_quick_return_and_no_town_earnings(self):
        places = states(
            ("MapCreek", 100, fg),
            ("G6_town", 40, fg),
            ("G6_town", 20, bg),
            ("MapCreek", 25, bg),
            ("MapCreek", 50, fg),
            ("G6_town", 61, fg),
            ("MapCreek", 30, fg),
            ("G6_town", 5, fg),
            ("MapCrypt", 20, fg),
            ("HideoutA", 5, fg),
            ("MapCrypt", 80, fg),
        )
        valid = dict(mixed=False, away=False, code="MapCreek", label="Field interval", net=100, panels=[])
        entries = [
            valid,
            dict(valid, code="G6_town"),
            dict(valid, away=True),
            dict(valid, mixed=True),
            dict(valid, panels=["vendor"]),
        ]
        movements = [dict(area="MapCreek", div=1), dict(area=None, div=5), dict(area="G6_town", div=3)]
        crypt, creek = area_rows(places, entries, movements, [], True)
        self.assertEqual(
            (creek.label, creek.focus, creek.bg, creek.field, creek.town), ("MapCreek", 220, 45, 180, 40)
        )
        self.assertEqual((creek.gold, creek.div), (100, 1))
        self.assertTrue(crypt.current)
        self.assertFalse(creek.provisional)
        self.assertEqual((crypt.span, crypt.town, crypt.gold, crypt.div), (100, 0, None, None))
        self.assertIsNone(total([crypt, creek], "Both").gold)

    def test_seven_distinct_most_recent_and_no_gap_bridge(self):
        places = states(
            *[(f"MapA{i}", 90, fg) for i in range(8)],
            ("MapA0", 10, fg),
            ("G1_town", 3, fg),
            ("", 1, "unobserved"),
            ("MapA0", 5, fg),
        )
        rows = area_rows(places, [], [], [], True)
        self.assertEqual(
            [r.label for r in rows], ["MapA0", "MapA7", "MapA6", "MapA5", "MapA4", "MapA3", "MapA2"]
        )
        self.assertEqual((rows[0].field, rows[0].town), (105, 0))

    def test_exclusive_boundaries_gap_and_missing(self):
        s = states(
            ("MapA", 290, fg),
            ("", 10, "unobserved"),
            ("G6_town", 240, bg),
            ("HideoutA", 60, fg),
            ("MapA", 300, fg),
        )

        def event(a, b, n):
            return dict(previous_utc=iso(a) if a is not None else None, observed_utc=iso(b), net=n)

        reads = [event(None, 20, None), event(100, 300, 70), event(350, 600, 5), event(650, 900, -1)]
        moves = [dict(t=300, div=0.125), dict(t=600, div=0.5), dict(t=900, div=0.25)]
        rows = interval_rows(s, reads, moves, 0, 900, 5)
        self.assertEqual([r.gold for r in rows], [4, 70, None])
        self.assertEqual([r.div for r in rows], [0.75, 0.125, None])
        self.assertEqual(rows[1].rates(), (None, 7.5, None))
        self.assertEqual(rows[1].rates(True)[0], 840)
        self.assertEqual((rows[1].home, rows[1].bg, rows[2].gap), (60, 240, 10))
        self.assertEqual(interval_rows(s, reads, moves, 0, 900, 5, [120])[2].div, 0)
        self.assertEqual(len(interval_rows(s, reads, [], 0, 900, 10)), 2)
        with self.assertRaises(ValueError):
            interval_rows(s, reads, [], 0, 900, 3)

    def test_duration_pooling_and_display_reconciliation(self):
        a = Row("A", focus=120, bg=60, gold=10, timed=10, div=-0.125)
        b = Row("B", focus=480, gold=10, timed=10, div=0.25)
        pooled = total([a, b], "All")
        self.assertAlmostEqual(pooled.up, 100 * 600 / 660)
        self.assertEqual(pooled.rates(), (120, 0.75, None))
        self.assertIsNone(hourly(999, 59.99))
        self.assertEqual(hourly(0, 60), 0)
        for f in range(0, 501, 3):
            r = Row("A", focus=f, bg=145, gap=31, town=f * 0.2, home=f * 0.2, unknown=f * 0.1)
            elapsed, back, gap, focused, town, home, other, field = minutes(r)
            self.assertEqual(elapsed, round(r.span / 60))
            self.assertEqual(elapsed - back - gap, focused)
            self.assertEqual(focused - town - home - other, field)

    def test_deposit_reconciliation_ledger_order_and_coverage(self):
        e = wealth.EX
        receipts = [(10, {e: 4}, None), (310, {e: 7}, {"stash": {e: 7}})]
        moves = [dict(item=e, t=190, delta=2, area="MapA", confirmed=310)]
        mark = dict(
            SessionID="s",
            SessionEx=3,
            PeriodEx={"15 min": 0},
            PeriodStarts={"15 min": 350},
            rates={e: 0.01},
            TotalDiv=0.07,
            TotalEx=7,
            Held=1,
            Priced=1,
            ChangedAt=310,
            ChangeEx=1,
        )
        view = SimpleNamespace(mark=mark, receipts=receipts, movements=moves)

        def blank():
            return Board(live=dict(id="s"), periods={"Session": Row("Session"), "15 min": Row("15 min")})

        b = blank()
        changes = attach_wallet(b, view, dict(session="previous", last_read=390), 100, 400)
        self.assertEqual(
            [(m["t"], m["div"], m["area"]) for m in changes], [(190, 0.02, "MapA"), (310, 0.01, None)]
        )
        self.assertAlmostEqual(b.wallet["session_div"], 0.03)
        self.assertEqual(b.wallet["session_ex"], 3)
        self.assertEqual(b.wallet["change_ex"], 1)
        self.assertAlmostEqual(b.wallet["change_div"], 0.01)
        self.assertIsNone(b.periods["15 min"].div)
        attach_wallet(b, view, dict(session="s", last_read=390), 100, 400)
        self.assertEqual(b.periods["15 min"].div, 0)
        self.assertNotIn("div", moves[0])
        self.assertFalse(attach_wallet(blank(), view, {}, 100, 300))
        mark["SessionEx"] = 4
        self.assertFalse(attach_wallet(b, view, {}, 100, 400))
        self.assertEqual(b.warning, "Check attribution")
        mark["SessionID"] = "previous"
        self.assertFalse(attach_wallet(blank(), view, {}, 100, 400))

    def test_unconfirmed_session_and_missing_prices_do_not_create_ex_equivalents(self):
        def project(feed):
            board = Board(live=dict(id="s"), periods={"Session": Row("Session")})
            attach_wallet(board, view, feed, 100, 400)
            return board.wallet

        mark = dict(SessionID="s", SessionEx=0, ChangeEx=5, ChangedAt=75, rates={wealth.EX: .01},
                    TotalDiv=.09, TotalEx=9, Held=1, Priced=1)
        view = SimpleNamespace(mark=mark, receipts=[(75, {wealth.EX: 9}, None)], movements=[])
        old = project({})
        self.assertIsNone(old["session_ex"])
        self.assertIsNone(old["session_div"])
        self.assertEqual(old["change_ex"], 5)  # Last change has its own clock.
        feed = dict(session="s", last_read=125)
        checked = project(feed)
        self.assertEqual((checked["session_ex"], checked["session_div"]), (0, 0))
        mark.update(SessionEx=None, ChangeEx=None)
        missing = project(feed)
        for key in ("session_div", "session_ex", "change_div", "change_ex"):
            self.assertIsNone(missing[key])
        mark["rates"] = {}
        self.assertFalse(project(feed))

    def test_exact_session_start_and_no_future_receipt(self):
        c = wealth._Changes(("s", 100, None), datetime.fromtimestamp(450, timezone.utc))
        for t, n in [(50, 10), (100, 12), (400, 17)]:
            c.observe(dict(Event="Inventory", Timestamp=iso(t), **{wealth.EX: n}))
        self.assertEqual(c.totals({wealth.EX: 17}, {wealth.EX: 1})["SessionEx"], 7)
        events = partition_receipts(c.receipts, [], 100, 300, {wealth.EX: 1})
        self.assertEqual([e["div"] for e in events], [2])

    def test_snapshot_cannot_write_or_block_the_recorder(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "test.db"
            db = sqlite3.connect(path, timeout=0.01)
            try:
                db.execute("CREATE TABLE live(n)")
                with read_snapshot(path) as snap:
                    with db:
                        db.execute("INSERT INTO live VALUES (1)")
                    self.assertEqual(snap.execute("SELECT count(*) FROM live").fetchone()[0], 0)
                    with self.assertRaises(sqlite3.OperationalError):
                        snap.execute("INSERT INTO live VALUES (2)")
            finally:
                db.close()

    def test_provisional_bar_capped_and_excluded_from_peak(self):
        p = Mock(w=761, h=211)
        b = Board(
            areas=[
                Row("Creek", focus=121, timed=50000, current=True),
                Row("Crypt", focus=150, timed=2500),
                Row("Ravine", focus=150, timed=1250),
            ]
        )
        ui.draw_detail(p, b, False, False)
        bars = [
            call
            for call in p.line.call_args_list
            if call.kwargs.get("width") == 3 and call.kwargs.get("color") != ui.FRAME
        ]
        self.assertEqual([call.args[2] - call.args[0] for call in bars], [29, 29, 14])
        self.assertNotEqual(bars[0].kwargs["color"], bars[1].kwargs["color"])


class ExperienceTest(unittest.TestCase):
    def test_one_character_incremental_tail(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "Client.txt"
            line = b"2026/12/19 12:00:00 1234 123a [INFO Client 1] : Ted (Huntress) is now level 49\n"
            path.write_bytes(line.replace(b"Ted", b"Other") + line[:-1])
            events = Milestones(path, "Ted")
            self.assertEqual(events.read(), [])
            with path.open("ab") as f:
                f.write(b"\n" + line + line.replace(b"12:00", b"12:02").replace(b"49", b"50"))
            self.assertEqual([r[1] for r in events.read()], [49, 50])
            self.assertEqual(len(events.read()), 2)

    def test_closed_thresholds_only(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE wallet(observed_utc TEXT)")
        install(db)
        db.execute("INSERT INTO gold_sessions VALUES ('s',0,600,NULL,NULL)")
        for a, b, focus, zone in [
            (0, 100, fg, "MapA"),
            (100, 200, bg, "MapA"),
            (200, 300, fg, "MapB"),
            (300, 320, "unobserved", ""),
            (320, 600, fg, "MapA"),
        ]:
            db.execute(
                "INSERT INTO gold_states(session,start,stop,focus,area) VALUES ('s',?,?,?,?)",
                (a, b, focus, zone),
            )
        levels = [(0, 60), (100, 61), (300, 62), (400, 63), (500, 65), (601, 66)]
        blocks = xp_blocks(db, levels, 700)
        self.assertEqual([b[4] for b in blocks], ["MapA", None])
        self.assertEqual([b[3] for b in blocks], [100, 100])
        self.assertEqual(blocks[1][2], XP[62] - XP[61])

    def test_rail_mask_repeat_missing_and_rollover(self):
        strip = bytearray([60] * (1040 * 21))
        for i in range(1, 20):
            strip[4160 + round(2.5 + 51.5 * i)] = 170
        for y in (12, 13):
            strip[y * 1040 + 10 : y * 1040 + 520] = bytes([210]) * 510
        self.assertEqual(progress(strip), 50)
        strip[12480 + 280] = strip[13520 + 280] = 60
        self.assertIsNone(progress(strip))
        self.assertIsNone(progress(bytes(len(strip))))
        reader = Gauge()
        self.assertIsNone(reader.update(61, 1, 51))
        self.assertEqual(reader.update(61, 3, 51), 51)
        self.assertIsNone(reader.update(61, 34, None))
        self.assertIsNone(reader.update(62, 36, 51))
