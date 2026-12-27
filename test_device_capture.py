"""Simulated game, log, clipboard and recorder. Never read a desktop."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time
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
        self.assertEqual(copy["source_tick"], 3)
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
