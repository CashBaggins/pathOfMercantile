"""Synthetic replay of the empty restart and edge cases. No private gameplay data."""
import json
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import campaign_gold
import earnings_history
from gold_sessions import Session, iso, periods
import monitor_data
import session_eligibility as eligibility
import session_performance as performance
import session_review


class EligibilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.live = self.folder / "live"
        self.live.mkdir()
        self.path = self.folder / "observations.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        campaign_gold.initialize(self.db)
        self.zone = SimpleNamespace(code="", scene="(unknown)", level=None)

    def row(self, sid, a, b, *, focus="foreground", visibility="hidden",
            trace=None, area="", panel=None, closed=True):
        with self.db:
            self.db.execute("INSERT INTO gold_sessions VALUES(?,?,?,?,NULL)",
                            (sid, a, b, b if closed else None))
            self.state(sid, a, b, focus, visibility, trace, area, panel)

    def state(self, sid, a, b, focus, visibility, trace=None, area="", panel=None):
        self.db.execute("""INSERT INTO gold_states
            (session,start,stop,focus,wallet_state,trace,area,panel) VALUES(?,?,?,?,?,?,?,?)""",
            (sid, a, b, focus, visibility, json.dumps(trace) if trace else None, area, panel))

    def read(self, sid, t, net=None, balance=0):
        with self.db:
            self.db.execute("INSERT INTO wallet VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                            (sid+str(t), sid, iso(t), balance, iso(t-1) if net is not None else None,
                             net, "", "", "field", "visible", None, "[]"))

    def restart(self):
        # Dec 21 shape, clock shifted and ID removed. The first poll is unobserved.
        with self.db:
            self.db.execute("INSERT INTO gold_sessions VALUES ('restart',100,200.214,200.214,NULL)")
            self.state("restart", 100, 100.746, "unobserved", "unknown")
            self.state("restart", 100.746, 101.295, "foreground", "hidden",
                       dict(play=None, xp_bar=None, panels=True, log=True))
            self.state("restart", 101.295, 200.214, "background", "unknown", dict(log=True))

    def test_restart_diagnostic_and_defaults_are_read_only(self):
        self.row("short", 91, 92)
        self.read("short", 91)
        self.read("short", 92, 0)
        self.restart()
        original = list(self.db.iterdump())
        self.db.execute("PRAGMA query_only=ON")
        cohort = eligibility.assess(self.db)
        self.assertEqual(cohort["restart"]["status"], "empty")
        self.assertEqual(eligibility.latest(cohort), "short")
        now = datetime.fromtimestamp(201, timezone.utc)
        for period in periods(self.db, now).values():
            self.assertEqual((period.elapsed, period.foreground, period.net), (1, 1, 0))
            self.assertEqual(period.per_hour(), 0)
        self.assertEqual(periods(self.db, now, "restart")["Session"].elapsed, 0)
        self.assertEqual(session_review.review(self.db, self.folder)["id"], "short")
        path = session_review.write_review(self.db, self.folder, "restart")
        self.assertIn('"status":"empty"', path.read_text(encoding="utf8"))
        index = (self.live/"performance.html").read_text(encoding="utf8")
        self.assertIn("Excluded sessions (1)", index)
        self.assertIn("reviews/restart.html", index)
        summary = performance.report(self.db, self.folder)
        self.assertEqual((summary["count"], summary["elapsed"], summary["mean_elapsed"]), (1, 1, 1))
        self.assertEqual(summary["mean_net"], 0)
        self.assertEqual([r["id"] for r in summary["completed"]], ["short"])
        with patch("monitor_data.wealth.report", side_effect=ValueError), self.assertLogs(level="WARNING"):
            board = monitor_data.read_board(self.path, now, {}, [])
        self.assertEqual(board.live["id"], "short")
        self.assertEqual(board.periods["League"].span, 1)
        self.assertEqual(list(self.db.iterdump()), original)

    def test_empty_only_implicit_review_does_not_fall_back(self):
        self.restart()
        self.assertIsNone(session_review.review(self.db, self.folder))
        r = performance.report(self.db, self.folder)
        self.assertEqual(r["count"], 0)
        self.assertIsNone(r["mean_elapsed"])
        self.assertIsNone(r["mean_net"])
        hist = earnings_history.build(self.folder, "a", "b", [])
        self.assertFalse(hist["sessions"][0]["eligibility"]["included"])
        self.assertIsNone(hist["sessions"][0]["gold_statement"]["net"])

    def test_evidence_beats_duration_even_with_missing_channels(self):
        self.row("xp", 1, 1.1, trace=dict(xp_bar=[1, 0]))
        self.row("panel", 2, 2.2, panel="stash")
        self.row("gold", 3, 3.5)
        self.read("gold", 3)
        self.row("area", 4, 4.1, area="MapA", visibility="unreadable")
        self.row("play", 5, 5.1, trace=dict(play="normal"))
        self.row("log", 6, 6.1, trace=dict(events=[dict(kind="level")]))
        self.row("inventory", 7, 7.1)
        self.row("prices", 8, 8.1)
        self.row("check", 9, 9.1)
        self.db.execute("CREATE TABLE IF NOT EXISTS currency_checks(first_utc TEXT,confirmed_utc TEXT)")
        self.db.execute("INSERT INTO currency_checks VALUES (?,?)", (iso(9), iso(9)))
        path = self.live / "wealth_log.csv"
        path.write_text(f"Timestamp,Event\n{iso(7)},Inventory\n{iso(8)},Refresh\n")
        decisions = eligibility.assess(self.db, detailed=True)
        self.assertEqual([k for k, x in decisions.items() if not x["included"]], ["prices"])
        self.assertIn("Gold capture incomplete.", decisions["area"]["issues"])
        self.assertIn("gold", decisions["xp"]["missing"])
        self.assertFalse(eligibility.assess(self.db)["prices"]["included"])
        self.assertIsNone(performance.report(self.db, self.folder)["mean_net"])
        self.assertIsNone(periods(self.db, datetime.fromtimestamp(10, timezone.utc))["League"].per_hour())
        self.assertIsNone(session_review.review(self.db, self.folder, "gold")["history"]["rates"][0])

    def test_exchange_visit_vs_launcher_and_price_refresh_only(self):
        self.row("scan", 1, 4, panel="exchange")
        self.row("background", 5, 8, focus="background")
        (self.live / "wealth_log.csv").write_text(
            f"Timestamp,Event\n{iso(6)},Refresh\n", encoding="utf8"
        )
        summary = performance.report(self.db, self.folder)
        self.assertEqual([r["id"] for r in summary["completed"]], ["scan"])
        self.assertEqual(summary["excluded"][0]["status"], "empty")
        self.assertIsNone(summary["mean_net"])
        report = session_review.review(self.db, self.folder, "scan")
        self.assertIsNone(report["gold_coverage"]["net"])
        self.assertFalse(report["area_rates"])

    def test_gold_sightings_preserve_the_original_ledger_and_shutdown_clock(self):
        self.row("s", 1, 10)
        self.read("s", 3, balance=20)
        self.read("s", 8, 2, 22)
        for first, at, last, value in [(2, 3, 4, 20), (7, 8, 9, 22)]:
            trace = dict(gold_v1=dict(state="confirmed", n=3, first=iso(first),
                                      at=iso(at), value=value),
                         gold_window_v1=dict(last=iso(last), receipt=last+.15, run="rec"))
            self.state("s", at+2, at+2, "foreground", "visible", trace)
        report = session_review.review(self.db, self.folder, "s")
        span = report["gold_coverage"]
        self.assertEqual((span["first"], span["last"], span["net"]), (3, 8, 2))
        self.assertEqual(span["sightings"]["opening"]["first"], 2)
        self.assertEqual(span["sightings"]["closing"]["last"], 9)
        self.assertEqual(span["sightings"]["closing"]["receipt"], 9.15)
        self.assertEqual(report["readings"], [[3, 20], [8, 22]])
        self.assertEqual(span["status"], "partial")

    def test_capture_failures_do_not_prove_empty_or_zero(self):
        self.row("unreadable", 1, 2, visibility="unreadable")
        self.row("log", 3, 4, trace=dict(log=False))
        self.row("bad", 5, 6, trace=dict(xp_bar=[-999, 20]))
        self.row("failed", 7, 8, trace=dict(play="unavailable"))
        self.row("noheartbeat", 9, 10, focus="unobserved")
        self.db.execute("INSERT INTO gold_sessions VALUES ('missing',11,12,12,NULL)")
        self.assertEqual({r["status"] for r in eligibility.assess(self.db).values()}, {"unknown"})
        self.row("partial", 13, 14, visibility="unreadable", trace=dict(xp_bar=[13, 10]))
        self.assertTrue(eligibility.assess(self.db)["partial"]["included"])
        self.assertIsNone(performance.report(self.db, self.folder)["mean_net"])

    def test_interrupted_and_resumed_id_reassessed(self):
        s = Session(self.db, 10)
        s.update(11, "foreground", "hidden", self.zone)
        self.assertEqual(eligibility.assess(self.db)[s.id]["status"], "pending")
        s.finish()
        self.assertEqual(eligibility.assess(self.db)[s.id]["status"], "empty")
        again = Session(self.db, 20, resume_id=s.id)
        again.update(21, "foreground", "hidden", self.zone, trace={"play": "normal"})
        self.assertTrue(eligibility.assess(self.db)[s.id]["included"])
        provisional = performance.report(self.db, self.folder)
        self.assertEqual(provisional["count"], 0)
        self.assertEqual(provisional["open"][0]["id"], s.id)
        again.update(22, "foreground", "hidden", self.zone)
        again.finish()
        summary = performance.report(self.db, self.folder)
        self.assertEqual((summary["count"], summary["elapsed"]), (1, 12))
        self.assertIn("Interrupted observation.", summary["completed"][0]["issues"])
        self.assertIsNone(summary["completed"][0]["net"])
        self.assertEqual(periods(self.db, datetime.fromtimestamp(23, timezone.utc))["League"].unobserved, 11)

    def test_unmeasured_sessions_count_for_time_but_never_dilute_gold(self):
        self.row("measured", 1, 61)
        self.read("measured", 1)
        self.read("measured", 61, 10, 10)
        self.row("baseline", 62, 122)
        self.read("baseline", 62)
        self.row("xp", 123, 183, trace=dict(xp_bar=[123, 1]))
        p = periods(self.db, datetime.fromtimestamp(184, timezone.utc))["League"]
        self.assertEqual((p.elapsed, p.gold_elapsed, p.per_hour()), (180, 60, 600))
        summary = performance.report(self.db, self.folder)
        self.assertEqual((summary["count"], summary["measured"], summary["mean_net"]), (3, 1, 10))

    def test_rolling_window_and_no_future_activity_leak(self):
        start = 1_000_000
        self.row("earlier", start, start+200, area="MapA")
        self.row("inactive", start+200, start+1050)
        self.row("later", start+1050, start+1060)
        self.read("later", start+1058)
        before = datetime.fromtimestamp(start+1055, timezone.utc)
        after = datetime.fromtimestamp(start+1060, timezone.utc)
        self.assertEqual(periods(self.db, before)["15 min"].elapsed, 45)
        self.assertEqual(periods(self.db, after)["15 min"].elapsed, 50)
        self.assertEqual(periods(self.db, after)["League"].elapsed, 210)

    def test_late_posted_transaction_qualifies_cached_earnings_review(self):
        self.row("s", 1, 2)
        snapshot = earnings_history.collect(self.folder, "a", "b", [])
        event = dict(v=1, account="a", league="b", session="s", id="sale1",
                     kind="sale", item="Boots", units=1, currency="Exalted Orb",
                     t=1.5, amount=3, proof=["row/1"], status="clear")
        result = earnings_history.assemble([event], **snapshot)
        self.assertTrue(result["sessions"][0]["eligibility"]["included"])
        self.assertEqual(snapshot["sessions"][0]["eligibility"]["status"], "empty")

    def test_merchant_gap_and_late_evidence(self):
        self.row("s", 1, 2)
        folder = self.live / "merchant"
        folder.mkdir()
        db = sqlite3.connect(folder / "observations.sqlite3")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE producer(stream,gold_session);
            CREATE TABLE input(id,stream,t);
            CREATE TABLE fact(id,body);
            INSERT INTO producer VALUES ('s/resume','s');
            INSERT INTO input VALUES ('a','s/resume',1);
            INSERT INTO fact VALUES ('a',NULL);
        """)
        for status, frame in [
            ("empty", dict(kind="notice", rows=[])),
            ("empty", dict(kind="gap", reason="inactive or unsupported layout")),
            ("unknown", dict(kind="gap", reason="capture unavailable: ValueError")),
            ("included", dict(kind="notice", rows=[{"read": "sale"}])),
        ]:
            with db:
                db.execute("UPDATE fact SET body=?", (json.dumps(frame),))
            self.assertEqual(eligibility.assess(self.db)["s"]["status"], status)
        self.assertFalse(eligibility.assess(self.db, until=0))
