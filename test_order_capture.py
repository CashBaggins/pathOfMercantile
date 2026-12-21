"""No desktop access, recordings or trade state needed."""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

import cv2 as cv
import numpy as np

import activity_reader
from merchant_capture.live import Timings
from merchant_capture.runtime import Desktop, serve
from order_cards.archive import (
    Store,
    capture_folder,
    read_events,
    read_pixels,
    spool_path,
)
from order_cards.calibrate import build
from order_cards.capture import Observer
from order_cards.reader import Reader
from test_order_cards import ART, EMPTY, SINGLE, render, sample


def region(centered=False):
    """Native BGRA guarded rectangle with a real heading and a synthetic grid."""
    frame = np.zeros((810, 1104, 4), np.uint8)
    x, y, w, h = activity_reader.TITLES["exchange"]
    x += 334 if centered else 0
    header = cv.resize(activity_reader.signatures()["exchange"], (w, h))
    frame[y - 111 : y - 111 + h, x - 240 : x - 240 + w, :3] = header[:, :, None]
    offset = 338 if centered else 4
    frame[45:809, offset : offset + 758, :3] = sample(
        (19, 221, render()), centered=centered
    )["pixels"]
    return cv.resize(frame, (1472, 1080), interpolation=cv.INTER_CUBIC)


class CaptureTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.profile = Path(temp.name) / "fixture"
        self.folder = capture_folder(self.profile)
        self.folder.mkdir(parents=True)
        self.path = spool_path(self.profile)
        self.pack = self.folder / "controls.npz"
        examples = []
        for label, badges in [
            ("listed", ("0", "12")),
            ("completed", ("24", "0")),
            ("cancelled", ("0", "1")),
        ]:
            examples.append(
                (
                    render(label, badges),
                    label,
                    ("24", "12"),
                    [
                        (name, value, [8] * len(value))
                        for name, value in zip(ART, badges)
                    ],
                )
            )
        build(examples, EMPTY, self.pack, single_counter=SINGLE)
        self.reader = Reader(self.pack, ART)
        self.frame = sample((19, 221, render()))

    def test_pending_interruption_delta_recovery_and_multiple_sessions(self):
        with closing(Store(self.path)) as s:
            a = s.save("one", self.frame, self.reader.calibration)
            self.assertFalse(read_events(self.path))
            s.decode(a, self.reader)
            frame = sample((19, 221, render("completed", ("24", "0"))), sec=2)
            b = s.save("one", frame, self.reader.calibration)
            self.assertEqual(len(read_events(self.path)), 1)
        with closing(Store(self.path)) as s:
            self.assertEqual(s.recover(self.reader), (1, 0))
            self.assertEqual(s.recover(self.reader), (0, 0))
            self.assertIsNotNone(
                s.db.execute(
                    "SELECT base FROM images WHERE digest=?", (frame["digest"],)
                ).fetchone()[0]
            )
            s.gap("two", frame["at"], frame["at"], "observer_start")
            c = s.save("two", self.frame, self.reader.calibration)
            s.decode(c, self.reader)
        events = read_events(self.path)
        self.assertEqual([e["seq"] for e in events], [a, b, b + 1, c])
        self.assertEqual([e["session"] for e in events], ["one", "one", "two", "two"])
        self.assertEqual(read_events(self.path, after=b, limit=1)[0]["kind"], "gap")
        np.testing.assert_array_equal(
            read_pixels(self.path, frame["digest"]), frame["pixels"]
        )
        digest = events[0]["packet"]["cards"][0]["card_digest"]
        np.testing.assert_array_equal(read_pixels(self.path, digest), render())

    def test_expiry_never_breaks_retained_deltas(self):
        rng = np.random.default_rng(83)
        with closing(Store(self.path, panels=140000, cards=60000, events=3)) as s:
            for i in range(8):
                frame = sample((19, 221, render()), sec=i)
                frame["pixels"][:20] = rng.integers(
                    0, 256, (20, 758, 3), dtype=np.uint8
                )
                frame["digest"] = sha256(frame["pixels"]).hexdigest()
                seq = s.save("one", frame, self.reader.calibration)
                s.decode(seq, self.reader)
            self.assertLessEqual(s.used["panel"], 140000)
            self.assertGreater(s.expired["panel"], 0)
            for (digest,) in s.db.execute("SELECT digest FROM images"):
                self.assertIsNotNone(read_pixels(self.path, digest))
        items = read_events(self.path)
        self.assertEqual([e["seq"] for e in items], [6, 7, 8])
        self.assertIsNone(read_pixels(self.path, "expired"))

    def test_corrupt_or_different_calibration_never_becomes_zero_cards(self):
        with closing(Store(self.path)) as s:
            s.save("one", self.frame, "older")
            self.assertEqual(s.recover(self.reader), (1, 1))
            s.save("one", self.frame, self.reader.calibration)
            with s.db:
                s.db.execute("UPDATE images SET data=x'0000'")
            self.assertEqual(s.recover(self.reader), (1, 1))
        self.assertEqual(
            [e["packet"]["reason"] for e in read_events(self.path)],
            ["recognition_failed"] * 2,
        )

    def test_hidden_guard_queue_pressure_and_recovery(self):
        o = Observer(self.profile, "test", Timings())
        o.ready = True  # Leave the consumer stopped to reproduce backpressure.
        capture = Mock(return_value=region())
        o._poll(1, False, True, capture)
        o._poll(2, True, False, capture)
        capture.assert_not_called()
        o._poll(3, True, True, lambda *_: None)
        self.assertEqual(o.health()["status"], "gaps_only")
        o._poll(3.5, True, True, lambda *_: np.zeros((1080, 1472, 4), np.uint8))
        for t in (4, 4.5, 5, 5.5):
            o._poll(t, True, True, capture)
        self.assertEqual(o.drops, 1)
        self.assertEqual(o.high_water, 3)
        self.assertEqual(capture.call_count, 3)
        s = o.sampler.out.get_nowait()
        self.assertEqual(set(s["gap"]["causes"]), {"covered", "unverified_layout"})
        self.assertEqual(s["layout"], "inventory")
        o._poll(6, True, True, lambda *_: region(True))
        for _ in range(3):
            s = o.sampler.out.get_nowait()
        self.assertEqual(s["layout"], "centered")
        self.assertEqual(s["gap"]["drops"], 1)
        o._poll(7, False, False, capture)
        self.assertEqual(o.sampler.close_gap()["reason"], "away")

    def test_capture_error_is_visible_without_private_exception_text(self):
        o = Observer(self.profile, "test", Timings())
        o.ready = True
        o._poll(1, True, True, Mock(side_effect=ValueError("private text")))
        health = o.health()
        self.assertEqual(health["status"], "gaps_only")
        self.assertEqual(health["last_failure"]["reason"], "capture_failed")
        self.assertEqual(health["last_failure"]["detail"], "ValueError")
        gap = o.sampler.close_gap()
        self.assertEqual(gap["details"]["capture_failed"], "ValueError")
        self.assertNotIn("private text", repr((health, gap)))

    def test_cadence_bursts_are_bounded_and_do_not_compound_tick_lag(self):
        o = Observer(self.profile, "test", Timings())
        c = Mock(return_value=region())
        for t in (10, 10.26, 10.52, 10.78, 11, 11.25):
            o._poll(t, True, True, c)
        self.assertEqual(c.call_count, 3)
        for _ in range(3):
            o.sampler.out.get_nowait()
        for t in (11.26, 11.51, 11.76):
            o.trigger.set()
            o._poll(t, True, True, c)
        self.assertEqual(o.bursts, 1)
        self.assertEqual(c.call_count, 6)

    def test_guarded_worker_no_trade_sink_and_health(self):
        merchant = self.profile / "live" / "merchant"
        merchant.mkdir(parents=True)
        refs = dict(
            close=(22, 23),
            merchant=(26, 116),
            earnings=(20, 197),
            page=(37, 71),
            ex=(23, 34),
            empty=(38, 38),
        )
        np.savez(
            merchant / "refs.npz",
            **{
                k: np.random.default_rng(24).integers(0, 256, shape, np.uint8)
                for k, shape in refs.items()
            },
        )
        d = object.__new__(Desktop)
        d.pid, d.win, d.process, d.grabber = 7, Mock(), Mock(), Mock()
        d.win.GetForegroundWindow.return_value = 13
        d.process.GetWindowThreadProcessId.return_value = (3, 7)
        d.win.GetWindowText.return_value = "Path of Exile 2"
        d.win.GetClientRect.return_value = (0, 0, 2560, 1440)
        d.win.ClientToScreen.side_effect = lambda hwnd, pt: pt
        d.win.WindowFromPoint.side_effect = lambda pt: 13 if pt[0] < 2550 else 99
        source = region()

        def grab(box):
            x, y, r, b = box
            if box == (320, 148, 1792, 1228):
                return source
            return np.zeros((b - y, r - x, 4), np.uint8)

        d.grabber.grab.side_effect = grab

        def lines():
            yield json.dumps(
                dict(
                    hwnd=13,
                    pid=7,
                    eligible=True,
                    t=time.monotonic(),
                    panel=None,
                    exchange_hint=True,
                )
            )
            yield json.dumps(
                dict(
                    hwnd=13, pid=7, eligible=False, t=time.monotonic(), panel="exchange"
                )
            )
            yield json.dumps(dict(stop=True, final=True))

        with patch("merchant_capture.runtime.attach", return_value=None), patch(
            "order_cards.capture.Reader", return_value=self.reader
        ):
            serve(self.profile, "test", lines(), d)
        health = json.loads((merchant / "health.json").read_text())
        self.assertEqual(health["capture"]["complete"], 1)
        self.assertEqual(health["exchange"]["decoded"], 1)
        self.assertTrue(health["exchange"]["finished"])
        events = read_events(self.path)
        self.assertEqual([e["kind"] for e in events], ["gap", "panel", "gap", "gap"])
        self.assertEqual(events[2]["packet"]["reason"], "away")
        self.assertEqual(events[1]["packet"]["session"], "test")
        self.assertTrue(events[1]["packet"]["cards"])
        self.assertFalse(list(self.profile.rglob("*.csv")))

    def test_missing_pack_is_explicit_and_does_not_start_sampling(self):
        self.pack.unlink()
        o = Observer(self.profile, "test", Timings())
        with self.assertLogs("order_cards.capture"):
            o.start()
        callback = Mock()
        o.poll(True, True, callback)
        self.assertEqual(o.health()["status"], "failed")
        self.assertIn("controls", o.health()["fault"])
        callback.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_worker_recovers_unfinished_panel_and_flushes_final_failure(self):
        with closing(Store(self.path)) as s:
            s.save("prior", self.frame, self.reader.calibration)
        o = Observer(self.profile, "new", Timings())
        with patch("order_cards.capture.Reader", return_value=self.reader):
            o.start()
            o.poll(True, True, lambda *_: None)
            self.assertTrue(o.close(5))
        self.assertEqual(o.health()["status"], "gaps_only")
        self.assertEqual(o.recovered, 1)
        events = read_events(self.path)
        self.assertEqual(events[0]["packet"]["session"], "prior")
        self.assertEqual(
            [e["packet"]["reason"] for e in events[1:]],
            ["observer_start", "covered", "observer_stop"],
        )

    @unittest.skipUnless(
        os.getenv("ORDER_CARD_REGRESSION"), "Private reviewed crops optional"
    )
    def test_reviewed_fields(self):
        path = Path(os.environ["ORDER_CARD_REGRESSION"])
        controls = Path(os.environ["ORDER_CARD_CONTROLS"])
        r = Reader(controls)
        reviewed = json.loads(path.read_bytes())["reviewed"]
        self.assertTrue(reviewed)
        for case in reviewed:
            with self.subTest(t=case["t"], slot=case["card"]):
                strip = cv.imread(str(path.parent / case["file"]))
                grid = np.zeros((764, 758, 3), np.uint8)
                grid[: len(strip)] = strip
                x, y = r.locate(grid)[case["card"]]
                card = r.decode(grid[y : y + 102, x : x + 330])
                for key, expected in case["expected"].items():
                    self.assertEqual(card[key], expected, key)
