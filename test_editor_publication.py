"""Deterministic delays in the optional editor output. Synthetic panels only."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

import desk_observer
import execution_inputs
from order_cards import editor_feed as editor
from test_order_cards import sample
from test_order_editor import TERMS, view
from test_order_pipeline import eventually


class Publication(unittest.TestCase):
    def setUp(self):
        self.profile = Path(self.enterContext(TemporaryDirectory()))
        self.start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.clock = self.enterContext(
            patch.object(editor, "now", return_value=self.start)
        )
        self.enterContext(
            patch(
                "desk_observer.time.time", lambda: self.clock.return_value.timestamp()
            )
        )
        db = self.db = sqlite3.connect(self.profile / "observations.sqlite3")
        self.addCleanup(db.close)
        with db:
            db.execute("create table gold_sessions(id, start, seen, ended)")
            db.execute(
                "insert into gold_sessions values('s', ?, ?, null)",
                (self.start.timestamp(), self.start.timestamp()),
            )
        self.feed = editor.Latest(self.profile, "s")
        self.addCleanup(self.feed.publisher.join, 3)
        self.addCleanup(self.feed.close)
        self.feed.path.parent.mkdir(parents=True)
        self.feed.reader = Mock()
        self.panel = sample()
        self.emit(0)
        self.published(0)

    def at(self, ms):
        return self.start + timedelta(milliseconds=ms)

    def emit(self, ms, offered=12, price="1:4", **overrides):
        self.clock.return_value = self.at(ms)
        self.feed.reader.decode.return_value = dict(
            view(dict(TERMS, offered=offered), price), **overrides
        )
        self.feed.consume(dict(self.panel, at=self.at(ms).isoformat()))

    def published(self, ms):
        # Poll worker state in memory. An open JSON handle can itself block
        # os.replace on Windows, independently of our controlled delay.
        stamp = self.at(ms).isoformat()
        eventually(lambda: self.feed.last == stamp and self.feed.publishing is None)
        self.assertEqual(editor.latest(self.profile, "s")["at"], stamp)

    def readings(self, offered=None):
        now = self.clock.return_value
        with self.db:
            self.db.execute("update gold_sessions set seen=?", (now.timestamp(),))
        desk = desk_observer.read_editor(self.profile, "s")
        trade = execution_inputs.editor_sample(self.profile, "s", now)
        if offered is None:
            self.assertIsNone(editor.read_comparison(self.profile, "s"))
            self.assertIsNone(desk)
            self.assertIsNone(trade)
        else:
            self.assertEqual(desk[-1]["observed"]["offered"], offered)
            self.assertEqual(trade["observed"]["offered"], offered)
            self.assertNotIn("_confirmation", trade)

    @contextmanager
    def stall(self, *, replacing=False):
        # Hold the first write during temp creation or the rename itself. Hold
        # its successor as well to make the intermediate result observable.
        entered, resume, following, finish = (Event() for _ in range(4))
        write, replace = Path.write_text, os.replace

        def pause():
            if entered.is_set():
                following.set()
                return finish.wait(5)
            entered.set()
            return resume.wait(5)

        def delayed(path, *args, **kwargs):
            result = write(path, *args, **kwargs)
            if path == self.feed.path.with_suffix(".tmp") and not pause():
                raise TimeoutError
            return result

        def rename(src, dst):
            if dst == self.feed.path and not pause():
                raise TimeoutError
            return replace(src, dst)

        intercept = (
            patch.object(os, "replace", rename)
            if replacing
            else patch.object(Path, "write_text", delayed)
        )
        with intercept:
            try:
                yield entered, resume, following
            finally:
                resume.set()
                finish.set()

    def test_delayed_ready_loses_to_new_terms_then_recovers(self):
        with self.stall() as (entered, resume, following):
            self.emit(500)
            self.assertTrue(entered.wait(2))
            self.emit(750, offered=13)
            resume.set()
            self.assertTrue(following.wait(2))
            self.readings()
            self.assertFalse(json.loads(self.feed.path.read_bytes())["ready"])
        self.published(750)
        self.emit(1250, offered=13)
        self.published(1250)
        self.readings(13)

    def test_identical_successor_preserves_valid_terms_without_restamping(self):
        with self.stall() as (entered, resume, following):
            self.emit(500)
            self.assertTrue(entered.wait(2))
            self.emit(750)
            resume.set()
            self.assertTrue(following.wait(2))
            self.readings(12)
            self.assertEqual(
                editor.latest(self.profile, "s")["at"], self.at(500).isoformat()
            )
            self.assertIsNone(editor.check_args(self.profile, "s", when=self.at(1351)))
        self.published(750)
        self.readings(12)

    def test_previously_published_offer_expires_immediately_on_invalid_read(self):
        for i, invalid in enumerate(
            (
                dict(visible=False, state="obstructed"),
                dict(state="uncertain", offered=None),
                dict(highlighted=False),
                dict(fields={}),
                dict(price="1:5"),
                dict(offered=13),
            )
        ):
            with self.subTest(invalid=invalid):
                t = 2000 * (i + 1)
                self.emit(t)
                self.emit(t + 500)
                self.published(t + 500)
                self.readings(12)
                try:
                    with self.stall() as (entered, _, _):
                        self.emit(t + 750, **invalid)
                        self.assertTrue(entered.wait(2))
                        self.readings()
                finally:
                    self.published(t + 750)

    def test_paint_rechecks_in_memory_even_when_a_ready_offer_returns(self):
        self.emit(500)
        self.published(500)
        row, args, valid = editor.read_comparison(self.profile, "s")
        self.assertEqual(row, editor.latest(self.profile, "s"))
        self.assertEqual(args, editor.check_args(self.profile, "s"))
        self.emit(750)
        self.published(750)
        with patch.object(Path, "read_bytes", side_effect=AssertionError), patch.object(
            editor, "_marker", side_effect=AssertionError
        ):
            self.assertTrue(valid())
            self.feed.invalidate("away")
            self.assertFalse(valid())
        self.emit(800)
        self.emit(1250)
        self.published(1250)
        self.assertTrue(editor.read_comparison(self.profile, "s")[-1]())
        self.assertFalse(valid())

    def test_failed_old_write_preserves_new_observation_and_cannot_regrant(self):
        self.emit(500)
        self.published(500)
        valid = editor.read_comparison(self.profile, "s")[-1]
        with patch.object(os, "replace", side_effect=PermissionError):
            self.emit(750, offered=13)
            eventually(lambda: self.feed.publish_failures == 1)
        self.assertFalse(valid())
        self.readings()
        self.emit(1250, offered=13)
        self.published(1250)
        self.readings(13)

    def test_rate_change_retires_old_quote_but_keeps_known_terms(self):
        self.emit(500)
        self.published(500)
        _, args, valid = editor.read_comparison(self.profile, "s")
        self.assertEqual(args["displayed_rate"], "1/4")
        self.emit(750, price="1:5")
        self.assertFalse(valid())
        self.published(750)
        self.readings(12)
        self.assertIsNone(editor.check_args(self.profile, "s")["displayed_rate"])
        self.emit(1000, price="1:5")
        self.published(1000)
        self.assertEqual(editor.check_args(self.profile, "s")["displayed_rate"], "1/5")

    def test_missing_or_inaccessible_marker_fails_closed(self):
        self.emit(500)
        self.published(500)
        if os.name == "nt":
            with patch.object(editor, "_marker", side_effect=PermissionError):
                self.readings()
        self.readings(12)
        self.feed.invalidate("away")
        self.readings()

    def test_gap_during_rename_and_same_terms_after_reentry(self):
        with self.stall(replacing=True) as (entered, resume, following):
            self.emit(500)
            self.assertTrue(entered.wait(2))
            self.clock.return_value = self.at(600)
            self.feed.invalidate("away")
            self.emit(750)
            self.emit(1200)
            resume.set()
            self.assertTrue(following.wait(2))
            self.readings()
        self.published(1200)
        self.readings(12)

    def test_close_retires_offer_while_replacement_stalls(self):
        self.emit(500)
        self.published(500)
        self.readings(12)
        with self.stall(replacing=True) as (entered, resume, following):
            self.emit(750)
            self.assertTrue(entered.wait(2))
            self.feed.close()
            self.assertTrue(self.feed.publisher.is_alive())
            self.readings()
            resume.set()
            self.assertTrue(following.wait(2))
            self.readings()
        self.feed.publisher.join(2)
        self.assertFalse(self.feed.publisher.is_alive())
        self.assertEqual(editor.latest(self.profile, "s")["state"], "stopped")
