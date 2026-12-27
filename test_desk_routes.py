"""Contract fixtures for ordinary focused quotes. Only temporary journals are writable."""
from copy import deepcopy
import json
import sys
from unittest import TestCase, skipUnless
from unittest.mock import patch

import desk_assessment
import desk_observer
import desk_route_panel
import desk_routes
import execution_evidence
import execution_shadow
import scan_desk
import test_desk_assessment as checks
from test_desk_integration import T


def projection(record, key, disposition="offered", orders=()):
    legs = [
        dict(leg_id=f"leg{i}", post_id=f"post{i}", terms=o)
        for i, o in enumerate(record["best_loop"]["orders"])
    ]
    outstanding = [o["order_id"] for o in orders if o["progress"] != "collected"]
    opened = disposition in ("offered", "selected")
    route = dict(
        plan_id="one",
        legs=legs,
        disposition=disposition,
        open=opened,
        selection=None if disposition == "offered" else "decision-id",
        closed_at=None,
        decisions=[] if disposition == "offered" else ["decision-id"],
        outstanding=outstanding,
        watch=bool(outstanding or opened),
    )
    return dict(
        schema="execution-shadow/v1",
        attempt_id=key,
        alert_utc=record["timestamp"],
        scan=record["scan_id"],
        route=route,
        orders=list(orders),
        status="listed" if orders else "no_verified_post",
        issues=[],
    )


class Routes(TestCase):
    write = checks.SupportedDesk.write
    issued = checks.SupportedDesk.issued
    poll = checks.SupportedDesk.poll
    paint = checks.SupportedDesk.paint

    def setUp(self):
        checks.SupportedDesk.setUp(self)
        root = execution_shadow.folder(self.root)
        root.mkdir(parents=True)
        self.j = self.enterContext(execution_evidence.Journal(root / "journal.sqlite3"))
        self.j.db.execute("CREATE TABLE latest(attempt TEXT PRIMARY KEY,result TEXT NOT NULL)")
        self.scope = execution_evidence.key("local", str(self.root.resolve()).casefold())
        self.original = self.issued(self.refresh, 2)
        self.key = self.j.start(self.scope, self.original)
        self.publish(projection(self.original, self.key))
        self.poll(self.refresh, 2)
        self.folder = desk_routes.directory(self.root, self.original)

    def publish(self, v):
        with self.j.db:
            self.j.db.execute("INSERT OR REPLACE INTO latest VALUES(?,?)", (v["attempt_id"], json.dumps(v)))
        self.d.journal_at = 0

    def events(self):
        events = []
        for path in self.folder.glob("*.json"):
            event = json.loads(path.read_bytes())
            self.assertEqual(event["id"], path.stem)
            self.assertEqual(event["version"], 1)
            self.assertEqual(event["alert"], self.original["timestamp"])
            self.assertEqual(event["session"], self.original["session"])
            self.assertEqual(event["scan_id"], 2)
            self.assertGreater(event["at"], event["alert"])
            events.append(event["decision"])
        return sorted(events)

    def test_async_plan_recovery_and_closure_invalidate_only_saved_recheck(self):
        from test_desk_poll import wait_for

        d = self.d = scan_desk.Desk()
        d.start_journal()
        self.addCleanup(d.journal_reader.close)

        def poll():
            d.journal_at = 0
            self.poll(self.first, 3)
            wait_for(lambda: not d.journal_reader.answers.empty())
            d.receive_journal()

        self.publish(projection(self.original, self.key, "selected"))
        poll()
        self.assertEqual(d.plans.key, self.key)
        d.action(("prices", self.key))
        expected = d.request
        self.assertEqual(expected["recheck"]["attempt_id"], self.key)
        with patch.object(desk_routes.Plans, "snapshot", side_effect=PermissionError()):
            poll()
        self.assertEqual(d.plans.rows[self.key][0], self.original)
        self.assertIsNone(d.start())
        poll()
        self.assertFalse(d.plans.problem)
        poll()
        self.assertEqual(d.request, expected)
        self.publish(projection(self.original, self.key, "completed"))
        poll()
        self.assertFalse(d.plans.available())
        self.assertIsNone(d.start())
        self.assertFalse(self.events())

    def test_async_journal_failure_leaves_manual_discovery_and_confirmation(self):
        from market_search import document
        from test_desk_poll import wait_for

        d = self.d = scan_desk.Desk()
        d.start_journal()
        self.addCleanup(d.journal_reader.close)
        with patch.object(desk_routes.Plans, "snapshot", side_effect=OSError()):
            self.poll(self.first, 1)
            wait_for(lambda: not d.journal_reader.answers.empty())
            d.receive_journal()
        self.assertTrue(d.plans.problem)
        d.use_search(document("Manual", [("Divine Orb", "Exalted Orb")]))
        self.assertEqual(d.request["mode"], "discovery")
        d.action(0)
        self.assertEqual(d.start()["selected"], self.pick)
        self.poll(self.refresh, 2)
        wait_for(lambda: not d.journal_reader.answers.empty())
        d.receive_journal()
        self.assertFalse(d.plans.problem)
        self.assertEqual(d.attempt_key, self.key)
        self.assertTrue(desk_observer.showing_orders(d))
        self.assertEqual(d.plans.rows[self.key][0], self.original)
        self.assertEqual(self.events(), [])

    @skipUnless(sys.platform == "win32", "Windows desktop")
    def test_async_journal_no_evidence_manual_log_pins_once_without_a_post(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        import gui
        import trade_log
        from test_desk_poll import wait_for

        # Withdrawn fixture, no watcher, hotkeys, screen reads or live files.
        session = self.original["session"]
        self.write("run_state.json", dict(last_scan_id=2, session=session, capture_id="one",
                                          phase="finished", service="offline-test"))
        self.write("ocr_complete.json", dict(latest_complete_scan=2, session=session,
                                             status="complete", service="offline-test"))
        self.write("alert.json", self.original)
        self.enterContext(patch.multiple(gui, PROFILE=self.root, BASE_SHARED_DIR=self.root,
            SETTINGS=SimpleNamespace(profile=self.root, session=session), ARBITRAGE_ALERT_FILE=self.root/"alert.json"))
        self.enterContext(patch("session.analysis_unavailable", return_value=False))
        self.enterContext(patch.object(gui.desk_shortlist, "connect", return_value=None))
        self.enterContext(patch.object(gui.desk_observer, "EditorPoll", return_value=Mock(response=None)))
        self.enterContext(patch("time.time", return_value=T))
        root = gui.tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        with patch.object(gui.ArbitrageOverlay, "update_loop"):
            w = gui.ArbitrageOverlay(root)
            w.withdraw()
        w.desk.sequence.poll = Mock()
        w.open_trades = Mock()
        with (patch.object(w, "after"), patch.object(gui.messagebox, "showerror") as error,
              patch.object(desk_routes.Plans, "snapshot", side_effect=PermissionError())):
            w.begin_read()
            wait_for(lambda: not w.poller.answers.empty())
            w.deliver_read()
            wait_for(lambda: not w.desk.journal_reader.answers.empty())
            w.poll_editor()
            self.assertTrue(w.desk.plans.problem)
            self.assertEqual(w.log_trade_button.winfo_manager(), "pack")
            self.assertEqual(trade_log.history(self.root), [])
            w.on_log_trade()
            w.on_log_trade()
            wait_for(lambda: not w.poller.answers.empty())
            w.deliver_read()
            error.assert_not_called()
            w.open_trades.assert_called_once()
            rows = trade_log.history(self.root)
            self.assertEqual([r["Status"] for r in rows], ["Pending"])
            self.assertEqual(trade_log.key(rows[0]), gui.alert_key(self.original))
            self.assertEqual(self.events(), [])
            self.assertEqual(self.j.db.execute("select count(*) from orders").fetchone()[0], 0)

    def test_restore_pending_then_selected_without_post_across_quotes_and_sessions(self):
        self.assertEqual(self.d.view, "main")
        self.assertEqual(self.events(), [])
        self.d.action(("choice", self.key, "select"))
        self.d.action(("choice", self.key, "select"))
        self.assertEqual(self.events(), ["select"])
        self.assertIn("Waiting for the order journal", self.paint(T + 130))
        self.d = scan_desk.Desk()
        self.poll(self.first, 3)
        self.assertEqual(self.d.view, "route")
        self.assertIn("No matched post", self.paint(T + 3600))
        self.publish(projection(self.original, self.key, "selected"))
        self.d = scan_desk.Desk()
        self.poll(self.first, 4)
        self.assertIn("Selected plan", self.paint(T + 86400))
        self.assertIn("Past estimate", self.paint(T + 86400))
        self.assertEqual(self.d.plans.rows[self.key][0], self.original)
        self.assertEqual(self.d.record["scan_id"], 4)
        self.assertIsNone(self.d.start())
        self.assertIsNone(desk_observer.editor_key(self.d))
        self.assertEqual(self.events(), ["select"])
        self.assertEqual(self.j.db.execute("select count(*) from orders").fetchone()[0], 0)

    def test_explicit_new_prices_only_stage_original_route_as_independent_refresh(self):
        self.publish(projection(self.original, self.key, "selected"))
        self.d = scan_desk.Desk()
        self.poll(self.first, 8)
        self.d.action(("prices", self.key))
        self.assertIn("Ctrl+Shift+F8", self.paint())
        self.assertFalse(self.d.active)
        self.assertEqual(self.d.request["previous"], 8)
        self.assertEqual(self.d.request["selected"], self.original["plan"]["candidates"][0])
        self.d.action(("route", self.key))
        self.assertIsNone(self.d.start())
        self.d.action(("prices", self.key))
        self.d.block = "OCR offline"
        self.assertIsNone(self.d.start())
        self.d.block = ""
        self.assertEqual(self.d.start()["mode"], "refresh")
        self.poll(self.refresh, 9)
        self.d.action(("route", self.key))
        self.assertIn("Scan 2", self.paint(T + 190))
        self.assertEqual(self.d.record["scan_id"], 9)
        self.assertEqual(self.events(), [])

    def test_pass_and_abandon_never_cancel_or_clear_collection(self):
        order = dict(
            self.original["best_loop"]["orders"][0],
            leg_id="leg0",
            planned_post_id="post0",
            order_id="a",
            progress="partial",
            partials=[dict(received=1)],
        )
        self.publish(projection(self.original, self.key, "selected", [order]))
        self.d = scan_desk.Desk()
        self.poll(self.first, 4)
        self.assertIn("Partial", self.paint())
        self.d.action(("choice", self.key, "pass"))
        self.assertEqual(self.events(), ["pass"])
        order.update(progress="awaiting_collection", uncollected={"received": 2})
        self.publish(projection(self.original, self.key, "passed", [order]))
        self.d = scan_desk.Desk()
        self.poll(self.first, 5)
        self.assertIn("Pickup", self.paint())
        self.assertIn("Passed", self.paint())
        self.assertFalse(self.d.plans.choose(self.key, "select"))
        self.assertFalse(self.d.plans.choose(self.key, "abandon"))
        self.assertEqual(self.events(), ["pass"])
        order.update(progress="collected", pickups=["observed"], withdrawn={"received": 2})
        self.publish(projection(self.original, self.key, "passed", [order]))
        self.poll(self.first, 6)
        self.assertIn("Collected", self.paint())
        self.assertEqual(self.d.plans.available(), [])
        self.assertNotIn("cancel", self.paint().lower())

    def test_manual_abandon_without_posts_never_reports_completion(self):
        self.publish(projection(self.original, self.key, "selected"))
        self.poll(self.refresh, 2)
        self.d.action(("choice", self.key, "abandon"))
        self.assertEqual(self.events(), ["abandon"])
        self.publish(projection(self.original, self.key, "abandoned"))
        self.poll(self.refresh, 2)
        self.assertIn("Abandoned", self.paint())
        self.d.action(("page", "main"))
        self.assertNotIn("Check 1 by hand", self.paint())
        self.assertEqual(self.events(), ["abandon"])

    def test_closed_by_tracker_only_and_no_automatic_decisions(self):
        self.d.action(("route", self.key))
        v = projection(self.original, self.key, "completed")
        v.update(status="route_observed")
        self.publish(v)
        self.poll(self.first, 3)
        self.assertIn("Route observed", self.paint())
        self.assertNotIn("complete", self.paint().lower())
        self.assertFalse(self.d.plans.available())
        self.assertEqual(self.events(), [])

    def test_discovery_focus_completion_and_return_keep_manual_search(self):
        from market_search import document
        d = self.d = scan_desk.Desk()
        self.poll(self.first, 1)
        d.use_search(document("Manual", [("Divine Orb", "Exalted Orb")]))
        discovery = d.request
        self.assertEqual(discovery["mode"], "discovery")
        d.action(0)
        self.assertEqual(d.start()["selected"], self.pick)
        self.poll(self.refresh, 2)
        d.action(("route", self.key))
        self.publish(projection(self.original, self.key, "completed"))
        self.poll(self.refresh, 2)
        self.assertFalse(d.plans.available())
        d.action("discover")
        self.poll(self.refresh, 2)
        self.assertEqual(d.request["mode"], "discovery")
        self.assertEqual(d.request["pairs"], discovery["pairs"])
        self.assertIsNone(d.active)
        self.assertEqual(self.events(), [])

    def test_reordered_foreign_or_unlinked_order_is_not_credited(self):
        o = dict(
            self.original["best_loop"]["orders"][0],
            order_id="o",
            leg_id="leg0",
            planned_post_id="post0",
            progress="listed",
        )
        v = projection(self.original, self.key, "selected", [o])
        self.assertIn("Listed", desk_route_panel.progress(v, 0)[0])
        for fault in (dict(leg_id="other"), dict(offered=o["offered"] + 1), dict(planned_post_id="xyz")):
            bad = dict(v, orders=[dict(o, **fault)])
            self.assertNotIn("Listed", desk_route_panel.progress(bad, 0)[0])
        self.assertIn("review", desk_route_panel.progress(dict(v, orders=[o, o]), 0)[0])
        self.assertIn("Review", desk_route_panel.progress(dict(v, unassigned_cards=["card"]), 0)[0])

    def test_conflicting_journal_cannot_replace_terms_or_authorize_a_choice(self):
        self.d.action(("route", self.key))
        bad = deepcopy(projection(self.original, self.key, "selected"))
        bad["route"]["legs"][0]["terms"]["requested"] += 1
        self.publish(bad)
        self.poll(self.first, 4)
        self.assertIn("Last reading only", self.paint())
        self.assertFalse(self.d.plans.choose(self.key, "select"))
        self.assertEqual(self.events(), [])
        self.assertEqual(self.d.plans.rows[self.key][0], self.original)

    def test_multiple_sessions_same_number_and_wrong_scope(self):
        other = dict(self.original, session="desk-other")
        key = self.j.start(self.scope, other)
        self.publish(projection(other, key, "selected"))
        foreign = self.j.start("another-profile", other)
        self.publish(projection(other, foreign, "selected"))
        self.d = scan_desk.Desk()
        self.poll(self.first, 3)
        self.assertEqual(self.d.plans.key, key)
        self.assertEqual(self.d.plans.available(), [key, self.key])
        self.paint()
        self.assertIn(("route", self.key), self.actions)
        self.d.action(("choice", key, "pass"))
        self.assertEqual(self.events(), [])
        self.assertEqual(self.d.plans.queued, {key: "pass"})

    def test_legacy_journal_and_failed_write_never_fake_a_choice(self):
        with patch("scan_protocol.write", side_effect=PermissionError):
            self.assertFalse(self.d.plans.choose(self.key, "select"))
        self.assertFalse(self.d.plans.queued)
        self.assertEqual(self.events(), [])
        old = projection(self.original, self.key)
        del old["route"]
        self.publish(old)
        self.poll(self.refresh, 2)
        self.assertIn("ORIGINAL ASK", self.paint(T + 130))
        self.assertEqual(self.d.plans.available(), [])
        self.assertEqual(self.events(), [])

    def test_live_selection_keeps_editor_and_missing_alert_keeps_terms(self):
        with patch("desk_assessment.time.time", return_value=T):
            self.d.action(("choice", self.key, "select"))
            self.assertTrue(desk_observer.showing_orders(self.d))
        self.d.poll(self.root, self.root, {}, None, False, False)
        self.assertEqual(self.d.view, "route")
        self.assertIn("ORIGINAL ASK", self.paint(T + 160))
        self.assertIsNone(self.d.start())
        self.assertEqual(self.events(), ["select"])

    def test_resume_requires_renewed_user_intent_and_cannot_reopen_pass(self):
        self.d.action(("choice", self.key, "select"))
        v = projection(self.original, self.key, "selected")
        self.publish(v)
        self.d = scan_desk.Desk()
        self.poll(self.first, 4)
        self.assertEqual(self.events(), ["select"])
        self.assertIn("Resume plan", self.paint(T + 86400))
        self.d.action(("choice", self.key, "resume"))
        self.d = scan_desk.Desk()
        self.poll(self.first, 4)
        self.assertIn(self.key, self.d.plans.queued)
        self.assertFalse(self.d.plans.choose(self.key, "resume"))
        v["route"]["decisions"].append("ack")
        self.publish(v)
        self.poll(self.first, 4)
        self.assertFalse(self.d.plans.queued)
        self.assertEqual(self.events(), ["resume", "select"])
        self.publish(projection(self.original, self.key, "passed"))
        self.poll(self.first, 4)
        self.assertFalse(self.d.plans.choose(self.key, "resume"))

    def test_order_detail_uses_physical_order_commitment_and_observed_pickups(self):
        order = dict(
            self.original["best_loop"]["orders"][0],
            leg_id="leg0",
            planned_post_id="post0",
            order_id="a",
            progress="partial",
            partials=[dict(received=1, spent=2)],
            withdrawn={"received": 3},
            terminal_bounds=[self.original["timestamp"], None],
        )
        v = projection(self.original, self.key, "selected", [order])
        v["performance"] = dict(
            commitments=[
                dict(order_id="other", commitment_s=[99, 111]),
                dict(order_id="a", commitment_s=[24, None]),
            ]
        )
        self.d.journal = [v]
        self.d.action(("orders", self.key))
        self.d.action(("posting", "a"))
        text = self.paint()
        self.assertIn("FUNDS COMMITTED", text)
        self.assertIn("24s – —", text)
        self.assertIn("TERMINAL", text)
        self.assertIn("3 " + checks.scan_planner.label(order["take"]), text)
        self.assertNotIn("99s", text)

    def test_startup_discovery_can_stage_behind_a_restored_plan(self):
        import market_search

        self.publish(projection(self.original, self.key, "selected"))
        self.d = scan_desk.Desk()
        self.d.poll(self.root, self.root, {}, None, False, False)
        self.d.use_search(market_search.document("Saved", checks.scan_planner.CROSSES))
        self.assertEqual(self.d.view, "route")
        self.assertIsNone(self.d.start())
        self.d.action(("page", "main"))
        self.assertEqual(self.d.request["mode"], "discovery")
        self.assertEqual(self.events(), [])

    def test_never_select_schedule_preview_replay_or_discovery(self):
        for bad in (
            dict(execution_schedule={}),
            dict(modeled_only=True),
            dict(comparison_only=True),
            dict(replay=True),
            dict(coverage={"status": "partial"}),
        ):
            record = dict(self.original, **bad)
            self.assertFalse(desk_routes.supported(record))
            self.assertFalse(desk_assessment.official(record))
        self.assertFalse(desk_routes.supported(self.first))
