"""Clock boundaries using only synthetic data and disposable SQLite files."""
from contextlib import closing, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import campaign_gold
import gold_persistence as gp
from gold_sessions import Session, iso
from gold_timing import Timing


class ClockTests(unittest.TestCase):
    def test_cycle_and_unrelated_inventory_failures(self):
        timing = Timing()
        with patch("gold_timing.perf_counter", side_effect=[1, 1.1, 1.25, 9]):
            timing.tick()
            timing.mark("capture")
            timing.mark("post")
            timing.tick()
        timing.inventory([
            {"utc": iso(100), "receipt": 101, "items": ["private"]},
            {"gap": "overrun", "lost": 7},
            {"gap": "late or clock mismatch", "utc": iso(102), "receipt": 111},
            {"utc": "bad"}, {"utc": iso(99), "receipt": float("nan")}, None,
        ])
        report = timing.snapshot()
        self.assertEqual(report["counts"], dict(inventory_lost=7, inventory_overruns=1, inventory_late=1))
        stages = report["stages"]
        self.assertEqual(stages["tick"]["max_ms"], 8000)
        self.assertEqual(stages["wait"]["max_ms"], 7750)
        self.assertEqual(stages["inventory_arrival"]["n"], 2)
        self.assertEqual(stages["inventory_arrival"]["max_ms"], 9000)
        self.assertNotIn("private", json.dumps(report, allow_nan=False))

    def test_busy_at_begin_and_commit_are_distinct(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "observations.sqlite3"
        db = self.enterContext(closing(sqlite3.connect(path)))
        lock = self.enterContext(closing(sqlite3.connect(path)))
        self.enterContext(redirect_stdout(StringIO()))
        campaign_gold.initialize(db)
        session = Session(db, 10)
        ctx = SimpleNamespace(code="map", scene="Field", level=70)
        lock.execute("BEGIN IMMEDIATE")
        session.update(11, "foreground", "hidden", ctx)
        lock.rollback()
        lock.execute("BEGIN")
        lock.execute("SELECT * FROM gold_sessions").fetchall()
        session.writer.pump(force=True)
        lock.rollback()
        session.writer.pump(force=True)
        self.assertTrue(session.finish())
        report = json.loads(gp.health(path).read_text())
        self.assertEqual(report["state"], "ended")
        counts = report["timing"]["counts"]
        self.assertEqual((counts["begin_busy"], counts["commit_busy"]), (1, 1))
        stages = report["timing"]["stages"]
        for name in ("begin", "write", "commit", "spool_save", "spool_ack", "health"):
            self.assertGreater(stages[name]["n"], 0)

