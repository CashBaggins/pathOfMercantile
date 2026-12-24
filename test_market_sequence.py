"""Read-only advisory planner, using synthetic market and scanner observations."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import json
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import market_discovery as discovery
import market_search as search
import market_sequence as seq
import market_themes as themes
import scan_planner as planner
from market_store import HOUR, stamp
from test_market_discovery import A, V, N, D, E, C, T, board, ITEMS, FEES


def observation(number=7, when=T, hit=False):
    pairs = sorted(discovery.basket([A]))
    candidate = dict(route=[D, A, E], legs=[[D, A], [A, E], [E, D]])
    return dict(
        scan=number,
        session="one",
        mode="discovery",
        pairs=pairs,
        first=when - 60,
        completed=when,
        captures=[dict(pair=p, at=when - 60 + i) for i, p in enumerate(pairs)],
        candidates=[candidate] if hit else [],
        signals=[dict(route=candidate["route"], witness={"gold": 50} if hit else None)],
    )


def refresh(first, survived):
    return dict(
        observation(8, T + 80), mode="refresh", selected=first["candidates"][0], survived=survived
    )


class SequenceTests(unittest.TestCase):
    def setUp(self):
        self.inputs = dict(selectors=ITEMS, fees=FEES, catalog={}, board=board(), samples=[])

    def plan(self, session="one", **kwargs):
        return seq.sequence(inputs=self.inputs, now=T + 100, session=session, **kwargs)

    def test_fresh_expansion_and_cross_contract(self):
        original = search.document("my draft", [(E, V), (E, A)], pinned=[(E, V)])
        before = deepcopy((original, self.inputs))
        report = json.loads(json.dumps(self.plan(base=original)))
        self.assertEqual(before, (original, self.inputs))
        offers = report["markets"]
        cross = next(r for r in offers if r["kind"] == "cross")
        self.assertEqual(set(cross["pair"]), {A, V})
        self.assertEqual(len(cross["add"]), 1)
        anchor = next(r for r in offers if N in r["pair"])
        self.assertIn([D, N], anchor["add"])
        with self.assertRaises(ValueError):
            seq.extend(report, [anchor["pair"]])
        with self.assertRaises(ValueError):
            seq.extend(report, [[D, "unoffered"]])
        edited = seq.extend(report, anchor["add"] + cross["add"])
        self.assertTrue(all(p in edited["pairs"] for p in original["pairs"]))
        self.assertEqual(edited["pinned"], original["pinned"])
        self.assertEqual(edited["title"], "my draft")
        self.assertEqual(planner.prepare({}, 0, [], draft=edited)["mode"], "discovery")
        self.assertGreater(anchor["extra_seconds"], 0)

    def test_rotating_drafts_can_replace_only_unpinned_and_repeat_is_independent(self):
        self.inputs["samples"] = [observation()]
        source = search.document("my picks", [(E, A), (C, V)], pinned=[(E, A)], exclude_pairs=[(E, N)])
        saved = search.document("more", [(C, N)], pinned=[(C, N)])
        conflicted = search.document("blocked", [(E, N)])
        out = self.plan(base=source, saved=[saved, conflicted], include=["rare"])
        next_search = out["recommendations"][0]
        self.assertIn(planner.book(C, V), next_search["removed"])
        self.assertIn([D, A], next_search["draft"]["pairs"])
        self.assertNotIn([E, N], next_search["draft"]["pairs"])
        self.assertEqual(next_search["draft"]["pinned"], source["pinned"])
        self.assertEqual(len(out["saved"][0]["draft"]["pinned"]), 2)
        self.assertEqual(len(saved["pinned"]), 1)
        self.assertEqual(len(out["skipped"]), 1)
        self.assertEqual(len(out["repeat"]["draft"]["pairs"]), 6)
        kept = self.plan(base=source, keep=True, include=["rare"])
        self.assertFalse(kept["recommendations"][0]["removed"])
        self.assertFalse(kept["repeat"]["removed"])

    def test_implicit_editor_uses_last_pins_and_explicit_editor_can_unpin(self):
        self.inputs["samples"] = [dict(observation(), pinned=[[E, A]])]
        out = self.plan(include=["rare"])
        self.assertEqual(out["recommendations"][0]["draft"]["pinned"], [[E, A]])
        self.assertEqual(out["repeat"]["draft"]["pinned"], [[E, A]])
        changed = self.plan(base=search.document("Fresh", []), include=["rare"])
        self.assertEqual(changed["repeat"]["draft"]["pinned"], [])

    def test_exclusions_apply_to_every_offer_including_implicit_marks(self):
        self.inputs["samples"] = [observation()]
        source = search.document("mine", [], excluded=[A], exclude_pairs=[(D, V)])
        out = self.plan(base=source, prefer=[V, N], mix=[A, "absent"])
        self.assertEqual(set(out["unavailable"]), {A, V, "absent"})
        self.assertIsNone(out["repeat"])
        self.assertEqual(set(out["materials"]), {N})
        for row in out["markets"] + out["additions"]:
            self.assertFalse(set().union(*row["add"]) & {A, V})
        self.assertEqual(out["recommendations"][0]["items"], [N])

    def test_session_recency_and_failed_exploration(self):
        fresh = self.plan()["materials"][A]
        self.inputs["samples"] = [observation(), observation(6, T - 120)]
        out = self.plan()
        item = out["materials"][A]
        self.assertEqual(item["history"]["tested"], 2)
        self.assertLess(item["score"], fresh["score"])
        self.assertEqual(out["recommendations"][0]["items"], [N])
        pair = next(r for r in out["book_history"] if A in r["pair"])
        self.assertEqual(pair["session_reads"], 2)
        self.assertGreater(pair["age_s"], 100)  # Not the scan completion timestamp.
        new_session = self.plan(session="two")["materials"][A]
        self.assertGreater(new_session["score"], item["score"])
        self.assertTrue(all(r["session_reads"] == 0 for r in new_session["reads"]))
        self.assertEqual(new_session["reads"][0]["age_s"], item["reads"][0]["age_s"])

    def test_follow_up_keeps_only_productive_dependencies_and_one_new_question(self):
        first = observation(hit=True)
        self.inputs["samples"] = [first]
        out = self.plan()
        self.assertEqual(out["review"]["scan"], 7)
        follow = out["recommendations"][0]
        self.assertEqual(follow["kind"], "continue")
        self.assertEqual(set(follow["items"]), {A, N})
        self.assertEqual(len(follow["draft"]["pairs"]), 8)  # Three core, two productive, three new.
        self.assertNotEqual(self.plan(session="two")["recommendations"][0]["kind"], "continue")
        self.assertNotEqual(self.plan(include=["rare"])["recommendations"][0]["kind"], "continue")
        self.assertIsNone(self.plan(session="two")["review"])
        self.inputs["samples"] = [observation(when=T - HOUR, hit=True)]
        self.assertNotEqual(self.plan()["recommendations"][0]["kind"], "continue")

    def test_only_linked_refresh_counts_and_settlement_is_separate(self):
        first = observation(hit=True)
        second = refresh(first, True)
        self.inputs["samples"] = [second, first]
        out = self.plan()
        self.assertIsNone(out["review"])
        item = out["materials"][A]
        self.assertEqual((item["candidates"], item["survived"], item["verified_sign_sum"]), (1, 1, 0))
        self.assertEqual(self.plan(verified={(A, D, E): -1})["materials"][A]["verified_sign_sum"], -1)
        second["survived"] = False
        lost = self.plan()
        self.assertEqual(lost["materials"][A]["lost"], 1)
        self.assertNotEqual(lost["recommendations"][0]["kind"], "continue")
        for changes in [
            dict(survived=None),
            dict(session="another"),
            dict(scan=9),
            dict(selected=dict(route=[D, V, E])),
            dict(first=T - 1),
        ]:
            self.inputs["samples"] = [dict(second, **changes), first]
            self.assertEqual(self.plan()["materials"][A]["lost"], 0)

    def test_no_missing_books_as_losses_and_no_lookahead(self):
        sample = observation(hit=True)
        sample.update(pairs=[[D, A]], captures=[], candidates=[])
        self.inputs["samples"] = [sample]
        out = self.plan()
        self.assertEqual(out["materials"][A]["history"]["tested"], 0)
        self.assertEqual(out["materials"][A]["standalone"], 0)
        self.assertIsNone(out["book_history"][0]["age_s"])
        for invalid in [
            dict(sample, completed=T + 110),
            dict(sample, captures=[dict(pair=[D, A], at=T + 5)]),
        ]:
            self.inputs["samples"] = [invalid]
            with self.assertRaises(ValueError):
                self.plan()
        self.inputs["samples"] = [sample, sample]
        with self.assertRaises(ValueError):
            self.plan()

    def test_no_fresh_board_no_guessed_activity(self):
        for invalid in [dict(board(), slot=T - HOUR), dict(board(), seen=stamp(T + 101))]:
            self.inputs.update(board=invalid)
            with self.assertRaises(ValueError):
                self.plan()
        self.inputs.update(board=None)
        out = self.plan()
        self.assertIsNone(out["data_through"])
        self.assertIsNone(out["materials"][A]["overlap"])
        self.assertIsNone(out["materials"][A]["check_gold"])
        self.assertIsNone(out["materials"][A]["check_capital"])
        self.assertEqual(self.plan(mix=[A])["recommendations"][0]["items"], [A])
        self.inputs["samples"] = [observation(hit=True)]
        out = self.plan(base=search.document("Clear", []))
        question = next(r for r in out["markets"] if set(r["pair"]) == {A, E})
        self.assertIsNone(question["flow"])
        self.assertEqual(question["history"]["sized"], 1)

    def test_saved_interests_have_a_small_nonbinding_weight(self):
        original = self.plan()["materials"][A]["score"]
        out = self.plan(saved=[search.document("A", [(E, A)])] * 2)
        self.assertAlmostEqual(out["materials"][A]["score"], original + 0.25)
        self.inputs["watched"] = [A]
        self.assertEqual(out["materials"][A]["score"], self.plan()["materials"][A]["score"])
        self.assertFalse(out["recommendations"][0]["draft"]["pinned"])

    def test_capital_and_gold_are_checks_not_hard_limits(self):
        self.inputs.update(capital=0.01, gold=2)
        out = self.plan(prefer=[N])
        choice = out["recommendations"][0]
        self.assertIn(N, choice["items"])
        self.assertIn(N, choice["pressure"])
        self.assertIn(N, out["markets"][0]["pressure"])
        self.inputs.update(wallet={N: 3}, gold=100)
        out = self.plan(prefer=[N])
        self.assertFalse(out["materials"][N]["check_capital"])
        self.assertFalse(out["materials"][N]["check_gold"])

    def test_no_vaal_requirement_and_preference_across_new_categories(self):
        essence, emotion = "Perfect Essence of Battle", "Liquid Disgust"
        self.inputs.update(
            catalog={"Essences": [essence], "Delirium": [emotion]},
            selectors=ITEMS | {essence, emotion},
            fees={**FEES, essence: 30, emotion: 20},
        )
        for theme, item in [("essences", essence), ("emotions", emotion)]:
            draft = self.plan(include=[theme])["recommendations"][0]["draft"]
            self.assertEqual(
                planner.normalize(draft["pairs"]), planner.normalize(discovery.basket([item]))
            )
        result = self.plan(prefer=[emotion, essence])
        self.assertEqual(result["additions"][0]["item"], emotion)
        self.assertEqual(result["recommendations"][0]["items"][:2], [emotion, essence])
        self.assertIsNotNone(result["pooled"])

    def test_read_only_adapter_supersession(self):
        first = observation(hit=True)
        self.inputs.update(samples=[first])
        settings = SimpleNamespace(session="one")
        meta = dict(previous=8, notices=[], observations=[7], league="example", resources={})
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(themes, "context", return_value=(self.inputs, meta, {})),
            patch.object(search.Library, "load", return_value={}),
            patch.object(search.Library, "save", side_effect=AssertionError),
            patch.object(planner, "prepare", side_effect=AssertionError),
            patch.object(discovery, "now", return_value=datetime.fromisoformat(stamp(T + 10))),
            patch.object(discovery, "read", return_value={"last_processed_id": 8}) as load,
        ):
            out = seq.recommend(profile=Path(folder), settings=settings)
            self.assertIsNone(out["review"])
            self.assertNotEqual(out["recommendations"][0]["kind"], "continue")
            self.assertEqual(out["previous"], 8)
            self.assertIn("Gold unknown", " ".join(seq.summary(out)))
            self.assertEqual(list(Path(folder).iterdir()), [])
            load.return_value = {"last_processed_id": 9}
            with self.assertRaisesRegex(ValueError, "new scan"):
                seq.recommend(profile=Path(folder), settings=settings)
