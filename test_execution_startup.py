"""Cold starts use only synthetic plans and disposable private databases."""
import json
import os
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

import execution_health as health
import execution_shadow as shadow
from execution_evidence import Journal
from test_execution_replay import example, t


class Startup(TestCase):
    def setUp(self):
        self.profile = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = shadow.folder(self.profile)
        self.root.mkdir(parents=True)
        self.path = self.root / "health.json"
        self.path.write_text(json.dumps(dict(v=1, pid=-1, state="active", at=t(0), capture="available")))

    def test_only_owner_announces_before_open_and_failed_open_retries(self):
        with patch("execution_shadow.threading.Thread"):
            runner = shadow.Supervisor(self.profile)
        runner.stop.set()
        old = self.path.read_bytes()
        with health.owner(self.root), patch("builtins.print"):
            runner.run()
        self.assertEqual(self.path.read_bytes(), old)

        seen = []

        def opening(*args, **kwargs):
            seen.append(health.read_health(self.profile, now=t(100), session="g"))
            raise OSError("interrupted")

        with patch.object(shadow, "clock", return_value=t(100)), patch.object(
            shadow, "Shadow", side_effect=opening
        ), patch("builtins.print"):
            runner.run()
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["state"], "starting")
        self.assertEqual(seen[0]["report"]["pid"], os.getpid())
        self.assertNotIn("capture", seen[0]["report"])
        self.assertFalse(seen[0]["observer_matches"])
        self.assertEqual(health.read_health(self.profile, now=t(101))["state"], "retrying")

    def test_progress_is_throttled_and_does_not_mask_stalls(self):
        with patch.object(shadow, "time") as timer, patch.object(shadow, "clock", side_effect=[t(1), t(7)]):
            timer.monotonic.side_effect = [1, 4, 7]
            progress = shadow._startup(self.root, t(1))
            progress("projecting")
            self.assertEqual(json.loads(self.path.read_bytes())["phase"], "opening")
            progress("replaying")
        info = health.read_health(self.profile, now=t(8))
        self.assertEqual(info["report"]["phase"], "replaying")
        self.assertEqual(info["age"], 1)
        self.assertEqual(health.read_health(self.profile, now=t(38))["state"], "stale")

    def test_long_first_pass_polls_again_once_even_if_startup_report_is_busy(self):
        with patch.object(shadow, "clock", return_value=t(40)), patch.object(shadow, "Shadow") as worker:
            with patch("execution_shadow.threading.Thread"):
                runner = shadow.Supervisor(self.profile)
            reader = worker.return_value.__enter__.return_value
            reader.health = {"backlog": False, "at": t(0)}
            # Each tick costs 40 seconds. The second must resume normal editor polling.
            calls = []

            def tick(*, final):
                calls.append((final, reader.editor.poll.call_count))
                if len(calls) >= 3:
                    runner.stop.set()

            reader.tick.side_effect = tick
            reader.editor.poll.side_effect = lambda *_: runner.stop.set()
            with patch.object(shadow, "write", side_effect=PermissionError), patch.object(
                runner.stop, "wait", return_value=True
            ):
                runner.run()
            self.assertEqual(calls, [(False, 0), (False, 0), (True, 1)])

    def test_old_poll_time_does_not_displace_newer_startup_progress(self):
        with shadow.Shadow(self.profile, now=t(0), stream=self.profile / "missing") as reader, patch.object(
            shadow, "clock", return_value=t(40)
        ):
            reader.startup = shadow._startup(self.root, t(0))
            reader.tick(t(1))
            self.assertEqual(health.read_health(self.profile, now=t(40))["state"], "starting")
            reader.startup = None
            reader.tick(t(41))
            info = health.read_health(self.profile, now=t(41))
            self.assertEqual(info["state"], "degraded")
            self.assertEqual(info["report"]["at"], t(41))
            self.assertEqual(info["report"]["first_poll"]["at"], t(1))

    def test_existing_links_stream_in_cursor_order_and_accept_late_delivery(self):
        alert = example()["forecast"]
        with Journal(self.root / "journal.sqlite3") as j:
            aid = j.start("demo", alert)
            other = j.start("demo", dict(alert, scan_id=2))
            with j.db:
                for n in range(768):
                    j.observe(aid if n % 3 else other, "gap", t(7), "fixture", str(n), {})
            original = j.db.execute("SELECT rowid,* FROM links ORDER BY rowid").fetchall()

        with shadow.Shadow(self.profile, now=t(9)) as reader:
            db = reader.j.db
            self.assertEqual(db.execute("SELECT rowid,* FROM links ORDER BY rowid").fetchall(), original)
            sql = []
            db.set_trace_callback(sql.append)
            reader._project(aid, t(10))
            db.set_trace_callback(None)
            query = next(s for s in sql if "SELECT links.rowid" in s)
            plan = " ".join(r[3] for r in db.execute("EXPLAIN QUERY PLAN " + query))
            self.assertNotIn("TEMP B-TREE", plan)
            self.assertIn("links_by_attempt", plan)
            expected = [rid for _, a, rid in original if a == aid]
            self.assertEqual([r["id"] for r in reader.cache[aid][2]], expected)
            # A late link to an existing, older reading and its duplicate.
            for _ in range(2):
                reader.j.observe(aid, "gap", t(7), "fixture", "0", {})
                reader._project(aid, t(11))
            self.assertEqual([r["id"] for r in reader.cache[aid][2]], expected + [original[0][2]])
