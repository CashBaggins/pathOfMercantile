"""Offline GUI lifecycle tests. Never install a real hook or capture a screen."""
import ctypes
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

if sys.platform != "win32":
    raise unittest.SkipTest("Windows desktop lifecycle")

import win32con

import desk_shortcuts as shortcuts
import gui
from currency_status import CurrencyFeed
from reader_watch import ReaderWatch


class Shutdown(unittest.TestCase):
    def test_owned_callback_dispatch_and_removal(self):
        native = Mock()
        handle = 0x100000003
        events = []
        handlers = {"f8": Mock(return_value=False)}

        def install(kind, callback, instance, tid):
            events.append(("install", threading.get_ident()))
            # Simulate Windows calling the ctypes thunk on its installing thread.
            for vk in (win32con.VK_F7, win32con.VK_F8):
                key = ctypes.wintypes.DWORD(vk)
                for message in (win32con.WM_KEYDOWN, win32con.WM_KEYUP):
                    events.append(callback(0, message, ctypes.addressof(key)))
            return handle

        native.SetWindowsHookExW.side_effect = install
        native.CallNextHookEx.return_value = 17
        native.UnhookWindowsHookEx.side_effect = lambda h: events.append(("remove", threading.get_ident())) or True
        with patch.object(shortcuts, "_user", native):
            owner = shortcuts.Shortcuts(handlers)
            owner.close()
            owner.close()
        self.assertFalse(owner.worker.is_alive())
        native.UnhookWindowsHookEx.assert_called_once_with(handle)
        self.assertNotEqual(events[0][1], threading.get_ident())
        self.assertEqual(events, [("install", owner.worker.ident), 17, 17, 1, 1, ("remove", owner.worker.ident)])
        self.assertEqual([c.args for c in handlers["f8"].call_args_list], [(False,), (True,)])

    def test_callback_unwinds_before_close_returns(self):
        entered, resume = threading.Event(), threading.Event()
        native = Mock()
        native.SetWindowsHookExW.return_value = 999

        def pump():
            entered.set()
            resume.wait(2)
            return False

        with (patch.object(shortcuts, "_user", native),
              patch.object(shortcuts.win32event, "MsgWaitForMultipleObjects", side_effect=[1, 0]),
              patch.object(shortcuts.win32gui, "PumpWaitingMessages", side_effect=pump)):
            owner = shortcuts.Shortcuts({})
            closing = threading.Thread(target=owner.close)
            try:
                self.assertTrue(entered.wait(2))
                closing.start()
                self.assertEqual(shortcuts.win32event.WaitForSingleObject(owner.stop, 1000), 0)
                native.UnhookWindowsHookEx.assert_not_called()
            finally:
                resume.set()
                if closing.ident is not None:
                    closing.join(2)
                else:
                    owner.close()
            self.assertFalse(closing.is_alive())
            self.assertFalse(owner.worker.is_alive())
            native.UnhookWindowsHookEx.assert_called_once_with(999)

    def test_registration_failure_has_no_handle_to_remove(self):
        with patch.object(shortcuts, "_user") as native, patch("sys.stdout", new_callable=io.StringIO) as output:
            native.SetWindowsHookExW.return_value = 0
            owner = shortcuts.Shortcuts({})
            owner.close()
            self.assertFalse(owner.worker.is_alive())
            native.UnhookWindowsHookEx.assert_not_called()
            self.assertIn("shortcuts unavailable", output.getvalue())

    def test_sync_failure_does_not_leave_tk_or_source_open(self):
        order = Mock()
        wallet = SimpleNamespace(sync=order.sync, source=order.source, reader_watch=order.watch,
                                 currency_feed=order.feed)
        order.sync.observe.side_effect = ValueError()
        with self.assertRaises(ValueError):
            gui.shutdown(order.root, wallet, order.keys)
        self.assertEqual([name for name, args, kw in order.mock_calls],
                         ["keys.close", "watch.close", "sync.observe", "source.close", "feed.end", "root.destroy"])


class Publication(unittest.TestCase):
    def setUp(self):
        buf = bytearray(CurrencyFeed.SIZE)
        self.reader = CurrencyFeed("offline", buffer=buf)
        source = SimpleNamespace(poll=Mock(return_value=None), status="Watching", bag=None, sightings={}, cells=None)
        sync = SimpleNamespace(last_read=datetime.now(timezone.utc).isoformat(), coverage={},
                               observe=lambda _: False, matches=0, pending=False, display_status=str)
        self.ui = SimpleNamespace(
            source=source, sync=sync, audit_window=None, reader_status="", reader_watch=Mock(error=None),
            bag_tracker=SimpleNamespace(observe=lambda _: None), inventory_publisher=Mock(),
            report=SimpleNamespace(mark={"TotalDiv": 7}), redraw=Mock(), after=Mock(),
            currency_feed=CurrencyFeed("offline", buffer=buf), poll_reader=Mock())

    def tick(self):
        self.ui.after.reset_mock()
        gui.WealthTrackerWindow.poll_reader(self.ui)
        self.ui.after.assert_called_once()
        return self.reader.read()

    def test_inactivity_focus_audit_errors_staleness_and_recovery(self):
        with patch("currency_status.time.monotonic") as clock:
            clock.return_value = 1000
            initial = self.tick()
            for i in range(1, 730):
                clock.return_value = 1000 + i * 0.75
                self.ui.source.status = "Away"
                self.assertEqual(self.tick()["state"], "Away")
                self.ui.after.assert_called_once_with(750, self.ui.poll_reader)
            self.ui.audit_window = Mock()
            self.ui.source.poll.reset_mock()
            self.assertEqual(self.tick()["state"], "Audit open")
            self.ui.source.poll.assert_not_called()
            self.ui.audit_window = None
            self.ui.source.poll.side_effect = OSError()
            self.assertEqual(self.tick()["state"], "Reader retrying")
            self.ui.source.poll.side_effect = None
            self.ui.source.status = "Watching"
            steady = self.tick()
            self.assertEqual(steady["last_read"], initial["last_read"])
            self.assertEqual(steady["state"], "Watching")
            self.ui.after.assert_called_once_with(250, self.ui.poll_reader)
            clock.return_value += 546
            stale = self.reader.read()
            self.assertEqual(stale["state"], "Feed stale")
            self.assertEqual(stale["total"], 7)
            self.assertEqual(stale["heartbeat"], steady["heartbeat"])
            self.assertEqual(self.tick()["state"], "Watching")

    def test_mapping_error_is_local_and_recovery_does_not_reset_the_reader(self):
        self.tick()
        self.ui.inventory_publisher.reset_mock()
        with patch.object(self.ui.currency_feed, "publish", side_effect=KeyError("private")):
            self.tick()
        self.assertEqual(self.ui.reader_watch.error, "KeyError")
        self.ui.inventory_publisher.poll.assert_called_once_with(self.ui.source, None, "feed unavailable", False)
        self.assertEqual(self.tick()["state"], "Watching")
        self.assertEqual(self.ui.reader_watch.published.call_count, 2)

    def test_explicit_failure_and_orderly_exit_do_not_forge_a_new_read(self):
        feed = self.ui.currency_feed
        feed.end(failed=True)
        self.assertEqual(self.reader.read(), {"state": "Reader offline"})
        original = self.tick()
        feed.end()
        stopped = self.reader.read()
        self.assertEqual(stopped["state"], "Reader stopped")
        for field in ("heartbeat", "total", "last_read"):
            self.assertEqual(original[field], stopped[field])
        self.assertEqual(original["bag"], stopped["bag"])
        self.assertEqual(self.tick()["state"], "Watching")

    def test_failed_redraw_cannot_kill_the_timer_or_drop_observations(self):
        self.ui.redraw.side_effect = RuntimeError()
        with self.assertRaises(RuntimeError):
            gui.WealthTrackerWindow.poll_reader(self.ui)
        self.ui.after.assert_called_once_with(750, self.ui.poll_reader)
        self.ui.inventory_publisher.poll.assert_called_once()
        self.assertEqual(self.reader.read()["state"], "Watching")
        self.ui.redraw.side_effect = None
        self.assertEqual(self.tick()["state"], "Watching")


class Diagnostics(unittest.TestCase):
    def test_one_private_snapshot_on_gap_and_one_on_recovery(self):
        with TemporaryDirectory() as folder:
            watch = ReaderWatch(Path(folder))
            try:
                stale, resumed = threading.Event(), threading.Event()
                record = watch._record

                def logged(event, **fields):
                    record(event, **fields)
                    (stale if event == "stale" else resumed).set()

                watch._record = logged
                private_value = "NEVER_CAPTURE_THIS"
                for _ in range(500):
                    watch.published()
                self.assertFalse(watch.path.exists())
                with watch.changed:
                    watch.phase = "publish"
                    watch.error = "OSError"
                    watch.last -= 546
                    watch.changed.notify()
                self.assertTrue(stale.wait(2))
                watch.published()
                self.assertTrue(resumed.wait(2))
                text = watch.path.read_text()
                self.assertNotIn(private_value, text)
                self.assertNotIn(folder, text)
                first, second = map(json.loads, text.splitlines())
                self.assertEqual((first["event"], first["phase"], first["error"]), ("stale", "publish", "OSError"))
                self.assertLessEqual(len(first["stack"]), 8)
                self.assertTrue(first["stack"])
                self.assertEqual(second["event"], "resumed")
                self.assertGreaterEqual(second["gap_s"], 546)
            finally:
                watch.close()
            self.assertFalse(watch.thread.is_alive())

    def test_bounded_rotation(self):
        with TemporaryDirectory() as folder:
            watch = ReaderWatch(Path(folder))
            try:
                for _ in range(100):
                    watch._record("stale", stack=["x" * 96] * 8)
                files = list(watch.path.parent.glob("*.jsonl"))
                self.assertEqual(len(files), 2)
                self.assertTrue(all(p.stat().st_size < 35000 for p in files))
            finally:
                watch.close()
