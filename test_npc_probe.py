"""No desktop, game, real wallet, recording, or OCR executable required."""
from contextlib import closing, nullcontext, ExitStack
import json
from pathlib import Path
from queue import Queue
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

import campaign_gold as gold
import inventory_probe
import npc_probe as probe
import npc_tooltip as tip


class Tooltip(unittest.TestCase):
    def parts(self, width=2):
        word = np.zeros((25, 336), bool)
        ink = np.zeros((25, 61), bool)
        ink[5:18, 5:44] = True
        return 0, 140, "rare", [1, 0, width, 4], .95, [word]*3+[ink]*2

    def setUp(self):
        self.frame = np.zeros((714, 792, 4), np.uint8)
        self.reader = tip.Reader()
        self.parts_mock = self.enterContext(patch.object(tip, "_parts", return_value=self.parts()))
        self.ocr = self.enterContext(patch.object(tip, "_ocr", return_value=[
            ("HEAVY CROSSBOW", 90), ("CROSSBOW", 80), ("CROSSBOW", 97),
            ("2,137", 94), ("2,137", 91)]))

    def test_distinct_observations_equal_price_and_repeat(self):
        obs = self.reader.read(self.frame, 1)
        self.assertEqual(obs["quote_gold"], 2137)
        self.assertEqual(obs["footprint"], [1, 0, 2, 4])
        self.assertEqual(self.reader.read(self.frame, 1), obs)
        self.ocr.assert_called_once()
        self.parts_mock.return_value = self.parts(width=1)
        self.ocr.return_value[0] = ("OTHER CROSSBOW", 89)
        other = self.reader.read(self.frame, 1)
        self.assertEqual(other["base_candidate"], "OTHER CROSSBOW")
        self.assertIsNone(other["footprint"])
        self.assertEqual(other["highlight"], [1, 0, 1, 4])
        self.reader.read(self.frame, 2)
        self.assertEqual(self.ocr.call_count, 3)

    def test_unreadable_price_or_class_holds_only_that_fact(self):
        for i, bad in enumerate(("2,187", "2137", "2,13", "0", "", "2,137+")):
            self.ocr.return_value[-1] = bad, 97
            result = self.reader.read(self.frame, i)
            self.assertIsNone(result["quote_gold"])
            self.assertEqual(result["item_class"], "CROSSBOW")
        self.ocr.return_value[2] = ("BOW", 92)
        self.ocr.return_value[-1] = ("2,137", 91)
        self.assertIsNone(self.reader.read(self.frame, "conflict")["item_class"])
        self.ocr.side_effect = OSError()
        a = self.reader.read(self.frame, "offline")
        self.assertEqual(a["highlight"], [1, 0, 2, 4])
        self.assertIn("gap", a)
        self.assertIsNone(a["quote_gold"])

    def test_clean_suffix_erasure_still_agrees_with_ocr(self):
        text = np.zeros((25, 278), bool)
        text[6:18, 100:162] = True  # Center of a three-digit tooltip
        mask = np.zeros((25, 61), bool)
        mask[6:18, 5:31] = True
        self.assertEqual(tip._price([("830", 95)]*2, [mask]*2, text), 830)
        mask[:, 22:] = False
        self.assertIsNone(tip._price([("83", 95)]*2, [mask]*2, text))
        self.assertEqual(tip._price([("83", 95)]*2, [mask]*2, np.roll(text, -5, 1)), 83)

    def test_reject_truncated_pixels_even_if_ocr_agrees(self):
        self.parts_mock.return_value[-1][-1][:, 30:] = False
        self.assertIsNone(self.reader.read(self.frame, None)["quote_gold"])


class Sampling(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(tip.Engine, "start"))
        self.offers = probe.Offers("s")
        self.addCleanup(self.offers.drain, final=True)
        self.p = SimpleNamespace(opening="abc", pending=Queue(1), audit=False)
        self.pixels = np.zeros((tip.BOX[3], tip.BOX[2], 4), np.uint8)
        self.grab = Mock(return_value=self.pixels)
        self.guard = self.enterContext(patch.object(probe, "vendor", return_value=True))
        self.clock = self.enterContext(patch.object(probe, "time",
            SimpleNamespace(monotonic=Mock(return_value=1.), time=time.time)))

    def tick(self, *, panel="vendor", key=1, visibility="visible", **kwargs):
        self.offers.sample(self.p, key, "Town", 5, panel, visibility, self.grab,
                           lambda: None, lambda *_: True, **kwargs)

    def finish_one(self):
        self.offers.done.put_nowait(self.offers.done.get(timeout=2))
        return self.offers.drain()

    def test_empty_screen_and_highlight_alone_never_quote(self):
        for color in (0, 90):
            self.pixels[630:750, 200:330, 1] = color
            self.assertEqual(tip.Reader().read(self.pixels, 0), {"gap": "no tooltip"})
        self.assertFalse(self.grab.called)

    def test_scope_and_pressure(self):
        for p in (None, "stash", "buyback", "merchant", "market", "exchange", "salvage", "purchase"):
            self.tick(panel=p)
        self.tick(key=None)
        self.tick(visibility="hidden")
        self.p.audit = True
        self.tick()
        self.p.audit = False
        self.tick(pressured=True)
        self.assertEqual(self.offers.drain()[0]["gap"], "recorder busy")
        self.grab.assert_not_called()
        self.clock.monotonic.return_value += .2
        self.guard.return_value = False
        self.tick()
        self.assertIn("panel changed", self.offers.drain()[0]["gap"])
        self.assertIsNone(self.offers.worker)

    def test_repeat_switch_and_shutdown_no_relabeling(self):
        self.offers.reader.read = Mock(return_value=dict(kind="tooltip", quote_gold=500))
        self.tick(visibility="unreadable")
        self.tick()
        first, = self.finish_one()
        self.assertEqual(self.grab.call_count, 1)
        self.assertEqual(first["opening"], "abc")
        self.clock.monotonic.return_value += .17
        self.tick()
        self.assertFalse(self.finish_one())
        self.tick(panel="stash")
        self.clock.monotonic.return_value += .17
        self.tick()
        other, = self.finish_one()
        self.assertNotEqual(first["visit"], other["visit"])
        self.assertFalse(self.offers.drain(final=True))

    def test_decoder_cannot_block_or_poison_recorder(self):
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def slow(*args):
            started.set()
            release.wait(3)
            return {"quote_gold": float("nan")}

        self.offers.reader.read = slow
        self.tick()
        self.assertTrue(started.wait(1))
        for _ in range(2):
            self.clock.monotonic.return_value += .2
            self.tick()
        self.assertEqual(self.grab.call_count, 2)
        self.assertEqual(self.offers.drain()[0]["gap"], "busy")
        self.assertFalse(release.is_set())
        release.set()
        item = self.offers.done.get(timeout=1)
        self.assertIn("decode ValueError", item[1]["gap"])
        self.offers.done.put_nowait(item)
        rows = self.offers.drain(final=True)
        self.assertEqual(len(rows), 2)
        self.assertTrue(all("gap" in r for r in rows))
        json.dumps(rows, allow_nan=False)


class Integration(unittest.TestCase):
    def test_recheck_inactive_vendor_buyback_and_damaged_label(self):
        refs = probe.activity_reader.signatures()
        gray = np.zeros((240, 534), np.uint8)
        gray[149:171, 324:452] = cv2.resize(refs["vendor"], (128, 22))

        def grab(*box):
            return cv2.cvtColor(cv2.resize(gray, box[2:]), cv2.COLOR_GRAY2BGRA)

        self.assertTrue(probe.vendor(grab))
        gray[199:227, 431:527] = cv2.resize(refs["buyback"], (96, 28))
        self.assertFalse(probe.vendor(grab))
        gray[199:227, 431:527] = 0
        gray[221:226, 441:511] = 220
        self.assertFalse(probe.vendor(grab))
        gray.fill(0)
        self.assertFalse(probe.vendor(grab))

    def test_default_and_parent_disables(self):
        with TemporaryDirectory() as temp:
            for options in ({}, {"POM_NPC_OFFERS": "0"}, {"POM_NPC_OFFERS": "1"}):
                with patch.dict("os.environ", options, clear=True):
                    p = inventory_probe.optional(Path(temp), "s")
                    self.assertEqual(p.offers is not None, options.get("POM_NPC_OFFERS") == "1")
                    p.close()
            for env in ("POM_CAPTURE_EVIDENCE", "POM_INVENTORY_PROBE"):
                with patch.dict("os.environ", {env: "0", "POM_NPC_OFFERS": "1"}):
                    self.assertIsNone(inventory_probe.optional(Path(temp), "s"))

    def test_busy_and_failed_optional_work_do_not_change_the_gold_sequence(self):
        # Full observation loop with fake capture, clock, worker and game.
        for mode in ("off", "error", "slow", "offer"):
            with self.subTest(mode=mode):
                wallet, rows, ticks = self._record(mode)
                self.assertEqual(wallet, [(100, None), (180, 80)])
                self.assertEqual(ticks, 7)
                if mode == "off":
                    self.assertFalse(rows)
                elif mode == "offer":
                    self.assertTrue(any(r.get("quote_gold") == 700 for r in rows))
                else:
                    self.assertTrue(rows)
                    self.assertTrue(all("gap" in r for r in rows))
                    self.assertFalse(any(r.get("quote_gold") for r in rows))

    def test_device_then_vendor_share_recorder_without_wallet_or_xp_loss(self):
        from test_map_device import STONE
        import device_capture

        attempts = Mock()
        attempts.sequence.return_value = 5
        attempts.read.return_value = STONE
        with (patch.dict("os.environ", POM_DEVICE_COPIES="1", POM_CAPTURE_EVIDENCE="1"),
              patch.object(device_capture, "Windows", return_value=attempts)):
            wallet, rows, ticks = self._record("offer", attempts)
        self.assertEqual(wallet, [(100, None), (180, 80)])
        self.assertTrue(any(r.get("quote_gold") == 700 for r in rows))
        self.assertEqual(ticks, 7)
        attempts.read.assert_called_once()
        self.assertEqual(attempts.sequence.call_count, 4)  # two Atlas ticks and worker checks

    def _record(self, mode, device=None):
        tick = 0
        db = self.enterContext(closing(sqlite3.connect(":memory:")))
        gold.initialize(db)
        session = gold.Session(db, 100)
        zone = gold.Context(Path("missing"))
        zone.code, zone.scene, zone.level = "HideoutTest", "Test", 67
        activity = Mock(candidate=None, selector_hint=None)
        activity.poll.return_value = ("vendor", None)
        if device:
            zone.scene = "Atlas"
            zone.path = Path(__file__)
            zone.offset, zone.identity = zone.path.stat().st_size, zone.path.stat().st_ino
            activity.poll.return_value = (None, None)
        offers = probe.Offers(session.id) if mode != "off" else None
        extra = SimpleNamespace(opening="opening", offers=offers, pending=Queue(1), audit=False,
                                poll=Mock(return_value=[]), finish_points=lambda: [])
        release = Event()
        if offers:
            if mode == "slow":
                offers.reader.read = lambda *_: release.wait(3)
            elif mode == "offer":
                offers.reader.read = Mock(return_value=dict(kind="tooltip", quote_gold=700))
            else:
                offers.reader.read = Mock(side_effect=ValueError)

        def now():
            return 100+tick*.2

        def step(duration):
            nonlocal tick
            if device and tick == 0:
                device.sequence.return_value += 1
            if device and tick == 1:
                zone.scene = "Test"
                activity.poll.return_value = ("vendor", None)
            if mode == "offer" and tick == (2 if device else 0):
                # Synchronize simulated time to exercise the successful drain.
                offers.done.put_nowait(offers.done.get(timeout=2))
            tick += 1

        def grab(box):
            if box[:2] == tip.BOX[:2]:
                return np.zeros((tip.BOX[3], tip.BOX[2], 4), np.uint8)
            return SimpleNamespace(rgb=bytes([tick])*27000)

        with ExitStack() as stack:
            for stub in (
                patch.dict("os.environ", POM_DESKTOP_GAME="42", POM_INVENTORY_HINT_PILOT="0"),
                patch("session.desktop_stop", return_value=None),
                patch.multiple("win32gui", FindWindow=lambda *_: 10, GetForegroundWindow=lambda: 10,
                               GetClientRect=lambda _: (0, 0, 2560, 1440),
                               ClientToScreen=lambda _, pos: pos, WindowFromPoint=lambda _: 10),
                patch("win32process.GetWindowThreadProcessId", return_value=(3, 42)),
                patch("win32api.OpenProcess", return_value=77),
                patch("win32api.GetCursorPos", return_value=(1940, 920)),
                patch("win32event.WaitForSingleObject", side_effect=lambda *_: 0 if tick == 7 else 258),
                patch("ascan.league_clock"), patch("ascan_settings.read_json", return_value={}),
                patch("capture_evidence.Evidence"), patch("activity_reader.Probe", return_value=activity),
                patch("grind_reader.PlayProbe", return_value=None),
                patch("currency_status.CurrencyFeed", return_value=None),
                patch("inventory_feed.Recorder", return_value=None),
                patch.object(gold, "inventory_points", return_value=nullcontext(extra)),
                patch.object(gold, "Context", return_value=zone),
                patch.object(zone, "poll", return_value=(zone.code, zone.scene, 67)),
                patch.object(gold, "time", SimpleNamespace(time=now, sleep=step, monotonic=now)),
                patch.object(probe, "time", SimpleNamespace(time=now, monotonic=now)),
                patch.object(tip.Engine, "start"),
                patch.object(probe, "vendor", return_value=True),
                patch.object(gold, "read_balance", side_effect=lambda _: 100 if tick < 3 else 180),
            ):
                stack.enter_context(stub)
            if device:
                # Deterministic simulated worker completion before the next tick.
                stack.enter_context(patch("device_capture.Thread",
                    side_effect=lambda target, args, **_: SimpleNamespace(start=lambda: target(*args))))
            screen = stack.enter_context(patch("mss.mss"))
            xp = stack.enter_context(patch("monitor_xp.BarSampler"))
            screen.return_value.__enter__.return_value.grab.side_effect = grab
            xp.return_value.poll.return_value = None
            try:
                gold.observe(db, session)
                self.assertTrue(session.finish())
            finally:
                release.set()
        if device:
            from device_capture import project_session
            stats = [json.loads(raw)["device_probe_v1"] for raw, in db.execute(
                "select trace from gold_states where trace like '%device_probe_v1%' order by start")]
            self.assertEqual(stats, [{"armed": 1}, {"armed": 1, "parsed": 1}])
            intent, = project_session(db, session.id, zone.watch)
            self.assertEqual((intent["kind"], intent["status"]), ("selection", "unlaunched"))
        rows = [r for raw, in db.execute("select trace from gold_states where trace is not null")
                for r in json.loads(raw).get("npc_offers_v1", [])]
        wallet = db.execute("select balance,net from wallet order by rowid").fetchall()
        return wallet, rows, xp.return_value.poll.call_count

    def test_shutdown_records_gap_with_no_wallet_entry(self):
        with closing(sqlite3.connect(":memory:")) as db:
            gold.initialize(db)
            session = gold.Session(db, time.time())
            context = SimpleNamespace(code="Town", scene="Test", level=1)
            session.update(time.time(), "foreground", "visible", context,
                           trace={"gold_v1": {"state": "seen", "value": 21}})
            offers = probe.Offers(session.id)
            offers.pending[1] = dict(id="v/1", visit="v", session=session.id)
            extra = SimpleNamespace(offers=offers, finish_points=lambda: [])
            with gold.final_points(session, None, extra):
                pass
            self.assertTrue(session.finish())
            trace = json.loads(db.execute(
                "select trace from gold_states where trace is not null").fetchone()[0])
            self.assertEqual(trace["npc_offers_v1"][0]["gap"], "unfinished at shutdown")
            self.assertEqual(trace["gold_v1"]["value"], 21)
            self.assertEqual(db.execute("select count(*) from wallet").fetchone()[0], 0)
