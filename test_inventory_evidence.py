"""Offline-only guarded capture, transport and persistence controls."""
from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import currency_tab as ct
import gold_sessions
import inventory_evidence as ie
import inventory_feed as feed
import test_paired_cells as pairs
import test_partial_runtime as runtime


def stamp():
    return datetime.now(timezone.utc).isoformat()


def fixture(case, paired=False):
    desktop = runtime.Integrated()
    desktop.setUp()
    case.addCleanup(desktop.doCleanups)
    desktop.start()
    buf = bytearray(feed.SIZE)
    desktop.ui.inventory_publisher = ie.Publisher("test", buffer=buf)
    if not paired:
        ct.crop(desktop.fake.rgb, ct.ANCHORS[0])[:] = 0
    desktop.recorder = feed.Recorder("test", buffer=buf)
    desktop.drain = lambda: desktop.recorder.take(1, "zone", 2, None, "visible")
    desktop.drain()
    return desktop


@unittest.skipUnless(sys.platform == "win32", "mocked Windows API")
class Integrated(unittest.TestCase):
    def test_held_pair_is_only_slot_evidence_and_no_second_pass(self):
        desktop = fixture(self, paired=True)
        desktop.fake.draw(ct.BAG[40], "Chaos Orb", "2")
        desktop.fake.draw(ct.BAG[51], "Verisium", "75")
        x, y = ct.BAG[50]
        desktop.fake.rgb[y:y+68, x:x+68] = 0
        before = desktop.wallet.read_bytes()
        reader = desktop.source.reader
        with patch.object(reader, "read_slot", wraps=reader.read_slot) as reads:
            desktop.tick()
            self.assertEqual(reads.call_count, 111)
        first, = desktop.drain()
        self.assertTrue(first["held"])
        self.assertEqual(first["panel"], "currency")
        self.assertEqual(first["mask"][50], "o")
        self.assertEqual([i[:3] for i in first["items"]], [[40, "Chaos Orb", 2], [51, "Verisium", 75]])
        self.assertEqual(desktop.drain(), [])
        desktop.tick(2)
        self.assertTrue(desktop.sync.pending)
        self.assertIsNone(desktop.ui.currency_feed.fresh_bag(0))
        self.assertEqual(desktop.wallet.read_bytes(), before)

    def test_hover_suppression_no_inference_on_close_or_reopen(self):
        d = fixture(self)
        d.fake.draw(ct.BAG[48], "Orb of Transmutation", "1")
        d.fake.draw(ct.BAG[59], "Scroll of Wisdom", "4")
        d.pointer.return_value = ct.BAG[48]
        d.tick()
        filtered, = d.drain()
        self.assertTrue(filtered["cursor"])
        self.assertEqual(filtered["mask"], "~"*48 + "c" + "~"*10 + "+")
        self.assertNotIn("Transmutation", json.dumps(filtered))
        self.assertEqual(filtered["items"][0][:3], [59, "Scroll of Wisdom", 4])
        d.pointer.return_value = (1200, 700)
        d.tick()
        d.fg.return_value = 0
        d.tick()
        d.fg.return_value = 12
        d.tick()
        first, boundary, reopened = d.drain()
        self.assertEqual(first["mask"][48], "+")
        self.assertEqual(boundary["gap"], "Away")
        self.assertNotIn("items", boundary)
        self.assertNotEqual(first["id"], reopened["id"])
        self.assertEqual(reopened["repeated"], 0)

    def test_pair_pointer_veto_audit_failure_and_corrupt_title(self):
        d = fixture(self, paired=True)
        d.pointer.return_value = ct.BAG[4]
        d.tick()
        self.assertEqual(d.drain()[0]["gap"], "Move cursor")
        d.pointer.return_value = (1200, 700)
        d.ui.audit_window = SimpleNamespace(winfo_exists=lambda: True)
        d.tick()
        self.assertEqual(d.drain()[0]["gap"], "audit open")
        d.ui.audit_window = None
        ct.crop(d.fake.rgb, ct.ANCHORS[4])[:] = 0
        d.tick()
        self.assertEqual(d.drain()[0]["gap"], "grid unconfirmed")

    def test_failure_cannot_veto_reader(self):
        d = fixture(self)
        d.fake.draw(ct.BAG[1])
        with patch.object(d.ui.inventory_publisher, "poll", side_effect=RuntimeError):
            d.tick(3)
        self.assertEqual(d.ui.bag_tracker.matches, 3)
        self.assertEqual(d.ui.currency_feed.fresh_bag(0)["counts"]["Divine Orb"], 1)
        self.assertFalse(d.drain())

    def test_early_sighting_reaches_real_recorder_even_after_close(self):
        import test_capture_reliability as reliability
        d = fixture(self)
        d.fake.draw(ct.BAG[40], "Chaos Orb", "2")
        x, y = ct.BAG[50]
        d.fake.rgb[y:y+68, x:x+68] = 0

        def publish():
            d.tick()
            ct.crop(d.fake.rgb, ct.ANCHORS[3])[:] = 0
            d.tick()

        with (closing(sqlite3.connect(":memory:")) as db,
              patch("inventory_feed.Recorder", return_value=d.recorder)):
            rows = reliability.record_ticks(db, d.ui.currency_feed, publish)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM wallet").fetchone()[0], 0)
        self.assertTrue(all(bag is None and "bag_items" not in trace for _, bag, trace in rows))
        point, gap = [e for _, _, trace in rows for e in trace.get("inventory_v1", [])]
        self.assertEqual(point["visibility_at_receipt"], "hidden")
        self.assertEqual(point["items"][0][:3], [40, "Chaos Orb", 2])
        self.assertEqual(point["mask"][50], "o")
        self.assertIsNone(point["area"])
        self.assertEqual(gap["gap"], "Watching")


class Decisions(unittest.TestCase):
    def setUp(self):
        self.fake = pairs.PairedCapture()
        self.fake.setUp()
        self.addCleanup(self.fake.doCleanups)
        self.r = self.fake.reader

    def test_readable_stacks_survive_unrelated_unknown_and_digit_failure(self):
        self.fake.draw(ct.BAG[2], "Divine Orb", "1")
        self.fake.draw(ct.BAG[8], "Chaos Orb", "2")
        self.fake.draw(ct.BAG[34], "Chaos Orb", "4")
        x, y = ct.BAG[8]
        self.fake.rgb[y:y+24, x:x+68] = 28
        x, y = ct.BAG[11]
        self.fake.rgb[y:y+68, x:x+68] = 47
        s = SimpleNamespace(reader=self.r, status="Bag unclear")
        self.assertIsNone(self.r.read_bag(self.fake.pack, at=stamp()))
        row = ie.sample(s, None, "", False)
        self.assertEqual(row["mask"][8], "q")
        self.assertEqual(row["mask"][11], "u")
        self.assertEqual(row["reasons"], [[8, "digits"]])
        self.assertEqual([a[0] for a in row["art"]], [8])
        self.assertEqual([i[:3] for i in row["items"]],
                         [[2, "Divine Orb", 1], [8, "Chaos Orb", None], [34, "Chaos Orb", 4]])
        self.assertEqual(ie.sample(s, None, "", False), {"gap": "grid unconfirmed"})

    def test_classification_is_conservative(self):
        rows = [(p, (None, None, None, None)) for p in ct.BAG]
        rows[0] = ct.BAG[0], (next(iter(ie._shared())), 1, None, .999)
        rows[1] = ct.BAG[1], ("Scroll of Wisdom", 8, "highlighted", .877)
        rows[2] = ct.BAG[2], ("Exalted Orb", 7, None, float("nan"))
        rows[3] = ct.BAG[3], (None, 5, "icon", .8)
        result = ie._coverage(self.r, rows, None)
        self.assertEqual(result["mask"][:5], "sh?i?")
        self.assertEqual(result["items"], [[1, "Scroll of Wisdom", None, .877]])
        self.assertRaises(ValueError, ie._coverage, self.r, rows[::-1], None)
        self.assertRaises(ValueError, ie._coverage, self.r, rows[:-1], None)

    def test_standalone_source_without_partial_wallet(self):
        with patch("mss.mss"):
            source = ie.ScreenSource()
        self.addCleanup(source.close)
        self.fake.draw(ct.BAG[1])
        source.status = "Check tab"
        self.assertEqual(source.reader.read_bag(self.fake.pack, at=stamp()), {"Divine Orb": 1})
        point = ie.sample(source, None, "", False)
        self.assertEqual(point["panel"], "other_stash")
        self.assertEqual(point["mask"], ".+" + "."*58)


class Transport(unittest.TestCase):
    def setUp(self):
        self.buffer = bytearray(feed.SIZE)
        self.writer = feed.Writer("", buffer=self.buffer)
        self.sink = feed.Recorder("", buffer=self.buffer)
        self.take()

    def take(self, key=1):
        return self.sink.take(key, "area", 12, "vendor", "visible")

    def send(self, qty=3, **overrides):
        self.writer.append(dict(dict(utc=stamp(), mono=time.monotonic(), panel="bag", cursor=False,
                                     mask="+" + "."*59, items=[[0, "Regal Orb", qty, .998]]), **overrides))

    def test_clocks_overrun_truncation_restart_and_bad_cell(self):
        for _ in range(feed.WINDOW + 3):
            self.send()
        self.assertEqual(self.take()[0]["lost"], 3)
        self.send(5)
        self.buffer[feed.HEADER.size + 5] ^= 1
        self.assertEqual(self.take()[0]["gap"], "invalid inventory window")
        self.assertFalse(self.take())
        self.buffer[feed.HEADER.size + 5] ^= 1
        self.assertEqual(self.take()[0]["items"][0][2], 5)
        self.writer = feed.Writer("", buffer=self.buffer)
        self.send(7)
        gap, point = self.take()
        self.assertEqual(gap["gap"], "source restarted")
        self.assertEqual(point["items"][0][2], 7)
        self.send(0)
        self.assertEqual(self.take()[0]["gap"], "invalid inventory sample")
        self.send(4)
        self.assertEqual(self.take()[0]["items"][0][2], 4)

    def test_transition_and_interruption_preserve_points_without_zone_claim(self):
        self.send()
        self.send(7)
        a, b = self.take(2)
        self.assertIsNone(a["seed"])
        self.assertIsNone(b["area"])
        self.assertEqual(b["context_gap"], "revision changed")
        self.assertEqual(b["items"][0][2], 7)
        # Bracket a point strictly inside two recorder ticks, even with the
        # coarse wall clock on the Windows runtime.
        time.sleep(.02)
        self.send(7)
        time.sleep(.02)
        self.assertEqual(self.take(2)[0]["area"], "area")
        self.send()
        self.assertIsNone(self.take(None)[0]["area"])
        self.send(utc="2000-01-01T00:00:00+00:00")
        self.assertEqual(self.take()[0]["gap"], "late or clock mismatch")
        self.send()
        restarted = feed.Recorder("", buffer=self.buffer)
        self.assertFalse(restarted.take(1, "area", 12, None, "visible"))

    def test_delayed_source_is_bracketed_only_across_unbroken_valid_ticks(self):
        origin = time.monotonic() + 10
        wall = time.time() + 10
        for i, interruption in enumerate(("none", "focus", "seed", "revision", "late",
                                          "clock", "guard", "restart", "overrun")):
            with self.subTest(interruption=interruption):
                start = origin + i*5
                boot = wall + i*5
                def tick(offset, key=1, seed=12):
                    with (patch.object(feed.time, "monotonic", return_value=start + offset),
                          patch.object(feed.time, "time", return_value=boot + offset)):
                        return self.sink.take(key, "area", seed, "stash", "visible")
                tick(0)
                tick(.20, None if interruption == "focus" else 2 if interruption == "revision" else 1,
                     34 if interruption == "seed" else 12)
                tick(.30)
                if interruption == "restart":
                    self.writer = feed.Writer("", buffer=self.buffer)
                if interruption == "overrun":
                    self.writer.seq += 2
                if interruption == "guard":
                    self.writer.append(dict(gap="Away", mono=start+.04,
                                            utc=datetime.fromtimestamp(boot+.04, timezone.utc).isoformat()))
                utc = datetime.fromtimestamp(boot + (.19 if interruption == "clock" else .05),
                                             timezone.utc).isoformat()
                self.send(7, mono=start+.05, utc=utc)
                point = tick(1.6 if interruption == "late" else .55)[-1]
                self.assertEqual((point["utc"], point["items"][0][2]), (utc, 7))
                if interruption == "none":
                    self.assertEqual((point["area"], point["seed"]), ("area", 12))
                    self.assertEqual(point["context_bracket"], "delayed")
                else:
                    self.assertIsNone(point["area"])
                    self.assertIsNone(point["seed"])
                    self.assertIn("context_gap", point)

    def test_stable_samples_and_archive_isolation(self):
        time.sleep(.02)
        for _ in range(6):
            self.send()
        self.send(2)
        time.sleep(.02)
        rows = self.take()
        self.assertEqual([p["repeated"] for p in rows], [0, 1, 0])
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE wallet(observed_utc)")
            gold_sessions.install(db)
            session = gold_sessions.Session(db, 100)
            ctx = SimpleNamespace(code="area", scene="test", level=1)
            session.update(101, "foreground", "visible", ctx, trace={"inventory_v1": rows})
            session.update(102, "foreground", "hidden", ctx)
            session.finish()
            saved, = db.execute("SELECT bag,trace FROM gold_states WHERE trace IS NOT NULL").fetchall()
            self.assertIsNone(saved[0])
            self.assertEqual(json.loads(saved[1]), {"inventory_v1": rows})
            self.assertFalse(db.execute("SELECT * FROM wallet").fetchall())
