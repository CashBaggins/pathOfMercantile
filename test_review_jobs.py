"""Private reports use only temporary recorder fixtures, without the game or desktop."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import io
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import campaign_gold as gold
import review_jobs as jobs
from gold_sessions import Session, iso
import session_performance
import session_review


class CloseReports(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("sys.stdout", new_callable=io.StringIO))
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.folder / "observations.sqlite3"
        self.enterContext(patch.object(gold, "DB", self.path))
        self.db = self.enterContext(closing(sqlite3.connect(self.path, timeout=0)))
        gold.initialize(self.db)
        self.session = Session(self.db, 100)
        self.tick(101, 12)
        jobs.arm(self.path, self.session.id)
        self.ticket = jobs._ticket(self.path, self.session.id)
        self.page = self.folder / "live" / "reviews" / (self.session.id + ".html")
        self.index = self.folder / "live" / "performance.html"

    def tick(self, at, amount):
        ledger = gold.Ledger(self.db, self.session.id, recorder=self.session)
        for _ in range(3):
            reading = ledger.sample(amount, ("Zone", "Camp", 1), iso(at))
        self.session.update(at, "foreground", "visible", SimpleNamespace(code="Zone", scene="Camp", level=1),
                            reading)

    def resume(self, at=102):
        self.session = Session(self.db, at, self.session.id)
        jobs.arm(self.path, self.session.id)

    def test_watcher_only_launches_after_commit_and_both_closes(self):
        services = [Mock(), Mock()]
        child = Mock()

        def launch(args, **options):
            for service in services:
                service.close.assert_called_once()
            with closing(sqlite3.connect(self.path, timeout=0)) as db:
                self.assertEqual(db.execute("SELECT ended FROM gold_sessions").fetchone(), (101,))
                self.assertEqual(db.execute("SELECT balance FROM gold_events").fetchone(), (12,))
            self.assertTrue(self.ticket.exists())
            self.assertEqual(args[-1], str(self.path))
            self.assertEqual(options["stdin"], subprocess.DEVNULL)
            self.assertTrue(options["close_fds"])
            self.assertIsNot(options["stdout"], subprocess.PIPE)
            if jobs.os.name == "nt":
                self.assertTrue(options["creationflags"] & subprocess.CREATE_NO_WINDOW)
            return child

        with patch.object(jobs.subprocess, "Popen", side_effect=launch) as popen, \
                patch.object(session_review, "write_review") as render:
            gold.finish_recorder(self.db, self.session, *services)
            popen.assert_called_once()
            child.wait.assert_not_called()
            render.assert_not_called()

    def test_spawn_failure_visible_and_later_completion_recovers_both_once(self):
        with patch.object(jobs.subprocess, "Popen", side_effect=OSError("fixture")), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            gold.finish_recorder(self.db, self.session, None, None)
            self.assertIn("fixture", out.getvalue())
        self.assertTrue(self.ticket.exists())
        second = Session(self.db, 103)
        jobs.arm(self.path, second.id)
        with self.assertRaises(jobs.Superseded):
            jobs.run(self.path)
        self.assertTrue(second.finish())
        with patch.object(session_performance, "publish", wraps=session_performance.publish) as publish:
            jobs.run(self.path)
            jobs.run(self.path)
            publish.assert_called_once()
        self.assertFalse(self.ticket.exists())
        self.assertTrue(self.page.is_file())
        self.assertTrue(self.page.with_name(second.id + ".html").is_file())
        self.assertIn(second.id, self.index.read_text("utf8"))

    def test_deferred_terminal_packet_requires_recovery_before_publication(self):
        with closing(sqlite3.connect(self.path)) as other:
            other.execute("BEGIN IMMEDIATE")
            self.assertFalse(self.session.finish(timeout=0))
            other.rollback()
        with self.assertRaises(jobs.Superseded):
            jobs.run(self.path)
        self.assertFalse(self.page.exists())
        next_session = Session(self.db, 105)
        self.assertTrue(next_session.finish())
        jobs.run(self.path)
        self.assertIn('"closing":12', self.page.read_text("utf8"))
        self.assertFalse(self.ticket.exists())

    def test_resume_between_stage_and_replace_cannot_publish(self):
        self.assertTrue(self.session.finish())
        atomic = jobs.atomic

        def pause(dest, body):
            atomic(dest, body)
            if dest.suffix == ".partial":
                self.resume()

        with patch.object(jobs, "atomic", side_effect=pause), self.assertRaises(jobs.Superseded):
            jobs.run(self.path)
        self.assertFalse(self.page.exists())
        self.assertFalse(self.index.exists())
        self.assertTrue(self.ticket.exists())
        self.tick(104, 21)
        self.assertTrue(self.session.finish())
        jobs.run(self.path)
        self.assertIn('"closing":21', self.page.read_text("utf8"))
        self.assertIn('"opening":12', self.page.read_text("utf8"))

    def test_reclose_at_same_timestamp_still_invalidates_owner(self):
        self.assertTrue(self.session.finish())
        render = session_review.render

        def changed(*args):
            self.resume()
            self.assertTrue(self.session.finish())
            self.assertEqual(self.db.execute("SELECT ended FROM gold_sessions").fetchone(), (101,))
            return render(*args)

        with patch.object(session_review, "render", side_effect=changed), self.assertRaises(jobs.Superseded):
            jobs.run(self.path)
        self.assertFalse(self.page.exists())
        jobs.run(self.path)
        self.assertTrue(self.page.exists())

    def test_index_failure_does_not_redo_review_or_hide_failure(self):
        self.assertTrue(self.session.finish())
        with patch.object(session_performance, "report", side_effect=RuntimeError("failed index")), \
                self.assertRaisesRegex(RuntimeError, "failed index"):
            jobs.run(self.path)
        self.assertTrue(self.page.is_file())
        self.assertFalse(self.index.exists())
        with patch.object(session_review, "write_review") as generate:
            jobs.run(self.path)
            generate.assert_not_called()
        self.assertTrue(self.index.exists())

    def test_resume_during_index_preserves_prior_index(self):
        self.assertTrue(self.session.finish())
        self.index.write_bytes(b"previous")
        render = session_performance.render

        def changed(summary):
            self.resume()
            return render(summary)

        with patch.object(session_performance, "render", side_effect=changed), self.assertRaises(jobs.Superseded):
            jobs.run(self.path)
        self.assertEqual(self.index.read_bytes(), b"previous")
        self.tick(104, 15)
        self.assertTrue(self.session.finish())
        jobs.run(self.path)
        self.assertIn('"closing":15', self.page.read_text("utf8"))
        self.assertIn(self.session.id, self.index.read_text("utf8"))

    def test_manual_snapshot_stays_open_and_does_not_acknowledge_closed_report(self):
        with patch.object(jobs.subprocess, "Popen") as launch:
            gold.save_review()
            launch.assert_not_called()
        self.assertIn('"ended":false', self.page.read_text("utf8"))
        self.assertFalse(self.index.exists())
        self.assertTrue(self.ticket.exists())
        self.assertTrue(self.session.finish())
        gold.save_review(self.session.id)
        self.assertIn('"ended":true', self.page.read_text("utf8"))
        self.assertTrue(self.index.exists())
        self.assertFalse(self.ticket.exists())

    def test_worker_interrupted_after_close_leaves_durable_ticket_and_old_page(self):
        self.assertTrue(self.session.finish())
        self.page.parent.mkdir()
        self.page.write_bytes(b"previous")
        with patch.object(session_review, "render", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            jobs.run(self.path)
        self.assertTrue(self.ticket.exists())
        self.assertEqual(self.page.read_bytes(), b"previous")
        jobs.run(self.path)
        self.assertFalse(self.ticket.exists())

    def test_slow_offline_render_does_not_hold_recorder_or_duplicate_publication(self):
        self.assertTrue(self.session.finish())
        entered = threading.Event()
        release = threading.Event()
        render = session_review.render

        def slow(*args):
            entered.set()
            self.assertTrue(release.wait(5))
            return render(*args)

        with patch.object(session_review, "render", side_effect=slow) as renders, \
                ThreadPoolExecutor(2) as pool:
            first = pool.submit(jobs.run, self.path)
            try:
                self.assertTrue(entered.wait(5))
                second = pool.submit(jobs.run, self.path)
                self.db.execute("BEGIN EXCLUSIVE")
                self.db.rollback()
            finally:
                release.set()
            first.result(timeout=5)
            second.result(timeout=5)
            renders.assert_called_once()
        self.assertTrue(self.index.is_file())

    def test_review_failure_is_reported_and_does_not_discard_other_sessions(self):
        self.assertTrue(self.session.finish())
        next_session = Session(self.db, 105)
        jobs.arm(self.path, next_session.id)
        self.assertTrue(next_session.finish())
        write = session_review.write_review

        def damaged(db, folder, sid, **kw):
            if sid == self.session.id:
                raise ValueError("test invalid review")
            return write(db, folder, sid, **kw)

        with patch.object(session_review, "write_review", side_effect=damaged), \
                patch("sys.stderr", new_callable=io.StringIO) as errors, \
                self.assertRaisesRegex(RuntimeError, self.session.id):
            jobs.run(self.path)
        self.assertIn("test invalid review", errors.getvalue())
        self.assertTrue(self.ticket.exists())
        self.assertFalse(self.page.exists())
        self.assertTrue(self.page.with_name(next_session.id + ".html").is_file())
        with patch.object(session_review, "write_review", wraps=write) as retry:
            jobs.run(self.path)
            retry.assert_called_once()
        self.assertTrue(self.page.is_file())

    def test_wal_resume_observed_before_remaining_projections(self):
        self.assertTrue(self.session.finish())
        self.assertEqual(self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        states = session_review.observed_states

        def resume(*args):
            self.session = gold.start_recorder(self.db, 102, self.session.id, lambda: False)
            jobs.arm(self.path, self.session.id)
            return states(*args)

        with patch.object(session_review, "observed_states", side_effect=resume), \
                patch.object(session_review.historical_analysis, "project") as project, \
                self.assertRaises(jobs.Superseded):
            jobs.run(self.path)
        project.assert_not_called()
        self.assertTrue(self.ticket.exists())
        self.assertFalse(self.page.exists())
        self.assertTrue(self.session.finish())
        jobs.run(self.path)
        self.assertTrue(self.page.is_file())

    def test_old_sessions_without_recorder_owner_and_missing_explicit_id(self):
        self.assertTrue(self.session.finish())
        self.db.execute("DROP TABLE gold_recorder")
        self.assertIsNone(jobs.run(self.path, requested="missing"))
        self.assertTrue(self.ticket.exists())
        jobs.run(self.path)
        self.assertIn('"closing":12', self.page.read_text("utf8"))
        self.assertTrue(self.index.is_file())
