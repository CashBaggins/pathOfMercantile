"""Disposable merchant and shadow sessions. Never samples a real desktop."""
from contextlib import closing
import csv
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from merchant_capture.bridge import Bridge
from merchant_capture.live import Session
from merchant_capture.ocr import LocalOCR
from merchant_capture.producer import begin, closed_sessions, drained, ownership
from merchant_capture.runtime import Desktop, serve
from merchant_capture.store import Archive
from merchant_capture.vision import ocr, parse


class ProducerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.profile = Path(temp.name) / "fixture"
        self.folder = self.profile / "live" / "merchant"
        self.folder.mkdir(parents=True)
        self.path = self.folder / "observations.sqlite3"
        rng = np.random.default_rng(28)
        shapes = dict(
            close=(22, 23),
            merchant=(26, 116),
            earnings=(20, 197),
            page=(37, 71),
            ex=(23, 34),
            empty=(38, 38),
        )
        np.savez(
            self.folder / "refs.npz",
            **{
                k: rng.integers(0, 255, shape, dtype=np.uint8)
                for k, shape in shapes.items()
            },
        )

    def rows(self, sql):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(sql).fetchall()

    def health(self):
        return json.loads((self.folder / "health.json").read_text())

    def test_one_writer_empty_stop_pause_resume_and_closed_generation(self):
        with ownership(self.folder):
            with self.assertRaises(TimeoutError), ownership(self.folder, timeout=0):
                self.fail("second owner")
        a = Session(self.folder, "id", None)
        a.start()
        self.assertFalse(a.close(final=False))
        self.assertEqual(closed_sessions(self.path), [])
        with closing(Archive(self.path)) as archive:
            self.assertEqual(begin(archive, "id", time.time()), "id")
            self.assertEqual(self.rows("select count(*) from pending"), [(1,)])
            self.assertEqual(closed_sessions(self.path), [])
        # Abandoned open producer. Pending input and the interruption survive.
        resumed = Session(self.folder, "id", None)
        resumed.start()
        self.assertTrue(resumed.close())
        self.assertEqual(closed_sessions(self.path), ["id"])
        self.assertEqual(self.rows("select count(*) from fact"), [(3,)])
        with closing(Archive(self.path)) as archive:
            with self.assertRaises(sqlite3.IntegrityError), archive.db:
                archive.add("live/id", time.time(), "notice")
            self.assertEqual(begin(archive, "id", time.time()), "id.2")
            drained(archive, "id.2", time.time(), final=True)
            self.assertEqual(
                self.rows("select gold_session from producer"), [("id",), ("id",)]
            )
            self.assertEqual(closed_sessions(self.path), ["id", "id.2"])

    def test_legacy_pending_recognition_and_crash_recovery(self):
        with closing(Archive(self.path)) as archive, archive.db:
            begin(archive, "abandoned", 0)
            archive.add("live/abandoned", 1, "notice")
            archive.db.executescript(
                "DROP TRIGGER enqueue_input;DROP TABLE pending;DROP TABLE capture_schema;"
            )
        current = Session(self.folder, "new", None)
        current.start()
        self.assertTrue(current.close())
        self.assertEqual(closed_sessions(self.path), ["abandoned", "new"])
        self.assertEqual(
            self.rows(
                "select distinct json_extract(body,'$.reason') from fact where json_extract(body,'$.kind')='gap' order by 1"
            ),
            [("no usable observations",), ("producer interrupted",)],
        )
        self.assertEqual(self.rows("select count(*) from pending"), [(0,)])

    def test_writer_drains_even_if_reader_exits_early(self):
        a = Session(self.folder, "pending", None)
        # The next process must finish committed jobs before consumer finalization.
        with patch.object(a, "recognize", lambda: None):
            a.start()
            for n in range(6):
                self.assertTrue(a.enqueue(n, "notice"))
            self.assertFalse(a.close())
        self.assertEqual(self.rows("select state from producer"), [("drained",)])
        self.assertEqual(self.rows("select count(*) from pending"), [(6,)])
        self.assertEqual(closed_sessions(self.path), [])
        b = Session(self.folder, "next", None)
        b.start()
        b.enqueue(11, "notice")
        b.enqueue(11, "notice")
        self.assertTrue(b.close())
        self.assertEqual(closed_sessions(self.path), ["pending", "next"])
        self.assertEqual(self.rows("select count(*) from fact"), [(7,)])

    def test_slow_writer_never_publishes_closed_early(self):
        started, release = threading.Event(), threading.Event()
        add = Archive.add

        def blocked(store, *args, **kwargs):
            started.set()
            release.wait(4)
            return add(store, *args, **kwargs)

        with patch.object(Archive, "add", blocked):
            a = Session(self.folder, "pending", None)
            a.start()
            try:
                a.enqueue(0, "notice")
                self.assertTrue(started.wait(3))
                self.assertFalse(a.close(timeout=0.01))
                self.assertEqual(self.rows("select state from producer"), [("open",)])
            finally:
                release.set()
                for thread in a.threads:
                    thread.join(4)

    def test_failure_isolation_and_ineligible_desktop(self):
        fake = object.__new__(Desktop)
        fake.pid = 7
        fake.win = Mock()
        fake.grabber = Mock()
        fake.process = Mock()
        msg = dict(hwnd=13, pid=7, t=time.monotonic(), panel="merchant", eligible=True)
        fake.win.GetForegroundWindow.return_value = 123
        with patch(
            "merchant_capture.runtime.attach", side_effect=RuntimeError
        ), self.assertLogs("merchant_capture.runtime"):
            serve(
                self.profile,
                "one",
                map(json.dumps, [dict(msg, t=0), dict(msg, pid=9), msg]),
                fake,
            )
        fake.grabber.grab.assert_not_called()
        self.assertFalse(self.health()["consumer"])
        self.assertEqual(self.health()["state"], "paused")
        self.assertEqual(self.health()["evidence"], "gaps_only")
        self.assertEqual(self.health()["capture"]["status"], "gaps_only")
        self.assertEqual(self.health()["capture"]["complete"], 0)
        self.assertIn(
            ("recorder disconnected",),
            self.rows("select json_extract(body,'$.reason') from fact"),
        )
        with patch(
            "merchant_capture.bridge.subprocess.Popen", side_effect=OSError
        ), patch("builtins.print"):
            bridge = Bridge(self.profile, "two").start()
            bridge.poll(0, 0, False, None)
            bridge.close()

    def test_fallback_single_threaded_ocr(self):
        reader = LocalOCR("fake")
        with patch.object(reader, "load", side_effect=OSError) as load, patch(
            "merchant_capture.vision.run", return_value=b""
        ) as run:
            for _ in range(2):
                self.assertEqual(ocr(np.zeros((5, 6), np.uint8), reader), [])
            load.assert_called_once()
            self.assertEqual(run.call_count, 2)

    def test_real_consumer_with_temporary_history_pause_and_final_drain(self):
        import campaign_gold
        from gold_sessions import iso
        from wealth import FIELDS, EX

        t = time.time() - 40
        with closing(sqlite3.connect(self.profile / "observations.sqlite3")) as db, db:
            campaign_gold.initialize(db)
            db.execute(
                "INSERT INTO gold_sessions VALUES(?,?,?,?,NULL)",
                ("one", t, t + 30, t + 30),
            )
        path = self.profile / "live" / "wealth_log.csv"
        with path.open("w", newline="") as f:
            out = csv.DictWriter(f, fieldnames=[*FIELDS, EX])
            out.writeheader()
            for at, amount in ((t, 6), (t + 20, 16)):
                out.writerow(dict(Timestamp=iso(at), Event="Inventory", **{EX: amount}))
        before = path.read_bytes()

        def tick(owner, msg):
            if msg["at"] == 0:
                owner.enqueue(t, "notice", through=t + 1)
            elif msg["at"] >= 3:
                # Four durable native grid inputs, covering both sides of a
                # withdrawal and six existing orbs in the bag.
                amount = 6 if msg["at"] < 4 else 16
                owner.enqueue(
                    t + msg["at"],
                    "balance",
                    np.full((16, 16, 3), amount, np.uint8),
                    native=True,
                )
            else:
                owner.enqueue(
                    t + msg["at"],
                    "notice",
                    np.full((16, 16), 12, np.uint8),
                    side=1881,
                    ys=[500, 550],
                )

        def grids(pixels):
            bag = int(pixels[0, 0, 0])
            items = [
                dict(name=EX, n=n, side=side, slot=0, reason=None)
                for side, n in (("bag", bag), ("merchant", 16 - bag))
                if n
            ]
            return dict(
                visible=True,
                native_bag={EX: bag},
                controls=dict(bag=0.98),
                items=items,
                problems=[],
            )

        row = dict(side=1881, read=parse("Your Knife has sold for 5x Exalted Orb."))
        desktop = Mock(tick=tick)

        def play(final, at):
            events = [dict(at=i) for i in at] + [dict(stop=True, final=final)]
            with patch(
                "merchant_capture.store.read_notice", return_value=[row, row]
            ), patch("merchant_capture.live.Reader.native", side_effect=grids):
                serve(self.profile, "one", map(json.dumps, events), desktop)

        play(False, [0, 1.25, 1.5, 1.5, 3, 3.2, 4, 4.2])
        folder = self.profile / "shadow"
        self.assertEqual(self.health()["earnings"], "Paused")
        with closing(sqlite3.connect(folder / "experimental.sqlite")) as db:
            self.assertEqual(db.execute("select count(*) from sealed").fetchone(), (0,))
        play(True, [])
        self.assertEqual(self.health()["state"], "closed")
        self.assertEqual(self.health()["earnings"], "Complete")
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue((folder / "index.html").is_file())
        with closing(sqlite3.connect(folder / "experimental.sqlite")) as db:
            self.assertEqual(
                db.execute("select session from sealed").fetchall(), [("one",)]
            )
            self.assertEqual(
                db.execute("select samples from generations").fetchall(), [(8,)]
            )
            self.assertEqual(
                db.execute(
                    "select json_extract(body,'$.bag_before.\"Exalted Orb\"'),"
                    " json_extract(body,'$.bag_after.\"Exalted Orb\"') from input"
                    " where json_extract(body,'$.kind')='collection'"
                ).fetchall(),
                [(6, 16)],
            )
            self.assertEqual(
                db.execute(
                    "select count(*) from input where json_extract(body,'$.kind')='sale'"
                ).fetchone(),
                (2,),
            )
