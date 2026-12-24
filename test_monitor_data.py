"""Accounting and render contracts for the read-only teleprompter."""
import json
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
    bar_blocks,
    bar_points,
    hourly,
    interval_rows,
    minutes,
    read_snapshot,
    set_xp,
    total,
    xp_blocks,
)
from monitor_xp import XP, BarSampler, Gauge, Milestones, progress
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
    def test_closed_review_keeps_all_areas_and_uses_board_clocks(self):
        from session_review import area_performance

        spans = states(*[(f"Map{i}", 120, fg) for i in range(8)], ("Map7", 60, bg))
        for s in spans:
            s.update(kind="map", scene="Repeated name")
        moves = [dict(area="Map7", delta=1, div=1., inferred=True),
                 dict(area=None, delta=2, div=.1)]
        display = area_rows(spans, [], moves, [], False)
        review = area_performance(spans, moves, settled=True)
        self.assertEqual((len(display), len(review)), (7, 8))
        self.assertEqual(len({r["code"] for r in review}), 8)
        self.assertTrue(review[0]["partial"] and review[0]["inferred"])
        self.assertEqual((review[0]["focused_rate"], review[0]["elapsed_rate"]), (30., 20.))
        self.assertIsNone(review[-1]["div"])
        self.assertIsNone(review[-1]["focused_rate"])

    def test_quick_hideout_return_no_hub_earnings_or_town_time(self):
        places = states(
            ("MapCreek", 100, fg),
            ("HideoutA", 40, fg),
            ("HideoutA", 20, bg),
            ("MapCreek", 25, bg),
            ("MapCreek", 50, fg),
            ("HideoutA", 61, fg),
            ("MapCreek", 30, fg),
            ("HideoutA", 5, fg),
            ("MapCrypt", 20, fg),
            ("G6_town", 5, fg),
            ("MapCrypt", 80, fg),
        )
        valid = dict(mixed=False, away=False, code="MapCreek", label="Field interval", net=100, panels=[])
        entries = [
            valid,
            dict(valid, code="G6_town"),
            dict(valid, code="HideoutA"),
            dict(valid, away=True),
            dict(valid, mixed=True),
            dict(valid, panels=["vendor"]),
        ]
        movements = [dict(area="MapCreek", div=1), dict(area=None, div=5), dict(area="G6_town", div=3)]
        movements.append(dict(area="HideoutA", div=2))
        crypt, creek = area_rows(places, entries, movements, [], True, [(1, 2, 50, 0, "MapCreek")])
        self.assertEqual(
            (creek.label, creek.focus, creek.bg, creek.field, creek.home), ("MapCreek", 220, 45, 180, 40)
        )
        self.assertEqual((creek.xp_focus, creek.xp_span, creek.town, crypt.home), (220, 265, 0, 0))
        self.assertEqual((ui.AREA[2][0], ui.AREA[2][2]), ("HIDEOUT", "home"))
        self.assertEqual([c[0] for c in ui.INTERVAL[2:4]], ["TOWN", "HIDEOUT"])
        interval, = interval_rows(places, [], [], 0, places[-1]["b"], 15)
        self.assertEqual((interval.town, interval.home), (5, 106))
        self.assertEqual((creek.gold, creek.div), (100, 1))
        self.assertTrue(crypt.current)
        self.assertFalse(creek.provisional)
        self.assertEqual((crypt.span, crypt.town, crypt.gold, crypt.div), (100, 0, None, None))
        self.assertIsNone(total([crypt, creek], "Both").gold)

    def test_seven_distinct_most_recent_and_no_gap_bridge(self):
        places = states(
            *[(f"MapA{i}", 90, fg) for i in range(8)],
            ("MapA0", 10, fg),
            ("HideoutA", 3, fg),
            ("", 1, "unobserved"),
            ("MapA0", 5, fg),
        )
        rows = area_rows(places, [], [], [], True)
        self.assertEqual(
            [r.label for r in rows], ["MapA0", "MapA7", "MapA6", "MapA5", "MapA4", "MapA3", "MapA2"]
        )
        self.assertEqual((rows[0].field, rows[0].home), (105, 0))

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

    def test_gross_pairs_share_right_edges_without_comparison_bars(self):
        p = Mock(w=761, h=211)
        visits = states(("MapCreek", 300, fg), ("MapCreek", 300, bg))
        visits[-1]["scene"] = "Atlas"
        changes = [dict(mixed=False, away=False, code="MapCreek", label="Field interval",
                        net=n, panels=[]) for n in (5000, -2500)]
        moves = [dict(area="MapCreek", div=n) for n in (.015, -.04)]
        samples = [(10, 20, 2000000, 10, "MapCreek"), (30, 40, -1000000, 10, "MapCreek")]
        b = Board(areas=area_rows(visits, changes, moves, [], True, samples))
        row, = b.areas
        self.assertEqual((row.label, row.gold, row.div, row.xp), ("MapCreek", 5000, .015, 2000000))
        self.assertEqual(row.rates(), (60000, .18, 24000000))
        self.assertEqual(row.rates(True), (30000, .09, 12000000))
        ui.draw_detail(p, b, False, False)
        self.assertFalse(any(c.kwargs.get("width") == 3 for c in p.line.call_args_list))
        headers = {c.args[0]: c.args[2] for c in p.text.call_args_list if c.args[1] == 13}
        for y in (36, 193):
            cells = {headers[c.args[0]]: c.args[2] for c in p.text.call_args_list
                     if c.args[1] == y and c.args[0] in headers}
            self.assertEqual(list(cells.items())[-6:], [
                ("GOLD (K)", "5.0"), ("GPH (K)", "60"), ("DIV", "0.015"),
                ("DPH", "0.18"), ("XP (M)", "≈2.0"), ("XPH (M)", "≈24")])


class ExperienceTest(unittest.TestCase):
    def test_fractional_progress_per_area_without_a_level_up(self):
        visits = states(("MapA", 90, fg), ("MapB", 100, fg))
        reads = [(12, 10), (22, 10.4), (85, 50), (92, 55), (99, 56), (106, 56)]
        blocks = list(bar_blocks(visits, [(0, 67)], reads))
        self.assertEqual([(a, b, code) for a,b,_,_,code in blocks],
                         [(12,22,"MapA"), (92,99,"MapB"), (99,106,"MapB")])
        b, a = area_rows(visits, [], [], [], True, blocks)
        self.assertAlmostEqual(b.xp, .01*(XP[68]-XP[67]), delta=1)
        self.assertAlmostEqual(a.xp, .004*(XP[68]-XP[67]), delta=1)
        self.assertEqual(b.rates()[2], 36*b.xp)
        self.assertEqual(total([a,b],"All").rates()[2], (a.xp+b.xp)*3600/190)
        zero = Row("Zero", xp=0, xp_focus=65)
        self.assertEqual(zero.rates()[2], 0)

    def test_level_wrap_replaces_covered_delta_exactly_once(self):
        visits = states(("MapA", 130, fg))
        samples = list(bar_blocks(visits, [(0,65), (100,66)], [(95,99), (101,99), (104,1)]))
        self.assertEqual([(a,b) for a,b,*_ in samples], [(95,100), (100,104)])
        row = Row("Session")
        set_xp(row, [(0,100, XP[66]-XP[65], 100, "MapA")], samples)
        self.assertEqual(row.xp, XP[66]-XP[65]+round((XP[67]-XP[66])*.01))
        self.assertEqual(row.xp_focus,104)
        self.assertTrue(row.xp_estimated)

    def test_gross_counts_observed_penalty_recovery_once_during_complete_level(self):
        visits = states(("MapA", 130, fg))
        samples = [(10, 18, -12000, 8, "MapA"), (18, 26, 15000, 8, "MapA")]
        exact = [(0, 100, 3000000, 100, "MapA")]
        row, = area_rows(visits, [], [], exact, True, samples)
        self.assertEqual(row.xp, 3012000)
        self.assertTrue(row.xp_estimated)
        period = Row("Session")
        set_xp(period, exact, samples)
        self.assertEqual(period.xp, 3000000)
        self.assertFalse(period.xp_estimated)

    def test_no_xp_bridge_across_gaps_entry_or_missing_character_level(self):
        points = [(38, 10), (42, 20)]
        for focus in (bg, "unobserved"):
            visits = states(("MapA", 39, fg), ("MapA", 1, focus), ("MapA", 16, fg))
            self.assertFalse(list(bar_blocks(visits, [(0, 68)], points)))
        visits[1].update(focus=fg, entry=True)
        self.assertFalse(list(bar_blocks(visits, [(0,68)], points)))
        self.assertFalse(list(bar_blocks(states(("MapA", 100, fg)), [], points)))

    def test_sampler_keeps_stable_endpoints_and_drops_old_context(self):
        sampler = BarSampler()
        poll = lambda t,pct: sampler.poll("A", t, lambda: pct)
        for t, pct in [(0,5), (2,5), (4,5.1)]:
            self.assertIsNone(poll(t, pct))
        self.assertEqual(poll(6,5.2), (6,5.1))
        self.assertEqual(poll(8,5.2), (8,5.2))
        for t in range(10,16,2):
            self.assertEqual(poll(t,5.2), (8,5.2))
        self.assertEqual(poll(16,5.2), (16,5.2))
        self.assertIsNone(sampler.poll("B", 18, lambda: 5.2))
        board = Board()
        old = [(2,33)]
        self.assertEqual(bar_points([],board,old), old)
        source = [dict(start=t, trace=json.dumps(dict(xp_bar=point)))
                  for t,point in [(6,[6,5.1]),(7,[6,5.1]),(8,[8,5.2]),(9,None),(10,[10,101])]]
        self.assertEqual(bar_points(source,board,old), [(6,5.1),(8,5.2)])
        self.assertTrue(board.recorded_bar)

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
        self.assertEqual(progress(strip), 49.9)  # Centre divider hides the precise boundary.
        strip[12480 + 280] = strip[13520 + 280] = 60
        self.assertIsNone(progress(strip))
        self.assertIsNone(progress(bytes(len(strip))))
        reader = Gauge()
        self.assertIsNone(reader.update(61, 1, 51))
        self.assertEqual(reader.update(61, 3, 51), 51)
        self.assertIsNone(reader.update(61, 34, None))
        self.assertIsNone(reader.update(62, 36, 51))
