"""Offline controls using only disposable databases and synthetic observations."""
from contextlib import closing, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import campaign_gold as gold
import capture_history as history
import gold_persistence
from gold_sessions import Session, iso
from test_inventory_signals import event


def pair(seq, amount, *, name="Divine Orb", **kw):
    cells = [[i+1, 18, None, "empty", None, 0, None, None] for i in range(51)]
    if amount is None:
        cells[0][3:] = ["quantity", name, None, "digits", .97]
    elif amount:
        cells[0][3:] = ["stack", name, amount, None, .996]
    return event(seq, panel="currency", guard="Reading", held=True,
                 tab_v1={"layout": 2, "cells": cells}, **kw)


def rows(*points):
    return [dict(session="test", trace=json.dumps({"inventory_v1": [p]})) for p in points]


class Retention(unittest.TestCase):
    def test_last_observed_is_not_continuity(self):
        a, b = pair(1, 4), pair(2, 4)
        c = pair(2000, 5, opening="return", area=None, context_gap="outside bracket")
        states = rows(a, a, b, {"gap": "Watching"}, c)
        before = json.dumps(states)
        steps = history.tab_steps("test", states)
        self.assertEqual(len(steps), 2)
        x, y = (s for t, s in steps)
        self.assertEqual((x["first"]["id"], x["last"]["id"]), ("desk/1", "desk/2"))
        self.assertEqual((y["prior"]["id"], y["previous"]), ("desk/2", ["Divine Orb", 4, None]))
        self.assertEqual((y["boundary"], y["held"], y["receipt"]), ("Watching", True, c["receipt"]))
        self.assertFalse(y["first"]["area"])
        self.assertTrue(y["evidence_only"])
        self.assertEqual(before, json.dumps(states))

    def test_empty_replacement_hold_and_missing_are_distinct(self):
        stream = rows(pair(1, 3), pair(2, None), pair(3, 0), pair(4, 2, name="Chaos Orb"))
        samples = history.tab_steps("test", stream)
        self.assertEqual([p["value"] for t, p in samples], [3, None, 2])
        self.assertEqual(samples[1][1]["reason"], "digits")
        self.assertEqual(samples[2][1]["prior"]["kind"], "empty")
        self.assertIsNone(samples[2][1]["previous"])
        self.assertTrue(all(p["evidence_only"] for _, p in samples))
        runs = list(history.cell_runs("test", stream, surface="bag"))
        self.assertEqual(next(r for r in runs if r["slot"] == 0)["fact"]["count"], 5)
        self.assertEqual(next(r for r in runs if r["slot"] == 1)["fact"]["kind"], "quantity")
        self.assertIsNone(next(r for r in runs if r["slot"] == 2)["fact"]["count"])

    def test_identity_ambiguity_does_not_become_a_comparison(self):
        x = pair(2, 1)
        x["tab_v1"]["cells"][0][3:] = ["unknown", None, None, "icon", None]
        _, end = history.tab_steps("test", rows(pair(1, 4), x, pair(3, 5)))
        self.assertIsNone(end[1]["previous"])
        self.assertEqual(end[1]["prior"]["issue"], "icon")

    def test_same_level_with_changing_bag_uncertainty_is_not_a_new_tab_step(self):
        a = pair(1, 4, name="Regal Orb")
        b = pair(2, 4, name="Regal Orb", mask="."*60, items=[], reasons=[], candidates=[])
        self.assertEqual(len(history.tab_steps("test", rows(a, b))), 1)
        self.assertTrue(history.tab_steps("test", rows(a))[0][1]["bag_hold"])

    def test_conflicts_restart_and_overrun_do_not_stitch(self):
        a, b, c = pair(1, 2), pair(2, 3), pair(3, 7)
        for problem in ((dict(gap="overrun"),), (b, pair(2, 6)),
                        (dict(b, tab_v1={}),), (dict(b, receipt=None),)):
            data = rows(a, *problem, c)
            samples = history.tab_steps("test", data)
            self.assertEqual([p["value"] for t, p in samples], [2, 7])
            self.assertIsNone(samples[-1][1]["prior"])
        reboot = dict(c, id="new/1")
        self.assertIsNone(history.tab_steps("test", rows(a, reboot))[-1][1]["previous"])
        with self.assertRaises(ValueError):
            history.tab_steps("wrong session", rows(a))

    def test_malformed_and_unobserved_rows_end_the_chain(self):
        for gap in (dict(trace="{"), dict(focus="unobserved", trace=None)):
            data = rows(pair(1, 3)) + [gap] + rows(pair(2, 5))
            self.assertIsNone(history.tab_steps("test", data)[-1][1]["previous"])

    def test_explicit_legacy_edges_and_conflicts(self):
        def sight(t, v, **extra):
            return dict(gold_v1=dict(first=iso(t), at=iso(t), n=1, state="seen", value=v, **extra))
        rows = [sight(1, 310), sight(2, 330, previous=iso(1.5)),
                dict(gold_v1=dict(state="lost", reason="hidden", last=iso(2.3)))]
        a, b = history.gold_runs("test", rows)
        self.assertEqual((a["last"], b["last"], b["reason"]), (iso(1.5), iso(2.3), "hidden"))
        bad, = history.gold_runs("test", [sight(1, 310), sight(1, 312)])
        self.assertIsNone(bad["value"])
        self.assertIn("conflicting", bad["gap"])

    def test_probe_supplies_separate_evidence(self):
        view = {"inventory_probe_v1": [event()]}
        self.assertFalse(history.tab_steps("test", [view]))
        point, = history.points("test", [view], "inventory_probe_v1")
        self.assertEqual(point["event"]["mask"], event()["mask"])
        self.assertEqual(point["cells"][2]["kind"], "unknown")
        self.assertEqual(point["event"]["candidates"], event()["candidates"])


class Endpoints(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(StringIO()))
        path = Path(self.enterContext(TemporaryDirectory()))/"test.sqlite3"
        self.db = self.enterContext(closing(sqlite3.connect(path, timeout=0)))
        self.other = self.enterContext(closing(sqlite3.connect(path, timeout=0)))
        gold.initialize(self.db)
        self.session = Session(self.db, 100)
        self.addCleanup(self.release)
        self.ledger = gold.Ledger(self.db, self.session.id, recorder=self.session)
        self.sight = gold.WalletSightings()
        self.context = SimpleNamespace(code="MapExample", scene="Example", level=1)

    def release(self):
        self.other.rollback()
        if self.session.writer.spool:
            self.session.writer.spool.close()

    def snapshot(self):
        return [dict(session=s, trace=t) for s,t in self.db.execute(
            "SELECT session,trace FROM gold_states ORDER BY start")]

    def tick(self, t, value, state="visible", *, gap=False):
        if gap or state == "away":
            self.ledger.interrupt()
        stamp = iso(t) if state != "away" else None
        ok = self.ledger.sample(value, ("MapExample", "Example", 1), stamp)
        point = self.sight.observe(state, stamp, value, b"ink" if state=="unreadable" else None, 1, ok, gap)
        self.assertTrue(self.session.update(
            t+.01, "foreground" if stamp else "background", state, self.context, ok,
            trace={"gold_v1": point} if point else {}, sampled=stamp))

    def test_final_sample_does_not_advance_the_confirmation_time_or_create_a_new_row(self):
        for i in range(20):
            self.tick(101+i/10, 500)
        self.session.finish()
        rows = self.snapshot()
        self.assertEqual(sum("gold_v1" in (r["trace"] or "") for r in rows), 3)
        run, = history.gold_runs(self.session.id, rows)
        self.assertEqual((run["first"], run["at"], run["last"]), (iso(101), iso(101.2), iso(102.9)))
        self.assertEqual((run["state"], run["reason"]), ("confirmed", "shutdown"))
        self.assertEqual(self.db.execute("SELECT balance FROM wallet").fetchall(), [(500,)])

    def test_window_is_owned_by_recorder_and_traces_stay_intact(self):
        original = {"gold_v1": dict(first=iso(101), at=iso(101), state="seen", value=31, n=1),
                    "gold_window_v1": {"run": "obsolete"}, "inventory_v1": [event(1)],
                    "tag": 'test },"value":1'}
        self.session.update(101.1, "foreground", "visible", self.context, trace=original,
                            sampled=iso(101))
        self.session.retain_arrivals("inventory_v1", [event(2, utc=iso(101.2))], cutoff=101.3)
        self.session.finish()
        text = self.snapshot()[-1]["trace"]
        self.assertEqual(text.count('"gold_window_v1"'), 1)
        trace = json.loads(text)
        self.assertEqual(trace["gold_window_v1"]["run"], self.session.writer.owner)
        self.assertEqual(original["gold_window_v1"]["run"], "obsolete")
        self.assertEqual(trace["tag"], original["tag"])
        self.assertEqual(trace["inventory_v1"][0], original["inventory_v1"][0])
        self.assertTrue(trace["inventory_v1"][1]["after_last_tick"])

    def test_unfinished_decoder_and_bad_final_feed_cannot_block_close(self):
        self.tick(101, 31)
        extra, feed = Mock(), Mock()
        extra.finish_points.return_value = [dict(gap="decoder unfinished at shutdown", receipt=102)]
        feed.take.side_effect = ValueError()
        with gold.final_points(self.session, feed, extra):
            pass
        self.assertTrue(self.session.finish())
        record, = history.gold_runs(self.session.id, self.snapshot())
        self.assertEqual(record["last"], iso(101))
        point, = history.points(self.session.id, self.snapshot(), "inventory_probe_v1")
        self.assertEqual(point["gap"], "decoder unfinished at shutdown")
        self.assertFalse(self.db.execute("SELECT * FROM wallet").fetchall())

    def test_focus_and_interruption_do_not_create_confirmation(self):
        self.tick(101, 142)
        self.tick(101.2, None, "away")
        self.tick(102, 142)
        self.tick(107, 142, gap=True)
        self.tick(107.2, None, "unreadable")
        self.tick(107.5, 141)
        self.session.finish()
        records = list(history.gold_runs(self.session.id, self.snapshot()))
        self.assertEqual([r["value"] for r in records], [142,142,142,None,141])
        self.assertEqual([r["reason"] for r in records[:2]], ["background","tick gap"])
        self.assertEqual(records[3]["state"], "unreadable")
        self.assertEqual(records[-1]["state"], "seen")
        self.assertFalse(self.db.execute("SELECT * FROM wallet").fetchall())

    def test_late_points_survive_locked_shutdown_and_replay_once(self):
        self.other.execute("BEGIN IMMEDIATE")
        for t in (100.1, 100.25, 100.4):
            self.tick(t, 20)
        self.tick(101, 35)
        source, extra = Mock(), Mock()
        source.take.return_value = [pair(1, 4, utc=iso(100.7), receipt=101.24, area=None)]
        extra.finish_points.return_value = [event(1, utc=iso(101.1), receipt=101.3),
                                            event(2, utc=iso(102), receipt=102.1)]
        with patch.object(gold, "time", SimpleNamespace(time=lambda:101.2)):
            with gold.final_points(self.session, source, extra):
                pass
        self.assertFalse(self.session.finish(timeout=0))
        self.other.rollback()
        gold_persistence.recover(self.db)
        snapshot = self.snapshot()
        gold_persistence.recover(self.db)
        self.assertEqual(snapshot, self.snapshot())
        self.assertEqual(self.db.execute("SELECT ended FROM gold_sessions").fetchone(), (101.01,))
        runs = list(history.gold_runs(self.session.id, snapshot))
        self.assertEqual([(r["value"], r["state"]) for r in runs], [(20,"confirmed"),(35,"seen")])
        self.assertEqual(self.db.execute("SELECT balance FROM wallet").fetchall(), [(20,)])
        tail, = history.points(self.session.id, snapshot, "inventory_probe_v1")
        self.assertTrue(tail["event"]["after_last_tick"])
        self.assertIsNone(tail["event"]["area"])
        step, = history.tab_steps(self.session.id, snapshot)
        self.assertTrue(step[1]["held"])
        self.assertEqual(step[1]["reason"], "late shutdown evidence")

    @unittest.skipUnless(os.getenv("PRIVATE_ENDPOINTS"), "private gold controls")
    def test_private_endpoint_sightings(self):
        from PIL import Image
        from wallet_reader import read_balance
        path = Path(os.environ["PRIVATE_ENDPOINTS"])
        for record in json.loads((path/"footer.json").read_bytes()):
            image = path/record["file"]
            self.assertEqual(sha256(image.read_bytes()).hexdigest(), record["sha256"])
            with Image.open(image) as im:
                self.assertEqual(read_balance(im.convert("RGB")), record["expected"])
