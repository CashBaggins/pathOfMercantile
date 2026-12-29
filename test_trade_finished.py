"""Offline manual completion. No keyboard, order, ledger or journal writer."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from unittest import TestCase, skipUnless
from unittest.mock import patch

import desk_completion as reports
import desk_history
import desk_progress
import route_history
import scan_desk
import scan_planner
import trade_log
from desk_route_view import View
from test_discovery_desk import receipt
import test_desk_progress as scenarios
from test_desk_integration import T


class Completion(TestCase):
    def setUp(self):
        self.scene = scenarios.Steps()
        self.addCleanup(self.scene.doCleanups)
        self.scene.setUp()
        self.root, self.quote = self.scene.root, self.scene.quote
        self.d = self.scene.d
        self.m = self.d.marks
        self.m.bind(self.root, self.d.attempt_key, self.quote)

    def read(self):
        return desk_progress.completion(self.root, self.quote)

    def save(self, i):
        target = self.m.target(i)
        self.assertTrue(self.m.save(target, datetime.now(timezone.utc)))
        self.assertFalse(self.m.save(target, datetime.now(timezone.utc)))

    def test_finish_without_steps_and_undo_survive_reopen(self):
        self.assertIsNone(self.read())
        self.save(None)
        proof = self.read()
        self.assertEqual((proof["via"], proof["steps"], proof["revision"]), ("finish", [], 1))
        self.assertEqual(proof["at"], self.m.finish["at"])
        self.assertEqual(proof["id"], self.m.finish["id"])
        self.assertEqual(proof["source"], "user_mark")
        self.assertFalse({"leg_id", "step", "planned_pair", "elapsed_seconds"} & self.m.finish.keys())
        self.m = desk_progress.Marks()
        self.m.bind(self.root, self.d.attempt_key, self.quote)
        self.save(None)
        proof = self.read()
        self.assertEqual((proof["complete"], proof["steps"], proof["revision"]), (False, [], 2))
        self.assertIsNone(proof["at"])

    def test_each_step_including_funding_and_explicit_correction(self):
        self.assertGreater(self.quote["best_loop"]["funding_orders"], 0)
        for i in reversed(range(self.m.count)):
            self.save(i)
            self.assertEqual(self.read()["complete"], i == 0)
        self.assertEqual(self.read()["via"], "all_steps")
        self.assertEqual(self.read()["id"], self.m.active[0]["id"])
        self.assertIsNone(self.m.target(None))
        self.save(0)
        self.assertFalse(self.read()["complete"])
        self.save(None)
        self.assertEqual(len(self.read()["steps"]), self.m.count - 1)
        self.save(1)
        self.assertTrue(self.read()["complete"])  # The independent whole report stands.
        self.save(None)
        self.assertFalse(self.read()["complete"])
        self.assertEqual(self.m.next_step, 0)

    def test_replacement_foreign_attempt_and_damaged_revision_never_inherit(self):
        self.save(None)
        for field, value in (("session", "other"), ("scan_id", 23), ("replay", True),
                             ("plan", {"mode": "discovery"}), ("timestamp", "2026-01-01T00:00:07Z")):
            self.assertIsNone(desk_progress.completion(self.root, dict(self.quote, **{field: value})))
        other = deepcopy(self.quote)
        other["best_loop"]["orders"][0]["fee"] += 1
        self.assertIsNone(desk_progress.completion(self.root, other))
        self.assertIsNone(desk_progress.completion(self.root / "other", self.quote))
        self.save(None)
        path = self.m.folder / "00000002.json"
        event = json.loads(path.read_bytes())
        event["undoes"] = "different"
        path.write_text(json.dumps(event))
        self.assertIsNone(self.read())

    def test_click_fresh_and_stale_reversible_without_any_ledger_or_post(self):
        for now in (T, T+600):
            target = self.scene.target(None, now)
            before = deepcopy(self.d.record)
            self.d.action(target)
            self.d.action(target)
            text = self.scene.paint(now)
            self.assertIn("Trade finished", text)
            self.assertIn("Undo finish", text)
            self.assertIn("Profit unknown", text)
            self.assertNotIn("Review before posting", text)
            self.assertEqual(before, self.d.record)
            self.assertFalse(self.d.journal or self.d.saved or self.d.active or self.d.plans.queued)
            self.assertEqual(self.read()["steps"], [])
            self.assertFalse(trade_log.ledger(self.root).exists())
            self.d.action(self.scene.target(None, now))
            self.assertFalse(self.read()["complete"])

    def test_completed_prep_and_route_available_in_both_views_and_history(self):
        for i in range(self.m.count):
            self.save(i)
        groups, counts = route_history.load(self.root)
        self.assertEqual(counts["User"], 1)
        for tab in ("Winners", "Completed"):
            row, = View(tab).rows(groups)
            self.assertEqual(row.source.confirmed, "All steps")
            self.assertTrue(scan_planner.dependencies(self.quote["plan"]["candidates"][0]) <= row.source.markets)
            self.assertIsNone(row.value)
            self.assertIsNone(row.gold)
            self.assertIsNone(row.rate)
            self.assertIsNone(row.route.pooled)
            self.assertEqual(row.route.positive, 0)
        entries, choices, warning = reports.review(None, self.root, True)
        self.assertFalse(warning)
        entry, = entries
        self.assertTrue(entry.state["complete"])
        self.assertIsNone(entry.ledger)
        self.assertEqual(choices[0].key, entry.key)
        reports.undo_mark(self.root, self.quote, 0, entry.state)
        with self.assertRaises(ValueError):
            reports.undo_mark(self.root, self.quote, 0, entry.state)
        self.assertFalse(self.read()["complete"])
        self.assertFalse(desk_history.winners(self.root)[0])

    def poll(self):
        self.d.apply_journal(scan_desk.read_journal(None, self.root, self.d.journal_identity(), {}))

    def tell(self, facts, ref="report", target=True, retract=()):
        return reports.reports.report(self.root, source="conversation", reference=ref,
                                      at=datetime.now(timezone.utc).isoformat(),
                                      statement="Explicit test report", facts=facts,
                                      record=self.quote if target else None, retract=retract)

    @skipUnless(reports.reports, "Shared assertion reader required")
    def test_no_click_or_ocr_then_later_evidence_then_specific_correction(self):
        self.tell([dict(field="completed", value=True), dict(field="result", value="loss"),
                   dict(field="loss", value=3, unit="Chaos", qualifier="about")])
        self.poll()
        self.assertIn("Your report", self.scene.paint())
        self.assertIn("loss", self.scene.paint(T+600))
        self.assertIsNone(self.m.target(None))
        self.assertFalse(self.m.active or self.d.journal or self.d.saved)
        self.assertFalse(trade_log.ledger(self.root).exists())
        entries, _, _ = reports.review(None, self.root, False)
        entry, = entries
        self.assertEqual(entry.state["facts"][2]["qualifier"], "about")
        self.assertTrue(entry.state["complete"])
        results, _ = desk_history.winners(self.root)
        self.assertEqual(len(results), 1)
        self.assertEqual((results[0].outcome, results[0].mark), ("loss", None))
        with patch.object(reports.reports, "completion", return_value=None):
            self.poll()
            self.assertTrue(self.m.confirmed)
        ledger = trade_log.prediction(self.quote)
        with patch.object(trade_log, "history", return_value=[ledger]):
            self.assertEqual(len(desk_history.winners(self.root)[0]), 1)
            self.assertEqual(len(reports.review(None, self.root, False)[0]), 1)
            old = self.m.report
            reports.declare(self.root, self.quote, undo=entry.state["completion_ids"][0])
            self.poll()
            self.assertFalse(self.m.confirmed)
            self.m.receive(old)
            self.assertFalse(self.m.confirmed)
            self.assertFalse(desk_history.winners(self.root)[0])
            self.assertEqual(len(self.m.facts), 2)

    @skipUnless(reports.reports, "Shared assertion reader required")
    def test_no_quote_explicit_statement_survives_without_inventing_markets(self):
        self.quote = {k: self.quote[k] for k in ("session", "scan_id", "timestamp")}
        self.quote["scan_id"] += 1
        self.tell([dict(field="completed", value=True)])
        groups, counts = route_history.load(self.root)
        self.assertEqual(counts["No route"], 1)
        for tab in ("Winners", "Completed"):
            view = View(tab)
            row, = view.rows(groups)
            self.assertEqual(row.source.confirmed, "Your report")
            self.assertFalse(row.source.route or row.source.markets)
            with self.assertRaises(ValueError):
                view.select(self.d, row.source)
        self.assertEqual(len(reports.review(None, self.root, False)[0]), 1)

    @skipUnless(reports.reports, "Shared assertion reader required")
    def test_mixed_steps_unlinked_assignment_and_independent_corrections(self):
        rid = self.tell([dict(field="completed", step=2, value=True)], target=False)
        entries, choices, _ = reports.review(None, self.root, False)
        self.assertEqual(entries[0].unlinked["id"], rid)
        self.assertEqual(len(choices), 1)
        self.poll()
        self.assertFalse(self.m.facts)
        reports.reports.link(self.root, rid, choices[0].record)
        self.poll()
        self.assertIn("Reported", self.scene.paint())
        self.assertIsNone(self.m.target(1))
        self.assertFalse(self.m.confirmed)
        for i in range(self.m.count):
            if i != 1:
                self.save(i)
        self.assertTrue(self.m.confirmed)
        state = reports.current(self.root, self.quote)
        self.assertEqual(state["via"], "all_steps")
        reports.declare(self.root, self.quote)
        self.save(0)
        self.poll()
        self.assertTrue(self.m.confirmed)
        self.assertEqual(len(desk_history.winners(self.root)[0]), 1)
        self.assertFalse(reports.reports.unlinked(self.root))
        self.assertIsNone(reports.current(self.root, dict(self.quote, session="desk-other")))

    @skipUnless(reports.reports, "Shared assertion reader required")
    def test_late_verified_result_zero_loss_conflict_once_no_forecast_credit(self):
        row = receipt()
        record = json.loads(row["Prediction"])
        record["plan"] = dict(mode="refresh")
        path = scan_planner.path(self.root, record["session"], record["scan_id"]).with_suffix(".result.json")
        path.write_text(json.dumps(record))
        reports.declare(self.root, record)
        for rate, expected in ((.01, .05), (.06, 0), (.08, -.02)):
            measured = deepcopy(record)
            measured["rates"][record["best_loop"]["orders"][0]["give"]] = rate
            linked = dict(row, Prediction=json.dumps(measured), MarkDiv=str(expected))
            with patch.object(trade_log, "history", return_value=[linked, linked]):
                ideas, counts = desk_history.winners(self.root)
                self.assertEqual(len(ideas), 1)
                self.assertEqual(counts["User"], 1)
                self.assertAlmostEqual(ideas[0].mark, expected)
                self.assertEqual(ideas[0].basis, "Verified")
                self.assertTrue(ideas[0].confirmed)
                group, = route_history.assemble([], ideas, {})
                self.assertEqual(group.positive, int(expected > 0))
                self.assertIsNotNone(group.pick("Completed"))
                self.assertEqual(bool(group.pick("Verified")), expected > 0)
        with patch.object(trade_log, "history", return_value=[row, dict(row, Status="Review")]):
            ideas, _ = desk_history.winners(self.root)
            self.assertEqual(len(ideas), 1)
            self.assertIsNone(ideas[0].mark)
