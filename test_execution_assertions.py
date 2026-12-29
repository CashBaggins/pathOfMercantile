"""User intent fixtures. Scratch profiles only. No GUI or external services."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import execution_assertions as reports
import test_execution_shadow as scenario
from test_execution_replay import t

FINISHED = {"field": "completed", "value": True}


class Declarations(unittest.TestCase):
    def setUp(self):
        self.profile = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.alert = scenario.complete()["forecast"]
        self.minimal = {k: self.alert[k] for k in ("session", "scan_id", "timestamp")}

    def say(self, ref, facts, **kwargs):
        return reports.report(self.profile, reference=ref, source="conversation", at=t(20),
                              statement="Reviewed example", facts=facts, **kwargs)

    def test_unlinked_report_is_not_a_fill_or_a_scan_lookup(self):
        rid = self.say("a", [FINISHED])
        self.assertEqual(len(reports.unlinked(self.profile)), 1)
        self.assertEqual(reports.history(self.profile), [])
        self.assertIsNone(reports.completion(self.profile, self.alert))
        self.assertEqual(self.say("a", [FINISHED]), rid)
        with self.assertRaises(ValueError):
            self.say("a", [dict(FINISHED, step=1)])
        with self.assertRaises(ValueError):
            reports.link(self.profile, rid, {"scan_id": 1})
        reports.link(self.profile, rid, self.minimal)
        reports.link(self.profile, rid, self.minimal)
        self.assertFalse(reports.unlinked(self.profile))
        self.assertEqual(len(reports.history(self.profile)), 1)
        self.assertTrue(reports.completion(self.profile, self.alert)["complete"])
        for kw in (dict(session="other"), dict(timestamp=t(5)), dict(scan_id=2)):
            other = dict(self.alert, **kw)
            self.assertIsNone(reports.completion(self.profile, other))
            with self.assertRaises(ValueError):
                reports.link(self.profile, rid, other)

    def test_no_automatic_transcript_or_speaker_inference(self):
        for facts in ([], [dict(FINISHED, value="maybe")], [dict(FINISHED, qualifier="about")],
                      [dict(FINISHED, step=True)], [dict(FINISHED, step=3)],
                      [dict(field="amount", value=float("inf"))]):
            with self.assertRaises(ValueError):
                self.say("x", facts, record=self.alert)
        with self.assertRaises(ValueError):
            reports.report(self.profile, reference="x", source="unreviewed", at=t(2),
                           statement="I might do it", facts=[FINISHED])
        self.assertFalse(reports.history(self.profile))

    def test_report_details_estimates_and_individual_corrections(self):
        rid = reports.report(self.profile, source="recording", reference="cue", at=None, record=self.alert,
                             statement="I finished at a different rate and lost about three.",
                             facts=[FINISHED, dict(field="result", value="loss"),
                                    dict(field="loss", value=3, unit="B", qualifier="about"),
                                    dict(field="changed_terms", step=2, value=True)])
        state = reports.completion(self.profile, self.alert)
        self.assertEqual((state["via"], state["at"]), ("report", None))
        self.assertTrue(all(f["report_id"] == rid for f in state["facts"]))
        amount = state["facts"][2]
        self.assertEqual((amount["qualifier"], amount["value"]), ("about", 3))
        with self.assertRaises(ValueError):
            self.say("bad", [], record=dict(self.alert, session="new"), retract=[amount["id"]])
        for _ in range(2):
            self.say("change", [dict(field="loss", value=2, unit="B")],
                     record=self.alert, retract=[amount["id"]])
        state = reports.history(self.profile)[0][1]
        self.assertEqual([f["value"] for f in state["facts"] if f["field"] == "loss"], [2])
        self.assertTrue(state["complete"])
        self.say("correction", [], record=self.alert, retract=state["completion_ids"])
        state = reports.history(self.profile)[0][1]
        self.assertFalse(state["complete"])
        self.assertEqual(len(state["facts"]), 3)
        self.assertEqual(len(state["reports"]), 3)

    def test_all_steps_including_report_only_and_mixed_undo(self):
        self.say("second", [dict(FINISHED, step=2)], record=self.alert)
        self.assertFalse(reports.history(self.profile)[0][1]["complete"])
        first = dict(step=1, action="done", at=t(22), id="mark")
        marks = reports._identity(self.profile, self.alert)
        marks.update(steps=[first], revision=1, complete=False, via=None)
        with patch("desk_progress.completion", create=True, return_value=marks):
            state = reports.completion(self.profile, self.alert)
            self.assertEqual((state["complete"], state["via"], state["at"]), (True, "all_steps", t(22)))
            marks.update(steps=[], revision=2)
            self.assertFalse(reports.completion(self.profile, self.alert)["complete"])
            self.say("whole", [FINISHED], record=self.alert)
            self.assertTrue(reports.completion(self.profile, self.alert)["complete"])
        self.say("retract", [], record=self.alert, retract=reports.history(self.profile)[0][1]["completion_ids"])
        self.say("first", [dict(FINISHED, step=1)], record=self.alert)
        self.assertEqual(reports.history(self.profile)[0][1]["via"], "all_steps")
        other = dict(self.alert, gold_read={"session": "foreign"})
        self.assertIsNone(reports.completion(self.profile, other))

    def test_missing_quote_does_not_strip_a_known_gameplay_or_plan(self):
        self.say("all", [dict(FINISHED, step=1), dict(FINISHED, step=2)], record=self.alert)
        first = reports.completion(self.profile, self.alert)
        record, state = reports.history(self.profile)[0]
        for k in ("plan_id", "attempt_id", "gameplay", "complete", "via"):
            self.assertEqual(first[k], state[k])
        self.assertTrue(state["complete"])
        self.assertEqual(record["gold_read"]["session"], "g")
        self.say("cost", [dict(field="fee", value=4)], record=self.minimal)
        self.assertEqual(reports.history(self.profile)[0][1]["gameplay"], "g")
        self.say("other", [FINISHED], record=dict(self.minimal, scan_id=2, gameplay="another"))
        self.assertEqual({s["gameplay"] for _, s in reports.history(self.profile)}, {"g", "another"})

    def test_delayed_archive_keeps_four_steps_and_gameplay_with_no_journal(self):
        import scan_planner
        quote = dict(self.alert, session="desk-test", plan={"mode": "refresh"},
                     best_loop={"orders": self.alert["best_loop"]["orders"] * 2})
        self.say("four", [dict(FINISHED, step=i) for i in (1, 2, 3, 4)], record=quote)
        archive = scan_planner.path(self.profile, quote["session"], 1).with_suffix(".result.json")
        direct = reports.completion(self.profile, quote)
        for stage in ("before", "after"):
            if stage == "after":
                archive.parent.mkdir(parents=True)
                archive.write_text(json.dumps(quote))
            (_, state), = reports.history(self.profile)
            self.assertTrue(state["complete"])
            self.assertEqual(state, direct)
            self.assertEqual(state["gameplay"], "g")

    def test_unlinked_correction_follows_its_own_source_only(self):
        first = self.say("first", [FINISHED, dict(field="fee", value=124)])
        self.say("second", [FINISHED])
        original = next(r for r in reports.unlinked(self.profile) if r["id"] == first)
        for _ in range(2):
            self.say("fix", [dict(field="fee", value=120)],
                     retract=[x["id"] for x in original["facts"]])
        self.assertEqual(len(reports.unlinked(self.profile)), 2)
        reports.link(self.profile, first, self.alert)
        state = reports.history(self.profile)[0][1]
        self.assertFalse(state["complete"])
        self.assertEqual([(f["field"], f["value"]) for f in state["facts"]], [("fee", 120)])
        self.assertEqual(len(reports.unlinked(self.profile)), 1)
        self.assertEqual(len(state["reports"]), 2)

    def test_broken_correction_tail_cannot_silently_revive_a_cached_assertion(self):
        self.say("first", [FINISHED], record=self.alert)
        cold = reports.Snapshot(self.profile)
        cold.refresh({})
        aid, = cold.states.keys()
        rid = self.say("fix", [], record=self.alert, retract=cold.states[aid]["completion_ids"])
        cold.refresh({})
        self.assertFalse(cold.states[aid]["complete"])
        (self.profile / "live/trade-reports" / (rid + ".json")).write_bytes(b"{")
        warm = reports.Snapshot(self.profile)
        warm.refresh(cold.states)
        self.assertTrue(warm.errors)
        self.assertFalse(warm.states[aid]["complete"])
        self.assertTrue(reports.history(self.profile)[0][1]["read_issues"])

    def test_independent_stream_survives_malformed_neighbor(self):
        self.say("valid", [FINISHED], record=self.alert)
        (self.profile / "live/trade-reports/damaged.json").write_bytes(b"{")
        self.assertTrue(reports.completion(self.profile, self.alert)["complete"])
        view = reports.Snapshot(self.profile)
        view.refresh({})
        self.assertTrue(view.errors)
        self.assertTrue(next(iter(view.states.values()))["complete"])


class Journal(unittest.TestCase):
    def setUp(self):
        self.data = scenario.PrivateSession()
        self.addCleanup(self.data.doCleanups)
        self.data.setUp()

    def test_no_click_no_machine_then_delayed_evidence_then_correction(self):
        d = self.data
        plan = d.plan_path.read_bytes()
        d.plan_path.unlink()
        reports.report(d.profile, record=d.plan, reference="statement", source="conversation",
                       at=t(10), statement="I completed it. Step two cost more.",
                       facts=[FINISHED, dict(field="fee", step=2, value=111, unit="gold")])
        with d.worker() as shadow:
            self.assertFalse(shadow.tick(t(10)))
            doc = json.loads((shadow.root / "cohort.json").read_bytes())
            self.assertFalse(doc["opportunities"])
            (aid, state), = doc["user_completions"].items()
            self.assertEqual((state["complete"], state["via"]), (True, "report"))
            self.assertIn("Completed", (shadow.root / "Journal.md").read_text(encoding="utf8"))
            d.plan_path.write_bytes(plan)
            view = shadow.tick(t(11))[aid]
            self.assertTrue(view["user_completion"]["complete"])
            self.assertIsNone(view["totals"])
            self.assertFalse(view["orders"])
            self.assertEqual(shadow.j.export(aid)["attributions"], [])
        d.packets(0, 25)
        with d.worker() as shadow:
            view = shadow.tick(t(25))[aid]
            self.assertEqual(view["status"], "reconciled")
            self.assertEqual(view["user_completion"]["facts"][1]["value"], 111)
            self.assertEqual(len(json.loads((shadow.root / "cohort.json").read_bytes())["user_completions"]), 1)
            original = view["totals"]
            with patch("execution_assertions._history", side_effect=OSError("offline")):
                with patch.object(shadow.declarations, "stamp", None):
                    self.assertTrue(shadow.tick(t(26))[aid]["user_completion"]["complete"])
            reports.report(d.profile, record=d.plan, reference="fix", source="conversation",
                           at=t(27), statement="Withdraw my completion statement.",
                           facts=[], retract=state["completion_ids"])
            corrected = shadow.tick(t(27))[aid]
            self.assertFalse(corrected["user_completion"]["complete"])
            self.assertEqual(corrected["totals"], original)
            self.assertEqual(corrected["status"], "reconciled")
            self.assertEqual(shadow.summaries()[aid], corrected)
            self.assertEqual(len(corrected["user_completion"]["facts"]), 1)
            self.assertEqual(shadow.j.export(aid)["attributions"], [])
        self.assertEqual(d.original, [p.read_bytes() for p in (d.source, d.ledger, d.live / "wealth_log.csv")])
