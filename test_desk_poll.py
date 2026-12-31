"""Local temp folders, blocked file handles, fake screen pixels. No live desk or hooks."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import desk_poll
import scan_protocol as protocol
from test_alert_panel import ALERT


def wait_for(test):
    until = time.monotonic() + 3
    while not test():
        if time.monotonic() > until:
            raise AssertionError("Background test did not settle")
        time.sleep(.005)


class Share(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.share = self.home / "share"
        (self.share / "pending").mkdir(parents=True)
        (self.home / "live").mkdir()
        self.alert = self.share / "arbitrage_alert.json"
        self.run = self.share / "run_state.json"
        self.done = self.share / "ocr_complete.json"
        self.state = dict(session="live", last_scan_id=10, capture_id="one", phase="finished", service="ocr")
        self.receipt = dict(session="live", latest_complete_scan=10, status="complete", service="ocr")
        protocol.write(self.home / "league.json", dict(league="league"))
        protocol.write(self.home / "my_currency.json", {})
        protocol.write(self.home / "live/last_processed.json", dict(last_processed_id=10))
        protocol.write(self.share / "trade_config.json", {"trade_sessions": []})
        protocol.write(self.share / "ocr_status.json", dict(version=protocol.PROTOCOL, at=time.time(),
                       ready=True, league="league", service="ocr"))
        protocol.write(self.run, self.state)
        protocol.write(self.done, self.receipt)
        protocol.write(self.alert, ALERT)
        self.reader = desk_poll.Reader("Test", desk_poll.sample)
        self.addCleanup(self.reader.close)
        self.args = self.home, self.share, self.alert, True, True

    def fetch(self):
        self.assertTrue(self.reader.request(*self.args))
        wait_for(lambda: not self.reader.answers.empty())
        return self.reader.take()

    def test_bounded_late_and_shutdown(self):
        entered, release = threading.Event(), threading.Event()
        read = Path.read_text
        calls = []

        def delay(path, *a, **kw):
            if path == self.alert:
                calls.append(threading.get_ident())
                entered.set()
                release.wait(5)
            return read(path, *a, **kw)

        with patch.object(Path, "read_text", delay):
            try:
                self.reader.request(*self.args)
                self.assertTrue(entered.wait(1))
                for _ in range(1000):
                    self.assertFalse(self.reader.request(*self.args))
                    self.assertIsNone(self.reader.take())
                self.assertEqual(calls, [self.reader.thread.ident])
                self.reader.close()
                self.assertTrue(self.reader.thread.is_alive())
                self.assertFalse(self.reader.request(*self.args))
            finally:
                release.set()
            self.reader.thread.join(2)
            self.assertFalse(self.reader.thread.is_alive())
            self.assertIsNone(self.reader.take())

    def test_cannot_accept_result_across_launch_or_after_21_seconds(self):
        self.reader.request(*self.args)
        wait_for(lambda: not self.reader.answers.empty())
        self.reader.invalidate()
        self.assertIsNone(self.reader.take())
        self.reader.request(*self.args)
        wait_for(lambda: not self.reader.answers.empty())
        with patch.object(desk_poll.time, "monotonic", return_value=self.reader.started + 21.437):
            self.assertEqual(self.reader.take()[2], ("Late", None))
        self.assertEqual(self.fetch()[1].alert, ALERT)

    def test_missing_partial_disconnected_and_recovered(self):
        cursor = desk_poll.Cursor()
        self.assertEqual(cursor.accept(self.fetch()[1], "live"), ALERT)
        for bad in (self.run, self.done, self.alert, self.share / "trade_config.json"):
            original = bad.read_bytes()
            bad.write_bytes(b'{"truncated":')
            self.assertIsNone(self.fetch()[1])
            bad.write_bytes(original)
        self.alert.unlink()
        with self.assertRaises(ValueError):
            cursor.accept(self.fetch()[1], "live")
        protocol.write(self.alert, ALERT)
        with patch("desk_poll.os.scandir", side_effect=PermissionError(13, "access denied")):
            self.assertEqual(self.fetch()[2:], (("PermissionError", 13), "queue"))
        protocol.write(self.done, dict(self.receipt, session="wrong"))
        self.assertIsNone(self.fetch()[1])
        protocol.write(self.done, self.receipt)
        self.assertEqual(cursor.accept(self.fetch()[1], "live"), ALERT)

    def test_wrong_or_regressed_state_cannot_revive_quote(self):
        cursor = desk_poll.Cursor()
        original = self.fetch()[1]
        cursor.accept(original, "live")
        for update in (dict(phase="capturing"), dict(capture_id="new"), dict(session="foreign")):
            protocol.write(self.run, dict(self.state, **update))
            protocol.write(self.done, dict(self.receipt, session=update.get("session", "live")))
            with self.assertRaises(ValueError):
                cursor.accept(self.fetch()[1], "live")
        protocol.write(self.run, self.state)
        for update in (dict(service="other"), dict(status="recovered"), dict(status="incomplete")):
            protocol.write(self.done, dict(self.receipt, **update))
            with self.assertRaises(ValueError):
                cursor.accept(self.fetch()[1], "live")
        protocol.write(self.done, self.receipt)
        protocol.write(self.alert, dict(ALERT, timestamp="2026-12-19T08:34:29+00:00"))
        cursor.accept(self.fetch()[1], "live")
        with self.assertRaises(ValueError):
            cursor.accept(original, "live")
        protocol.write(self.run, dict(self.state, last_scan_id=11, capture_id="two"))
        self.assertEqual(cursor.accept(self.fetch()[1], "live"), {})
        with self.assertRaises(ValueError):
            cursor.accept(original, "live")

    def test_incomplete_run_cannot_claim_the_next_identity(self):
        cursor = desk_poll.Cursor()
        cursor.accept(self.fetch()[1], "live")
        for field in ("capture_id", "session", "service", "phase"):
            incomplete = dict(self.state, last_scan_id=11)
            del incomplete[field]
            protocol.write(self.run, incomplete)
            with self.assertRaises(ValueError):
                cursor.accept(self.fetch()[1], "live")
        protocol.write(self.run, dict(self.state, last_scan_id=11, capture_id="real"))
        protocol.write(self.done, dict(self.receipt, latest_complete_scan=11))
        new = dict(ALERT, scan_id=11)
        protocol.write(self.alert, new)
        self.assertEqual(cursor.accept(self.fetch()[1], "live"), new)
        protocol.write(self.run, {})
        self.assertIsNone(self.fetch()[1])

    def test_broken_or_cross_request_result_cannot_mask_a_correction(self):
        cursor = desk_poll.Cursor()
        for bad in ({"plan": {"previous": 8}}, {"best_loop": None}, {"plan": {"candidates": None}}):
            protocol.write(self.alert, dict(ALERT, **bad))
            with self.assertRaises(ValueError):
                cursor.accept(self.fetch()[1], "live")
        protocol.write(self.alert, ALERT)
        self.assertEqual(cursor.accept(self.fetch()[1], "live"), ALERT)
        protocol.write(self.run, dict(self.state, phase="aborted"))
        with self.assertRaises(ValueError):
            cursor.accept(self.fetch()[1], "live")

    @unittest.skipUnless(os.name == "nt", "Windows client")
    def calculation(self):
        import scan_planner
        from test_scan_planner import SESSION, BASE

        self.state.update(session=SESSION, started=time.time())
        self.receipt.update(session=SESSION)
        protocol.write(self.run, self.state)
        protocol.write(self.done, self.receipt)
        protocol.write(self.alert, {})
        protocol.write(self.share / "trade_config.json", BASE)
        self.marker = self.home / "live/last_processed.json"
        protocol.write(self.marker, dict(last_processed_id=9))
        self.file = scan_planner.path(self.home, SESSION, 10).with_suffix(".progress.json")
        self.file.parent.mkdir()
        self.step = dict(route=150, total=371, sizes=38400)
        protocol.write(self.file, self.step)

    @unittest.skipUnless(os.name == "nt", "Windows replacement sharing")
    def test_local_snapshot_can_be_read_during_replacement(self):
        import win32con
        import win32file as win

        self.calculation()
        # Deterministic overlap with the DELETE access used during replacement.
        handle = win.CreateFile(str(self.file), win32con.DELETE,
                                win.FILE_SHARE_READ | win.FILE_SHARE_WRITE | win.FILE_SHARE_DELETE,
                                None, win.OPEN_EXISTING, 0, None)
        try:
            with self.assertRaises(PermissionError):
                protocol.read(self.file)
            self.assertEqual(desk_poll.desktop_file(self.file), self.step)
        finally:
            handle.Close()
        self.file.unlink()  # No retained handle.

    def test_local_miss_is_neither_lost_progress_nor_fresh_authority(self):
        import scan_desk

        self.calculation()
        d = scan_desk.Desk()
        d.journal_at = float("inf")

        def poll():
            d.poll(self.home, self.share, {}, None, None, False)
            self.assertIsNone(d.start())
            return d.progress

        good = poll()
        self.assertIn("Route 150/371", good)
        self.done.unlink()
        self.assertEqual(poll(), good)
        self.assertIn("OCR status", d.block)
        protocol.write(self.done, self.receipt)
        for bad in ("{", "{}", '{"sizes": 10}', "[]", None,
                    dict(self.step, sizes=True), dict(self.step, route=0), dict(self.step, route=372),
                    dict(self.step, total=375), dict(self.step, route=149), dict(self.step, sizes=1)):
            with self.subTest(bad=bad):
                if bad is None:
                    self.file.unlink()
                else:
                    self.file.write_text(json.dumps(bad) if isinstance(bad, dict) else bad)
                self.assertEqual(poll(), good)
                self.assertFalse(d.block)
        d.calculation.missed -= desk_poll.STALE_SECONDS
        self.assertTrue(d.calculation.delayed)
        protocol.write(self.file, dict(self.step, route=170))
        self.assertIn("Route 170", poll())
        self.assertFalse(d.calculation.delayed)
        d.session = "desk-another"
        self.assertNotIn("Route", poll())
        self.assertIsNone(d.calculation)
        d.session = self.state["session"]
        self.assertIn("Route 170", poll())
        self.marker.write_text("{")
        self.assertIn("Route 170", poll())
        self.assertIn("Local analysis", d.block)
        protocol.write(self.marker, dict(last_processed_id=9))
        (self.home / "my_currency.json").write_text("{")
        self.assertIn("Route 170", poll())
        self.assertIn("wallet", d.block)
        protocol.write(self.home / "my_currency.json", {})
        protocol.write(self.run, dict(self.state, last_scan_id=11, capture_id="two"))
        protocol.write(self.done, dict(self.receipt, latest_complete_scan=11))
        self.assertIn("Verifying", poll())
        self.assertNotIn("Route", d.progress)

    def window(self):
        import gui
        from test_scan_planner import SESSION

        settings = SimpleNamespace(profile=self.home, session=SESSION)
        self.enterContext(patch.multiple(gui, SETTINGS=settings, PROFILE=self.home,
                                        BASE_SHARED_DIR=self.share, ARBITRAGE_ALERT_FILE=self.alert))
        self.enterContext(patch("session.analysis_unavailable", return_value=False))
        self.enterContext(patch.object(gui.desk_shortlist, "connect", return_value=None))
        root = gui.tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        with patch.object(gui.ArbitrageOverlay, "update_loop"):
            w = gui.ArbitrageOverlay(root)
            w.withdraw()
        w.desk.sequence.poll = Mock()  # No research worker or live subscription.
        return w

    def test_planned_desktop_keeps_manual_choice_without_replaying_a_trigger(self):
        import gui
        import market_search
        from test_scan_planner import BASE, C, A

        protocol.write(self.share / "trade_config.json", BASE)
        w = self.window()
        ui, reads, original = threading.get_ident(), [], Path.read_text

        def track(path, *args, **kw):
            if path.is_relative_to(self.share):
                reads.append(threading.get_ident())
            return original(path, *args, **kw)

        def cycle():
            w.begin_read()
            wait_for(lambda: not w.poller.answers.empty())
            w.deliver_read()

        with (patch.object(w, "after"), patch.object(gui.subprocess, "Popen") as launch,
              patch.object(Path, "read_text", track)):
            cycle()
            self.assertFalse(w.link)
            self.assertFalse(w.current_alert_data)  # Previous desktop session
            w.desk.use_search(market_search.document("Manual", [(C, A)]))
            expected = w.desk.request
            self.assertTrue(expected)
            self.alert.write_text("{")
            cycle()
            self.assertTrue(w.link)
            self.assertIsNone(w.desk.request)
            w.trigger_scan()
            protocol.write(self.alert, ALERT)
            cycle()
            self.assertFalse(w.link)
            self.assertEqual(w.desk.request, expected)
            launch.assert_not_called()
            launch.return_value.poll.return_value = None
            w.trigger_scan()
            w.trigger_scan()
            launch.assert_called_once()
            self.assertTrue(reads)
            self.assertNotIn(ui, reads)

    def test_sizing_while_disconnected_and_reconnecting(self):
        import gui
        self.calculation()
        w = self.window()
        self.enterContext(patch.object(w, "after"))
        launch = self.enterContext(patch.object(gui.subprocess, "Popen"))

        def share():
            wait_for(lambda: not w.poller.answers.empty())
            w.deliver_read()

        def local():
            wait_for(lambda: not w.sizing_reader.answers.empty())
            w.deliver_calculation(calc)

        w.begin_read()
        share()
        calc = w.desk.calculation
        local()
        self.assertIn("Route 150", w.desk.progress)
        original = protocol.read
        release, entered = threading.Event(), threading.Event()

        def slow(path, *args):
            if path == self.run:
                entered.set()
                release.wait(3)
                raise ConnectionError
            return original(path, *args)

        with patch.object(protocol, "read", slow):
            try:
                w.begin_read()
                self.assertTrue(entered.wait(2))
                w.received -= desk_poll.STALE_SECONDS
                w.update_loop()
                self.assertIn("slow", w.desk.block)
                protocol.write(self.file, dict(self.step, route=201))
                w.read_calculation(calc)
                local()
                self.assertIn("Route 201", w.desk.progress)
                self.assertFalse(w.desk.request)
                w.trigger_scan()
            finally:
                release.set()
            share()
        self.assertIn("Check shared files", w.desk.block)
        self.assertIsNone(w.current_alert_data)
        self.assertIn("Route 201", w.desk.progress)
        w.trigger_scan()
        launch.assert_not_called()
        # Retiring the cursor wakes a fresh full read. It cannot itself
        # authorize an alert, even at the end of the route count.
        protocol.write(self.marker, dict(last_processed_id=10))
        protocol.write(self.alert, dict(session=self.state["session"], scan_id=10, profitable=False,
                                       timestamp="2026-01-01T01:02:03+00:00"))
        w.read_calculation(calc)
        local()
        self.assertIsNotNone(w.poller.started)
        self.assertFalse(w.desk.record)
        self.assertFalse(w.desk.start())
        share()
        self.assertFalse(w.desk.progress)
        self.assertFalse(w.desk.block)
        self.assertIsNone(w.desk.calculation)
        self.assertEqual(w.desk.record["scan_id"], 10)
        w.read_calculation(calc)
        self.assertIsNone(w.sizing_reader.started)
        launch.assert_not_called()

    def test_retirement_racing_old_snapshot_and_late_progress(self):
        self.calculation()
        w = self.window()
        self.enterContext(patch.object(w, "after"))

        def receive():
            wait_for(lambda: not w.poller.answers.empty())
            w.deliver_read()

        w.begin_read()
        receive()
        calc = w.desk.calculation
        wait_for(lambda: not w.sizing_reader.answers.empty())
        w.deliver_calculation(calc)
        w.begin_read()
        wait_for(lambda: not w.poller.answers.empty())  # Sampled before the result.
        protocol.write(self.alert, dict(session=self.state["session"], scan_id=10, profitable=False,
                                       timestamp="2026-01-01T01:02:03+00:00"))
        protocol.write(self.marker, dict(last_processed_id=10))
        w.read_calculation(calc)
        wait_for(lambda: not w.sizing_reader.answers.empty())
        w.deliver_calculation(calc)
        receive()
        self.assertIs(calc, w.desk.calculation)
        self.assertIsNone(w.desk.start())
        self.assertIsNotNone(w.poller.started)
        receive()
        self.assertEqual(w.desk.record["scan_id"], 10)
        self.assertIsNone(w.desk.calculation)
        late = desk_poll.Reply(time.monotonic(), (False, (300, 371, 90000)), None, "progress")
        with patch.object(w.sizing_reader, "take", return_value=late):
            w.deliver_calculation(calc)
        self.assertFalse(w.desk.progress)
        self.assertEqual(w.desk.record["scan_id"], 10)

    def test_changed_during_read_and_watchdog_unavailable(self):
        read = protocol.read

        def swap(path, *args):
            if path == self.alert:
                protocol.write(self.run, dict(self.state, capture_id="replaced"))
            return read(path, *args)

        with patch.object(protocol, "read", swap):
            result = self.fetch()
            self.assertIsNone(result.value)
            self.assertEqual(result.phase, "run transition")
        protocol.write(self.run, self.state)
        (self.share / "ocr_status.json").unlink()
        self.assertIn("OCR offline", self.fetch()[1].inputs.block)

    @unittest.skipUnless(os.name == "nt", "Windows client")
    def test_history_reopen_during_blocked_archive_load(self):
        import search_editor
        with patch.object(search_editor.library, "history", return_value=[]) as h:
            with search_editor._history:
                search_editor.search_history(self.home, self.share)
            h.assert_called_once_with(self.home)
            search_editor.search_history(self.home, self.share)
            h.assert_called_with(self.home, self.share)


@unittest.skipUnless(os.name == "nt", "Windows client")
class Desktop(unittest.TestCase):
    def test_wallet_timer_and_real_save_while_share_open_is_blocked(self):
        import gui
        import test_partial_runtime as runtime

        fixture = runtime.Integrated()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.start()
        fixture.fake.draw(runtime.ct.FIXED[runtime.E], runtime.E, "25")
        tmp = fixture.root / "share"
        tmp.mkdir()
        alert = tmp / "arbitrage_alert.json"
        protocol.write(alert, {})
        entered, release = threading.Event(), threading.Event()
        read = Path.read_text
        ui = threading.get_ident()
        touched = []

        def slow(path, *args, **kw):
            if path.parent == tmp:
                touched.append(threading.get_ident())
            if path == alert:
                entered.set()
                release.wait(5)
            return read(path, *args, **kw)

        # Run real Tcl timers without displaying a window, registering a hotkey or using a live capture.
        loop = gui.tk.Tcl()
        timers = []
        observed = []
        worker = desk_poll.Reader("Blocked share", desk_poll.sample)

        def pulse():
            timers.append(time.monotonic())
            if len(timers) < 7:
                loop.after(40, pulse)

        def tick():
            gui.WealthTrackerWindow.poll_reader(fixture.ui)
            observed.append(fixture.ui.currency_feed.read()["heartbeat"])
            if len(observed) < 3:
                loop.after(110, tick)
            else:
                loop.setvar("finished", 1)

        with patch.object(Path, "read_text", slow):
            try:
                worker.request(fixture.root, tmp, alert, False, False)
                self.assertTrue(entered.wait(2))
                loop.after(3000, loop.setvar, "finished", 0)
                loop.after(0, pulse)
                loop.after(0, tick)
                loop.eval("vwait finished")
                self.assertEqual(loop.getvar("finished"), 1)
                self.assertGreaterEqual(len(timers), 3)
                self.assertEqual(len(set(observed)), 3)
                self.assertTrue(worker.answers.empty())
                self.assertNotIn(ui, touched)
                self.assertEqual(json.loads(fixture.wallet.read_bytes())[runtime.E], 25)
                self.assertTrue(fixture.sync.last_read)
            finally:
                worker.close()
                release.set()
                worker.thread.join(1)
                for token in loop.tk.splitlist(loop.eval("after info")):
                    loop.after_cancel(token)

    def test_poll_editor_after_startup_delay_worker_error_and_recovery(self):
        import gui
        import scan_desk

        d = scan_desk.Desk()
        d.editor_feed = Mock()
        d.start_journal()
        r = d.journal_reader
        self.addCleanup(r.close)
        ui = Mock(desk=d)
        d.journal, d.health = ["previous"], {"capture": "available"}
        d.paired, d.free = 12, {"Ex": 5}
        home = Path(self.enterContext(TemporaryDirectory()))

        def poll(*, delay=0):
            self.assertTrue(r.request(home, d.journal_identity(), d.wallet))
            wait_for(lambda: not r.answers.empty())
            # The worker finished on time. Tk could not consume its answer
            # during the observed 12.172 s reader startup.
            with patch.object(time, "monotonic", return_value=r.started + delay):
                gui.ArbitrageOverlay.poll_editor(ui)
            self.assertIsNone(r.started)
            ui.after.assert_called_with(100, ui.poll_editor)

        with (patch("desk_routes.Plans.snapshot", return_value=({}, {})) as plans,
              patch("desk_journal.read", return_value=(["fresh"], {"at": "new"}))):
            poll(delay=12.172)
            self.assertIn("delayed", d.plans.problem)
            self.assertEqual((d.journal, d.paired, d.free), (["previous"], 0, {}))
            self.assertIn("errors", d.health)
            plans.side_effect = PermissionError(13, "fixture")
            poll()
            self.assertEqual(d.journal, ["previous"])
            plans.side_effect = None
            poll()
            self.assertFalse(d.plans.problem)
            self.assertEqual((d.journal, d.health), (["fresh"], {"at": "new"}))
            self.assertEqual(d.editor_feed.select.call_count, 3)

    def test_successful_journal_reply_and_local_intent_race(self):
        import scan_desk

        d = scan_desk.Desk()
        d.start_journal()
        r = d.journal_reader
        self.addCleanup(r.close)
        home = Path(self.enterContext(TemporaryDirectory()))
        with (patch("desk_routes.Plans.snapshot", return_value=({}, {})),
              patch("desk_journal.read", return_value=(["current"], {"at": "now"})) as read):
            d.observations(home, False)
            wait_for(lambda: not r.answers.empty())
            self.assertTrue(d.receive_journal())
            self.assertEqual(d.journal, ["current"])
            self.assertFalse(d.plans.problem)
            read.return_value = ["superseded"], {}
            self.assertTrue(r.request(home, d.journal_identity(), d.wallet))
            wait_for(lambda: not r.answers.empty())
            d.plans.queued["a"] = "pass"
            self.assertFalse(d.receive_journal())
            self.assertEqual(d.journal, ["current"])
            self.assertEqual(d.plans.queued, {"a": "pass"})

    def test_unavailable_journal_keeps_share_independent_and_drops_obsolete_snapshot(self):
        import scan_desk
        d = scan_desk.Desk()
        d.start_journal()
        self.addCleanup(d.journal_reader.close)
        d.result = 10, "first"
        identity = d.journal_identity()
        d.result = 11, "next"
        self.assertFalse(d.apply_journal((None, identity, {}, ({}, {}), ["wrong"], {}, 0, {})))
        self.assertEqual(d.journal, [])
        d.plans.queued["a"] = "pass"
        identity = d.journal_identity()
        d.plans.queued["b"] = "select"
        self.assertFalse(d.apply_journal((None, identity, {}, ({}, {}), [], {}, 0, {})))
        self.assertIn("b", d.plans.queued)

    def test_held_and_success_are_separate_from_feed_age(self):
        import wallet_panel
        from launcher.health import desk_ocr, wallet_signal

        self.assertEqual(desk_ocr({"block": "Shared files slow"}).label, "Delayed")
        self.assertEqual(desk_ocr({"block": "Check shared files"}).label, "Unknown")

        sync = SimpleNamespace(matches=3, pending=True, status="Held")
        reading = SimpleNamespace(bag_aliases=("ambiguous",), unknown=())
        caption = wallet_panel.reader_caption
        # A partial save and a quest alias can coexist. Keep the specific warning.
        partial = "Partial · Alchemy held"
        for saved in (True, False):
            self.assertEqual(caption(partial, "Reading", sync, reading, saved), partial)
        self.assertEqual(wallet_signal(dict(state=partial), None, {}).label, "Held")
        self.assertEqual(caption("Reading 1/3", "Reading", sync, reading, False), "Reading 1/3")
        self.assertEqual(caption("Check R5 C11 icon", "Reading", sync, reading, False), "Held · R5 C11 icon")
        self.assertEqual(caption("Check R5 C11 icon", "Watching", sync, None, False), "Watching · hold")
        sync.pending = False
        self.assertEqual(caption("Checked · 1 held", "Reading", sync, reading, True), "Saved · 1 held")
        self.assertEqual(caption("Checked · 1 held", "Reading", sync, reading, False), "Checked · 1 held")
        for state, expected in (("Saved · 1 held", "Held"), ("Reading 2/3", "Reading"), ("Feed stale", "Stale")):
            self.assertEqual(wallet_signal(dict(state=state, heartbeat=time.monotonic()), None, {}).label, expected)
