"""Currency coverage on the board and the closed review. Synthetic timelines only."""
import json
import unittest
from copy import deepcopy

import monitor_data as md
import session_review as sr
from test_area_items import NAME, gain, state


def reading(a, b, n=1, **fields):
    bag = json.dumps(dict(stash=False, counts={NAME: n} if n else {}))
    return state(a, b, "East", wallet="visible", bag=bag, **fields)


def visit(start=0, end=300, n=1):
    return [reading(start, start + 10), state(start + 10, end - 1, "East"), reading(end - 1, end, n)]


class AreaCoverage(unittest.TestCase):
    def check_area(self, spans, moves=(), *, div=None, partial=True, settled=True, focus=300, elapsed=300):
        before = deepcopy((spans, moves))
        live = next(r for r in md.area_rows(spans, (), moves, (), True, settled=settled)
                    if r.area_code == "East")
        saved = next(r for r in sr.area_performance(spans, moves, settled=settled) if r["code"] == "East")
        expected = (div, partial, focus, elapsed, md.hourly(div, focus), md.hourly(div, elapsed))
        self.assertEqual((live.div, live.div_partial, live.focus, live.span,
                          live.rates()[1], live.rates(elapsed=True)[1]), expected)
        self.assertEqual(tuple(saved[k] for k in ("div", "partial", "focus", "elapsed",
                                                  "focused_rate", "elapsed_rate")), expected)
        self.assertEqual((spans, moves), before)

    def test_early_or_late_comparison_does_not_measure_the_remainder(self):
        east = visit(end=13) + [state(13, 300, "East"), state(300, 360, "West")]
        self.check_area(east)
        self.check_area(east, [gain(320, 1)])
        self.check_area([state(0, 287, "East")] + visit(start=287))

    def test_zero_depends_on_the_visit_not_unassigned_gains_elsewhere(self):
        spans = visit() + [state(300, 360, "West")]
        for moves in ([], [gain(300, 1)], [gain(320, 1)], [gain(150, 1, non_field=True)]):
            self.check_area(spans, moves, div=0, partial=False)
        self.check_area(spans, [gain(150, 1)])
        self.check_area(spans, settled=False)

    def test_every_revisit_needs_its_own_comparison(self):
        first = visit(end=120)
        again = visit(150, 300)
        for s in again:
            s["seed"] = "new"
        stop = state(120, 150)  # Brief hideout return still counts in the rate denominator.
        self.check_area(first + [stop] + again, [gain(125, 1)], div=0, partial=False)
        self.check_area(first + [stop, state(150, 300, "East")])
        self.check_area([state(0, 120, "East"), stop] + again)
        self.check_area([reading(0, 120), stop, reading(150, 300)])

    def test_gaps_and_invalid_comparisons_do_not_prove_zero(self):
        for change in (dict(seed="new"), dict(panel="vendor"), dict(unreliable=True),
                       dict(login=True), dict(entry=True), dict(wallet="unknown"),
                       dict(wallet="visible"), dict(scene="Another instance")):
            with self.subTest(change=change):
                spans = visit()
                spans[1].update(change)
                self.check_area(spans)
        self.check_area([reading(0, 10), state(10, 299, "East", focus="background"),
                         reading(299, 300)], focus=11)
        self.check_area([reading(0, 10), sr.gap(10, 40), state(40, 299, "East"),
                         reading(299, 300)], focus=270, elapsed=270)
        self.check_area([reading(0, 10), state(40, 299, "East"), reading(299, 300)],
                        focus=270, elapsed=270)
        self.check_area([reading(0, 10), reading(10, 300)])

    def test_missing_time_between_two_comparisons_is_not_a_known_departure(self):
        first = visit(end=120)
        last = visit(150, 300)
        self.check_area(first + [sr.gap(120, 150)] + last, focus=270, elapsed=270)
        self.check_area(first + [state(120, 150, "West")] + last,
                        focus=270, elapsed=270, div=0, partial=False)
        self.check_area(visit() + [sr.gap(300, 340), state(340, 360, "West")],
                        div=0, partial=False)

    def test_a_pending_frame_during_reopening_neither_proves_nor_erases_a_comparison(self):
        spans = [reading(0, 10), state(10, 295, "East"),
                 state(295, 299, "East", wallet="visible"), reading(299, 300)]
        self.check_area(spans, div=0, partial=False)
        spans[2]["bag_items"] = {NAME: 1}
        self.check_area(spans, div=0, partial=False)
        spans[2]["bag_items"] = {NAME: 2}
        self.check_area(spans)
        spans[2].pop("bag_items")
        spans[-1].pop("bag")
        self.check_area(spans)

    def test_unusable_bag_is_local_to_its_visit(self):
        for raw in ('{"stash": true, "counts": {}}', '{"counts": {}}', '{',
                    '{"stash": false, "counts": {"x": false}}'):
            with self.subTest(raw=raw):
                spans = visit()
                spans[-1]["bag"] = raw
                self.check_area(spans)
                self.check_area(visit() + [dict(spans[-1], code="West", a=300, b=310)],
                                div=0, partial=False)

    def test_flat_pair_cannot_hide_a_change_or_round_trip(self):
        spans = visit(end=60) + [state(60, 120, "East"), reading(120, 140, 2),
                                 state(140, 299, "East"), reading(299, 300)]
        self.check_area(spans)
        self.check_area(visit(n=2))
        self.check_area(visit(n=0))
        self.check_area([state(0, 300, "East")], [gain(40, -1, area="East")])

    def test_direct_change_and_partial_lower_bound_use_the_full_row_clock(self):
        move = gain(299, 1, area="East", confirmed=340)
        self.check_area(visit(n=2), [move, gain(320, 1)], div=.02, partial=False)
        self.check_area(visit(n=2), [move, gain(120, 1)], div=.02)
        self.check_area(visit(n=2), [dict(move, div=None)])
        self.check_area(visit(n=2), [dict(move, confirmed=None)], div=.02)
        self.check_area(visit(n=2), [move, gain(299, 2, item="Other", area="East", div=None)], div=.02)
        self.check_area(visit(n=2), [dict(move, provisional=True)], div=.02)
        self.check_area(visit(n=2), [move], div=.02, settled=False)
        self.check_area(visit(end=120, n=2) + [state(120, 300, "East")],
                        [dict(move, t=119)], div=.02)
        self.check_area(visit(n=0), [gain(299, -1, area="East")], div=0, partial=False)

    def test_shared_settlement_keeps_only_the_supported_units(self):
        allocation = [dict(area="East", scene="East", units=2), dict(area=None, scene=None, units=1)]
        move = gain(340, 3, allocation=allocation)
        spans = [state(0, 300, "East"), state(300, 360, "West")]
        self.check_area(spans, [move], div=.04)
        allocated = dict(move, allocation=[allocation[0], dict(area="West", scene="West", units=1)])
        self.check_area(spans, [allocated, gain(330, 1)], div=.04, partial=False)
        self.check_area(spans, [allocated, gain(340, 1, item="Other")], div=.04)


if __name__ == "__main__":
    unittest.main()
