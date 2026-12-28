"""Discovery desk without a desktop, shared drive, real inputs, or active subscriptions."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import desk_poll
import desk_searches
import desk_sequence
import gui
import market_search
import scan_desk
import scan_planner as planner
import scan_protocol as files
import sequence_panel
from test_desk_integration import replay
from test_desk_sequence import Immediate
from test_scan_planner import BASE, SESSION, D, E, C, A, V


class LocalSearches(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        (self.root / "live" / "plans").mkdir(parents=True)
        files.write(self.root / "league.json", dict(league="test"))
        files.write(self.root / "my_currency.json", {})
        files.write(self.root / "live" / "last_processed.json", dict(last_processed_id=9))
        self.enterContext(patch("session.analysis_unavailable", return_value=False))
        self.enterContext(patch.multiple(gui, PROFILE=self.root, BASE_SHARED_DIR=self.root / "missing"))
        self.enterContext(patch.object(desk_sequence, "resource_key", return_value=1))
        self.research = self.enterContext(patch.object(desk_sequence, "research", side_effect=OSError()))
        self.thread = patch.object(desk_sequence, "Thread", Immediate)
        self.thread.start()
        self.addCleanup(self.thread.stop)
        d = self.d = scan_desk.Desk()
        self.feed = d.sequence = desk_sequence.Feed(self.root, SimpleNamespace(session=SESSION))
        w = self.w = SimpleNamespace(desk=d, packet=None, alert_record={}, saved_trade=None, editor=None,
                                     dismissed_timestamp=None, scan_process=None, link="Checking shared files",
                                     update_actions=Mock(), update_display=Mock())
        w.sync_desk = lambda: gui.ArbitrageOverlay.sync_desk(w)
        w.choose_search = lambda target: gui.ArbitrageOverlay.choose_search(w, target)
        self.doc = market_search.document("Craft", [(E, A)], [(E, A)], excluded=[V])
        self.lib = market_search.Library(self.root)
        self.lib.save(self.doc)

    def tick(self, link="", block=""):
        self.w.link = link
        self.w.packet = None if link else SimpleNamespace(
            inputs=desk_poll.Inputs(dict(session=SESSION, last_scan_id=9), dict(latest_complete_scan=9), BASE, block))
        self.w.sync_desk()

    def click(self, key):
        action = next(a for _, a in scan_desk.render(self.d)[1]
                      if isinstance(a, tuple) and a[:2] == ("library", key))
        gui.ArbitrageOverlay.desk_action(self.w, action)
        return action

    def plan(self, n, status="complete", title="Craft"):
        request = planner.prepare(BASE, n - 1, (), draft=dict(self.doc, title=title))
        path = planner.path(self.root, SESSION, n)
        files.write(path, dict(session=SESSION, scan_id=n, request=request))
        if status:
            count = len(request["pairs"])
            files.write(path.with_suffix(".coverage.json"), dict(
                session=SESSION, scan_id=n, status=status, requested=count, handoff=dict(boundary=1),
                markets=[dict(pair=p) for p in request["pairs"]], verified=count if status == "complete" else 2))
        return path

    def test_worker_reply_already_queued_during_disconnect(self):
        self.tick()
        self.assertTrue(self.feed.running)
        self.assertFalse(self.feed.jobs.empty())
        self.feed.started -= 587
        self.tick("Shared files slow")
        self.assertTrue(self.feed.jobs.empty())
        self.assertFalse(self.feed.running)
        self.assertIsNone(self.feed.context)
        self.assertIn("laptop share", sequence_panel.research_status(self.feed))
        self.assertIsNone(self.d.start())
        for _ in range(3):
            self.tick("Check shared files")
        self.assertEqual(self.research.call_count, 1)
        self.tick()
        self.assertEqual(self.research.call_count, 2)

    def test_hung_research_repeated_disconnect_manual_selection_and_late_reply(self):
        self.thread.stop()
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def stall(*args):
            started.set()
            release.wait(5)
            return {"obsolete": True}

        self.research.side_effect = stall
        self.tick()
        self.assertTrue(started.wait(2))
        self.feed.started -= 587
        self.assertIn("delayed", sequence_panel.research_status(self.feed))
        self.tick("Shared files slow")
        self.click("Favorites")
        self.assertIsNone(self.d.start())
        self.click("stage")
        self.assertIsNone(self.d.start())
        self.assertEqual(self.doc, self.d.draft)
        self.w.alert_record = dict(replay()[0], scan_id=9, session=SESSION)
        for _ in range(3):
            self.tick("Shared files slow")
            self.tick()
        self.assertIsNone(self.d.choice)
        self.assertEqual(self.d.request["mode"], "discovery")
        self.assertEqual(self.d.request["previous"], 9)
        self.assertEqual(self.research.call_count, 1)
        self.research.side_effect = OSError()
        release.set()
        self.feed.jobs.put(self.feed.jobs.get(timeout=2))
        self.tick()
        self.assertIsNone(self.feed.report)
        self.assertIsNone(self.d.active)
        self.assertEqual(self.d.draft, self.doc)
        self.assertIsNone(self.feed.waiting)
        self.assertIsNone(self.feed.jobs.get(timeout=2)[2])
        self.assertEqual(self.research.call_args.args[2], self.doc)

    def test_cold_start_offline_and_pending_review_are_independent(self):
        self.tick("Check shared files")
        self.click("Favorites")
        self.click("stage")
        self.assertIsNone(self.d.request)
        self.assertIsNone(self.d.start())
        self.assertEqual(self.d.draft["excluded"], [V])
        self.assertTrue(scan_desk.render(self.d)[1])
        self.tick(block="OCR offline")
        self.assertIsNone(self.d.start())
        self.assertEqual(len(self.d.request["pairs"]), 3)
        self.w.saved_trade = {"Status": "Pending"}
        self.tick()
        self.assertIn("pending trade", self.d.block)
        self.assertIsNone(self.d.start())
        self.w.saved_trade = {"Status": "Review"}
        self.tick()
        self.assertIs(self.d.saved, self.w.saved_trade)
        self.assertEqual(self.d.request["mode"], "discovery")
        self.assertEqual(self.d.draft, self.doc)
        self.assertIsNone(self.d.active)
        self.assertEqual(self.d.start()["draft"]["pinned"], self.doc["pinned"])

    def test_history_never_uses_refresh_sale_or_wrong_identity(self):
        self.plan(1)
        self.plan(2, "partial")
        self.plan(3, "early_stop")
        self.plan(4, None)
        self.plan(5).write_text("{", encoding="utf8")
        for n, patch_values in ((6, {"mode": "refresh"}), (7, {"mode": "consolidate"}),
                                (8, {"previous": -1}), (9, {"pairs": [[D, V]]})):
            path = self.plan(n)
            obj = files.read(path)
            obj["request"].update(patch_values)
            files.write(path, obj)
        self.tick("Check shared files")
        self.click("Recent")
        rows = self.d.shelf.rows
        self.assertEqual([r.scan for r in rows], [4, 3, 2, 1])
        self.assertEqual([r.coverage for r in rows],
                         ["Plan only", "Stopped at 1/3", "Partial · 2/3 verified", "3/3 verified"])
        staged = next(a for _, a in scan_desk.render(self.d)[1] if a[-1] == rows[2])
        self.d.action(staged)
        self.assertIsNone(self.d.start())
        self.tick()
        self.assertEqual(self.d.request, planner.prepare(BASE, 9, (), draft=self.doc))

    def test_old_render_and_broken_files_do_not_retarget_a_click(self):
        for n in range(1, 8):
            self.plan(n, title=f"Scope {n}")
        self.tick()
        self.click("Recent")
        old = next(a for _, a in scan_desk.render(self.d)[1] if a[:2] == ("library", "stage"))
        self.click("page")
        self.assertEqual(self.d.shelf.offset, 5)
        self.lib.path.write_text("{", encoding="utf8")
        self.click("Favorites")
        self.assertTrue(self.d.shelf.error)
        self.d.action(old)
        self.assertIsNone(self.d.request)
        self.click("Recent")
        self.click("stage")
        self.assertEqual(self.d.draft["title"], "Scope 7")
        self.click("Recent")
        self.assertIsNone(self.d.start())
        self.click("back")
        self.assertIsNotNone(self.d.request)

    def test_unknown_coverage_and_missing_selector_preserve_other_choices(self):
        path = self.plan(9, "partial")
        saved = files.read(path.with_suffix(".coverage.json"))
        files.write(path.with_suffix(".coverage.json"), dict(saved, session="desk-other"))
        self.tick("Check shared files")
        self.click("Recent")
        self.assertEqual(self.d.shelf.rows[0].coverage, "Plan only")
        with patch.object(planner, "coverage", return_value=({E, D}, {E, D, A})):
            self.click("stage")
        self.assertIn("selector", self.d.shelf.error)
        self.assertIsNone(self.d.request)
        self.click("Favorites")
        self.click("stage")
        self.assertEqual(self.d.draft, self.doc)
        self.assertIsNone(self.d.start())

    def test_disconnected_repeated_retry_keeps_local_selection_and_one_worker(self):
        self.tick()
        self.tick("Check shared files")
        self.click("Favorites")
        self.click("stage")
        for _ in range(3):
            self.w.choose_search(sequence_panel.action(self.feed, "retry"))
        self.assertEqual(self.research.call_count, 1)
        self.assertIsNone(self.d.start())
        self.tick()
        self.assertEqual(self.research.call_count, 2)
        self.assertEqual(self.d.draft, self.doc)
        self.assertEqual(self.d.request["mode"], "discovery")

    def test_explicit_search_preserves_previous_trade_and_fresh_start_still_shows_results(self):
        self.w.alert_record = dict(replay()[0], scan_id=9, session=SESSION)
        self.tick()
        self.assertEqual(self.d.request["mode"], "refresh")
        self.d.action("discover")
        self.click("Favorites")
        self.click("stage")
        view = dict(status="review", route=dict(open=True, selection=True))
        rows = {"pinned": (deepcopy(self.w.alert_record), view)}
        self.d.plans.apply(self.d, self.root, (rows, {}))
        self.assertEqual(self.d.plans.available(), ["pinned"])
        self.assertEqual(self.d.view, "main")
        self.assertEqual(self.d.start()["mode"], "discovery")
        self.w.alert_record = dict(replay()[3], scan_id=10, session=SESSION)
        files.write(self.root / "live" / "last_processed.json", dict(last_processed_id=10))
        self.w.packet.inputs = desk_poll.Inputs(dict(session=SESSION, last_scan_id=10),
                                               dict(latest_complete_scan=10), BASE)
        self.w.sync_desk()
        self.assertEqual(self.d.choice, 0)
        self.assertEqual(self.d.request["mode"], "refresh")

    def test_interrupted_recheck_does_not_fall_through_to_an_older_discovery(self):
        self.w.alert_record = dict(replay()[3], scan_id=9, session=SESSION)
        self.tick()
        self.d.use_search(self.doc)
        self.d.action(1)
        selected = deepcopy(self.d.request)
        self.tick("Shared files slow")
        self.assertTrue(self.d.waiting_recheck)
        self.assertIsNone(self.d.start())
        self.click("Recent")
        self.click("back")
        self.tick()
        self.assertEqual(self.d.request, selected)
        self.tick("Shared files slow")
        self.click("Favorites")
        self.click("stage")
        self.assertFalse(self.d.waiting_recheck)
        self.tick()
        self.assertEqual(self.d.request["mode"], "discovery")
        self.assertIsNone(self.d.active)
