"""Offline tests. No desktop, wallet or session files are opened."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

import campaign_gold
from gold_sessions import Session
import inventory_probe as ip
from inventory_probe import ct
import loot_labels


class Shot:
    def __init__(self, rgb):
        self.rgb = rgb.tobytes()
        self.bgra = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGRA)

    def __array__(self, *args, **kwargs):
        return self.bgra


class Frames(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(root)
        self.p = ip.Probe(self.root, "test")
        self.addCleanup(self.p.close)
        self.reader = self.p.reader
        self.screen = np.zeros((1440, 2560, 3), np.uint8)
        for index in (3, 4):
            ct.crop(self.screen, ct.ANCHORS[index])[:] = self.reader.anchors[index]
        self.clear = lambda x, y: True
        self.cursor = lambda: (900, 350)
        self.calls = []
        self.coin = self.enterContext(patch.object(ip, "has_wallet_icon", return_value=True))

    def draw(self, index, name="Exalted Orb", count="2"):
        x, y = ct.BAG[index]
        tile = self.screen[y:y+68, x:x+68]
        tile[:] = 28
        tile[26:61, 8:61] = self.reader.icons[name]
        left = 7
        for ch in count:
            digit = self.reader.digits[ch]
            h, w = digit.shape
            tile[7:7+h, left:left+w][digit] = 255
            left += w+2

    def grab(self, x, y, w, h):
        self.calls.append((x, y, w, h))
        return Shot(self.screen[y:y+h, x:x+w])

    def guard(self):
        return ip.guarded_frame(self.grab, self.cursor, self.clear, self.reader)

    def decode(self):
        return self.p.decoder.decode(dict(opening="a", panel=None), self.guard())

    def tick(self, key=1, visibility="visible", points=()):
        return self.p.poll(key, "MapTest", "41", None, visibility, points,
                           self.grab, self.cursor, self.clear)

    def test_only_clear_rows_and_no_inferred_zeros(self):
        self.clear = lambda x, y: y > 850
        ct.crop(self.screen, ct.ANCHORS[4])[:] = 0
        self.draw(2)
        self.draw(37)
        self.draw(58, "Regal Orb", "")
        result = self.decode()
        self.assertEqual(result["mask"][:12], "-"*12)
        self.assertEqual(result["mask"][37], "+")
        self.assertEqual(result["mask"][58], "q")
        self.assertEqual([v[:3] for v in result["items"]],
                         [[37, "Exalted Orb", 2], [58, "Regal Orb", None]])
        self.assertFalse(any(y == 789 for x, y, w, h in self.calls))
        self.assertNotIn("counts", result)
        self.assertNotIn("bag", result)

    def test_distance_is_evidence_quality_not_permission(self):
        self.draw(0)
        self.draw(39)
        self.draw(51)
        self.cursor = lambda: (ct.BAG[51][0]+34, ct.BAG[51][1]+46)
        r = self.decode()
        self.assertEqual([a[0] for a in r["items"]], [0])
        self.assertEqual([a[0] for a in r["candidates"]], [39])
        self.assertEqual(r["mask"][51], "c")
        self.assertEqual(r["mask"][39], "!")
        self.cursor = iter((ct.BAG[36], ct.BAG[47])).__next__
        row = self.decode()
        self.assertEqual(row["mask"][39], "c")
        self.assertFalse(any(a[0] == 39 for a in row["items"]+row["candidates"]))

    def test_change_only_repeat_and_erasure_not_sale(self):
        self.draw(25, count="1")
        self.assertEqual(self.decode()["items"][0][2], 1)
        with patch.object(self.reader, "read_slot", wraps=self.reader.read_slot) as read:
            self.assertIsNone(self.decode())
            read.assert_not_called()
            self.draw(25, count="14")
            self.assertEqual(self.decode()["items"][0][2], 14)
            self.assertEqual(read.call_count, 1)
        self.draw(25, count="")
        self.assertIsNone(self.decode()["items"][0][2])
        self.screen[810:] = 0
        self.assertEqual(self.decode()["mask"][25], "o")

    def test_hidden_unconfirmed_obscured_transition(self):
        self.assertEqual(self.tick(None), [])
        self.assertEqual(self.tick(visibility="hidden"), [])
        self.assertEqual(self.tick(points=[{"gap":"audit open"}]), [])
        self.assertEqual(self.calls, [])
        self.clear = lambda *_: False
        self.assertEqual(self.guard(), "covered")
        self.clear = lambda *_: True
        self.coin.return_value = False
        self.assertEqual(self.guard(), "panel changed")
        self.screen[:] = 0
        self.assertEqual(self.guard(), "heading and rim unavailable")
        self.assertFalse(self.p.worker)

    @unittest.skipUnless(sys.platform == "win32", "mocked recorder")
    def test_normal_launcher_persists_initial_frame_even_if_closed_next_tick(self):
        from contextlib import closing
        import inventory_feed
        from currency_status import CurrencyFeed
        db = self.enterContext(closing(sqlite3.connect(":memory:")))
        campaign_gold.initialize(db)
        session = Session(db, 10)
        ctx = campaign_gold.Context(self.root / "missing")
        ctx.code, ctx.scene, ctx.level, ctx.offset = "MapTest", "Test", 68, 0
        self.draw(26, "Chaos Orb", "3")
        tick = 0

        def sleep(_):
            nonlocal tick
            self.p.pending.join()
            tick += 1

        def read(rect):
            x, y, r, b = rect
            if (x, y) == ip.BOX[:2]:
                self.screen[y:b, x:r] = tick
            return self.grab(x, y, r-x, b-y)

        self.enterContext(patch.dict("os.environ", POM_DESKTOP_GAME="42"))
        self.enterContext(patch("session.desktop_stop", return_value=None))
        self.enterContext(patch("ascan.league_clock"))
        self.enterContext(patch("ascan_settings.read_json", return_value={}))
        self.enterContext(patch("activity_reader.Probe", return_value=None))
        self.enterContext(patch("grind_reader.PlayProbe", return_value=None))
        with (
            patch.multiple("win32gui", FindWindow=lambda *_: 10, GetForegroundWindow=lambda: 10,
                           GetClientRect=lambda _: (0, 0, 2560, 1440),
                           ClientToScreen=lambda _, pos: pos, WindowFromPoint=lambda _: 10),
            patch("win32api.GetCursorPos", return_value=(800, 500)),
            patch("win32api.OpenProcess", return_value=77),
            patch("win32process.GetWindowThreadProcessId", return_value=(3, 42)),
            patch("win32event.WaitForSingleObject", side_effect=lambda *_: 0 if tick >= 3 else 258),
            patch("mss.mss") as screen,
            patch("monitor_xp.BarSampler") as xp,
            patch("currency_status.CurrencyFeed", return_value=CurrencyFeed(
                "test", buffer=bytearray(CurrencyFeed.SIZE))),
            patch("inventory_feed.Recorder", return_value=inventory_feed.Recorder(
                "test", buffer=bytearray(inventory_feed.SIZE))),
            patch.object(ip, "optional", return_value=self.p),
            patch.object(campaign_gold, "PROFILE", self.root),
            patch.object(campaign_gold, "Context", return_value=ctx),
            patch.object(ctx, "poll", return_value=("MapTest", "Test", 68)),
            patch.object(campaign_gold, "read_balance", side_effect=lambda _: 20 if tick == 0 else None),
            patch.object(campaign_gold, "has_wallet_icon", return_value=False),
            patch.object(campaign_gold, "time", SimpleNamespace(
                time=lambda: 10+tick*.25, monotonic=lambda: 10+tick*.25, sleep=sleep)),
        ):
            xp.return_value.poll.return_value = None
            screen.return_value.__enter__.return_value.grab.side_effect = read
            campaign_gold.observe(db, session)
            session.finish()
        records = [(vis, bag, record) for vis, bag, raw in db.execute(
            "select wallet_state,bag,trace from gold_states where trace is not null")
            for record in json.loads(raw).get("inventory_probe_v1", []) if "mask" in record]
        (visibility, bag, point), = records
        self.assertEqual((visibility, bag), ("hidden", None))
        self.assertEqual(point["items"][0][:3], [26, "Chaos Orb", 3])
        self.assertEqual(db.execute("SELECT count(*) FROM wallet").fetchone(), (0,))

    def test_first_tick_persists_after_close_in_separate_trace(self):
        self.draw(20, "Chaos Orb", "3")
        self.assertFalse(self.tick())
        self.p.pending.join()
        result, gap = self.tick(visibility="hidden")
        self.assertEqual(gap["gap"], "hidden")
        self.assertEqual(result["items"][0][:3], [20, "Chaos Orb", 3])
        self.assertEqual(result["seed"], "41")
        self.assertLessEqual(datetime.fromisoformat(result["utc"]).timestamp(), result["receipt"])
        self.assertFalse(self.tick(visibility="hidden"))
        self.p.close()
        self.assertEqual(len(list(self.root.rglob("*.png"))), 1)
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE wallet(observed_utc)")
        campaign_gold.install(db)
        s = Session(db, 100.)
        ctx = SimpleNamespace(code="MapTest", scene="Test", level=1)
        s.update(101, "foreground", "hidden", ctx, trace={"inventory_probe_v1":[result, gap]})
        s.finish()
        bag, trace = db.execute("SELECT bag,trace FROM gold_states WHERE trace IS NOT NULL").fetchone()
        self.assertIsNone(bag)
        self.assertEqual(json.loads(trace)["inventory_probe_v1"][0]["id"], result["id"])
        self.assertEqual(db.execute("SELECT count(*) FROM wallet").fetchone(), (0,))

    def test_brief_reopen_context_and_optional_faults(self):
        self.draw(20)
        self.tick()
        self.p.pending.join()
        row, = self.tick(2)
        self.assertIsNone(row["area"])
        self.p.pending.join()
        reopened, = self.tick(2)
        self.assertNotEqual(row["opening"], reopened["opening"])
        self.assertFalse(self.tick(2, points=[dict(mask="?"*60, utc=datetime.now(timezone.utc).isoformat(),
                                                area="MapTest", seed="41")]))
        with patch.object(self.p.decoder, "decode", side_effect=ValueError("bad pixels")):
            self.tick(3)
            self.p.pending.join()
        self.assertIn("decoder", self.tick(3)[0]["gap"])
        with patch.dict("os.environ", POM_CAPTURE_EVIDENCE="0"):
            self.assertIsNone(ip.optional(self.root, "test"))

    def test_overload_keeps_earlier_work(self):
        self.p.pending.put(1)
        self.p.pending.put(2)
        self.assertEqual(self.tick()[0]["gap"], "decoder busy")
        self.assertFalse(self.calls)
        self.assertEqual([self.p.pending.get(), self.p.pending.get()], [1, 2])

    def test_failed_followup_keeps_previous_snapshot_and_cannot_relabel_it(self):
        self.draw(24)
        self.tick()
        self.p.pending.join()
        self.cursor = lambda: 1/0
        point, gap = self.tick(2)
        self.assertEqual(point["mask"][24], "+")
        self.assertIsNone(point["area"])
        self.assertEqual(gap["gap"], "sample ZeroDivisionError")

    def test_clean_wallet_feed_suppresses_optional_resampling(self):
        self.tick()
        self.p.pending.join()
        self.p.next = 0
        self.p.started -= 1
        self.calls.clear()
        self.tick(points=[dict(mask="?"*60, utc=datetime.now(timezone.utc).isoformat(),
                               area="MapTest", seed="41")])
        self.assertFalse(self.calls)


class Field(unittest.TestCase):
    def test_only_masks_and_no_unbounded_position_cache(self):
        from capture_evidence import Evidence
        with tempfile.TemporaryDirectory() as path:
            with Evidence(path, "labels", "offline") as writer:
                for x in (8, 8, 12):
                    writer.record("label", (x, 0), lambda: bytes(600*64*3), None, at="test")
            self.assertEqual(writer.written, 3)
            self.assertEqual(len(writer.previous), 1)
            self.assertEqual(len(list(Path(path).rglob("*.png"))), 3)

    def test_unread_or_clipped_text_is_not_a_drop(self):
        grid = np.zeros((144, 1440, 4), np.uint8)
        grid[30:81, 90:350] = 255
        self.assertIsNone(loot_labels.glyphs(grid))
        for x in range(98, 345, 20):
            grid[45:66, x:x+6, :3] = (10, 10, 190)
        x, y, mask = loot_labels.glyphs(grid)
        self.assertEqual((x,y), (90,30))
        self.assertEqual(set(np.unique(mask)), {0,255})
        self.assertIsNone(loot_labels.glyphs(grid[:, 100:]))
        grid[47:49, 170:188, :3] = 12
        self.assertIsNone(loot_labels.glyphs(grid))
        grid[45:66, 90:350] = 0
        self.assertIsNone(loot_labels.glyphs(grid))
        snap = SimpleNamespace(bgra=bytes(400*480*4))
        self.assertIsNone(loot_labels.cue(snap))
