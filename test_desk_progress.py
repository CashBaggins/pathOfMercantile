"""Synthetic, local-only desk interactions. Never run the exchange or a journal writer."""
import json
import sys
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

import desk_observer
import desk_orders
import desk_progress
import desk_quotes
import execution_evidence
import scan_desk
import scan_planner
import test_desk_assessment as scenarios
import test_desk_feedback as reviews
from test_desk_integration import T


class Steps(TestCase):
    write = scenarios.SupportedDesk.write
    issued = scenarios.SupportedDesk.issued
    poll = scenarios.SupportedDesk.poll
    paint = scenarios.SupportedDesk.paint

    def setUp(self):
        scenarios.SupportedDesk.setUp(self)
        self.quote = self.poll(self.refresh, 2)
        self.file = scan_planner.path(self.root, self.quote["session"], 2).with_suffix(".result.json")
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps(self.quote))
        self.d.health = {"stopped": True}
        self.assertFalse(self.d.journal)

    def target(self, i, now=T):
        self.paint(now)
        return next(a for a in self.actions if isinstance(a, tuple) and a[:1] == ("mark",) and a[2] == i)

    def test_unseen_orders_waits_undo_reopen_no_execution_side_effects(self):
        d = self.d
        before = deepcopy((d.record, d.request, d.saved, d.wallet, d.journal, d.plans.rows))
        first = self.target(0)
        # Editor and tracker have no evidence. Save without relying on their clocks.
        d.editor_feed = None
        d.block = "Share unavailable"
        d.action(first)
        d.action(first)
        self.assertEqual((d.marks.revision, d.leg), (1, 1))
        later = self.target(1, T+500)
        saved = d.marks.active[0]
        t = datetime.fromisoformat(saved["at"])
        with patch("scan_desk.datetime") as clock:
            clock.now.return_value = t + timedelta(seconds=133)
            d.action(later)
        self.assertEqual(d.marks.active[1]["elapsed_seconds"], 133)
        self.assertIn("2m 13s since prior mark", self.paint(T+500))
        undo = self.target(1, T+501)
        d.action(undo)
        d.action(undo)
        self.assertEqual(d.marks.next_step, 1)
        d.action(self.target(1, T+502))
        self.assertEqual(before, (d.record, d.request, d.saved, d.wallet, d.journal, d.plans.rows))
        self.assertIsNone(d.active)
        self.assertFalse(d.plans.queued)
        events = [json.loads(p.read_bytes()) for p in sorted(d.marks.folder.glob("*.json"))]
        self.assertEqual([e["action"] for e in events], ["done", "done", "undo", "done"])
        self.assertEqual(events[2]["undoes"], events[1]["id"])
        self.assertEqual(events[-1]["previous_mark"], events[0]["id"])
        plan_id = execution_evidence.key("single-plan/v1", d.attempt_key, d.record["best_loop"]["orders"])
        self.assertEqual(saved["plan_id"], plan_id)
        self.assertEqual(saved["leg_id"], execution_evidence.key(plan_id, "leg", 0))
        self.assertTrue(all(e["source"] == "user_mark" and e["attempt_id"] == d.attempt_key for e in events))
        self.assertFalse(list(self.file.parent.glob("*.intent")))
        self.d = scan_desk.Desk()
        self.poll(self.refresh, 2)
        self.assertIn("Marked 2/", self.paint(T+900))
        self.assertEqual(self.d.marks.active, d.marks.active)

    def test_recover_without_alert_or_tracker_cannot_stage_old_quote(self):
        self.d.action(self.target(0))
        self.d = d = scan_desk.Desk()
        self.poll(self.first, 4)
        d.action(("page", "journal"))
        self.assertIn("My steps", self.paint())
        self.assertIn(("marked", 0), self.actions)
        d.action(("marked", 0))
        text = self.paint(T+1200)
        self.assertIn("Past estimate", text)
        self.assertIn("Marked 1/", text)
        self.assertNotIn("New prices", text)
        self.assertIsNone(d.start())
        self.assertIsNone(d.request)
        self.assertIsNone(desk_observer.editor_key(d))
        d.action(self.target(0, T+1200))
        self.assertFalse(d.marks.active)
        self.assertEqual(d.record["scan_id"], 4)
        self.assertFalse(d.journal or d.plans.rows or d.active)
        d.action(("page", "journal"))
        self.file.write_text(json.dumps(self.issued(self.refresh, 8)))
        d.action(("marked", 0))
        self.assertEqual(d.view, "journal")
        self.assertIn("unavailable", d.notice)

    def test_manual_steps_stay_independent_of_an_editor_mismatch(self):
        d = self.d
        plan = deepcopy(d.record["best_loop"]["orders"])
        actual = dict(plan[0], requested=plan[0]["requested"] + 2)
        mismatch = dict(step=0, changed=True, actual=actual)
        with patch("desk_observer.compare", return_value=mismatch):
            d.action(self.target(0))
            self.assertIn("STOP", self.paint())
            self.assertIn("Marked 1/", self.paint())
        self.assertEqual(plan, d.record["best_loop"]["orders"])
        self.assertFalse(d.plans.queued or d.saved)

    def test_archived_alternative_compares_its_source_not_an_intervening_scan(self):
        original = deepcopy(self.quote)
        original["plan"].update(previous=8, option={"source": {"scan_id": 3}})
        previous = desk_orders.previous(self.d, original)
        self.assertEqual(previous["scan"], 3)
        self.assertEqual(previous["profit"], self.pick["profit"])

    def test_new_terms_and_other_attempts_ignore_old_clicks(self):
        d = self.d
        first = self.target(0)
        d.action(first)
        stale = self.target(1)
        self.poll(self.refresh, 3)
        d.action(stale)
        self.assertFalse(d.marks.active)
        self.assertEqual(self.target(0)[3], "done")
        d.action(self.target(0))
        old = self.target(1)
        d.record["best_loop"]["orders"][0]["fee"] += 1
        d.marks.bind(self.root, d.attempt_key, d.record)
        self.assertFalse(d.marks.active)
        self.assertNotEqual(old[1], d.marks.target(1)[1])
        self.assertFalse(d.marks.save(old, datetime.now(timezone.utc)))

    def test_old_snapshot_keeps_original_manual_terms_after_discovery(self):
        d = self.d
        d.action(self.target(0))
        self.poll(self.first, 3)
        d.action(("page", "journal"))
        d.action(("marked", 0))
        original = d.marked
        self.poll(self.first, 5)
        self.assertEqual(d.view, "marks")
        self.assertEqual(d.marked, original)
        self.assertEqual(self.target(0)[3], "undo")
        self.assertIsNone(d.start())
        d.action(("page", "journal"))
        self.assertFalse(d.journal or d.saved)

    def test_no_step_controls_for_discovery(self):
        self.poll(self.first, 3)
        self.paint()
        self.assertFalse(any(isinstance(a, tuple) and a[0] == "mark" for a in self.actions))
        self.assertFalse((self.root / "live" / "step-marks").exists())

    def test_slow_storage_renders_immediately_and_drains_in_order_at_exit(self):
        d = self.d
        release, entered = Event(), Event()
        publish = desk_progress._publish

        def block(*args):
            entered.set()
            if not release.wait(10):
                raise AssertionError("Worker did not run independently")
            publish(*args)

        d.marks.start()
        self.addCleanup(d.marks.close)
        self.addCleanup(release.set)
        with patch("desk_progress._publish", block):
            d.action(self.target(0))
            self.assertTrue(entered.wait(3))
            self.assertIn("Saving your marks", self.paint())
            d.action(self.target(1))
            d.action(self.target(1))
            self.assertIn("Marked 1/", self.paint())
            self.assertFalse(d.marks.collect())
            self.assertEqual(len(d.marks.pending), 3)
            self.assertFalse(d.marks.folder.exists())
            d.marks.close()
            release.set()
            d.marks.pending[-1][2].result(timeout=5)
        self.assertTrue(d.marks.collect())
        self.assertFalse(d.marks.saving)
        other = desk_progress.Marks()
        other.bind(self.root, d.attempt_key, d.record)
        self.assertEqual(other.active, d.marks.active)
        self.assertEqual(other.revision, 3)

    def test_storage_failure_cannot_leave_a_later_undo_or_taint_another_plan(self):
        d = self.d
        d.marks.start()
        self.addCleanup(d.marks.close)
        with patch("desk_progress.os.link", side_effect=PermissionError):
            d.action(self.target(0))
            d.action(self.target(0))
            failed = d.marks.pending[-1][2]
            self.assertIsInstance(failed.exception(timeout=5), PermissionError)
        self.poll(self.refresh, 3)
        d.action(self.target(0))
        d.marks.pending[-1][2].result(timeout=5)
        d.marks.collect()
        self.assertFalse(d.marks.error)
        self.assertIn("Marked 1/", self.paint())
        self.poll(self.refresh, 2)
        self.assertIn("not saved", self.paint())
        self.assertEqual(d.marks.revision, 0)
        self.assertFalse(list(d.marks.folder.glob("*.json")))
        d.action(self.target(0))
        d.marks.pending[-1][2].result(timeout=5)
        d.marks.collect()
        self.assertFalse(d.marks.error)
        self.assertEqual(d.marks.revision, 1)

    def test_collision_error_and_partial_file_do_not_claim_success(self):
        d = self.d
        target = self.target(0)
        other = desk_progress.Marks()
        other.bind(self.root, d.attempt_key, d.record)
        with patch("desk_progress.os.link", side_effect=PermissionError):
            d.action(target)
        self.assertIn("not saved", self.paint())
        self.assertFalse(d.marks.active)
        d.action(target)
        self.assertFalse(other.save(other.target(1), datetime.now(timezone.utc)))
        self.assertEqual(other.active, d.marks.active)
        (d.marks.folder / "00000002.json").write_text("{")
        self.d = scan_desk.Desk()
        self.poll(self.refresh, 2)
        self.assertIn("history incomplete", self.paint())
        self.assertIn(0, self.d.marks.active)
        self.assertIsNone(self.d.marks.target(1))
        self.assertIn(("page", "journal"), self.actions)

    def test_pager_includes_prep_and_follows_next_mark_without_skipping(self):
        d = self.d
        terms = d.record["best_loop"]["orders"]
        self.assertGreater(len(terms), 3)
        self.paint()
        for i in range(len(terms)):
            d.action(self.target(i))
            self.assertEqual(len(d.marks.active), i+1)
        self.assertIn("All marked", self.paint())
        self.assertFalse(d.saved or d.journal or d.active)
        self.assertIsNone(d.marks.next_step)


class Evidence(TestCase):
    setUp = reviews.TradeFeedback.setUp
    paint = reviews.TradeFeedback.paint

    def test_corroboration_is_neither_fill_nor_historical_credit(self):
        v, w = self.view, self.window
        check = dict(status="historical_comparison", settled=False, wallet_delta={"B": 3},
                     net_gold_spent=130, replacements=[{}, {}])
        w["route_check"] = check
        self.assertIn("Historical comparison only", self.paint("route")[0])
        v["review_window"] = v.pop("observed_sequence")
        w["wallet"].pop("display_only")
        check["status"] = "wallet_corroborated"
        for page in ("journal", "route"):
            text = self.paint(page)[0]
            self.assertIn("Route corroborated", text)
            self.assertIn("2 relists", text)
            self.assertIn("3 B", text)
            self.assertIn("Settlement unverified", text)
            self.assertNotIn("Wallet matched", text)
        for field in ("backlog", "stopped"):
            with patch.dict(self.desk.health, {field: True}):
                self.assertNotIn("Route corroborated", self.paint("route")[0])
        w["disputed"] = True
        self.assertNotIn("Route corroborated", self.paint("route")[0])
        self.assertIsNone(v["totals"])

    def test_hold_pending_mixed_and_unknown_explanations(self):
        x = {"A": 5, "B": 4}
        market = SimpleNamespace(wallet={"B": 2})
        r = dict(reserved={"A": 5, "B": 2})
        self.assertIn("and pending", desk_quotes.reservation_reason(r, dict(wallet=x, manual=["A"]), market))
        self.assertIn("Pending", desk_quotes.reservation_reason(r, dict(wallet=x), market))
        self.assertFalse(desk_quotes.reservation_reason(r, dict(wallet=x), SimpleNamespace(wallet={})))
        market.wallet = {"B": 4}
        reason = desk_quotes.reservation_reason(dict(reserved={"A": 5}), dict(wallet=x, held=["A"]), market)
        self.assertNotIn("pending", reason.lower())
        self.assertIn("holds", reason)


@skipUnless(sys.platform == "win32", "Desktop layout")
class NativeLayout(TestCase):
    def test_short_screen_and_custom_wallet_position(self):
        import gui
        coords = {1: (0, 0, 800, 450), 2: (0, 450, 800, 728)}

        def position(hwnd, _, x, y, w, h, flags):
            self.assertTrue(flags & gui.win32con.SWP_NOACTIVATE)
            coords[hwnd] = (x, y, x+w, y+h)

        dock = gui.DeskStack([(1, 0, 0, 800, 450), (2, 0, 450, 800, 278)], 728, 230)
        with (patch.object(gui.win32gui, "GetWindowRect", side_effect=coords.get),
              patch.object(gui.win32gui, "SetWindowPos", side_effect=position)):
            dock.fit(440)
            self.assertEqual(coords[1][3], coords[2][1])
            self.assertEqual(coords[2], (0, 498, 800, 728))
            dock.fit(366)
            self.assertEqual(coords[2], (0, 450, 800, 728))
            coords[2] = (50, 200, 850, 478)
            dock.fit(440)
            self.assertEqual(coords[1][3], 450)
            self.assertEqual(coords[2][0], 50)

    def test_full_screen_expansion_keeps_wallet_and_returns_it_to_origin(self):
        import gui
        coords = {11: (1920, 0, 2720, 454), 12: (1920, 454, 2720, 816)}
        start = coords.copy()

        def position(hwnd, _, x, y, w, h, flags):
            coords[hwnd] = (x, y, x+w, y+h)

        dock = gui.DeskStack([(11, 1920, 0, 800, 454), (12, 1920, 454, 800, 362)], 1040, 226)
        with (patch.object(gui.win32gui, "GetWindowRect", side_effect=coords.get),
              patch.object(gui.win32gui, "SetWindowPos", side_effect=position) as move):
            dock.fit(440)
            self.assertEqual(coords[11][3], coords[12][1])
            self.assertEqual(coords[12], (1920, 528, 2720, 890))
            dock.fit(440)
            self.assertEqual(move.call_count, 2)
            dock.fit(366)
            self.assertEqual(coords, start)

    def test_scaled_click_and_second_click_after_repaint(self):
        import gui
        ui = object.__new__(gui.ArbitrageOverlay)
        ui.desk_scale = .8
        ui.desk, ui.update_display = Mock(), Mock()
        hit = (704, 155, 774, 187)
        token = ("mark", "plan", 0, "done", 0)
        ui.desk_hits = [(hit, token)]
        event = SimpleNamespace(x=585, y=140)
        ui.choose_market(event)
        ui.desk_hits = [(hit, ("mark", "plan", 0, "undo", 1))]
        ui.choose_market(event, repeat=True)
        ui.desk.action.assert_called_once_with(token)
        ui.update_display.assert_called_once()
