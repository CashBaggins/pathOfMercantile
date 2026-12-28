"""Simulated game, log, clipboard and recorder. Never read a desktop."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import campaign_gold as gold
import device_capture as dc
from test_map_device import STONE, TABLET


def ctx():
    path = Path(__file__)
    stat = path.stat()
    return SimpleNamespace(pid=42, watch="Example", scene="Atlas", code="HideoutTest",
                           level=70, revision=8, partial=b"", path=path, offset=stat.st_size,
                           identity=stat.st_ino)


class Read(unittest.TestCase):
    def setUp(self):
        self.scope = ctx()
        self.source = Mock()
        self.source.sequence.return_value = 100
        self.source.read.return_value = STONE
        self.probe = dc.Copies("test", 42, self.source)
        self.probe.sample(self.scope, 10, 1)

    def change(self):
        self.source.sequence.return_value += 1
        self.probe.sample(self.scope, 10, 2)

    def result(self):
        if self.probe.pending:
            # Synchronize fixture time only.
            self.probe.ready.put_nowait(self.probe.ready.get(timeout=2))
        return self.probe.drain()

    def test_disabled_or_unpinned_never_touches_clipboard(self):
        with patch.object(dc, "Windows") as windows:
            for options in ({"POM_CAPTURE_EVIDENCE": "0"}, {"POM_DEVICE_COPIES": "0"},
                            {"POM_DEVICE_COPIES": "invalid"}):
                with patch.dict("os.environ", options, clear=True):
                    self.assertIsNone(dc.optional("s", 42))
            with patch.dict("os.environ", clear=True):
                self.assertIsNone(dc.optional("s", 0))
                windows.assert_not_called()
                self.assertIsInstance(dc.optional("s", 42), dc.Copies)

    def test_arm_again_on_focus_pid_scene_log_and_revision_changes(self):
        for k, val in (("scene", ""), ("pid", 50), ("offset", None), ("watch", "")):
            original = vars(self.scope)[k]
            setattr(self.scope, k, val)
            self.change()
            setattr(self.scope, k, original)
            self.change()
        self.probe.sample(self.scope, None, 2)
        self.change()
        self.scope.revision += 1
        self.change()
        self.probe.sample(self.scope, 10, 3)
        self.source.read.assert_not_called()
        self.assertFalse(self.probe.pending)

    def test_stale_text_no_reads_and_duplicate_deliveries(self):
        self.probe.sample(self.scope, 10, 2)
        self.assertFalse(self.result())
        self.source.owns.return_value = False
        self.change()
        self.source.owns.return_value = True
        self.probe.sample(self.scope, 10, 3)
        self.source.eligible.return_value = False  # batch or wrong executable
        self.change()
        self.assertFalse(self.result())
        self.source.read.assert_not_called()
        self.source.eligible.return_value = True
        self.change()
        a, = self.result()
        self.probe.sample(self.scope, 10, 3)
        self.assertEqual([], self.result())
        self.change()
        b, = self.result()
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual(a["item"], b["item"])
        self.assertEqual(len(dc.project([a, b, a])), 1)

    def test_changed_log_waits_for_existing_poll(self):
        self.scope.offset -= 1
        self.change()
        self.assertFalse(self.probe.pending)
        self.scope.offset += 1
        self.probe.sample(self.scope, 10, 3)
        copy, = self.result()
        self.assertEqual(copy["source_tick"], 2)  # first detection, not later eligibility
        self.assertEqual(copy["kind"], "device_copy")

    def test_unknown_or_oversize_never_retained_and_race_has_no_text(self):
        for value in ("private", None, STONE+" "*16000, STONE+"\n"+TABLET,
                      STONE.replace("Waystones", "Equipment")):
            self.source.read.return_value = value
            self.change()
            self.assertFalse(self.result())
        self.source.read.side_effect = OSError("private")
        self.change()
        failed, = self.result()
        self.assertEqual(failed["kind"], "gap")
        self.assertNotIn("private", json.dumps(failed))

        def race(valid):
            self.source.sequence.return_value += 1
            return STONE

        self.source.read.side_effect = race
        self.change()
        lost, = self.result()
        self.assertEqual(lost["kind"], "gap")
        self.assertNotIn("item", lost)

    def test_owner_changes_before_worker_never_opens_new_contents(self):
        self.source.owns.side_effect = [True, False]
        self.change()
        gap, = self.result()
        self.source.read.assert_not_called()
        self.assertEqual(gap["reason"], "copy superseded")
        self.assertNotIn("item", gap)

    def test_no_wait_queue_or_late_item_on_shutdown(self):
        entered, release, left = Event(), Event(), Event()

        def slow(valid):
            entered.set()
            release.wait(3)
            left.set()
            return STONE

        self.source.read.side_effect = slow
        self.change()
        self.assertTrue(entered.wait(2))
        try:
            self.assertFalse(self.probe.drain())
            self.change()
            self.assertEqual(self.source.read.call_count, 1)
            gap, = self.probe.drain(final=True)
            self.assertFalse(left.is_set())
            self.assertEqual(gap["reason"], "unfinished at shutdown")
        finally:
            release.set()
        self.assertTrue(left.wait(2))
        self.assertFalse(self.probe.drain())

    def test_windows_adapter_rechecks_owner_and_closes_even_on_error(self):
        io = object.__new__(dc.Windows)
        io.clip = Mock()
        io.clip.GetClipboardOwner.return_value = 12
        with (patch("win32gui.GetForegroundWindow", return_value=10),
              patch("win32process.GetWindowThreadProcessId", side_effect=lambda h: (1, h))):
            self.assertFalse(io.owns(10, 10))
            io.clip.GetClipboardOwner.return_value = 10
            self.assertTrue(io.owns(10, 10))
        self.assertIsNone(io.read(lambda: False))
        io.clip.OpenClipboard.assert_not_called()
        self.assertIsNone(io.read(Mock(side_effect=[True, False])))
        io.clip.GetClipboardData.assert_not_called()
        io.clip.CloseClipboard.assert_called_once()
        io.clip.GetClipboardDataHandle.return_value = 5
        with patch("ctypes.WinDLL") as dll:
            size = dll.return_value.GlobalSize
            size.return_value = 1000000
            self.assertIsNone(io.read(lambda: True))
            io.clip.GetClipboardData.assert_not_called()
            size.return_value = 2048
            io.clip.GetClipboardData.return_value = TABLET
            self.assertEqual(io.read(lambda: True), TABLET)
            io.clip.GetClipboardData.side_effect = OSError
            with self.assertRaises(OSError):
                io.read(lambda: True)
        self.assertEqual(io.clip.CloseClipboard.call_count, 4)

    def test_storage_after_scene_change_and_again_at_shutdown(self):
        now = time.time()
        db = self.enterContext(closing(sqlite3.connect(":memory:")))
        gold.initialize(db)
        sess = gold.Session(db, now)
        self.probe.session = sess.id
        self.change()
        stone, = self.result()
        stone["source_tick"] = now + .1
        self.source.read.return_value = TABLET
        self.change()
        tablet, = self.result()
        tablet["source_tick"] = now + .2
        meta = dict(log=True, watch="Example")
        for t in (.1, .2):
            sess.update(now+t, "foreground", "hidden", self.scope, trace=meta)
        e = dict(kind="entry", area="MapTest", pid="42", tick="100", seed="12",
                 utc=stone["at"], client_instance_id="80")
        self.scope.scene = ""
        sess.update(now+.3, "background", "unknown", self.scope,
                    trace=dict(meta, events=[e], device_v1=[stone]))
        # A queued observation survives an unrelated visibility change.
        self.probe.retry = [tablet]
        with gold.final_points(sess, None, None, self.probe):
            pass
        self.assertTrue(sess.finish())
        rows = dc.project_session(db, sess.id, "Example")
        self.assertEqual(rows, dc.project_session(db, sess.id, "Example"))
        sel, tab, run = rows
        self.assertEqual(sel["status"], "associated")
        self.assertEqual(tab["remaining"], 4)
        self.assertIsNone(tab["slot"])
        self.assertEqual(run["tablets"], [])
        self.assertEqual((run["selection_id"], run["status"]), (stone["id"], "probable"))
        self.assertFalse(dc.project_session(db, sess.id, "Different"))
        self.assertFalse(db.execute("select count(*) from wallet").fetchone()[0])

    def test_same_tick_gap_after_copy_and_late_delivery(self):
        db = self.enterContext(closing(sqlite3.connect(":memory:")))
        gold.initialize(db)
        now = time.time()
        sess = gold.Session(db, now)
        self.probe.session = sess.id
        self.change()
        row, = self.result()
        meta = dict(log=True, watch="Example")
        for t in (.1, .2):
            sess.update(now+t, "foreground", "hidden", self.scope, trace=meta)
        row["source_tick"] = sess.last
        event = dict(kind="entry", area="MapTest", pid="42", seed="7", utc=row["at"])
        sess.update(now+5, "foreground", "hidden", self.scope,
                    trace=dict(meta, events=[event], device_v1=[row]))
        sess.finish()
        selection, run = dc.project_session(db, sess.id, "Example")
        self.assertEqual((selection["status"], run["status"]), ("uncertain", "unknown"))

    def test_windows_collector_and_game_process_guard(self):
        import win32api
        handle = Mock()
        handle.__int__ = lambda self: 1
        with (patch("win32event.OpenMutex") as mutex,
              patch("win32api.OpenProcess", return_value=handle) as process,
              patch("ctypes.WinDLL") as dll):
            self.assertFalse(dc.Windows.eligible(42, "Other"))
            process.assert_not_called()
            mutex.return_value.Close.assert_called_once()
            mutex.side_effect = win32api.error(2, "OpenMutex", "absent")
            query = dll.return_value.QueryFullProcessImageNameW

            def image(name):
                def lookup(h, flags, buffer, size):
                    buffer.value = name
                    return 1
                return lookup

            query.side_effect = image("unrelated.exe")
            self.assertFalse(dc.Windows.eligible(42, "Example"))
            query.side_effect = image("PathOfExileSteam.exe")
            self.assertTrue(dc.Windows.eligible(42, "Example"))
            self.assertEqual(handle.Close.call_count, 2)
            mutex.side_effect = win32api.error(5, "OpenMutex", "denied")
            with self.assertRaises(win32api.error):
                dc.Windows.eligible(42, "Example")

    def test_continuity_gap_keeps_observation_without_credit(self):
        db = self.enterContext(closing(sqlite3.connect(":memory:")))
        gold.initialize(db)
        now = time.time()
        session = gold.Session(db, now)
        self.probe.session = session.id
        self.change()
        row, = self.result()
        row["source_tick"] = now+.1
        trace = dict(log=True, watch="Example")
        session.update(now+.1, "foreground", "visible", self.scope, trace=trace)
        session.update(now+.2, "foreground", "visible", self.scope, trace=dict(trace, device_v1=[row]))
        e = dict(kind="entry", area="MapTest", pid="42", seed="12", utc=row["at"])
        session.update(now+5, "foreground", "hidden", self.scope, trace=dict(trace, events=[e]))
        session.finish()
        sel, run = dc.project_session(db, session.id, "Example")
        self.assertEqual(sel["status"], "uncertain")
        self.assertEqual(run["status"], "unknown")
        self.assertIsNone(run["selection_id"])


class CopyTiming(unittest.TestCase):
    """Exercise the native adapter with a scripted API and no real clipboard."""

    def setUp(self):
        import win32clipboard
        self.scope = ctx()
        self.clip = Mock(error=win32clipboard.error)
        self.clip.GetClipboardSequenceNumber.return_value = 10
        self.clip.GetClipboardOwner.return_value = 8
        self.clip.GetClipboardDataHandle.return_value = 55
        self.clip.GetClipboardData.return_value = STONE
        self.io = object.__new__(dc.Windows)
        self.io.clip = self.clip
        self.io.eligible = Mock(return_value=True)
        self.focus = self.enterContext(patch("win32gui.GetForegroundWindow", return_value=10))
        self.enterContext(patch("win32process.GetWindowThreadProcessId",
                                side_effect=lambda h: (1, 42 if h in (8, 10) else 55)))
        kernel = self.enterContext(patch("ctypes.WinDLL"))
        kernel.return_value.GlobalSize.return_value = 1024
        self.wait = self.enterContext(patch.object(dc, "sleep"))
        self.probe = dc.Copies("demo", 42, self.io)
        self.probe.sample(self.scope, 10, 1)

    def begin(self):
        self.clip.GetClipboardSequenceNumber.return_value += 1
        self.probe.sample(self.scope, 10, 2)

    def finish(self):
        if self.probe.pending:
            self.probe.ready.put_nowait(self.probe.ready.get(timeout=2))
        return self.probe.drain()

    def test_late_game_owner_recognized_without_mandatory_wait(self):
        self.clip.GetClipboardOwner.side_effect = [
            self.clip.error(0, "GetClipboardOwner", "sensitive"), 0, *([8]*8)]
        self.begin()
        event, = self.finish()
        self.assertEqual((event["kind"], event["source_tick"]), ("device_copy", 2))
        self.assertEqual(event["ownership"], "game")
        self.assertEqual(self.probe.counts["retries"], 0)
        self.clip.OpenClipboard.assert_called_once()
        self.probe.sample(self.scope, 10, 3)
        self.assertEqual(self.finish(), [])
        self.clip.GetClipboardData.assert_called_once()
        self.assertNotIn("sensitive", json.dumps(self.probe.counts))

    def test_ownerless_nonitem_does_not_displace_intent_or_authorize_foreign_reads(self):
        self.begin()
        old = self.finish()
        self.clip.GetClipboardOwner.side_effect = self.clip.error(0, "GetClipboardOwner", "x")
        self.clip.GetClipboardData.return_value = "private"
        self.begin()
        self.assertEqual(self.finish(), [])
        self.assertEqual(self.probe.counts["not_device"], 1)
        self.assertEqual(self.wait.call_count, 0)
        self.clip.OpenClipboard.reset_mock()
        self.clip.GetClipboardOwner.side_effect = None
        self.clip.GetClipboardOwner.return_value = 77
        self.begin()
        self.assertFalse(self.finish())
        self.assertEqual(self.probe.counts["other_owner_or_focus"], 1)
        self.clip.GetClipboardOwner.return_value = 8
        self.probe.sample(self.scope, 10, 3)
        self.assertEqual(self.finish(), [])
        self.clip.OpenClipboard.assert_not_called()
        self.assertEqual(dc.project(old)[0]["status"], "pending")

    def test_busy_then_delayed_unicode_and_renderer(self):
        self.clip.OpenClipboard.side_effect = [
            self.clip.error(5, "OpenClipboard", "sensitive"), None, None, None]
        self.clip.IsClipboardFormatAvailable.side_effect = [False, True, True]
        self.clip.GetClipboardDataHandle.side_effect = [
            self.clip.error(0, "GetClipboardDataHandle", "sensitive"), 55]
        self.clip.GetClipboardData.return_value = TABLET
        self.begin()
        row, = self.finish()
        self.assertEqual((row["item"]["kind"], row["remaining"], row["slot"]), ("tablet", 4, None))
        self.assertEqual(self.clip.CloseClipboard.call_count, 3)
        self.clip.GetClipboardData.assert_called_once()
        self.assertEqual(self.probe.counts, {"armed": 1, "parsed": 1, "retries": 3})

    def test_busy_stays_a_gap_and_never_leaks_exception(self):
        self.clip.OpenClipboard.side_effect = self.clip.error(5, "OpenClipboard", "private words")
        self.begin()
        row, = self.finish()
        self.assertEqual(row["kind"], "gap")
        self.assertEqual(self.clip.OpenClipboard.call_count, 4)
        self.clip.CloseClipboard.assert_not_called()
        self.assertNotIn("private words", json.dumps([row, self.probe.counts]))
        self.assertEqual(self.probe.counts["busy"], 1)

    def test_recheck_process_before_each_retry(self):
        self.io.eligible.side_effect = [True, False]
        self.clip.IsClipboardFormatAvailable.return_value = False
        self.begin()
        self.assertEqual(self.finish(), [])
        self.clip.OpenClipboard.assert_called_once()
        self.clip.CloseClipboard.assert_called_once()
        self.clip.GetClipboardData.assert_not_called()
        self.assertEqual(self.probe.counts["excluded_source"], 1)

    def test_owner_switched_while_waiting(self):
        self.clip.GetClipboardOwner.return_value = None
        self.clip.OpenClipboard.side_effect = self.clip.error(5, "OpenClipboard", "busy")
        self.wait.side_effect = lambda _: setattr(self.clip.GetClipboardOwner, "return_value", 77)
        self.begin()
        self.assertEqual(self.finish(), [])
        self.clip.OpenClipboard.assert_called_once()
        self.clip.GetClipboardData.assert_not_called()

    def test_drop_first_change_when_log_revision_moves_before_poll(self):
        self.scope.partial = b"incomplete"
        self.begin()
        self.scope.partial = b""
        self.scope.revision += 1
        self.probe.sample(self.scope, 10, 3)
        self.assertFalse(self.finish())
        self.clip.OpenClipboard.assert_not_called()
        self.assertEqual(self.probe.counts, {"armed": 2, "deferred_log": 1})

    def test_stale_worker_cannot_cross_focus_break_even_if_same_sequence_returns(self):
        entered, release = Event(), Event()

        def slow(*_):
            entered.set()
            release.wait(2)
            return STONE

        self.clip.GetClipboardData.side_effect = slow
        self.begin()
        try:
            self.assertTrue(entered.wait(2))
            self.probe.sample(self.scope, None, 3)
            self.probe.sample(self.scope, 10, 4)
        finally:
            release.set()
        row, = self.finish()
        self.assertEqual(row["kind"], "gap")
        self.assertNotIn("item", row)

    def test_replacement_during_delay_uses_only_new_verified_item(self):
        entered, release = Event(), Event()

        def wait(_):
            entered.set()
            release.wait(2)

        self.wait.side_effect = wait
        self.clip.OpenClipboard.side_effect = [self.clip.error(5, "OpenClipboard", ""), None]
        self.begin()
        try:
            self.assertTrue(entered.wait(2))
            self.assertEqual(self.probe.drain(), [])
            self.clip.GetClipboardSequenceNumber.return_value += 1
            self.clip.GetClipboardData.return_value = TABLET
            self.probe.sample(self.scope, 10, 3)
        finally:
            release.set()
        gap, = self.finish()
        self.assertEqual(gap["kind"], "gap")
        self.assertEqual(self.probe.counts["deferred_worker"], 1)
        self.probe.sample(self.scope, 10, 4)
        tablet, = self.finish()
        self.assertEqual(tablet["item"]["kind"], "tablet")
        self.assertNotEqual(gap["id"], tablet["id"])
        self.clip.GetClipboardData.assert_called_once()
        self.probe.retry = [tablet]  # recorder's primary queue was full
        self.assertEqual(self.probe.drain(), [tablet])
        self.probe.sample(self.scope, 10, 5)
        self.assertEqual(self.finish(), [])
        self.assertEqual(self.probe.counts["parsed"], 1)

    def test_only_committed_receipt_is_visible_after_a_blocked_write(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "test.sqlite3"
        db = self.enterContext(closing(sqlite3.connect(path, timeout=.01)))
        gold.initialize(db)
        other = self.enterContext(closing(sqlite3.connect(path, timeout=.01)))
        self.enterContext(patch.object(gold, "DB", path))
        now = time.time()
        session = gold.Session(db, now)
        self.probe.session = session.id
        trace = dict(log=True, watch=self.scope.watch)
        session.update(now, "foreground", "hidden", self.scope, trace=trace)
        self.clip.GetClipboardSequenceNumber.return_value += 1
        self.probe.sample(self.scope, 10, now)
        events = self.finish()
        self.assertEqual(len(events), 1)
        other.execute("BEGIN IMMEDIATE")
        try:
            # Acknowledgement from the recorder queue is not a receipt.
            self.assertTrue(session.update(now+.1, "foreground", "visible", self.scope,
                            trace=dict(trace, device_v1=events, device_probe_v1=dict(self.probe.counts))))
            self.assertFalse(dc.project_session(other, session.id, self.scope.watch))
        finally:
            other.rollback()
        self.assertTrue(session.finish())
        selection, = dc.project_session(other, session.id, self.scope.watch)
        self.assertEqual((selection["id"], selection["status"]), (events[0]["id"], "unlaunched"))
        self.assertEqual(other.execute("SELECT count(*) FROM wallet").fetchone()[0], 0)

    def test_shutdown_during_null_owner_check_cannot_manufacture_a_gap(self):
        entered, release = Event(), Event()
        self.clip.GetClipboardOwner.return_value = None
        self.clip.OpenClipboard.side_effect = self.clip.error(5, "OpenClipboard", "busy")
        self.wait.side_effect = lambda _: (entered.set(), release.wait(2))
        self.begin()
        try:
            self.assertTrue(entered.wait(2))
            self.assertEqual(self.probe.drain(final=True), [])
        finally:
            release.set()
        self.probe.ready.get(timeout=2)
        self.clip.OpenClipboard.assert_called_once()
        self.clip.GetClipboardData.assert_not_called()
