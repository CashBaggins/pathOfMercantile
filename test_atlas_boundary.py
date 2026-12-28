"""Windows boundary rehearsal with synthetic data and a private temporary recorder."""

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import json
import time
from types import SimpleNamespace

from atlas_feedback import Feedback
import gold_persistence as gp
from atlas_setup import replay
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import campaign_gold as gold
import device_capture as dc
from monitor_data import read_board
import monitor_receipts as ui
from test_device_capture import ctx
from test_map_device import STONE, TABLET


class AtlasBoundary(unittest.TestCase):
    def setUp(self):
        import win32api
        import win32clipboard

        folder = Path(self.enterContext(TemporaryDirectory()))
        (folder / "live").mkdir()
        self.path = folder / "observations.sqlite3"
        self.db = self.enterContext(closing(sqlite3.connect(self.path)))
        gold.initialize(self.db)
        self.t = 100.0
        self.session = gold.Session(self.db, self.t)
        self.clock = self.enterContext(patch.object(dc, "datetime", wraps=datetime))
        self.clip = Mock(error=win32clipboard.error)
        self.clip.GetClipboardSequenceNumber.return_value = 300
        self.clip.GetClipboardOwner.side_effect = self.clip.error(0, "GetClipboardOwner", "")
        self.clip.GetClipboardDataHandle.return_value = 7
        source = object.__new__(dc.Windows)
        source.clip = self.clip
        self.mutex = self.enterContext(
            patch("win32event.OpenMutex", side_effect=win32api.error(2, "OpenMutex", ""))
        )
        self.enterContext(patch("win32gui.GetForegroundWindow", return_value=10))
        self.enterContext(
            patch(
                "win32process.GetWindowThreadProcessId",
                side_effect=lambda h: (2, 42 if h == 10 else 43),
            )
        )
        process = Mock()
        process.__int__ = lambda _: 11
        self.enterContext(patch("win32api.OpenProcess", return_value=process))
        kernel = self.enterContext(patch("ctypes.WinDLL")).return_value
        kernel.GlobalSize.return_value = 2048

        def game(_, flags, buf, size):
            buf.value = "PathOfExileSteam.exe"
            return 1

        kernel.QueryFullProcessImageNameW.side_effect = game
        self.probe = dc.Copies(self.session.id, 42, source)
        self.scope = ctx()
        self.layer = self.enterContext(patch.object(ui, "Layer"))
        self.wall = self.enterContext(patch.object(ui, "time"))
        self.wall.time.return_value = self.t
        self.wall.monotonic.return_value = 1
        self.popup = ui.Receipts(Mock(), (-1024, 0, 0, 560))
        self.addCleanup(self.popup.close)
        self.feedback = Feedback(self.path, 100)
        self.enterContext(
            patch.object(
                gp,
                "time",
                SimpleNamespace(time=lambda: self.t, monotonic=time.monotonic, sleep=time.sleep),
            )
        )
        self.tick(101)

    def tick(self, t, text=None, wallet="hidden", wait=True):
        self.t = t
        self.clock.now.return_value = datetime.fromtimestamp(t, timezone.utc)
        if text:
            self.clip.GetClipboardSequenceNumber.return_value += 1
            self.clip.GetClipboardData.return_value = text
        trace = dict(log=True, watch=self.scope.watch)
        self.probe.observe(
            trace,
            self.scope,
            10,
            t,
            "foreground",
            "inventory" if wallet == "visible" else None,
            False,
        )
        events = trace.get("device_v1", [])
        accepted = self.session.update(t, "foreground", wallet, self.scope, trace=trace)
        self.probe.delivery(self.session.writer, events, accepted)
        self.assertTrue(accepted)
        if wait and self.probe.pending:
            self.probe.ready.put_nowait(self.probe.ready.get(timeout=2))
        return events

    def show(self, t):
        self.wall.time.return_value = t
        with patch("monitor_data.wealth.report", side_effect=ValueError), patch(
            "monitor_data.logging.warning"
        ):
            board = read_board(
                self.path, datetime.fromtimestamp(t, timezone.utc), {}, [], atlas=self.popup.history
            )
        self.popup.accept(*board.receipts)
        return board.receipts

    def test_two_installed_copies_then_inventory(self):
        # No key-state sampling. First changes separated by three seconds.
        self.tick(102, TABLET)
        first = self.tick(102.25)
        self.tick(105, TABLET.replace("Sample", "Other"))
        second = self.tick(105.25)
        self.show(106)
        self.assertEqual(
            [r.name for r in self.popup.rows], ["Sample Tablet", "Other Tablet"], self.probe.counts
        )
        self.assertNotEqual(first[0]["id"], second[0]["id"])
        self.assertEqual(self.layer.call_count, 1)
        self.tick(107, STONE, wallet="visible")
        self.tick(107.1, wallet="visible")
        self.show(108)
        self.assertEqual(self.popup.rows[0].tier, 8)
        self.assertEqual(self.layer.call_count, 2)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM wallet").fetchone()[0], 0)
        self.assertTrue(self.session.finish())
        self.assertEqual(
            [e["kind"] for e in dc.project_session(self.db, self.session.id, self.scope.watch)],
            ["tablet", "tablet", "selection"],
        )

    def copies(self):
        return [
            e
            for (raw,) in self.db.execute(
                "SELECT trace FROM gold_states WHERE session=? ORDER BY start", (self.session.id,)
            )
            for e in json.loads(raw or "{}").get("device_v1", [])
        ]

    def test_writing_blocked_then_late_display_same_profile_two_occurrences(self):
        self.assertEqual(self.feedback.poll(101), "Watching for copies")
        with closing(sqlite3.connect(self.path)) as other:
            other.execute("BEGIN IMMEDIATE")
            self.tick(102, TABLET)
            (first,) = self.tick(102.1)
            self.tick(105, TABLET)
            (second,) = self.tick(105.1)
            self.assertFalse(self.copies())
            writer = self.session.writer
            writer.report = 0
            writer.status("buffering")
            self.assertEqual(self.feedback.poll(105.1), "Copy captured · save pending")
            other.rollback()
            writer.pump(force=True)
        self.assertEqual(self.copies(), [first, second])
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual([e["source_tick"] for e in self.copies()], [102, 105])
        self.show(115)
        self.assertFalse(self.popup.rows)
        self.assertTrue(self.feedback.poll(115).startswith("2 tablet copies saved · "))
        self.assertIsNone(self.feedback.poll(122))
        self.assertIsNone(Feedback(self.path, 120).poll(122))
        self.tick(122.1)
        self.assertEqual(self.feedback.poll(122.1), "Watching for copies")
        self.session.finish()

    def test_interrupted_flush_recovers_once_and_preserves_original_identity(self):
        self.tick(102, TABLET)
        with closing(sqlite3.connect(self.path)) as other:
            other.execute("BEGIN IMMEDIATE")
            (first,) = self.tick(102.2)
            self.assertFalse(self.session.finish(timeout=0))
            self.assertFalse(self.copies())
            other.rollback()
        gp.recover(self.db)
        gp.recover(self.db)
        self.assertEqual(self.copies(), [first])

    def test_two_distinct_copies_replaced_immediately_after_unlocked(self):
        def next_copy():
            self.clip.GetClipboardSequenceNumber.return_value += 1
            self.clip.GetClipboardData.return_value = TABLET.replace("Sample", "Different")

        self.clip.CloseClipboard.side_effect = next_copy
        self.tick(102, TABLET)
        self.clip.CloseClipboard.side_effect = None
        (first,) = self.tick(102.09)
        (second,) = self.tick(102.18)
        self.assertEqual(
            [r["item"]["name"] for r in [first, second]], ["Sample Tablet", "Different Tablet"]
        )
        self.assertTrue(all(r["ownership"] == "ownerless" for r in [first, second]))
        self.assertEqual(self.copies(), [first, second])

    def test_replaced_inside_lock_excludes_unverified_bytes(self):
        def replace(_):
            self.clip.GetClipboardSequenceNumber.return_value += 1
            return TABLET

        self.clip.GetClipboardData.side_effect = replace
        self.tick(102, TABLET)
        self.clip.GetClipboardData.side_effect = None
        self.clip.GetClipboardData.return_value = STONE
        self.assertEqual(self.tick(102.1), [])
        (later,) = self.tick(102.2)
        self.assertEqual(self.copies(), [later])
        self.assertEqual(later["item"]["kind"], "waystone")
        self.assertEqual(self.probe.counts["superseded"], 1)

    def test_malformed_changed_and_unrelated_contents_keep_useful_facts_only(self):
        self.tick(102, STONE)
        (stone,) = self.tick(102.1)
        self.tick(103, "unrelated private line")
        self.assertFalse(self.tick(103.1))
        self.assertEqual(self.feedback.poll(103.2), "No device item recognized")
        changed = TABLET.replace("Rarity: Magic", "Rarity: Exotic").replace(
            "Item Class:", "Item Type:"
        )
        self.tick(104, changed + "\nunrelated private line")
        (partial,) = self.tick(104.2)
        self.assertEqual(partial["kind"], "device_unresolved")
        self.assertEqual(partial["facts"], dict(kind="tablet", remaining=4))
        self.assertEqual(self.feedback.poll(104.3), "Copy unresolved")
        self.tick(105, TABLET + "\nunrelated private line")
        (tablet,) = self.tick(105.2)
        self.assertFalse(tablet["item"]["text"])
        self.assertNotIn(
            "unrelated private line",
            json.dumps(self.db.execute("SELECT trace FROM gold_states").fetchall()),
        )
        altered = STONE.replace("Rarity: Rare", "Rarity: Exotic")
        self.tick(106, altered)
        (unknown,) = self.tick(106.2)
        self.assertEqual(unknown["facts"], dict(kind="waystone", tier=8))

        def state(t, e=None):
            trace = dict(watch=self.scope.watch, log=True, device_v1=[e] if e else [])
            if not e:
                trace["events"] = [dict(kind="entry", area="MapExample", seed="17")]
            return self.session.id, 100, t, json.dumps(trace), "foreground"

        states = [state(e["source_tick"], e) for e in [stone, partial, tablet, unknown]]
        self.assertEqual(replay(states, self.scope.watch, 107).stone.key[-1], stone["id"])
        rows = []
        replay([*states, state(107)], self.scope.watch, 108, records=rows)
        (run,) = [r for r in rows if r["kind"] == "use"]
        self.assertIsNone(run["selection_id"])
        self.assertEqual(run["evidence"], "unresolved_copy")

    def test_count_changes_do_not_create_new_profiles(self):
        variants = [
            "4 uses remaining",
            "Uses remaining: 3",
            "Remaining uses: 2",
            "1 use left",
            "0 uses left",
            "Uses remaining: 5/10",
            "4 uses remaining\n1 use left",
        ]
        events = []
        for t, count in enumerate(variants, 102):
            self.tick(t, TABLET.replace("4 uses remaining", count))
            (row,) = self.tick(t + 0.1)
            events.append(row)
        self.assertEqual([r["remaining"] for r in events], [4, 3, 2, 1, 0, None, None])
        self.assertEqual(len({r["item"]["key"] for r in events}), 1)

    def test_foreign_owner_and_collector_excluded_before_read(self):
        self.clip.GetClipboardOwner.side_effect = None
        self.clip.GetClipboardOwner.return_value = 99
        self.tick(102, STONE)
        self.assertEqual(self.feedback.poll(102), "Copy unresolved")
        self.clip.GetClipboardOwner.return_value = 0
        self.mutex.side_effect = None
        self.tick(103, TABLET)
        self.assertFalse(self.tick(103.2))
        self.assertIn("collector", self.feedback.poll(103.2))
        self.clip.GetClipboardData.assert_not_called()
        self.assertFalse(self.copies())

    def test_shutdown_keeps_retry_and_a_second_ready_observation(self):
        self.tick(102, TABLET)
        (first,) = self.probe.drain()
        self.tick(102.2, STONE)
        self.probe.delivery(self.session.writer, [first], False)
        with gold.final_points(self.session, None, None, self.probe):
            pass
        self.session.finish()
        tablet, stone = self.copies()
        self.assertEqual(dict(first, shutdown=True), tablet)
        self.assertNotEqual(first["id"], stone["id"])
        self.assertEqual(stone["source_tick"], 102.2)

    def test_scope_breaks_ignore_stale_revisions_even_with_no_keystroke_sampling(self):
        for focus, panel, interrupted, log in [
            ("foreground", "exchange", False, True),
            ("foreground", "vendor", False, True),
            ("background", None, False, True),
            ("foreground", None, False, False),
            ("foreground", None, True, True),
        ]:
            self.clip.GetClipboardSequenceNumber.return_value += 1
            self.probe.observe(dict(log=log), self.scope, 10, 102, focus, panel, interrupted)
            trace = dict(log=True)
            self.probe.observe(trace, self.scope, 10, 102.5, "foreground", None, False)
            self.assertEqual(trace["device_state_v1"], "armed")
            self.assertNotIn("device_v1", trace)
        self.clip.GetClipboardData.assert_not_called()
        self.tick(103, TABLET, wallet="size")
        self.scope.scene = "Other"
        result = self.tick(103.2, wallet="size")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["source_tick"], 103)
        self.assertIsNone(self.probe.armed)

    def test_prompter_when_full_board_failed(self):
        import gold_monitor as monitor

        self.tick(102, TABLET)
        self.tick(102.2)
        model = Mock(
            currency_feed=None,
            next_read=0,
            error=False,
            stop=None,
            evidence=False,
            elapsed=True,
            full_wallet=None,
            xp_points=[],
            current=None,
            history=monitor.Board(recorded_bar=True),
            replay_failed=False,
            feed_key=(None,)*4,
            data=monitor.Board(recorded_bar=True),
            atlas_feedback=self.feedback,
        )
        for name in ("statement", "detail", "periods", "wallet", "currency", "xp"):
            self.enterContext(patch.object(monitor, "draw_" + name))
        self.enterContext(patch.object(monitor, "currency_reading", return_value=({}, None)))
        clock = self.enterContext(patch.object(monitor, "datetime", wraps=datetime))
        clock.now.return_value = datetime.fromtimestamp(113, timezone.utc)
        # Both independent workers return failed reads on this paint.
        model.recent.take.return_value = Mock(error=sqlite3.OperationalError("busy"))
        model.replay.take.return_value = Mock(error=sqlite3.OperationalError("busy"))
        with self.assertLogs(level="WARNING"):
            monitor.Monitor.update(model)
        self.assertTrue(model.error)
        self.assertTrue(model.replay_failed)
        labels = [call.args[2] for call in model.activity.text.call_args_list]
        self.assertTrue(any(s.startswith("Tablet saved · 4 left · ") for s in labels))

    def test_late_scope_and_replayed_receipt_never_revive_stale_success(self):
        self.tick(102, TABLET)
        (event,) = self.tick(102.2)
        self.assertIn("saved", self.feedback.poll(103))
        # Late redelivery with original ID, after the notice has expired.
        self.probe.retry = [event]
        self.tick(110)
        self.assertEqual(self.feedback.poll(110), "Watching for copies")
        self.scope.watch = "Other"
        self.probe.retry = [event]
        self.tick(111)
        self.assertEqual(self.feedback.poll(111), "Watching for copies")

    def test_privacy_guards_for_bad_headers_and_mixed_owners(self):
        for seconds, item in enumerate(
            [
                TABLET.replace("Sample Tablet", "private@example.org Tablet"),
                TABLET.replace("Sample Tablet", "Sample Waystone"),
                TABLET + "\n" + STONE,
                "private\n" + TABLET,
                "Item Class: Tablet\nRarity: Magic\nFake Tablet\n--------\nunrelated private line",
            ],
            102,
        ):
            self.tick(seconds, item)
            events = self.tick(seconds + 0.1)
            self.assertTrue(all(r["kind"] == "device_unresolved" for r in events))
        self.assertNotIn("private", json.dumps(self.copies()))
        self.assertFalse(dc.project_session(self.db, self.session.id, self.scope.watch))

    def test_queue_rejection_keeps_first_observation_and_the_next_revision(self):
        self.tick(102, TABLET)
        with closing(sqlite3.connect(self.path)) as other, patch.object(gp, "MAX_PACKETS", 0):
            other.execute("BEGIN IMMEDIATE")
            trace = dict(log=True, watch=self.scope.watch)
            self.probe.observe(trace, self.scope, 10, 102.2, "foreground", None, False)
            accepted = self.session.update(102.2, "foreground", "hidden", self.scope, trace=trace)
            self.assertFalse(accepted)
            (first,) = trace["device_v1"]
            self.probe.delivery(self.session.writer, trace["device_v1"], accepted)
            self.assertFalse(self.copies())
            other.rollback()
        self.assertEqual(self.tick(102.5, STONE), [first])
        (second,) = self.tick(102.75)
        self.assertEqual([e["id"] for e in self.copies()], [first["id"], second["id"]])
        self.assertEqual(second["source_tick"], 102.5)
        self.assertTrue(self.session.finish())

    def test_late_owner_loss_requires_strong_item_evidence(self):
        # The initial owner alone must never unlock unfiltered body retention.
        self.clip.GetClipboardOwner.side_effect = [10, 10, 10, 0, 0, 0, 0]
        self.tick(102, TABLET + "\nprivate unrelated line")
        (row,) = self.tick(102.2)
        self.assertEqual(row["ownership"], "ownerless")
        self.assertTrue(row["item"]["profile_redacted"])
        self.assertNotIn("private unrelated line", json.dumps(self.copies()))

    def test_recognizable_item_does_not_retain_unstructured_sections(self):
        self.tick(
            102,
            TABLET + "\nprivate unrelated line\n--------\n"
            "Can be used in a personal Map Device to add modifiers to a Map.",
        )
        (row,) = self.tick(102.1)
        self.assertEqual(row["remaining"], 4)
        self.assertEqual(row["item"]["text"], "")
        self.assertTrue(row["item"]["profile_redacted"])
        self.assertNotIn("private unrelated line", json.dumps(self.copies()))
