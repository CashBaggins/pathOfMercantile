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
        self.assertFalse(desk_history.winners(self.root)[0])
        results, _ = desk_history.outcomes(self.root)
        self.assertEqual(len(results), 1)
        self.assertEqual((results[0].outcome, results[0].mark), ("loss", None))
        self.assertEqual(results[0].declaration, "about 3 Chaos")
        with patch.object(reports.reports, "completion", return_value=None):
            self.poll()
            self.assertTrue(self.m.confirmed)
        ledger = trade_log.prediction(self.quote)
        with patch.object(trade_log, "history", return_value=[ledger]):
            self.assertFalse(desk_history.winners(self.root)[0])
            self.assertEqual(len(desk_history.outcomes(self.root)[0]), 1)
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
                ideas, counts = desk_history.outcomes(self.root)
                self.assertEqual(bool(desk_history.winners(self.root)[0]), expected > 0)
                self.assertEqual(len(ideas), 1)
                self.assertEqual(counts["User"], 1)
                self.assertAlmostEqual(ideas[0].mark, expected)
                self.assertEqual(ideas[0].basis, "Verified")
                self.assertTrue(ideas[0].confirmed)
                group, = route_history.assemble([], ideas, {})
                self.assertEqual(group.positive, int(expected > 0))
                self.assertEqual(len(View("Winners").rows([group])), int(expected > 0))
                self.assertAlmostEqual(View("Completed").rows([group])[0].value, expected)
                self.assertIsNotNone(group.pick("Completed"))
                self.assertEqual(bool(group.pick("Verified")), expected > 0)
        with patch.object(trade_log, "history", return_value=[row, dict(row, Status="Review")]):
            ideas, _ = desk_history.outcomes(self.root)
            self.assertEqual(len(ideas), 1)
            self.assertIsNone(ideas[0].mark)
            self.assertFalse(desk_history.winners(self.root)[0])

    def test_wallet_confirmation_with_finish_is_not_fill_verification(self):
        row = trade_log.prediction(self.quote)
        plan = self.quote["best_loop"]["orders"]
        currency = plan[0]["give"]
        self.save(None)
        for quantity in (-2, 0, 3):
            with self.subTest(quantity=quantity):
                proof = dict(clean=True, fees=[-o["fee"] for o in plan], net={currency: quantity})
                reviewed = dict(row, Status="Review", Evidence=trade_log.pack(proof))
                with patch.object(trade_log, "store", side_effect=lambda folder, updated, previous: updated):
                    actual = trade_log.confirm_totals(self.root, reviewed)
                with patch.object(trade_log, "history", return_value=[actual, actual]):
                    groups, counts = route_history.load(self.root)
                    done, = View("Completed").rows(groups)
                    self.assertEqual(done.source.basis, "Confirmed")
                    self.assertEqual(done.value, float(actual["MarkDiv"]))
                    self.assertEqual(done.gold, int(actual["ActualGold"]))
                    self.assertEqual(done.source.outcome, {-2: "loss", 0: "break_even", 3: "profit"}[quantity])
                    self.assertEqual(counts["User"], 1)
                    self.assertEqual(len(View("Winners").rows(groups)), int(quantity > 0))
                    self.assertEqual(bool(done.route.pooled), quantity > 0)
                    self.assertFalse(done.route.verified)
        for status in ("Review", "Pending", "Matched"):
            with patch.object(trade_log, "history", return_value=[dict(actual, Status=status)]):
                idea, = desk_history.winners(self.root)[0]
                self.assertEqual((idea.mark, idea.outcome, idea.basis), (None, "", "Completed"))
        with patch.object(trade_log, "history", return_value=[dict(actual, MarkDiv="999")]):
            self.assertFalse(desk_history.winners(self.root)[0])
            self.assertEqual(desk_history.outcomes(self.root)[0][0].basis, "Disputed")

    @skipUnless(reports.reports, "Shared assertion reader required")
    def test_declared_loss_over_conflicting_positive_measurement_not_pooled(self):
        row = receipt()
        self.quote = json.loads(row["Prediction"])
        self.quote["timestamp"] = self.quote["timestamp"].replace("+00:00", "Z")
        self.tell([dict(field="completed", value=True), dict(field="result", value="loss")])
        with patch.object(trade_log, "history", return_value=[row]):
            ideas, counts = desk_history.outcomes(self.root)
            self.assertFalse(desk_history.winners(self.root)[0])
            self.assertEqual(len(ideas), 1)
            self.assertEqual((ideas[0].outcome, ideas[0].basis), ("loss", "Disputed"))
            self.assertIsNone(ideas[0].mark)
            self.assertEqual(counts["User"], 1)
            group, = route_history.assemble([], ideas, {})
            self.assertFalse(group.pick("Verified") or group.pick("Pooled") or group.pooled)
            self.assertTrue(group.pick("Completed"))
            entries, _, _ = reports.review(None, self.root, False)
            entry, = entries
            self.assertTrue(entry.state["complete"])
            self.assertEqual(entry.ledger, row)

    @skipUnless(reports.reports, "Shared assertion reader required")
    def test_archive_only_focused_attempts_and_history_correction_reach_open_desk(self):
        f = scan_planner.path(self.root, self.quote["session"], 3).with_suffix(".result.json")
        f.write_text(json.dumps(dict(self.quote, scan_id=3, plan=dict(mode="discovery"))))
        rows, _, _ = reports.review(None, self.root, True)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0].state or rows[0].ledger)
        self.save(None)
        self.poll()
        state = reports.current(self.root, self.quote)
        reports.undo_mark(self.root, self.quote, None, state)
        self.poll()
        self.assertFalse(self.m.confirmed)
        self.assertEqual(self.m.revision, 2)
        self.assertTrue(self.m.target(None))
        self.assertFalse(desk_history.winners(self.root)[0])

    @skipUnless(reports.reports, "Shared assertion reader required")
    def test_same_alert_different_plan_never_merges_financial_results(self):
        row = receipt()
        self.quote = json.loads(row["Prediction"])
        self.quote["plan"] = {"mode": "refresh"}
        self.quote["best_loop"]["orders"][0]["offered"] += 1
        path = scan_planner.path(self.root, self.quote["session"], self.quote["scan_id"])
        path.with_suffix(".result.json").write_text(json.dumps(self.quote))
        self.tell([dict(field="completed", value=True)])
        with patch.object(trade_log, "history", return_value=[row]):
            ideas, counts = desk_history.winners(self.root)
            self.assertEqual(counts["User"], 1)
            self.assertEqual(len(ideas), 1)
            self.assertIsNone(ideas[0].mark)
            entries, _, warning = reports.review(None, self.root, False)
            self.assertTrue(warning)
            self.assertTrue(entries[0].state["complete"])
            self.assertIsNone(entries[0].ledger)

    @skipUnless(reports.reports, "Shared assertion reader required")
    def test_legacy_gain_estimate_cannot_leak_after_reported_loss(self):
        from test_discovery_desk import Discovery

        sample = Discovery()
        self.addCleanup(sample.doCleanups)
        sample.setUp()
        estimate = sample.evidence(7, "Reported", estimate_div=.15, gold=300)
        sample.annotate([estimate])
        self.root = sample.root
        path = scan_planner.path(self.root, estimate["session"], estimate["scan"])
        self.quote = json.loads(path.with_suffix(".result.json").read_bytes())
        before, = desk_history.winners(self.root)[0]
        self.assertEqual(before.mark, .15)
        # The reviewed gain must also disappear if an actual wallet/fill result
        # uses an equivalent UTC spelling for this same attempt.
        ledger = receipt()
        plan = json.loads(ledger["Prediction"])
        plan["rates"][plan["best_loop"]["orders"][0]["give"]] = .08
        ledger["AlertUTC"] = plan["timestamp"] = estimate["alert_utc"].replace("+00:00", "Z")
        ledger.update(Prediction=json.dumps(plan), MarkDiv="-0.02")
        with patch.object(trade_log, "history", return_value=[ledger]):
            self.assertFalse(desk_history.winners(self.root)[0])
            actual, = desk_history.outcomes(self.root)[0]
            self.assertEqual(actual.basis, "Verified")
            self.assertAlmostEqual(actual.mark, -.02)
        self.tell([dict(field="completed", value=True), dict(field="profit", value=-1, unit="Div")])
        groups, counts = route_history.load(self.root)
        self.assertEqual(counts["User"], 1)
        self.assertFalse(View("Winners").rows(groups))
        done, = View("Completed").rows(groups)
        self.assertEqual((done.source.route, done.source.outcome, done.source.declaration),
                         (before.route, "loss", "-1 Div"))
        self.assertFalse(done.route.pooled)
        self.assertIsNone(done.value)
        self.assertIsNone(done.gold)

    @skipUnless(reports.reports, "Shared assertion reader required")
    def test_report_correction_changes_winner_eligibility_without_unfinishing(self):
        self.tell([dict(field="completed", value=True), dict(field="result", value="profit")])
        for i, value in enumerate(("profit", "loss", "break_even", "profit")):
            if i:
                old = next(f for f in reports.current(self.root, self.quote)["facts"] if f["field"] == "result")
                self.tell([dict(field="result", value=value)], f"edit-{i}", retract=[old["id"]])
            groups, counts = route_history.load(self.root)
            self.assertEqual(counts["User"], 1)
            self.assertEqual(len(View("Winners").rows(groups)), int(value == "profit"))
            done, = View("Completed").rows(groups)
            self.assertEqual((done.count, done.source.outcome), (1, value))
            self.assertIsNone(done.rate)
            self.assertIsNone(done.route.pooled)
            self.assertTrue(reports.review(None, self.root, False)[0][0].state["complete"])

    @skipUnless(reports.reports, "Shared assertion reader required")
    def test_no_quote_whole_zero_vs_qualified_step_or_fee(self):
        minimal = dict(session=self.quote["session"], timestamp=self.quote["timestamp"])
        zero = dict(field="profit", value=0, unit="Div")
        for i, fact in enumerate((zero, dict(zero, qualifier="about"), dict(zero, step=2),
                                  dict(zero, field="fee"), dict(zero, value=-1)), 10):
            self.quote = dict(minimal, scan_id=i)
            self.tell([dict(field="completed", value=True), fact], f"result-{i}")
        groups, counts = route_history.load(self.root)
        done = {r.source.scan: r for r in View("Completed").rows(groups)}
        self.assertEqual((len(done), counts["User"]), (5, 5))
        self.assertEqual((done[10].source.outcome, done[10].source.declaration), ("break_even", "0 Div"))
        self.assertEqual(done[14].source.outcome, "loss")
        self.assertEqual({r.source.scan for r in View("Winners").rows(groups)}, {11, 12, 13})
        self.assertTrue(all(r.value is None and r.rate is None for r in done.values()))
        self.assertFalse(any(done[n].source.outcome for n in (11, 12, 13)))
