"""Replay contracts on synthetic data. No private assets or running capture."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import campaign_gold
from gold_sessions import iso
import grind
import historical_analysis
import history_enrichment as history
import history_replay as replay
import review_archive
import session_performance
import session_review


class ReplayTests(unittest.TestCase):
    def test_media_overlap_clips_pauses_and_remuxes(self):
        self.assertEqual(replay.coverage(1, 20, [(0, 5), (0, 5), (4, 7), (11, 23)]), 15)
        self.assertEqual(replay.coverage(3, 7, [(0, 2), (12, 17)]), 0)
        with self.assertRaises(ValueError):
            replay.coverage(0, 1, [(2, 1)])

    def test_split_clocks_reject_incomplete_pauses(self):
        windows = replay.segments(10, 30, [(12, 22), (32, 35)])
        self.assertEqual(replay.segments(10, 30, [(40.1, 90)]), [(10, 40, 0)])
        self.assertEqual(replay.frame_time(windows, 2), 22)
        self.assertEqual(replay.frame_time(windows, 12), 35)
        self.assertIsNone(replay.frame_time(windows, 30))
        for invalid in ([(9, 11)], [(13, None)], [(11, 13), (12, 14)]):
            with self.assertRaises(ValueError):
                replay.segments(10, 30, invalid)

    def test_locked_trials_and_abstentions(self):
        score = replay.benchmark(
            [(1, 4), (1, 4), (2, 5), (3, 0), (4, None), (6, 3)],
            {1: 3, 2: 1, 3: None, 4: 0, 5: None}, 1,
        )
        self.assertEqual(score, dict(correct=1, incorrect=1, duplicates=1, missed=1,
                                    negative=1, false_positive=1, unscored=1,
                                    trials=5, max_error=4))

    def test_only_bounded_foreground_gets_signals(self):
        s = dict(a=0, b=10, focus="foreground", code="A", entry=True)
        spans = list(replay.play_samples(
            [s, dict(s, a=10, b=14), dict(s, a=14, b=20, play="normal")],
            {1: ("tree", "A"), 9: ("paused", "A"), 12: ("still", "B")},
        ))
        self.assertEqual(sum(z["b"]-z["a"] for z in spans), 20)
        self.assertEqual([z["a"] for z in spans if z["entry"]], [0, 10, 14])
        self.assertEqual([z["play"] for z in spans], [None, "tree", None, "paused", None, None, "normal"])

    def test_only_observed_focus_and_turnaround(self):
        r = history.activity_window(10, 14, [dict(a=11, b=14, focus="foreground")],
                                    [grind.Span(10, 15, "route")], 2, 1.9, 16)
        self.assertIsNone(r["focus"])
        self.assertAlmostEqual(r["ordinary"], .1)
        self.assertEqual((r["elapsed"], r["grinding"], r["turnaround"]), (4, 5, 6))

    def test_partial_return_cancel_and_unmatched_debit(self):
        first = dict(order_id="first", give="X", take="Y", offered=10, spent=6,
                     received=12, returned=4, fee=20, credit=8)
        second = dict(first, order_id="cancel", spent=0, returned=10, fee=5, credit=0, received=0)
        totals = dict(net={"X": -6, "Y": 12}, gross=25, credits=8, net_gold=17)
        self.assertEqual(history.verified_trade([first, second], [-20, 8, -5], totals), totals["net"])
        for bad in (dict(second, returned=8), dict(second, order_id="first")):
            with self.assertRaises(ValueError):
                history.verified_trade([first, bad], [-20, 8, -5], totals)
        with self.assertRaises(ValueError):
            history.verified_trade([first, second], [-25, 8], totals)

    def test_turnover_and_deposit_keep_units_and_value(self):
        moves = [dict(item="A", delta=2, div=4), dict(item="B", delta=-1, div=-1),
                 dict(item="U", delta=1, div=None)]
        group = dict(rows=[0, 1], source="Field", evidence="bag and wallet",
                     confidence="estimated", net={"A": 2, "B": -1},
                     turnover=[dict(item="X", units=1, div=2, kind="consumed", proof="craft"),
                               dict(item="A", units=8, div=None, kind="principal", proof="order")])
        result, other = replay.settle(moves, [group])
        self.assertEqual(other, [2])
        self.assertEqual([result[0][k] for k in ("positive", "spent", "div")], [6, 3, 3])
        unpriced = dict(group, rows=[2], net={"U": 1})
        self.assertIsNone(replay.settle(moves, [unpriced])[0][0]["div"])
        for groups in ([group, group], [group, unpriced],
                       [dict(group, turnover=group["turnover"] * 2)],
                       [dict(group, rows=[0, 0])],
                       [dict(group, net={"A": 3})], [dict(group, rows=[-1])]):
            with self.assertRaises(ValueError):
                replay.settle(moves, groups)


class CompletedSession(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.sid = "b" * 32
        self.root = self.folder / "live" / "reviews"
        self.root.mkdir(parents=True)
        self.db = sqlite3.connect(self.folder / "observations.sqlite3")
        self.addCleanup(self.db.close)
        campaign_gold.initialize(self.db)
        with self.db as db:
            db.execute("insert into gold_sessions values(?,100,200,200,180)", (self.sid,))
            db.execute("""insert into gold_states(session,start,stop,focus,wallet_state,area)
                          values(?,100,200,'foreground','hidden','MapTest')""", (self.sid,))
            for t, total, change in [(102, 120, None), (119, 80, -40), (130, 100, 20), (180, 175, 75)]:
                db.execute("insert into wallet values(?,?,?,?,?,?,?,?,?,?,?,?)",
                           (str(t), self.sid, iso(t), total, iso(t-1) if change else None,
                            change, "", "", "field", "visible", None, "[]"))
        self.db.row_factory = sqlite3.Row
        self.db.execute("pragma query_only=on")
        self.base = self.review()

    def review(self):
        return session_review.review(self.db, self.folder, self.sid)

    def test_replay_keeps_the_gold_clock_but_excludes_estimated_returns(self):
        report = self.base
        lines = report["history"]["cash"]["lines"]
        cash = dict(lines=[dict(l, category="Exchange returns") if l["amount"] == 20 else l
                           for l in lines])
        corrected = dict(report, economy=dict(cash=cash))
        args = (self.db, corrected, [], [])
        normal = replay.replay_pace(*args)["session"]
        original = replay.replay_pace(*args, original=True)["session"]
        self.assertEqual(normal["gold"], 75)
        self.assertEqual(original["gold"], 95)
        self.assertEqual(normal["seconds"], original["seconds"])

    def test_progress_replaces_samples_across_capture_outage(self):
        levels = [(110, 5), (140, 6)]
        pts = [(115, 10), (120, 40), (160, 5), (170, 10)]
        args = (self.db, self.base, [], levels, pts)
        measured = replay.replay_pace(*args)
        self.assertEqual(len(measured["thresholds"]), 1)
        self.assertEqual(len(measured["partial"]), 1)
        self.assertEqual(measured["session"]["xp"], measured["progress"])
        self.assertEqual(measured["progress_seconds"], 40)
        with self.assertRaises(ValueError):
            replay.replay_pace(*args[:4], pts + [(120, 32)])
        # An elapsed threshold is still useful where the focused clock has a gap.
        self.db.execute("pragma query_only=off")
        self.db.execute("update gold_states set stop=125")
        incomplete = replay.replay_pace(*args)
        self.assertEqual(incomplete["progress"], measured["progress"])
        self.assertFalse(incomplete["thresholds"])
        self.assertNotEqual(incomplete["session"]["xp"], measured["session"]["xp"])

    def test_enriched_review_round_trip_and_stale_fallback(self):
        sid = self.sid
        actual = [dict(r) for r in self.db.execute("select * from gold_events order by seq")]
        notes = []
        for r, category in zip(actual[1:3], ["Loop fees", "Exchange returns"]):
            notes.append(dict(seq=r["seq"], event_id=r["id"], wallet_net=r["net"],
                              previous_utc=r["previous_utc"], observed_utc=r["observed_utc"],
                              balance=r["balance"], session_id=sid, basis="Settled",
                              parts={category: r["net"]}))
        pace = replay.replay_pace(self.db, self.base, [], [])
        pace["session"]["gold"] = 75
        report = dict(method="test", sources=["review"], pace=pace, media=100,
                      before=pace, div=None, ex=None, who=[], timeline=[], events=[],
                      story=[], breakdown=[])
        envelope = history.packet(self.base, notes, [], report)
        file = self.root / (sid + ".enrichment.json")
        file.write_text(json.dumps(envelope))
        projected = self.review()
        changed = projected["enrichment"]
        self.assertEqual(changed["original"], self.base["history"])
        self.assertEqual(changed["exchange"], dict(charged=40, refunded=20, net=20))
        self.assertEqual(projected["history"]["cash"]["net"], 55)
        self.assertEqual(session_performance.report(self.db, self.folder)["completed"][0]["gross"], 75)
        self.assertEqual(session_review.review(self.db, self.folder, sid, enriched=False), self.base)
        stamp = datetime.now(timezone.utc).isoformat()
        _, blob, _ = review_archive.packet("Test", sid, stamp, projected,
                                          review_archive.inputs(self.root, sid),
                                          review_archive.TEMPLATE.read_text(encoding="utf8"))
        key, parts = next(review_archive.revisions(review_archive.unpack_rows(blob)))
        files = review_archive.rebuild(review_archive.extract(key, parts))
        self.assertEqual(files["enrichment.json"], file.read_bytes())
        with self.assertRaises(ValueError):
            historical_analysis.checked_annotations(dict(session_id=sid, annotations=notes*2), actual)
        for invalid in (dict(envelope, original="changed"), dict(envelope, flows=[{}])):
            file.write_text(json.dumps(invalid))
            current = self.review()
            self.assertNotIn("enrichment", current)
            self.assertEqual(current["history"], self.base["history"])
            self.assertIn("stale", current["warnings"][-1])
