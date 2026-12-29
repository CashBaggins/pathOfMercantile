"""Gameplay reporting across declarations and independent economic evidence."""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import campaign_gold
from execution_shadow import folder
import session_performance
import session_review as review


def declaration(**kw):
    return dict(dict(attempt_id="attempt", scan_id=7, gameplay="run", complete=True, via="report",
                     at="2026-01-01T00:04:00Z", source="user_report", revision=0, steps=[],
                     facts=[dict(id="one", field="completed", value=True, source="conversation")],
                     reports=[dict(statement="raw statement stays private")]), **kw)


def measure(**kw):
    entry = dict(basis="corroborated", session="run", net={"A": -2, "B": 7}, marked_div=0.25, net_gold=12)
    return dict(dict(scan=7, attempt_id="attempt", earnings=entry, forecast_div=90), **kw)


class ReportedTrades(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cohort = folder(self.root) / "cohort.json"
        self.cohort.parent.mkdir(parents=True, exist_ok=True)
        self.current = []
        reader = SimpleNamespace(history=lambda _: [({}, r) for r in self.current])
        self.enterContext(patch.dict(sys.modules, execution_assertions=reader))

    def save(self, *opportunities):
        self.cohort.write_text(json.dumps(dict(opportunities=opportunities)))

    def results(self):
        return review.trading_results(self.root, "run")

    def test_declaration_with_no_journal_then_corroboration_and_correction(self):
        state = declaration()
        gain = dict(id="two", field="profit", unit="Div", value=1, qualifier="about",
                    source="conversation", reference="trusted", at=state["at"])
        state["facts"].append(gain)
        self.current.extend([state, state])
        first = self.results()
        self.assertEqual(first["confirmed_count"], 1)
        self.assertEqual(first["confirmations"][0]["facts"][-1], gain)
        self.assertEqual(first["rows"], [])
        self.assertIsNone(first["marked_div"])
        self.assertIsNone(first["net_gold"])
        self.assertNotIn("raw statement", json.dumps(first))

        observed = measure(user_completion=state)
        self.save(observed)
        second = self.results()
        self.assertEqual((second["confirmed_count"], second["corroborated_count"]), (1, 1))
        self.assertEqual(second["marked_div"], 0.25)
        self.assertEqual(second["net_gold"], 12)
        self.assertEqual(self.results(), second)

        # The resolver supplies only still-active facts. Replacing a reported
        # amount does not undo completion or reprice independent evidence.
        updated = dict(gain, value=0.3, id="three")
        self.current[:] = [declaration(facts=[state["facts"][0], updated])]
        later = self.results()
        self.assertEqual(later["confirmations"][0]["facts"][-1], updated)
        self.assertEqual((later["confirmed_count"], later["marked_div"]), (1, 0.25))

        self.current[:] = [declaration(complete=False, via=None, facts=[])]
        self.assertNotIn("confirmations", self.results())
        self.assertEqual(self.results()["marked_div"], 0.25)
        self.current.clear()  # unavailable is not an Undo
        self.assertEqual(self.results()["confirmed_count"], 1)

    def test_published_confirmation_without_opportunity(self):
        prior = declaration()
        self.cohort.write_text(json.dumps(dict(user_completions={"attempt": prior, "alien": prior})))
        self.assertEqual(self.results()["confirmed_count"], 1)
        self.assertIsNone(self.results()["marked_div"])
        self.current.append(declaration(complete=False, facts=[], steps=[]))
        self.assertIsNone(self.results())

    def test_snapshot_can_retain_prior_marks_or_apply_newer_undo(self):
        state = declaration(via="finish", revision=1, source="user_mark", facts=[], reports=[])
        self.save(measure(user_completion=state))

        class Snapshot:
            def __init__(self, profile):
                self.errors = []

            def refresh(self, previous):
                self.states = previous
                if previous["attempt"]["revision"] == 1:
                    self.states = {"attempt": dict(previous["attempt"], complete=False, revision=2)}

        with patch.dict(sys.modules, execution_assertions=SimpleNamespace(Snapshot=Snapshot)):
            self.assertNotIn("confirmations", self.results())
            self.assertEqual(self.results()["marked_div"], 0.25)

    def test_step_only_and_identity_no_scan_join(self):
        self.current.append(declaration(complete=False, via=None, at=None,
                                        steps=[dict(step=2, id="leg")], facts=[]))
        self.current.append(declaration(attempt_id="other", gameplay="different"))
        self.current.append(declaration(attempt_id="unknown", gameplay=None))
        self.save(measure(attempt_id="machine"))
        result = self.results()
        self.assertEqual(result["confirmed_count"], 0)
        self.assertEqual([c["attempt_id"] for c in result["confirmations"]], ["attempt"])
        self.assertEqual(result["confirmations"][0]["steps"][0]["step"], 2)
        self.assertEqual(result["rows"][0]["attempt_id"], "machine")
        self.assertEqual(review.trading_results(self.root, "different")["confirmed_count"], 1)
        self.assertIsNone(review.trading_results(self.root, "missing"))

    def test_conflicting_or_missing_machine_data_never_erases_completion(self):
        self.current.append(declaration(via="finish", source="user_mark", facts=[]))
        self.save(measure(), measure())
        self.assertEqual(self.results()["marked_div"], 0.25)
        clash = measure()
        clash["earnings"]["marked_div"] = -1
        self.save(measure(), clash)
        self.assertIsNone(self.results()["marked_div"])
        self.cohort.write_text("{")
        self.assertEqual(self.results()["confirmed_count"], 1)
        self.save(measure(earnings=dict(session="run", basis="settled")))
        self.assertEqual(self.results()["confirmed_count"], 1)
        for value in (None, -2, 0):
            row = measure()
            row["earnings"].update(marked_div=value, basis="settled")
            self.save(row)
            self.assertEqual((self.results()["confirmed_count"], self.results()["marked_div"]), (1, value))

    def test_actual_review_and_index_with_no_other_observations(self):
        from contextlib import closing

        db = self.enterContext(closing(sqlite3.connect(self.root / "observations.sqlite3")))
        campaign_gold.initialize(db)
        with db:
            db.execute("INSERT INTO gold_sessions VALUES('run',1,5,5,NULL)")
            db.execute("""INSERT INTO gold_states(session,start,stop,focus,wallet_state)
                          VALUES('run',1,5,'foreground','hidden')""")
        self.assertIsNone(review.review(db, self.root))
        self.current.append(declaration(via="all_steps", source="user_mark", facts=[]))
        data = review.review(db, self.root)
        self.assertEqual(data["trading"]["confirmed_count"], 1)
        self.assertIsNone(data["trading"]["marked_div"])
        self.assertTrue(data["eligibility"]["included"])
        self.assertFalse(data["earnings"] or data["changes"])
        self.assertEqual(session_performance.report(db, self.root)["count"], 1)
        self.save(measure())
        updated = review.review(db, self.root)
        self.assertEqual(updated["trading"]["confirmed_count"], 1)
        self.assertEqual(updated["trading"]["marked_div"], 0.25)
        self.assertEqual(updated["earnings"], data["earnings"])
        self.assertEqual(updated["currency"], data["currency"])
        self.current.clear()
        self.assertEqual(session_performance.report(db, self.root)["count"], 1)
        self.save()
        self.assertEqual(session_performance.report(db, self.root)["count"], 0)
