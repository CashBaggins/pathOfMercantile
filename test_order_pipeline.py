"""Ordered evidence tests. Synthetic crops only. No desktop or live stores."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import json
import sqlite3
import time
import unittest
from unittest.mock import patch

from merchant_capture.live import Timings
from order_cards.archive import (
    Store,
    image_omissions,
    read_events,
    read_pixels,
    spool_path,
)
from order_cards.capture import Observer
from order_cards.editor_feed import Feed, Latest
from order_cards.pending import Pending
import test_order_cards as fixtures
from test_order_cards import render, sample


def eventually(check):
    until = time.monotonic() + 8
    while not check():
        if time.monotonic() > until:
            raise AssertionError("No progress")
        time.sleep(0.01)


class Pipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.TestCards.setUpClass()
        cls.reader = fixtures.TestCards.r

    def setUp(self):
        self.profile = Path(self.enterContext(TemporaryDirectory()))
        self.path = spool_path(self.profile)
        self.path.parent.mkdir(parents=True)
        self.o = Observer(self.profile, "test", Timings())
        self.frames = [
            sample((19, 221, render("listed", ("4", "10")))),
            sample((19, 221, render("completed", ("24", "0"))), sec=1),
            sample((19, 221, render("completed", ("24", "0"))), sec=2),
            sample(sec=3),
            sample(
                (19, 221, render()),
                (384, 221, render()),
                sec=4,
                gap=dict(start="a", stop="b", reason="covered"),
            ),
        ]

    def launch(self, store=Store):
        self.enterContext(patch("order_cards.capture.Store", store))
        self.enterContext(patch("order_cards.capture.Reader", return_value=self.reader))
        self.enterContext(patch.object(Feed, "open"))
        self.addCleanup(self.o.close, 8)
        self.o.worker.start()
        eventually(lambda: self.o.ready)

    def send(self, frame):
        self.o.accepted += 1
        self.o.attempts += 1
        self.o.last_sample = frame["at"]
        self.o.sampler.out.put(frame, timeout=5)

    def test_stalled_checkpoint_retains_independent_results_and_drain(self):
        entered, release = Event(), Event()

        class Stalled(Store):
            def publish(self, *args):
                entered.set()
                if not release.wait(12):
                    raise TimeoutError
                return super().publish(*args)

        self.o.pending = Pending(images=self.frames[0]["pixels"].nbytes)
        self.launch(Stalled)
        self.addCleanup(release.set)
        self.send(self.frames[0])
        self.assertTrue(entered.wait(8))
        for frame in self.frames[1:]:
            self.send(frame)
        eventually(lambda: self.o.recognized == len(self.frames))
        self.assertFalse(self.o.close(0.01))
        progress = self.o.health()["persistence"]
        self.assertEqual((progress["pending"], progress["checkpoint"]), (5, 2))
        self.assertEqual(progress["volatile"], 4)
        self.assertIsNone(progress["committed_through"])
        self.assertEqual(self.o.decoded, 0)
        self.assertEqual(len(read_events(self.path)), 1)  # start gap only
        from execution_shadow import Shadow

        with Shadow(self.profile, stream=self.path) as consumer:
            first = {}
            consumer._stage(first)
            self.assertEqual(first["last_sequence"], 1)
            self.assertTrue(first["decode_pending_utc"])
            release.set()
            self.assertTrue(self.o.close(12), self.o.fault)
            for _ in range(2):
                final = {}
                consumer._stage(final)
                self.assertEqual(final["last_sequence"], 7)
                self.assertIsNone(final["decode_pending_utc"])
                queue = consumer.j.db.execute("SELECT payload FROM queue ORDER BY seq")
                self.assertEqual(
                    [json.loads(r[0]) for r in queue], read_events(self.path)
                )
        events = read_events(self.path)
        self.assertEqual([r["seq"] for r in events], list(range(1, 8)))
        self.assertEqual(
            [r["at"] for r in events[1:-1]], [f["at"] for f in self.frames]
        )
        for row, frame in zip(events[1:-1], self.frames):
            self.assertEqual(
                row["packet"],
                dict(
                    self.reader.read(frame, session="test"),
                    calibration=self.reader.calibration,
                ),
            )
        self.assertEqual(image_omissions(self.path, 2), {})
        self.assertEqual(image_omissions(self.path, 3)["panel"], "buffer_limit")
        self.assertTrue(image_omissions(self.path, 3)["missing_cards"])
        self.assertIsNone(read_pixels(self.path, self.frames[1]["digest"]))
        self.assertEqual(self.o.pending.status()["pending"], 0)
        self.assertEqual(self.o.pending.omitted, 4)
        self.assertLessEqual(self.o.pending.max_raw, self.o.pending.images)
        self.assertEqual(self.o.saved, self.o.decoded)

    def test_writer_pressure_yields_only_the_optional_burst(self):
        from test_order_capture import region

        for frame in self.frames[:3]:
            self.o.pending.begin(frame, self.reader.calibration)
        frame = region()
        self.o._poll(5, True, True, lambda *_: frame)
        self.o.trigger.set()
        self.o.edit_trigger.set()
        self.o._poll(5.25, True, True, lambda *_: frame)
        self.assertEqual(self.o.accepted, 1)
        self.o._poll(5.5, True, True, lambda *_: frame)
        self.assertEqual(self.o.accepted, 2)
        self.assertEqual(self.o.bursts, 0)

    def test_busy_then_release_clear_only_committed_prefix(self):
        class FastTimeout(Store):
            def __init__(self, path):
                super().__init__(path)
                self.db.execute("PRAGMA busy_timeout=10")

        self.launch(FastTimeout)
        with closing(sqlite3.connect(self.path)) as other:
            other.execute("BEGIN IMMEDIATE")
            for x in self.frames:
                self.send(x)
            eventually(lambda: self.o.retries and self.o.recognized == 5)
            self.assertEqual(self.o.health()["status"], "pending")
            self.assertEqual(len(read_events(self.path)), 1)
            self.assertEqual(self.o.saved, 0)
            other.rollback()
        self.assertTrue(self.o.close(12), self.o.fault)
        self.assertEqual(
            [r["at"] for r in read_events(self.path)[1:-1]],
            [x["at"] for x in self.frames],
        )
        self.assertIsNone(self.o.retrying)

    def test_image_error_after_insert_rolls_back_before_body_only_retry(self):
        class Broken(Store):
            def _image(self, *args):
                super()._image(*args)
                raise OSError("sensitive")

        with closing(Broken(":memory:")) as store:
            frame = self.frames[0]
            job = self.o.pending.begin(frame, self.reader.calibration)
            self.o._prepare(job, self.reader, frame)
            self.o._commit(store, job)
            event = store.db.execute("SELECT seq,meta,body FROM events").fetchall()
            self.assertEqual(len(event), 1)
            seq, meta, body = event[0]
            self.assertEqual(seq, 1)
            self.assertEqual(json.loads(meta)["retention"]["panel"], "image_error")
            self.assertNotIn("sensitive", meta)
            self.assertEqual(json.loads(body)["cards"][0]["buy_badge"], 4)
            self.assertEqual(store.used, {"panel": 0, "card": 0})
            self.assertEqual(store.written, 0)
            self.assertEqual(
                store.db.execute("SELECT count(*) FROM images").fetchone()[0], 0
            )

    def test_missing_panel_preserves_tile_and_does_not_create_pending(self):
        self.o.pending = Pending(images=200000)
        with closing(Store(":memory:")) as store:
            for frame in self.frames[:2]:
                job = self.o.pending.begin(frame, self.reader.calibration)
                self.o._prepare(job, self.reader, frame)
                self.o._commit(store, job)
            self.assertEqual(store.recover(self.reader), (0, 0))
            self.assertEqual(
                store.db.execute(
                    "SELECT count(*) FROM images WHERE kind='card'"
                ).fetchone()[0],
                2,
            )
            self.assertEqual(self.o.pending.omitted, 2)
            self.assertEqual(self.o.pending.missing_cards, 0)

    def test_slow_latest_publication_does_not_serialize_capture(self):
        entered, release = Event(), Event()
        published = []

        def stall(_, data):
            entered.set()
            release.wait(10)
            published.append(data["state"])

        with patch.object(Feed, "_write", stall):
            feed = Latest(self.profile, "test")
            try:
                feed.clear("waiting")
                self.assertTrue(entered.wait(3))
                feed.clear("first")
                feed.clear("hidden")
                self.assertEqual(feed.replaced, 1)
                self.assertEqual(published, [])
            finally:
                release.set()
                feed.close()
            eventually(lambda: not feed.publisher.is_alive())
            self.assertNotIn("first", published)
            self.assertEqual(published[-1], "stopped")

    def test_abrupt_exit_preserves_checkpoint_but_not_volatile_suffix(self):
        # Exit only the disposable subprocess after committing one raw source.
        import subprocess
        import sys

        code = """
import os, sys
from order_cards.archive import Store
from test_order_cards import render, sample
store = Store(sys.argv[1])
store.save("prior", sample((19,221,render())), sys.argv[2])
store.db.execute("BEGIN IMMEDIATE")
store._event("prior", "uncommitted", "panel", None, "{}")
os._exit(0)
"""
        subprocess.run(
            [sys.executable, "-B", "-c", code, str(self.path), self.reader.calibration],
            check=True,
            timeout=30,
        )
        self.assertEqual(read_events(self.path), [])
        self.launch()
        self.send(self.frames[1])
        self.assertTrue(self.o.close(10))
        rows = read_events(self.path)
        self.assertEqual([x["kind"] for x in rows], ["panel", "gap", "panel", "gap"])
        self.assertEqual(rows[0]["session"], "prior")
        self.assertEqual(rows[1]["packet"]["reason"], "observer_start")
        self.assertEqual(rows[2]["session"], "test")
        self.assertEqual(self.o.recovered, 1)

    def test_blocked_startup_and_reader_error_have_distinct_boundaries(self):
        entered, release = Event(), Event()

        class Blocked(Store):
            def __init__(self, *args):
                entered.set()
                if not release.wait(10):
                    raise TimeoutError
                super().__init__(*args)

        self.enterContext(patch("order_cards.capture.Store", Blocked))
        self.enterContext(patch("order_cards.capture.Reader", return_value=self.reader))
        self.enterContext(patch.object(Feed, "open"))
        self.addCleanup(self.o.close, 8)
        self.addCleanup(release.set)
        self.o.pending = Pending(images=0)
        self.o.worker.start()
        self.assertTrue(entered.wait(4))
        with patch.object(self.reader, "read", side_effect=ValueError("private")):
            self.send(self.frames[0])
            eventually(lambda: self.o.recognized == 1)
        for frame in self.frames[1:]:
            self.send(frame)
        eventually(lambda: self.o.recognized == len(self.frames))
        self.assertEqual(self.o.health()["persistence"]["volatile"], 5)
        self.assertEqual(self.o.decoded, 0)
        release.set()
        self.assertTrue(self.o.close(12))
        rows = read_events(self.path)
        self.assertEqual(rows[1]["packet"]["reason"], "recognition_failed")
        self.assertNotIn("private", str(rows))
        self.assertEqual(rows[2]["packet"]["cards"][0]["buy_badge"], 24)
        self.assertEqual(self.o.failed, 1)
        self.assertEqual(self.o.decoded, 4)
        self.assertEqual(self.o.pending.omitted, 5)
