"""Offline capture boundaries. All pixels, processes and wallet state are fixtures."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2 as cv
import numpy as np

import campaign_gold
from currency_status import CurrencyFeed
from currency_tab import BAG, BagTracker, Reader, cell_evidence
from gold_sessions import Session
from merchant_capture.live import Probe, Session as Merchant, pair
from merchant_capture.runtime import Desktop, status


NAME = "Divine Orb"
UTC = "2026-01-01T12:00:00+00:00"


def packet(t, qty=1):
    return cell_evidence(
        [dict(row=3, column=12, item=NAME, quantity=qty, icon_score=0.99)], (), t, UTC
    )


def feeds():
    buf = bytearray(CurrencyFeed.SIZE)
    return CurrencyFeed("test", buffer=buf), CurrencyFeed("test", buffer=buf)


def record_ticks(db, reader, publish):
    """Real recorder and SQLite writer with a bag close before the next poll."""
    tick = 0
    ctx = campaign_gold.Context(Path("unused"))
    ctx.code, ctx.scene, ctx.level = "MapTest", "Test", 68

    def sleep(_):
        nonlocal tick
        if tick == 0:
            publish()
        tick += 1

    def blank(rect):
        x, y, r, b = rect
        return SimpleNamespace(rgb=bytes([tick]) * ((r - x) * (b - y) * 3))

    clock = SimpleNamespace(
        time=lambda: 10 + tick * 0.25, monotonic=lambda: 10 + tick * 0.25, sleep=sleep
    )
    with (
        patch.dict("os.environ", POM_DESKTOP_GAME="42", POM_INVENTORY_HINT_PILOT="0"),
        patch("session.desktop_stop", return_value=None),
        patch.multiple(
            "win32gui",
            FindWindow=lambda *_: 10,
            GetForegroundWindow=lambda: 10,
            GetClientRect=lambda _: (0, 0, 2560, 1440),
            ClientToScreen=lambda _, pt: pt,
            WindowFromPoint=lambda _: 10,
        ),
        patch("win32process.GetWindowThreadProcessId", return_value=(3, 42)),
        patch("win32api.OpenProcess", return_value=77),
        patch(
            "win32event.WaitForSingleObject",
            side_effect=lambda *_: 0 if tick >= 3 else 258,
        ),
        patch("mss.mss") as screen,
        patch("ascan.league_clock"),
        patch("ascan_settings.read_json", return_value={}),
        patch("capture_evidence.Evidence"),
        patch("activity_reader.Probe", return_value=None),
        patch("grind_reader.PlayProbe", return_value=None),
        patch("monitor_xp.BarSampler") as xp,
        patch("currency_status.CurrencyFeed", return_value=reader),
        patch.object(campaign_gold, "Context", return_value=ctx),
        patch.object(ctx, "poll", return_value=("MapTest", "Test", 68)),
        patch.object(campaign_gold, "time", clock),
        patch.object(
            campaign_gold,
            "read_balance",
            side_effect=lambda _: 100 if tick == 0 else None,
        ),
        patch.object(campaign_gold, "has_wallet_icon", return_value=False),
        patch("builtins.print"),
    ):
        screen.return_value.__enter__.return_value.grab.side_effect = blank
        xp.return_value.poll.return_value = None
        campaign_gold.initialize(db)
        session = Session(db, 10)
        campaign_gold.observe(db, session)
        session.finish()
    return [
        (v, bag, json.loads(trace))
        for v, bag, trace in db.execute(
            "select wallet_state,bag,trace from gold_states where trace is not null order by start"
        )
    ]


class PointEvidenceTests(unittest.TestCase):
    def test_single_read_is_per_slot_and_excludes_highlights_and_unknowns(self):
        r = object.__new__(Reader)
        r.matches = lambda *_: True
        r.tracked = (NAME, "Scroll of Wisdom")
        choices = {
            BAG[0]: (None, None, "icon", 0.91),
            BAG[1]: ("Scroll of Wisdom", 5, "highlighted", 0.83),
            BAG[2]: (NAME, 3, "digits", 0.99),
            BAG[35]: (NAME, 1, None, 0.99),
            BAG[47]: (NAME, 2, None, 0.98),
        }
        r.read_slot = lambda _, xy, *a, **kw: choices.get(xy, (None, 0, None, None))
        self.assertIsNone(r.read_bag(np.zeros((374, 860, 3), np.uint8)))
        self.assertEqual(
            [(x["row"], x["column"], x["quantity"]) for x in r.cells],
            [(3, 12, 1), (4, 12, 2)],
        )
        self.assertEqual(r.sightings[NAME], 3)
        self.assertIsNotNone(cell_evidence(r.cells, [BAG[0], BAG[1]], 10, UTC))
        self.assertIsNone(cell_evidence(r.cells, [BAG[0], BAG[47]], 10, UTC))
        r.matches = lambda *_: False
        self.assertIsNone(r.read_bag(np.zeros((374, 860, 3), np.uint8)))
        self.assertEqual(r.cells, [])

    @unittest.skipUnless(
        sys.platform == "win32", "Windows recorder with simulated desktop"
    )
    def test_single_poll_through_gui_feed_and_hidden_recorder_tick(self):
        from gui import WealthTrackerWindow

        writer, reader = feeds()
        source = SimpleNamespace(
            status="Bag unclear", bag=None, sightings={NAME: 1}, poll=lambda: None
        )
        sync = SimpleNamespace(
            last_read=None,
            observe=lambda _: False,
            matches=0,
            coverage={},
            display_status=str,
        )
        ui = SimpleNamespace(
            source=source,
            sync=sync,
            audit_window=None,
            report=None,
            bag_tracker=BagTracker(),
            currency_feed=writer,
            reader_status="",
            after=Mock(),
            poll_reader=Mock(),
        )

        def publish():
            source.cells = packet(time.monotonic())
            WealthTrackerWindow.poll_reader(ui)
            source.status, source.cells, source.sightings = "Watching", None, {}
            WealthTrackerWindow.poll_reader(ui)

        with closing(sqlite3.connect(":memory:")) as db:
            rows = record_ticks(db, reader, publish)
            self.assertEqual(db.execute("select count(*) from wallet").fetchone()[0], 0)
        self.assertTrue(
            all(bag is None and "bag_items" not in trace for _, bag, trace in rows)
        )
        [(state, event)] = [
            (v, e) for v, _, trace in rows for e in trace.get("bag_cells", [])
        ]
        self.assertEqual(state, "hidden")
        self.assertEqual(event["utc"], UTC)
        self.assertEqual(event["items"], packet(0)["items"])
        self.assertIsNone(reader.read()["total"])

    def test_no_replay_across_zone_focus_or_timeout(self):
        writer, reader = feeds()
        with patch("currency_status.time.monotonic") as clock:
            clock.return_value = 2
            self.assertFalse(reader.take_cells(1))
            for n in range(3):
                clock.return_value = 2.1 + n * 0.1
                writer.publish(
                    None,
                    "Bag unclear",
                    None,
                    cells=packet(clock.return_value),
                    sightings={NAME: 1},
                )
                self.assertEqual(len(reader.take_cells(1)), int(n == 0))
                self.assertIsNone(reader.fresh_bag(2))
                self.assertEqual(reader.fresh_items(2), {NAME: 1} if n == 2 else {})
            clock.return_value = 2.4
            writer.publish(None, "Bag unclear", None, cells=packet(2.4, 2))
            clock.return_value = 2.5
            self.assertFalse(reader.take_cells(2))
            self.assertFalse(reader.take_cells(2))
            writer.publish(None, "Bag unclear", None, cells=packet(2.5, 3))
            self.assertFalse(reader.take_cells(None))
            clock.return_value = 2.6
            self.assertFalse(reader.take_cells(2))
            writer.publish(None, "Bag unclear", None, cells=packet(2.6, 4))
            clock.return_value = 4
            self.assertFalse(reader.take_cells(2))

    def test_bad_optional_cells_do_not_block_confirmed_bag(self):
        writer, reader = feeds()
        reader.take_cells(0)
        bag = dict(stash=False, counts={NAME: 12})
        for changed in (
            dict(quantity=0),
            dict(quantity=True),
            dict(row=6),
            dict(icon_score=float("nan")),
            dict(item=None),
        ):
            frame = packet(time.monotonic())
            frame["items"][0].update(changed)
            writer.publish(None, "Checked", None, cells=frame, bag=bag)
            self.assertFalse(reader.take_cells(0))
            self.assertEqual(reader.fresh_bag(0), bag)

    def test_bounded_burst_survives_close_without_changing_wallet(self):
        writer, reader = feeds()
        with patch("currency_status.time.monotonic") as clock:
            clock.return_value = 1
            reader.take_cells(0)
            for n in range(1, 6):
                clock.return_value += 0.1
                writer.publish(
                    None, "Bag unclear", None, cells=packet(clock.return_value, n)
                )
            bag = dict(stash=True, counts={NAME: 12})
            writer.publish(None, "Checked", None, bag=bag)
            self.assertEqual(reader.fresh_bag(1), bag)
            self.assertEqual(
                [e["items"][0]["quantity"] for e in reader.take_cells(0)], [2, 3, 4, 5]
            )
            self.assertFalse(reader.take_cells(0))
            self.assertFalse(reader.fresh_items(1))


class MerchantGuardTests(unittest.TestCase):
    def setUp(self):
        self.refs = dict(
            close=np.random.default_rng(4).integers(0, 256, (22, 23), dtype=np.uint8)
        )
        self.out = []
        self.probe = Probe(self.refs, lambda *a, **kw: self.out.append((a, kw)) or True)

    def test_adjacent_window_edge_is_never_captured(self):
        d = object.__new__(Desktop)
        d.pid, d.win, d.process, d.grabber = 7, Mock(), Mock(), Mock()
        d.win.GetForegroundWindow.return_value = 13
        d.process.GetWindowThreadProcessId.return_value = (3, 7)
        d.win.GetWindowText.return_value = "Path of Exile 2"
        d.win.GetClientRect.return_value = (0, 0, 2560, 1440)
        d.win.ClientToScreen.side_effect = lambda hwnd, pt: pt
        d.win.WindowFromPoint.side_effect = lambda pt: 13 if pt[0] < 2550 else 99
        frame = np.zeros((1080, 1920), np.uint8)
        frame[535:557, 1895:1918] = self.refs["close"]
        native = cv.resize(frame, (2560, 1440), interpolation=cv.INTER_CUBIC)
        d.grabber.grab.side_effect = lambda box: native[
            box[1] : box[3], box[0] : box[2]
        ]
        d.tick(
            self.probe,
            dict(hwnd=13, pid=7, t=time.monotonic(), panel=None, eligible=True),
        )
        self.assertEqual(self.probe.health()["status"], "observing")
        [(a, k)] = self.out
        self.assertEqual((a[1], k["side"], k["ys"]), ("notice", 1881, [546]))
        self.assertTrue(
            all(c.args[0][2] <= 2550 for c in d.grabber.grab.call_args_list)
        )

    def test_pair_padding_only_outside_reader(self):
        def capture(x, y, w, h):
            self.assertEqual(w, 2550)
            return np.full((h, w, 4), 13, np.uint8)

        result = pair(capture)
        self.assertEqual(result.shape, (1462, 880, 3))
        self.assertTrue(np.all(result[1080:1454, 10:870] == 13))
        self.assertFalse(result[1080:, 870:].any())

    def test_failed_lane_does_not_certify_quiet_or_block_balance(self):
        def grab(x, y, w, h):
            return np.zeros((h, w), np.uint8) if x < 2400 else None

        with patch.object(self.probe, "_balance") as balance:
            for n in range(10):
                self.probe.poll(n, True, "inventory", grab)
            self.assertEqual(balance.call_count, 10)
        health = self.probe.health()
        self.assertEqual(health["status"], "gaps_only")
        self.assertEqual(health["failures"], {"strip 1881: covered": 10})
        self.probe.poll(10, True, None, lambda x, y, w, h: np.zeros((h, w), np.uint8))
        self.probe.flush(11)
        self.assertEqual(self.probe.health()["status"], "observing")
        self.assertEqual([a[1] for a, k in self.out], ["gap", "gap", "notice"])
        self.assertEqual(self.out[1][1]["samples"], 9)
        self.assertEqual(self.out[2][0][0], 10)

    def test_coverage_health_is_separate_from_lifecycle_and_private(self):
        with tempfile.TemporaryDirectory() as root:
            owner = Merchant(root, "fixture", None)
            owner.calibration = "fixture"
            owner.probe = self.probe
            owner.poll = self.probe.poll
            owner.poll(1, False, None, None)
            self.assertEqual(self.probe.health()["status"], "inactive")
            owner.poll(2, True, None, Mock(side_effect=ValueError("private")))
            status(owner, "closed")
            body = json.loads((Path(root) / "health.json").read_text())
            self.assertNotIn("private", str(body))
            self.assertEqual(body["state"], "closed")
            self.assertEqual(body["capture"]["status"], "gaps_only")
            self.assertIsNone(body["capture"]["last_success"])
            self.assertEqual(body["stored"]["notice"], 0)
