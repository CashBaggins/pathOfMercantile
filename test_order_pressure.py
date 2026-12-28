"""Synthetic pixels, private temporary SQLite files and no live desktop."""
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from desk_journal import current
from merchant_capture import runtime
from merchant_capture.live import Timings
from order_cards.archive import Store, read_events, spool_path
from order_cards.capture import Observer
from order_cards.editor_feed import Feed
import test_order_cards as fixtures
from test_order_capture import region
from test_order_cards import render, sample


class PressureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.TestCards.setUpClass()
        cls.reader = fixtures.TestCards.r

    def setUp(self):
        td = TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.profile = Path(td.name)
        self.path = spool_path(self.profile)
        self.path.parent.mkdir(parents=True)
        self.obs = Observer(self.profile, "study", Timings())
        self.frame = sample((19, 221, render("listed", ("4", "10"))))
        self.start = datetime.fromisoformat(self.frame["at"])

    def consume(self, store, frame):
        store.pressure = self.obs.pressure
        self.obs.accepted += 1
        job = self.obs.pending.begin(frame, self.reader.calibration)
        self.obs._prepare(job, self.reader, frame)
        self.obs._commit(store, job)

    def test_full_before_grab_busy_shutdown_fifo_and_grouped_gap(self):
        obs = self.obs
        # Force one in-flight item to exercise the original full-FIFO boundary.
        obs.pending.records = 1
        entered, release = threading.Event(), threading.Event()
        grab = Mock(return_value=region())

        class Blocked(Store):
            def save(self, *args):
                entered.set()
                if not release.wait(5):
                    raise TimeoutError
                return super().save(*args)

        with patch("order_cards.capture.Store", Blocked), patch(
            "order_cards.capture.Reader", return_value=self.reader
        ), patch.object(Feed, "open"):
            obs.worker.start()
            try:
                obs._poll(5, True, True, grab)
                self.assertTrue(entered.wait(2))
                for t in range(6, 14):
                    obs._poll(t, True, True, grab)
                self.assertEqual((obs.attempts, obs.accepted, obs.drops), (9, 4, 5))
                self.assertEqual(grab.call_count, 4)
                self.assertFalse(obs.close(0.01))
                p = obs.health()["pressure"]
                self.assertEqual(p["last_drop"]["active"]["stage"], "save")
                self.assertEqual(p["drops_by_stage"], {"save": 5})
                self.assertEqual(p["shutdown"]["queued"], 3)
                self.assertEqual(p["shutdown"]["unsaved"], 4)
                self.assertTrue(p["shutdown"]["worker_alive"])
                self.assertIsNotNone(p["oldest_queued"])
            finally:
                release.set()
                obs.worker.join(5)
        self.assertTrue(obs.done)
        events = read_events(self.path)
        self.assertEqual([e["seq"] for e in events], list(range(1, 8)))
        self.assertEqual([e["kind"] for e in events[1:5]], ["panel"] * 4)
        self.assertEqual(events[2]["at"], p["oldest_queued"])
        self.assertEqual(events[5]["packet"]["drops"], 5)
        self.assertEqual((obs.saved, obs.decoded, obs.pressure.gap_seq), (4, 4, 7))
        self.assertEqual(obs.health()["pressure"]["unsaved"], 0)

    def test_lock_is_an_unsaved_panel_not_a_decode_loss(self):
        with closing(Store(self.path)) as store, closing(
            sqlite3.connect(self.path)
        ) as other:
            self.consume(store, self.frame)
            self.assertEqual(store.db.execute("PRAGMA synchronous").fetchone()[0], 2)
            other.execute("BEGIN IMMEDIATE")
            store.db.execute("PRAGMA busy_timeout=10")
            # Inspect the first failed transaction. Concurrent retry is tested separately.
            self.obs._retry = lambda fn, *args: fn(*args)
            with self.assertRaises(sqlite3.OperationalError):
                self.consume(store, sample(sec=1))
            p = self.obs.health()["pressure"]
            self.assertEqual(p["failed"]["stage"], "panel_event")
            self.assertIsNone(p["failed"]["panel_seq"])
            self.assertEqual(
                (p["last_panel_seq"], p["last_packet_seq"], p["unsaved"]), (1, 1, 1)
            )
            other.rollback()
        self.assertEqual(len(read_events(self.path)), 1)

    def test_commit_interruption_does_not_advance_proof_or_skip_recovery(self):
        for fail in (1, 2):
            with self.subTest(transaction=fail):
                self.obs = Observer(self.profile, "study", Timings())
                commits = 0

                def authorize(action, name, *_):
                    nonlocal commits
                    if action == sqlite3.SQLITE_TRANSACTION and name == "COMMIT":
                        commits += 1
                        if commits == fail:
                            return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK

                path = self.path.with_suffix(f".{fail}")
                with closing(Store(path)) as store:
                    store.db.set_authorizer(authorize)
                    with self.assertRaises(sqlite3.DatabaseError):
                        self.consume(store, self.frame)
                    p = self.obs.health()["pressure"]
                    self.assertEqual(
                        p["failed"]["stage"],
                        "panel_commit" if fail == 1 else "packet_commit",
                    )
                    self.assertEqual(p["last_panel_seq"], None if fail == 1 else 1)
                    self.assertIsNone(p["last_packet_seq"])
                self.assertEqual(read_events(path), [])
                with closing(Store(path)) as recovered:
                    self.assertEqual(recovered.recover(self.reader), (fail - 1, 0))
                    self.assertEqual(recovered.recover(self.reader), (0, 0))
                self.assertEqual(
                    [e["at"] for e in read_events(path)],
                    [self.frame["at"]] * (fail - 1),
                )

    def test_eviction_peaks_bounded_and_explicit_decode_gap(self):
        rng = np.random.default_rng(440)
        with closing(Store(self.path, panels=140000)) as store:
            for i in range(7):
                frame = sample(sec=i)
                frame["pixels"][:20] = rng.integers(
                    0, 256, (20, 758, 3), dtype=np.uint8
                )
                frame["digest"] = sha256(frame["pixels"]).hexdigest()
                self.consume(store, frame)
            with patch.object(
                self.reader, "read", side_effect=ValueError("do not retain")
            ):
                self.consume(store, frame)
        h = self.obs.health()
        p = h["pressure"]
        for stage in (
            "panel_compress",
            "panel_insert",
            "panel_evict",
            "panel_commit",
            "decode",
            "gap_write",
            "packet_write",
            "packet_commit",
        ):
            self.assertIn(stage, p["peaks"])
        self.assertEqual((h["saved"], h["decoded"], h["decode_errors"]), (8, 7, 1))
        self.assertEqual(
            (p["last_panel_seq"], p["last_packet_seq"], p["last_gap_seq"]), (8, 7, 8)
        )
        self.assertEqual(
            read_events(self.path)[-1]["packet"]["reason"], "recognition_failed"
        )
        self.assertNotIn("do not retain", json.dumps(h))
        self.assertNotIn(frame["digest"], json.dumps(h))
        self.assertLess(len(json.dumps(p)), 12000)

    def test_retired_editor_skips_only_dead_work_not_partial_terminal_or_pickup(self):
        obs = self.obs
        feed = obs.editor = Feed(self.profile, "study")

        feed.reader = Mock()
        frames = [
            self.frame,
            sample((19, 221, render("completed", ("24", "0"))), sec=1),
            sample(sec=2),
        ]
        with closing(Store(self.path)) as store:
            with patch(
                "order_cards.editor_feed.now",
                return_value=self.start + timedelta(seconds=3),
            ):
                feed.invalidate("away")
                for frame in frames:
                    self.consume(store, frame)
                feed.reader.decode.assert_not_called()
                self.assertEqual(feed.skipped_invalid, 3)
                feed.reader.decode.return_value = dict(state="empty")
                with patch(
                    "order_cards.editor_feed.os.replace",
                    side_effect=PermissionError("private"),
                ):
                    self.consume(store, sample(sec=3))
                self.assertEqual(feed.health()["publish_failures"], 1)
                self.assertEqual(feed.state, "write_failed")
                self.assertNotIn("editor_publish", obs.pressure.last["wall_ms"])
        packets = [e["packet"] for e in read_events(self.path)]
        self.assertEqual(
            [p["cards"][0]["status"] for p in packets[:2]], ["partial", "completed"]
        )
        self.assertTrue(packets[2]["empty_counter"])
        self.assertEqual((obs.saved, obs.decoded, len(packets)), (4, 4, 4))
        self.assertNotIn("private", json.dumps(obs.health()))

    def test_fresh_health_is_not_a_new_frame_or_recovery_from_a_fault(self):
        obs = self.obs
        obs.ready = True
        obs.attempts = obs.accepted = obs.saved = obs.decoded = 1
        obs.last_attempt = obs.last_sample = obs.last_decode = self.frame["at"]
        owner = SimpleNamespace(
            folder=self.profile,
            exchange=obs,
            gold="study",
            sid="run",
            stored=Counter(),
            probe=Mock(health=lambda: {}),
            high_water=1,
            drops=0,
            pixel_bytes=0,
            omitted=0,
            recognition_errors=0,
            persistence=lambda: {},
            ocr_mode="",
            failure=None,
            calibration=None,
            metrics=obs.metrics,
        )
        later = self.start + timedelta(seconds=30)
        with patch(
            "merchant_capture.runtime.time.time", return_value=later.timestamp()
        ):
            h = runtime._snapshot(owner, "open")
        x = h["exchange"]
        self.assertEqual(x["last_sample"], self.frame["at"])
        self.assertEqual(x["last_decode"], self.frame["at"])
        self.assertEqual(x["status"], "away")
        poll = dict(
            at=later.isoformat(),
            observer_reported=h["t"],
            observer=x,
            capture="available",
        )
        self.assertTrue(current(poll, h["t"]))
        for bad in (
            dict(at=self.frame["at"]),
            dict(observer_reported=self.start.timestamp()),
            dict(backlog=True),
            dict(errors=1),
            dict(stopped=True),
        ):
            self.assertFalse(current(dict(poll, **bad), h["t"]))
        obs.active = True
        obs.last_probe = -10
        self.assertEqual(obs.health()["status"], "stalled")
        obs.consecutive = 1
        self.assertEqual(obs.health()["status"], "degraded")
        obs.fault = "storage"
        self.assertEqual(obs.health()["status"], "failed")
        self.assertFalse(current(dict(poll, observer=obs.health()), h["t"]))

    def test_invalidation_during_editor_decode_and_late_frame(self):
        feed = Feed(self.profile, "study")
        feed.reader = Mock()
        feed.reader.decode.side_effect = lambda *a, **kw: feed.invalidate("away")
        with patch(
            "order_cards.editor_feed.now",
            return_value=self.start + timedelta(seconds=1),
        ):
            feed.consume(self.frame)
        self.assertEqual(
            (feed.invalidated, feed.skipped_invalid, feed.frames), (1, 0, 0)
        )
        self.assertFalse(feed.path.exists())
        feed.reader.decode.side_effect = None
        feed.reader.decode.return_value = dict(state="populated")
        with patch(
            "order_cards.editor_feed.now",
            return_value=self.start + timedelta(seconds=4),
        ):
            feed.consume(sample(sec=2))
        self.assertEqual((feed.frames, feed.late, feed.ready), (1, 1, 0))
        self.assertEqual(feed.state, "late")


class PulseTests(unittest.TestCase):
    def test_tick_only_one_waiting_snapshot_no_redating_on_slow_writer(self):
        entered, release, last = threading.Event(), threading.Event(), threading.Event()
        published = []

        def publish(path, info, cancelled):
            published.append(info)
            if len(published) == 1:
                entered.set()
                return release.wait(4)
            last.set()
            return True

        owner = SimpleNamespace(folder=Path("."))
        with patch.object(runtime, "_publish", side_effect=publish), patch.object(
            runtime, "_snapshot", side_effect=[{"t": t} for t in (1, 2, 3)]
        ) as source:
            hb = runtime.Heartbeat(owner)
            try:
                hb.poll(owner, None)
                source.assert_not_called()
                hb.due = 0
                hb.poll(owner, None)
                self.assertTrue(entered.wait(2))
                for _ in range(2):
                    hb.due = 0
                    hb.poll(owner, None)
                self.assertEqual(hb.pending.qsize(), 1)
                release.set()
                self.assertTrue(last.wait(2))
            finally:
                hb.stop()
                release.set()
                hb.thread.join(2)
            self.assertFalse(hb.thread.is_alive())
            self.assertEqual([r["t"] for r in published], [1, 3])
            self.assertEqual(published[-1]["publication"]["skipped"], 1)

    def test_only_due_ticks_take_snapshots_and_stop_cancels_blocked_publication(self):
        owner = SimpleNamespace(folder=Path("."))
        entered, release = threading.Event(), threading.Event()

        def blocked(path, info, cancelled):
            entered.set()
            release.wait(3)
            return not cancelled.is_set()

        with patch.object(runtime, "_publish", side_effect=blocked), patch.object(
            runtime, "_snapshot", return_value={"t": 3}
        ) as snapshot, patch.object(runtime.time, "monotonic", return_value=0) as tick:
            hb = runtime.Heartbeat(owner)
            try:
                for t in (0, 1, 2.99, 3, 3.1, 5.99):
                    tick.return_value = t
                    hb.poll(owner, None)
                self.assertTrue(entered.wait(2))
                self.assertEqual(snapshot.call_count, 1)
                tick.return_value = 90
                hb.poll(owner, None)
                self.assertEqual(snapshot.call_count, 2)
                hb.stop()
                self.assertTrue(hb.cancelled.is_set())
                self.assertTrue(hb.thread.is_alive())
            finally:
                release.set()
                hb.thread.join(2)
            self.assertFalse(hb.thread.is_alive())
            self.assertEqual(hb.metrics()["skipped"], 2)

    def test_cancelled_or_denied_publish_never_advances_clock(self):
        with TemporaryDirectory() as td:
            path = Path(td) / "health.json"
            self.assertTrue(runtime._publish(path, {"t": 0}))
            cancel = threading.Event()
            cancel.set()
            self.assertFalse(runtime._publish(path, {"t": 1}, cancel))
            with self.assertLogs("merchant_capture.runtime"), patch.object(
                runtime.os, "replace", side_effect=PermissionError
            ):
                self.assertFalse(runtime._publish(path, {"t": 2}))
            self.assertEqual(json.loads(path.read_text()), {"t": 0})
