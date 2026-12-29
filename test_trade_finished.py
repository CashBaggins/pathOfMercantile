"""Offline manual completion. No keyboard, order, ledger or journal writer."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from unittest import TestCase
from unittest.mock import patch

import desk_progress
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
