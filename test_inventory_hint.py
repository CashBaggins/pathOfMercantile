"""Deterministic booleans and fixture pixels only. Never query a desktop."""
from contextlib import closing
import json
import os
import sqlite3
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import campaign_gold as gold
from inventory_hint import Pilot


class Clock:
    t = 0.

    def now(self):
        return self.t

    def sleep(self, delay):
        self.t += delay


class Timing(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.extra = SimpleNamespace(opening=None, serial=6, audit=False, reader=None,
                                     pending=SimpleNamespace(full=lambda: False),
                                     retain_next_poll=Mock())
        self.visual = Mock(return_value=True)
        self.level = Mock(side_effect=lambda: self.clock.t >= .03)
        self.p = Pilot(lambda _: True, self.level, self.visual,
                       now=self.clock.now, sleep=self.clock.sleep)

    def wait(self, eligible=True, rows=(), delay=.25):
        self.p.wait(delay, 42, self.extra, None, rows, eligible)

    def test_off_without_explicit_setting_and_pinned_recorder(self):
        with patch("inventory_hint.windows") as factory:
            for flag, pid, extra in (("", 3, self.extra), ("true", 3, self.extra),
                                     ("1", 0, self.extra), ("1", 3, None)):
                with (patch.dict(os.environ, POM_INVENTORY_HINT_PILOT=flag),
                      gold.inventory_hint(pid, extra) as service):
                    self.assertIsNone(service)
            factory.assert_not_called()

    def test_chat_repeats_and_no_hint(self):
        self.visual.return_value = False
        for _ in range(5):
            self.wait()
        self.assertAlmostEqual(self.clock.t, 1.25)
        self.assertEqual(self.visual.call_count, 2)
        self.assertIsNone(self.p.trial)
        self.assertEqual(self.p.stats["early"]["opportunities"], 0)
        self.assertEqual(self.p.stats["normal"]["opportunities"], 0)
        self.extra.retain_next_poll.assert_not_called()

    def test_no_sampling_when_ineligible_held_busy_or_auditing(self):
        self.wait(False)
        self.extra.audit = True
        self.wait()
        self.extra.audit = False
        self.extra.opening = "already visible"
        self.wait()
        self.extra.opening = None
        self.extra.pending.full = lambda: True
        self.wait()
        self.level.assert_not_called()
        self.extra.pending.full = lambda: False
        self.wait()  # held on entry, no observed release
        self.visual.assert_not_called()
        self.assertAlmostEqual(self.clock.t, 1.25)

    def test_loss_during_query_or_grab_and_refocus(self):
        self.p.focused = Mock(side_effect=[True, True, True, False])
        self.wait()
        self.visual.assert_not_called()
        self.assertFalse(self.p.armed)
        self.p.focused = lambda _: True
        self.wait()  # still held
        self.visual.assert_not_called()
        self.level.side_effect = iter([False, True])
        self.p.focused = Mock(side_effect=[True]*5 + [False])
        self.wait()
        self.visual.assert_called_once()
        self.assertIsNone(self.p.trial)
        self.assertAlmostEqual(self.clock.t, .75)

    def test_checked_twice_then_ordinary_tick_and_alternating_control(self):
        self.visual.side_effect = [False, True, True]
        self.wait()
        self.assertAlmostEqual(self.clock.t, .128)
        self.extra.opening = "sample"
        self.extra.serial += 1
        self.wait(False, delay=.08)
        self.extra.retain_next_poll.assert_called_once()
        self.assertAlmostEqual(self.clock.t, .25)
        row = dict(id="sample/7", opening="sample", mask="!"+"+"+"?"*58,
                   area="secret area", seed="game", items=[[1, "Chaos Orb", 3, .93]])
        before = json.dumps(row)
        self.extra.opening = None
        self.level.side_effect = iter([False, True])
        self.wait(rows=[row, row])
        self.assertAlmostEqual(self.clock.t, .5)
        self.assertEqual(json.dumps(row), before)
        self.assertEqual(self.p.stats["early"]["positive"], 1)
        self.assertGreater(self.p.stats["early"]["positive_lead_ms"], 0)
        self.assertEqual(self.p.stats["normal"]["opportunities"], 1)
        self.extra.opening = "other"
        self.extra.serial += 1
        self.wait(False)
        self.wait(False, [dict(row, id="other/8", mask="!"*60)])
        self.assertEqual(self.p.stats["normal"]["delivered"], 1)
        self.assertEqual(self.p.stats["normal"]["positive"], 0)
        self.extra.retain_next_poll.assert_called_once()
        for field in ("secret", "Chaos", "sample/", "other/", "utc", "timestamp"):
            self.assertNotIn(field, self.p.report())

    def test_anchor_success_with_no_grid_or_late_heading(self):
        self.wait()
        self.assertLess(self.clock.t, .25)
        self.wait()  # closed between anchor and normal capture
        self.assertAlmostEqual(self.clock.t, .25)
        self.assertFalse(self.p.stats["early"]["queued"])
        self.level.side_effect = iter([False, True])
        self.visual.side_effect = lambda *_: self.clock.sleep(.12) or True
        self.wait()
        self.assertAlmostEqual(self.clock.t, .5)
        self.assertIsNone(self.p.trial)

    def test_slow_visual_check_yields_immediately_and_reports_pressure(self):
        self.visual.side_effect = lambda *_: self.clock.sleep(.21) or True
        self.wait()
        self.assertAlmostEqual(self.clock.t, .274)
        self.assertIsNone(self.p.trial)
        self.assertEqual(self.p.stats["late_10ms"], 1)
        self.assertEqual(self.p.stats["faults"], 0)

    def test_failure_disables_pilot_without_losing_fallback(self):
        self.visual.side_effect = RuntimeError("private details")
        self.wait()
        self.wait()
        self.assertEqual(self.p.stats["faults"], 1)
        self.assertAlmostEqual(self.clock.t, .50)
        self.visual.assert_called_once()
        self.assertNotIn("private", self.p.report())

    def test_interrupted_exchange_is_not_delayed(self):
        self.wait()
        before = self.clock.t
        self.wait(False, delay=.10)
        self.assertAlmostEqual(self.clock.t-before, .10)

    def test_windows_boundary_with_in_memory_stubs_only(self):
        from inventory_hint import windows
        query = Mock(return_value=1)
        win = SimpleNamespace(GetForegroundWindow=lambda: 89)
        process = SimpleNamespace(GetWindowThreadProcessId=lambda _: (1, 40))
        with patch.dict(sys.modules, dict(win32api=SimpleNamespace(GetAsyncKeyState=query),
                                         win32gui=win, win32process=process,
                                         inventory_probe=SimpleNamespace(_anchor=self.visual))):
            self.p = windows(42)
            self.p.now, self.p.sleep = self.clock.now, self.clock.sleep
            self.wait()
            win.GetForegroundWindow = lambda: 42
            self.wait()
            query.assert_not_called()
            process.GetWindowThreadProcessId = lambda _: (1, 42)
            self.wait()
            self.visual.assert_not_called()  # low bit alone
            query.return_value = -32768
            self.wait()
            self.visual.assert_called_once()
            self.assertEqual({call.args for call in query.call_args_list}, {(0x49,)})


@unittest.skipUnless(sys.platform == "win32", "mocked desktop fixture")
class Recorder(unittest.TestCase):
    def test_early_and_scheduled_guarded_reads_share_opening(self):
        from test_inventory_probe import Frames
        f = Frames()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.draw(22)
        f.tick()
        f.p.pending.join()
        f.p.retain_next_poll()
        f.p.next = float("inf")
        f.draw(22, count="4")
        first, = f.tick()
        f.p.pending.join()
        second, = f.tick(visibility="hidden")[:1]
        self.assertEqual(first["opening"], second["opening"])
        self.assertEqual([point["items"][0][2] for point in (first, second)], [2, 4])

    def test_real_loop_rechecks_after_early_anchor(self):
        from test_inventory_probe import Frames, ip
        import inventory_feed
        from currency_status import CurrencyFeed
        f = Frames()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.draw(26, "Chaos Orb", "3")
        clock = Clock()
        db = self.enterContext(closing(sqlite3.connect(":memory:")))
        gold.initialize(db)
        session = gold.Session(db, 10)
        ctx = gold.Context(f.root / "missing")
        ctx.code, ctx.scene, ctx.level, ctx.offset = "test", "test", 68, 1
        frames = []

        def read(box):
            x, y, r, b = box
            if (x, y) == ip.BOX[:2]:
                f.screen[y:b, x:r] = 1 if .06 < clock.t < .2 else 0
                frames.append(clock.t)
            return f.grab(x, y, r-x, b-y)

        def sleep(dt):
            f.p.pending.join()
            clock.sleep(dt)

        pilot = Pilot(lambda _: True, lambda: clock.t >= .03,
                      lambda capture, reader: ip._anchor(capture, reader, 3),
                      now=clock.now, sleep=sleep)
        for stub in (
            patch.dict(os.environ, POM_DESKTOP_GAME="42", POM_INVENTORY_HINT_PILOT="1"),
            patch("inventory_hint.windows", return_value=pilot),
            patch("session.desktop_stop", return_value=None),
            patch("ascan.league_clock"), patch("ascan_settings.read_json", return_value={}),
            patch("activity_reader.Probe", return_value=None),
            patch("grind_reader.PlayProbe", return_value=None),
        ):
            self.enterContext(stub)
        with (
              patch.multiple("win32gui", FindWindow=lambda *_: 10, GetForegroundWindow=lambda: 10,
                             GetClientRect=lambda _: (0, 0, 2560, 1440),
                             ClientToScreen=lambda _, pos: pos, WindowFromPoint=lambda _: 10),
              patch("win32api.GetCursorPos", return_value=(800, 500)),
              patch("win32api.OpenProcess", return_value=77),
              patch("win32process.GetWindowThreadProcessId", return_value=(3, 42)),
              patch("win32event.WaitForSingleObject", side_effect=lambda *_: 0 if clock.t >= .45 else 258),
              patch("mss.mss") as screen, patch("monitor_xp.BarSampler") as xp,
              patch("currency_status.CurrencyFeed", return_value=CurrencyFeed(
                  "test", buffer=bytearray(CurrencyFeed.SIZE))),
              patch("inventory_feed.Recorder", return_value=inventory_feed.Recorder(
                  "test", buffer=bytearray(inventory_feed.SIZE))),
              patch.object(ip, "optional", return_value=f.p),
              patch.object(gold, "PROFILE", f.root), patch.object(gold, "Context", return_value=ctx),
              patch.object(ctx, "poll", return_value=("test", "test", 68)),
              patch.object(gold, "read_balance", side_effect=lambda crop: 24 if crop.getpixel((0, 0))[0] else None),
              patch.object(gold, "has_wallet_icon", return_value=False),
              patch.object(gold, "time", SimpleNamespace(time=lambda: 10+clock.t,
                          monotonic=clock.now, sleep=sleep))):
            xp.return_value.poll.return_value = None
            screen.return_value.__enter__.return_value.grab.side_effect = read
            gold.observe(db, session)
            session.finish()
        self.assertIn(.064, frames)
        self.assertIn(.25, frames)
        self.assertEqual(pilot.stats["early"]["positive"], 1)
        self.assertEqual(db.execute("SELECT count(*) FROM wallet").fetchone()[0], 0)
        events = [row for raw, in db.execute("SELECT trace FROM gold_states WHERE trace IS NOT NULL")
                  for row in json.loads(raw).get("inventory_probe_v1", []) if "mask" in row]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["items"][0][:3], [26, "Chaos Orb", 3])
        self.assertFalse({"hint", "pilot", "key", "early", "down"} & events[0].keys())
