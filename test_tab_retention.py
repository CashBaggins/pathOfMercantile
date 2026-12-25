"""Durable observations use the original capture clock and reader."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import area_evidence as ae
import area_items as ai
import area_recovery as ar
from test_area_items import NAME, RATES, anchor, gain, journey, stamp, tile


def retained(at, old, value, **changes):
    return dict(
        tile(at, old, value)[1],
        id=f"poll/{at}",
        utc=stamp(at),
        session="s",
        receipt=at + 0.2,
        **changes,
    )


class RetainedTabs(unittest.TestCase):
    def report(self, ring, retained):
        with TemporaryDirectory() as folder, patch.object(ar, "recent_tabs", return_value=ring):
            return ae.display(
                Path(folder),
                "s",
                0,
                journey(),
                [gain(99, -1)],
                [anchor(1, 10), anchor(99, 9)],
                RATES,
                retained_tabs=retained,
            )

    def test_partial_and_overlapping_delivery(self):
        old = [tile(92, 10, 12), tile(96, 12, 9)]
        all_rows = [retained(92, 10, 12), retained(96, 12, 9)]
        ref = self.report(old, [])
        self.assertEqual(ref[0][0]["area_offset"], 3)
        self.assertEqual([p["units"] for p in ref[1]], [2])
        for ring, records in [
            ([], all_rows),
            (old, all_rows * 2),
            (old[1:], all_rows[:1]),
            (old[:1], all_rows[1:]),
            ([], list(reversed(all_rows))),
        ]:
            self.assertEqual(self.report(ring, records), ref)
        self.assertFalse(self.report(old[1:], [])[1])
        self.assertFalse(self.report([], all_rows[:1])[1])

    def test_reject_unavailable_and_conflicting_evidence(self):
        first = retained(92, 10, 12)
        end = retained(96, 12, 9)
        for bad in [
            dict(receipt=101),
            dict(receipt=95),
            dict(session="other"),
            dict(held=True),
            dict(gap=True),
            dict(paired=False),
            dict(source="bag"),
            dict(utc=stamp(102)),
            dict(previous=[NAME, 11, None]),
            dict(id=""),
            dict(utc="2020-01-01"),
        ]:
            self.assertFalse(self.report([], [first, dict(end, **bad)])[1], bad)
        self.assertFalse(self.report([], [first, end, dict(first, value=11)])[1])
        self.assertFalse(self.report([tile(92, 10, 11)], [first, end])[1])
        self.assertFalse(self.report([], [first, dict(end, reader="other")])[1])

    def test_gap_without_count_interrupts_only_its_own_item(self):
        rows = [retained(92, 10, 12), retained(96, 12, 9)]
        gap = dict(retained(94, 12, 12), gap=True)
        del gap["value"]
        self.assertFalse(self.report([], rows + [gap])[1])
        other = dict(gap, item="Other", origin=[4, 4])
        self.assertEqual(self.report([], rows + [other]), self.report([], rows))
        self.assertFalse(self.report([], rows + [retained(94, 12, 12, previous=["Other", 12, None])])[1])

    def test_rotated_native_prefix_does_not_displace_durable_first_step(self):
        def level(n):
            return ("inventory_v1/original", (1, 2), n, None)

        paired = {10: level(7), 20: level(8), 30: level(10)}
        late = {30: ("native", (1, 2), 10, [NAME, 8, None])}
        series = ai._series(late, paired, 1, 40, 7)
        self.assertEqual(list(series), [10, 20, 30])
        self.assertEqual(series[20], paired[20])
        self.assertEqual(series[30][3], [NAME, 8, None])
        self.assertFalse(ai._series({30: level(11)}, paired, 1, 40, 7))
