"""Synthetic coverage checks shared by the teleprompter and session review."""
from copy import deepcopy
import unittest

import monitor_data as md
import session_review as sr
from test_area_coverage import reading, visit
from test_area_items import NAME, OTHER, gain, point, stamp, state


def field(end=2):
    return [reading(0, 20, 2), state(20, 90, "East"),
            state(90, 110, "East", wallet="visible"), state(110, 200, "East"),
            reading(200, 218, end)]


class AreaCounterevidence(unittest.TestCase):
    def check(self, spans, moves=(), *, value=0., partial=False, seconds=218, area="East"):
        original = deepcopy((spans, moves))
        board = next(r for r in md.area_rows(spans, [], moves, [], True) if r.area_code == area)
        review = next(r for r in sr.area_performance(spans, moves, settled=True) if r["code"] == area)
        rate = None if value is None else value * 3600 / seconds
        self.assertEqual((board.div, board.div_partial, board.rates()[1], board.rates(True)[1]),
                         (value, partial, rate, rate))
        self.assertEqual((review["div"], review["partial"], review["focused_rate"], review["elapsed_rate"]),
                         (value, partial, rate, rate))
        self.assertEqual((spans, moves), original)

    def test_accepted_points_can_disprove_zero_but_never_add_income(self):
        for tag in ("inventory_v1", "inventory_probe_v1"):
            with self.subTest(tag=tag):
                spans = field()
                point(spans[2], 91, 2, tag=tag)
                self.check(spans)
                point(spans[2], 100, 3, tag=tag)
                self.check(spans, value=None, partial=True)
                point(spans[2], 101, 3, tag=tag)
                self.check(spans, value=None, partial=True)

    def test_untrusted_or_ambiguous_cells_do_not_veto(self):
        for tag in ("inventory_v1", "inventory_probe_v1"):
            for fields in (dict(held=True), dict(seed="elsewhere"), dict(receipt=130)):
                with self.subTest(tag=tag, fields=fields):
                    spans = field()
                    point(spans[2], 91, 4, tag=tag, **fields)
                    self.check(spans)
            spans = field()
            frame = point(spans[2], 97, 4, tag=tag)
            frame["candidates"] = [frame["items"].pop()]
            frame["mask"] = frame["mask"][:1] + "!" + frame["mask"][2:]
            self.check(spans)
            point(spans[2], 103, 3, tag=tag)
            point(spans[2], 103, 4, tag=tag)  # Conflicting payloads with the same ID.
            self.check(spans)

    def test_legacy_cells_are_lower_bounds_and_never_summed_across_frames(self):
        spans = field()
        cell = dict(row=1, column=2, quantity=2, item=NAME, icon_score=.98)
        frames = spans[3]["bag_cells"] = [
            dict(utc=stamp(t), cursor_filtered=True, items=[dict(cell)]) for t in (109.8, 109.9)
        ]
        self.check(spans)
        frames[1]["items"][0]["quantity"] = 3
        self.check(spans, value=None, partial=True)

    def test_delayed_evidence_uses_capture_time_and_the_bag_at_that_time(self):
        spans = field(end=1)
        moves = [gain(200, -1, area="East", confirmed=281)]
        # A stack of two before spending one agrees with the earlier bag,
        # even when the observation arrives after spending.
        point(spans[-1], 199.9, 2, receipt=200.1)
        self.check(spans, moves)
        point(spans[-1], 201, 2)
        self.check(spans, moves, value=None, partial=True)

    def test_counterevidence_on_revisit_stays_local(self):
        west = [dict(s, code="West", scene="West") for s in visit(218, 338)]
        again = [dict(s, seed="next") for s in visit(338, 438)]
        spans = field() + west + again
        self.check(spans, seconds=318)
        point(again[1], 390, 1, item="New stack")
        self.check(spans, seconds=318, value=None, partial=True)
        self.check(spans, seconds=120, area="West")

    def test_direct_gain_and_residual_use_the_confirmation_not_just_first_sight(self):
        spans = field(end=3) + [state(218, 300)]
        point(spans[2], 100, 3)
        direct = gain(200, 1, area="East", confirmed=281)
        for other_time in (281, 282):
            with self.subTest(other_time=other_time):
                amounts = {NAME: 3, OTHER: int(other_time == 281)}
                receipts = [(0, {NAME: 2}, {}), (281, amounts, {}), (282, {NAME: 3, OTHER: 1}, {})]
                rows = sr.partition_receipts(receipts, [direct], 0, 300, {NAME: .003, OTHER: .4})
                self.assertEqual([(m["t"], m["confirmed"]) for m in rows], [(200, 281), (other_time, other_time)])
                self.check(spans, rows, value=.003, partial=other_time == 281)

    def test_shared_receipt_does_not_require_identical_observation_times(self):
        spans = field(end=3) + [state(218, 300)] + visit(300, 400)
        direct = gain(200, 1, area="East", confirmed=281)
        other = gain(254, 1, item=OTHER, confirmed=281)
        self.check(spans, [direct, other], value=.02, seconds=318, partial=True)
        for changes in (dict(confirmed=282), dict(non_field=True), dict(delta=-1, div=-.02), dict(area_offset=True)):
            self.check(spans, [direct, dict(other, **changes)], value=.02, seconds=318)
