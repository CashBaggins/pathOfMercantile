"""Closed historical reports choose evidence, never another ledger."""
import copy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import area_evidence
import area_recovery
from test_area_items import NAME, RATES, anchor, gain, journey, stamp, tile
from test_capture_history import pair, rows


def tab(serial, at, value, **overrides):
    event = pair(serial, value, name=NAME, area="Home", seed="Home-1",
                 utc=stamp(at), receipt=at + .1, panel_at_receipt="stash")
    return dict(event, **overrides)


class ReviewSources(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.states = journey()
        self.first = tab(1, 91, 10)
        self.pick = tab(2, 92, 12, opening="second")
        self.spend = tab(3, 96, 9, opening="third")
        self.ring = [tile(92, 10, 12), tile(96, 12, 9)]

    def display(self, raw, ring=()):
        moves = [gain(99, -1)]
        before = copy.deepcopy(moves)
        with patch.object(area_recovery, "recent_tabs", return_value=ring) as legacy:
            result = area_evidence.display(
                self.folder, "test", 0, self.states, moves, [anchor(1, 10), anchor(99, 9)],
                RATES, review_rows=raw,
            )
        self.assertEqual(moves, before)
        return result, legacy.called

    def test_rotation_repeated_delivery_and_unrelated_hold(self):
        # Every poll has a wallet hold and an unrelated quantity problem.
        # Two pickups followed by three units spent still settle to minus one.
        raw = rows(self.first, self.pick, self.pick, self.spend)
        before = copy.deepcopy(raw)
        expected, _ = self.display(None, self.ring)
        self.assertEqual([x["units"] for x in expected[1]], [2])
        for remaining in ([], self.ring[:1], self.ring, [tile(92, 10, 100)]):
            actual, used_ring = self.display(raw, remaining)
            self.assertFalse(used_ring)
            self.assertEqual(actual, expected)
        self.assertEqual(before, raw)

    def test_live_and_legacy_paths_do_not_run_reconstruction(self):
        with patch("capture_history.tab_steps", side_effect=AssertionError("unexpected replay")):
            ref, legacy = self.display(None, self.ring)
            self.assertTrue(legacy)
            for raw in ([], rows(dict(gap="other panel")), [dict(trace=None)]):
                self.assertEqual(self.display(raw, self.ring), (ref, True))

    def test_unsupported_step_is_not_replaced_by_diagnostic(self):
        for raw in (
            rows(self.first, self.pick, dict(gap="overrun"), self.spend),
            rows(self.first, self.pick, dict(self.spend, seed="foreign")),
            rows(self.first, self.pick, dict(self.spend, receipt=101)),
            rows(self.first, self.pick, dict(self.spend, shutdown=True)),
            rows(self.first, self.pick, dict(self.spend, tab_gap="lost")),
            rows(self.first, self.pick, dict(self.spend, receipt=95)),
            rows(self.first, self.pick, dict(self.spend, tab_v1={})),
            rows(self.first, self.pick, dict(self.spend, warning="cursor")),
            rows(self.first, self.pick, dict(self.spend, id="replacement/1")),
            rows(self.first, self.pick, tab(3, 96, None)),
            rows(self.first, self.pick, self.spend, tab(3, 96, 8)),
        ):
            with self.subTest(last=raw[-1]["trace"][:64]):
                (moves, extra), legacy = self.display(raw, self.ring)
                self.assertFalse(legacy)
                self.assertFalse(extra)
                self.assertFalse(moves[0].get("area_offset"))
