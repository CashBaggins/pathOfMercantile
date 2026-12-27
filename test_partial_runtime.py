"""Exercise the real guarded reader, wallet, publication and journal on a fake desktop."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from threading import Event
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import currency_tab as ct
from currency_status import CurrencyFeed
import partial_journal as pj
import partial_runtime as pr
from partial_report import report as inspect_journal
import test_paired_cells as producer_tests

D, E = "Divine Orb", "Exalted Orb"


@unittest.skipUnless(sys.platform == "win32", "mocked Windows desktop")
class Integrated(unittest.TestCase):
    def setUp(self):
        import gui

        self.gui = gui
        self.fake = producer_tests.PairedCapture()
        self.fake.setUp()
        self.addCleanup(self.fake.doCleanups)
        self.fake.draw(ct.FIXED[D], D, "2")
        self.fake.draw(ct.FIXED[E], E, "18")
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root.joinpath("league.json").write_text(
            '{"league":"Test","start_utc":"2025-01-01T00:00:00Z"}'
        )
        self.wallet = self.root / "my_currency.json"
        self.wallet.write_bytes(pj.encode({D: 2, E: 18}))
        self.dir = pr.directory(self.root)
        self.dir.mkdir(parents=True)
        self.db = self.root / "observations.sqlite3"
        self.session()
        self.screen = self.enterContext(patch("mss.mss")).return_value
        self.screen.grab.side_effect = lambda box: cv2.cvtColor(
            ct.crop(self.fake.rgb, box), cv2.COLOR_RGB2BGRA
        )
        self.fg = self.enterContext(patch("win32gui.GetForegroundWindow", return_value=12))
        for name, value in (
            ("GetWindowText", "Path of Exile 2"),
            ("GetClientRect", (0, 0, 2560, 1440)),
            ("ClientToScreen", (0, 0)),
            ("WindowFromPoint", 12),
        ):
            self.enterContext(patch("win32gui." + name, return_value=value))
        self.pointer = self.enterContext(patch("win32api.GetCursorPos", return_value=(1300, 670)))
        self.opened = False
        self.addCleanup(self.close)

    def session(self, name="s1", age=0):
        now = time.time()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS gold_sessions(id,start,seen,ended)")
            db.execute("UPDATE gold_sessions SET ended=?", (now,))
            db.execute("INSERT INTO gold_sessions VALUES (?,?,?,NULL)", (name, now - 60, now - age))

    def start(self, scanner="desk-a", objects=None):
        self.sync = ct.BalanceSync(self.root)
        (self.dir / "enabled.json").write_bytes(pj.encode(pr.ENABLE))
        with patch.object(pr.Objects, "load", return_value=objects):
            self.source = pr.create_source(self.root, scanner, self.sync, None)
        self.opened = True
        self.sink = self.source.sink
        self.assertTrue(self.sink.ready.wait(2))
        self.assertEqual(self.sink.health()["state"], "waiting", self.sink.health())
        self.ui = SimpleNamespace(
            sync=self.sync,
            source=self.source,
            audit_window=None,
            bag_tracker=ct.BagTracker(),
            reader_status="",
            report=None,
            currency_feed=CurrencyFeed("test", buffer=bytearray(CurrencyFeed.SIZE)),
            update_wealth_display=Mock(),
            on_balance_change=None,
            after=Mock(),
            poll_reader=Mock(),
        )

    def tick(self, n=1):
        for _ in range(n):
            # Real GUI delays are >=110 ms. Avoid equal Windows clock ticks.
            time.sleep(0.019)
            self.gui.WealthTrackerWindow.poll_reader(self.ui)
            self.assertNotEqual(self.ui.reader_status, "Reader retrying")

    def close(self):
        if self.opened:
            self.source.close()
            self.opened = False

    def results(self, dropped=0):
        self.close()
        self.assertNotEqual(self.sink.health()["state"], "failed", self.sink.health())
        events = []
        totals = pj.verify(self.dir, lambda s, p, c, r: events.append((p, c, r)))
        self.assertEqual(self.sink.dropped, dropped)
        self.assertEqual(len(events), totals["revision_retained"])
        return events, totals["report"]

    def test_opt_in_and_real_start_hook(self):
        source = pr.create_source(self.root, "desk", ct.BalanceSync(self.root), None)
        self.assertIs(type(source), pr.inventory_evidence.ScreenSource)
        self.assertIsInstance(source, ct.ScreenSource)
        self.assertFalse(hasattr(source, "sink"))
        source.close()
        (self.dir / "enabled.json").write_bytes(pj.encode(pr.ENABLE))
        ui = SimpleNamespace(poll_reader=Mock())
        with (
            patch.object(self.gui, "PROFILE", self.root),
            patch.object(self.gui, "SETTINGS", SimpleNamespace(session="desk")),
            patch.object(self.gui, "CurrencyFeed"),
            patch("capture_evidence.Evidence"),
        ):
            self.gui.WealthTrackerWindow.start_reader(ui)
        self.addCleanup(ui.source.close)
        self.assertIsInstance(ui.source, pr.Source)
        ui.poll_reader.assert_called_once()
        self.assertIsNone(ui.source.sink.objects)

    def test_unchanged_save_and_same_pair_transfer(self):
        self.start()
        self.tick(3)
        stamp = self.sync.last_read
        self.assertTrue(stamp)
        self.assertFalse(self.sync.pending)
        self.fake.draw(ct.FIXED[D], D, "1")
        self.fake.draw(ct.BAG[1], D, "1")
        self.tick(3)
        self.assertNotEqual(stamp, self.sync.last_read)
        self.fake.draw(ct.BAG[2], D, "1")
        self.tick(3)
        events, report = self.results()
        self.assertEqual([c.status for _, c, _ in events[2::3]], ["full"] * 3)
        self.assertEqual([c.totals[D] for _, c, _ in events[2::3]], [2, 2, 3])
        self.assertEqual(events[5][2].items[D].status, "redistributed")
        self.assertEqual(json.loads(self.wallet.read_bytes())[D], 3)
        self.assertEqual(report["counts"]["simultaneous_same"], 6)
        self.assertEqual(report["account_confirmed"], 0)
        self.assertEqual(sum(c.args[0] == ct.WALLET_FRAME for c in self.screen.grab.call_args_list), 9)

    def test_guarded_partial_save_updates_wallet_without_a_whole_check(self):
        self.start()
        self.fake.draw(ct.FIXED[E], E, "")
        self.fake.draw(ct.FIXED[D], D, "3")
        self.tick(3)
        self.assertEqual(json.loads(self.wallet.read_bytes()), {D: 3, E: 18})
        self.ui.update_wealth_display.assert_called()
        self.assertTrue(self.sync.pending)
        self.assertIn("Partial", self.ui.reader_status)
        self.assertIsNone(self.sync.last_read)
        self.assertIsNone(self.ui.currency_feed.read()["bag"])
        events, report = self.results()
        self.assertEqual(events[-1][1].status, "failed")
        self.assertEqual(report["account_confirmed"], 0)
        self.assertEqual(sum(c.args[0] == ct.WALLET_FRAME for c in self.screen.grab.call_args_list), 3)

    def test_failure_clean_departure_revisit_and_wait(self):
        self.start()
        self.fake.draw(ct.FIXED[E], E, "")
        self.tick(3)
        self.assertTrue(self.sync.pending)
        self.assertFalse(self.sync.checked)
        self.assertIsNone(self.sync.last_read)
        self.assertEqual(json.loads(self.wallet.read_bytes()), {D: 2, E: 18})
        self.fake.rgb.fill(28)
        self.tick(4)
        for rect, a in zip(ct.ANCHORS, self.fake.reader.anchors):
            ct.crop(self.fake.rgb, rect)[:] = a
        self.fake.draw(ct.FIXED[E], E, "18")
        self.fake.draw(ct.FIXED[D], D, "2")
        self.tick(3)
        events, report = self.results()
        self.assertEqual(len(events), 7)
        self.assertEqual(events[2][1].status, "failed")
        self.assertEqual(events[2][2].items[E].status, "stale")
        self.assertEqual(events[2][2].items[D].retained.total, 2)
        self.assertEqual(events[3][1].status, "closed")
        self.assertNotEqual(events[2][0].character, events[-1][0].character)
        c = report["counts"]
        self.assertEqual((c["confirmed"], c["recovered"], c["session_time_only"]), (1, 1, 1))
        self.assertEqual(c["vacancy_confirmations"], len(pr.OWNERS) - 2)
        self.assertGreater(report["mean_lead_ms"], 0)
        self.assertNotIn("subsequent_same", c)

    def test_interrupted_publication_and_gaps_reject_evidence(self):
        self.start()
        self.tick(2)
        with patch.object(self.ui.currency_feed, "publish", side_effect=ValueError("offline")):
            self.tick()
        self.assertTrue(self.sync.last_read)
        self.pointer.return_value = ct.BAG[1]
        self.tick(2)
        self.pointer.return_value = (1200, 500)
        self.tick(3)
        events, report = self.results()
        self.assertEqual(events[2][1].status, "unknown")
        self.assertFalse(events[2][0].guarded)
        self.assertEqual(events[2][2].kind, "gap")
        self.assertEqual(report["counts"]["full"], 1)
        self.assertEqual(events[-1][2].items[D].retained.total, 2)

    def test_reload_manual_edit_and_unrelated_hold(self):
        self.start()
        self.tick(3)
        self.close()
        self.start("desk-b")
        self.tick(2)
        saved = json.loads(self.wallet.read_bytes())
        self.wallet.write_bytes(pj.encode({**saved, D: 4}))
        self.tick()
        self.tick(3)
        events, _ = self.results()
        self.assertEqual(events[0][0].veto, "wallet edited")
        self.assertEqual(events[-1][2].items[D].status, "stale")
        self.assertEqual(events[-1][2].items[E].retained.total, 18)
        self.assertTrue(all(e[0].scanner == "desk-b" for e in events))
        self.assertGreater(pj.verify(self.dir)["retained"], len(events))
        self.assertEqual(inspect_journal(self.dir)["retained_sessions"]["s1"]["polls"], 9)

    def test_session_absent_then_changed(self):
        self.session(age=30)
        self.start()
        self.tick(2)
        self.wait_worker()
        self.session("s2")
        self.tick(3)
        self.wait_worker()
        self.session("s3")
        self.tick(3)
        events, _ = self.results()
        self.assertFalse(any(e[0].guarded for e in events[:2]))
        self.assertEqual(events[2][0].session, "s2")
        self.assertEqual(events[5][0].session, "s3")
        self.assertEqual(events[5][2].items[D].status, "stale")
        self.assertEqual(events[7][2].items[D].status, "rebase")

    def wait_worker(self):
        end = time.monotonic() + 2
        while self.sink.status.get("committed") != self.sink.submitted:
            self.assertLess(time.monotonic(), end, self.sink.health())
            time.sleep(0.005)

    def test_audit_and_consumer_fault_leave_production_alone(self):
        self.start()
        self.tick(2)
        self.ui.audit_window = SimpleNamespace(winfo_exists=lambda: True)
        self.tick(2)
        self.ui.audit_window = None
        with patch.object(self.sink, "send", side_effect=RuntimeError("mock")):
            self.tick(3)
        self.assertFalse(self.sync.pending)
        self.assertTrue(self.sync.checked)
        self.assertEqual(self.sink.dropped, 3)
        self.close()
        got = pj.verify(self.dir)
        self.assertEqual(got["report"]["counts"]["transport_drops"], 3)

    def test_coverage_exceptions_are_local_and_reload_does_not_discard_them(self):
        self.start()
        self.sync.coverage = {"portable": [E], "views": {"essence": {"stacks": {E: 4}}}}
        self.tick(3)
        self.close()
        self.start("desk-b")
        self.tick(3)
        events, report = self.results()
        self.assertEqual(events[-1][2].items[E].status, "stale")
        self.assertEqual(events[-1][2].items[D].retained.total, 2)
        self.assertEqual(report["counts"]["reloads"], 1)

    def test_verified_liquidations_reach_the_whole_check(self):
        self.wallet.write_bytes(pj.encode({D: 2, E: 18, "Chaos Orb": 1, "Regal Orb": 1, "Vaal Orb": 3}))
        self.start()
        self.tick(3)
        self.assertFalse(self.sync.pending)
        events, report = self.results()
        self.assertEqual(events[-1][1].status, "full")
        self.assertFalse(events[-1][1].veto)
        for item in ("Chaos Orb", "Regal Orb", "Vaal Orb"):
            self.assertEqual(events[-1][1].totals[item], 0)
            self.assertEqual(events[-1][2].items[item].retained.total, 0)

    def test_queue_overflow_breaks_repeats_without_holding_the_reader(self):
        self.start()
        entered, release = Event(), Event()
        original = self.sink._prepare

        def blocked(*args):
            entered.set()
            release.wait(4)
            return original(*args)

        with patch.object(self.sink, "_prepare", side_effect=blocked):
            try:
                self.tick()
                self.assertTrue(entered.wait(1))
                self.tick(8)
                self.assertTrue(self.sync.checked)
                self.assertEqual(self.sink.dropped, 2)
                self.assertEqual(self.sink.peak, 6)
            finally:
                release.set()
            end = time.monotonic() + 2
            while self.sink.status["committed"] < 7:
                self.assertLess(time.monotonic(), end)
                time.sleep(0.005)
        self.tick(3)
        events, report = self.results(dropped=2)
        self.assertEqual(self.sink.dropped, 2)
        self.assertEqual(report["counts"]["transport_drops"], 2)
        self.assertEqual([e[2].items[D].status for e in events[-3:]], ["stale", "stale", "rebase"])


if __name__ == "__main__":
    unittest.main()
