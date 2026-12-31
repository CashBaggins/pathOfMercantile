"""A partial discovery has real sizing progress, never a focused result."""
import unittest

import desk_poll
import scan_desk
import test_desk_poll


class Counts(unittest.TestCase):
    def setUp(self):
        sample = test_desk_poll.Share("test_local_miss_is_neither_lost_progress_nor_fresh_authority")
        sample.setUp()
        self.addCleanup(sample.doCleanups)
        sample.calculation()
        self.sample = sample
        self.desk = scan_desk.Desk(sample.state["session"])
        self.desk.journal_at = float("inf")

    def check(self, *, run=None, **updates):
        sample = self.sample
        done = dict(sample.receipt, status="incomplete", processed=8, expected=9)
        done.update(updates)
        inputs = desk_poll.Inputs(dict(sample.state, **(run or {})), done, {})
        self.desk.poll(sample.home, sample.share, {}, None, None, False, inputs=inputs)
        self.assertIsNone(self.desk.start())
        self.assertIsNone(self.desk.request)
        return self.desk.calculation

    def test_partial_work_and_terminal_exclusions(self):
        active = self.check()
        self.assertTrue(active)
        self.assertIn("150/371", self.desk.progress)
        self.assertIn("OCR 8/9", self.desk.note)
        self.assertNotIn("History only", self.desk.note)
        self.assertIs(active, self.check())
        for fields in (dict(status="recovered"), dict(run={"handoff": {"boundary": 5}}),
                       dict(service="old"), dict(session="old"), dict(processed=0),
                       dict(run={"phase": "aborted"}), dict(processed=10)):
            with self.subTest(fields=fields):
                self.assertIsNone(self.check(**fields))
        self.desk.active = {"mode": "refresh"}
        self.assertIsNone(self.check())
        self.assertIn("History only", self.desk.note)
        self.assertTrue(self.check(status="complete", processed=9))
