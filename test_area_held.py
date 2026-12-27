"""Offline held-currency visits. The optional Wallet proofs are consumer fixtures."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import area_evidence as ae
import session_review as sr
from test_area_items import NAME, anchor, gain, journey, point, show, state, tile


def held(t=96, visible=12, *, bag=None, **kw):
    scope = dict(panel="currency_partial", blocked=[NAME], confirmed=[], scoped_bag={},
                 visible_at=t - .1, visible=dict(stash={NAME: visible}, bag={} if bag is None else {NAME: bag}))
    scope.update(kw)
    return t, {NAME: 10}, None, scope


def route():
    states = journey()
    point(states[1], 42, 2)
    return states


def two_trips():
    states = route() + [state(100, 180, "West"), state(180, 200, panel="stash")]
    point(states[4], 102, 0)
    point(states[4], 130, 3)
    point(states[4], 132, 3)
    return states


class HeldTab(unittest.TestCase):
    def test_hold_is_not_a_split_and_estimate_is_replaced_once(self):
        states = route()
        checks = [anchor(1, 10), held(), held(97)]
        self.assertIsNone(ae.bag_units(checks[-1], NAME))
        self.assertIsNone(ae.opening_for(checks, 99, NAME))
        rows, pending = show(states, anchors=checks)
        self.assertFalse(rows)
        estimate, = pending
        self.assertTrue(estimate["provisional"])
        self.assertEqual((estimate["area"], estimate["delta"], estimate["confirmed"]), ("East", 2, None))
        self.assertEqual(ae.summary(rows, pending)["inferred_gross"], 0)
        before, = sr.area_performance(states, pending, settled=False)
        self.assertTrue(before["provisional"])
        events = [gain(99, 2)]
        checks.append(anchor(99, 12))
        original = deepcopy((events, checks))
        rows, pending = show(states, events, checks)
        self.assertEqual(original, (events, checks))
        self.assertFalse(pending)
        self.assertEqual(rows[0]["area"], "East")
        after, = sr.area_performance(states, rows, settled=True)
        self.assertNotIn("provisional", after)
        self.assertTrue(after["inferred"])
        for k in ("div", "focus", "focused_rate"):
            self.assertEqual(before[k], after[k])
        self.assertEqual(ae.summary(rows)["inferred_gross"], .04)

    def test_hold_requires_independent_tab_and_matching_bag_evidence(self):
        checks = [anchor(1, 10), held(), anchor(99, 12)]
        for states, samples in [(route(), []), (journey(), [tile(95, 10, 12)]),
                                (route(), [tile(95, 10, 11)]),
                                (route(), [tile(95, 10, 12, reason="digits")])]:
            moves = [gain(99, 2)]
            self.assertEqual(show(states, moves, checks, samples), (moves, []))
        for bad in (held(96, 11), held(96, 0), held(96, 12, invalid=True),
                    held(96, visible_at=1), held(96, visible_at=97),
                    held(96, None), held(96, bag=2)):
            self.assertFalse(show(route(), anchors=[checks[0], bad])[1])
        for bad in (held(97, visible_at=95.9), held(97, 13), held(96)):
            self.assertFalse(show(route(), anchors=[*checks[:2], bad])[1])

    def test_transfer_and_reversal_cannot_produce_or_keep_credit(self):
        states = route()
        visits = [anchor(1, 10), held()]
        for checks, samples in (
            ([anchor(1, 10, 2), held()], [tile(95, 8, 12)]),
            ([visits[0], held(3, 10, bag=2), held()], [tile(2, 10, 10), tile(95, 10, 12)]),
            (visits, [tile(2, 10, 8), tile(95, 8, 12)]),
            (visits, [tile(95, 10, 12), tile(98, 12, 10)]),
            (visits, [tile(95, 10, 12), tile(95, 10, 11)]),
            ([*visits, anchor(99, 10)], [tile(95, 10, 12)]),
            ([*visits, anchor(99, None)], [tile(95, 10, 12)]),
        ):
            self.assertEqual(show(states, anchors=checks, samples=samples), ([], []))
        for moves, end in (([gain(99, 1)], anchor(99, 11)), ([gain(99, 2)], anchor(99, 12, 2)),
                           ([gain(99, 2, non_field="exchange interval")], anchor(99, 12)),
                           ([gain(99, 2), gain(99, 2)], anchor(99, 12))):
            self.assertEqual(show(states, moves, [*visits, end]), (moves, []))

    def test_distinct_return_before_vendor_and_genuine_competitors(self):
        checks = [anchor(1, 10), held()]
        for change in (dict(login=True), dict(panel="exchange"), dict(panel="salvage"),
                       dict(panel="purchase"), dict(panel="merchant"), dict(focus="unobserved")):
            states = route()
            states[2].update(change)
            self.assertFalse(show(states, anchors=checks)[1])
        states = journey()
        states[1]["inventory_probe_v1"].pop()
        point(states[2], 81, 2)
        point(states[2], 82, 2)
        states[2:3] = [dict(states[2], b=83), state(83, 90, panel="vendor")]
        self.assertEqual(show(states, anchors=checks)[1][0]["area"], "East")
        states[2].update(panel="vendor")
        self.assertFalse(show(states, anchors=checks)[1])
        # A hidden slot on another page never supplies positive evidence.
        states = route()
        point(states[0], 3, 2)
        self.assertFalse(show(states, anchors=checks)[1])

    def test_timed_and_direct_parts_reserved_before_splitting_residual(self):
        states = two_trips()
        checks = [anchor(1, 10), held(), held(195, 15), anchor(199, 16)]
        samples = [tile(95, 10, 12), tile(193, 12, 15)]
        moves = [gain(133, 1, seen="West", confirmed=199),
                 gain(140, 2, seen="West", area="West", scene="West", confirmed=199), gain(199, 3)]
        original = deepcopy(moves)
        out, pending = show(states, moves, checks, samples)
        self.assertFalse(pending)
        self.assertEqual(moves, original)
        self.assertEqual(out[1], original[1])
        self.assertEqual([(m["area"], m["delta"]) for m in ae.area_parts(out)],
                         [("West", 1), ("West", 2), ("East", 2), (None, 1)])
        for x, y in zip(out, original):
            for k in ("confirmed", "t", "delta", "div", "seen"):
                self.assertEqual(x[k], y[k])
        residual = list(ae.area_parts(out))[-1]
        self.assertEqual((residual["basis"], residual["observed_at"]), ("Unresolved residual", 199))
        self.assertNotIn("tab_at", residual)
        self.assertAlmostEqual(ae.summary(out)["gross"], .02)
        self.assertAlmostEqual(sum(m["div"] for m in ae.area_parts(out)), .12)
        for bad in (dict(seen="Another"), dict(confirmed=145), dict(delta=-1)):
            altered = [dict(moves[0], **bad), *moves[1:]]
            self.assertEqual(show(states, altered, checks, samples), (altered, []))

    def test_multiple_deposits_and_later_unsettled_bag(self):
        states = two_trips()
        checks = [anchor(1, 10), held(), held(195, 15)]
        steps = [tile(95, 10, 12), tile(193, 12, 15)]
        out, pending = show(states, [gain(199, 5)], [*checks, anchor(199, 15)], steps)
        self.assertFalse(pending)
        east, west = ae.area_parts(out)
        self.assertEqual([(m["area"], m["delta"]) for m in (east, west)], [("East", 2), ("West", 3)])
        self.assertEqual([(m["observed_at"], m["tab_at"], m["t"], m["confirmed"]) for m in (east, west)],
                         [(40, 95, 199, 199), (130, 193, 199, 199)])
        later = [gain(133, 3, seen="West", confirmed=None)]
        for anchors, samples in ((checks[:2], steps[:1]), (checks, steps)):
            projected, pending = show(states, later, anchors, samples)
            self.assertEqual([(m["area"], m["delta"]) for m in pending], [("East", 2)])
            self.assertEqual(len(projected), 1)
            self.assertEqual(projected[0]["delta"], 3)
        self.assertTrue(projected[0]["provisional"])
        self.assertEqual(projected[0]["area"], "West")

    def test_failed_check_does_not_erase_next_valid_window(self):
        states = two_trips()
        bad = held()
        del bad[3]["visible"]
        checks = [anchor(1, 10), bad, anchor(99, 12), (195, {NAME: 12}, None, held(195, 15)[3])]
        out, pending = show(states, [gain(99, 2)], checks, [tile(95, 10, 12), tile(193, 12, 15)])
        self.assertIsNone(out[0]["area"])
        self.assertEqual([(p["area"], p["delta"]) for p in pending], [("West", 3)])

    def test_earlier_missing_poll_needs_reobserved_opening_and_clear_bag(self):
        states = route()
        states[:1] = [state(0, 1), state(1, 2, focus="background"), state(2, 3, panel="stash"),
                      state(3, 5, bag=json.dumps(dict(stash=False, counts={})), wallet="visible")]
        visits = [anchor(.5, 10), held(2.9, 10), held()]
        sparse = [tile(1.5, 10, 10), tile(95, 10, 12)]
        native = [tile(2.7, 10, 10), tile(95, 10, 12)]
        with patch("area_items._paired", return_value=native):
            self.assertEqual(show(states, anchors=visits, samples=sparse)[1][0]["delta"], 2)
            for conflict in (tile(2.5, 10, 9), tile(2.5, 10, 10, origin=[1, 3]),
                             tile(2.7, 10, 11), tile(94, 10, 10, reason="held")):
                self.assertFalse(show(states, anchors=visits, samples=[*sparse, conflict])[1])
            states[3].pop("bag")
            self.assertFalse(show(states, anchors=visits, samples=sparse)[1])

    def test_sparse_tab_prefix_and_independent_last_position(self):
        # A compressed stream omits repeated equal counts. Absence of a
        # change before a hold agrees only with the actual opening.
        checks = [anchor(.5, 10), held(3, 10), held()]
        self.assertEqual(len(show(route(), anchors=checks)[1]), 1)
        checks[1] = held(3, 11)
        self.assertFalse(show(route(), anchors=checks)[1])

    def test_deposit_with_uncertain_origin_leaves_later_independent_stack_eligible(self):
        # First stack could have come from either map. The exact slot is
        # empty in the same observation as its matching tab increase.
        states = [state(0, 2), state(2, 4, "West"), state(4, 5), state(5, 80, "East"),
                  state(80, 90), state(90, 100, panel="stash"), state(100, 180, "East"),
                  state(180, 200, panel="stash")]
        point(states[2], 4.5, 0)
        point(states[4], 81, 2)
        point(states[4], 82, 2)
        point(states[5], 95, 0, tag="inventory_v1", panel="currency", guard="Reading")
        point(states[6], 102, 0, index=2)
        point(states[6], 130, 1, index=2)
        point(states[6], 132, 1, index=2)
        checks = [anchor(1, 10), held(), held(195, 13)]
        steps = [tile(95, 10, 12), tile(193, 12, 13)]

        def replay(path, observations=steps, *, settled=False):
            with patch("area_items._paired", return_value=observations):
                if settled:
                    return show(path, [gain(199, 3)], [*checks, anchor(199, 13)], [])
                return show(path, anchors=checks, samples=[])

        self.assertEqual([(m["delta"], m["observed_at"]) for m in replay(states)[1]], [(1, 130)])
        out, pending = replay(states, settled=True)
        self.assertFalse(pending)
        self.assertEqual([(m["area"], m["delta"]) for m in ae.area_parts(out)], [("East", 1), (None, 2)])
        for change in ("obscured", "same stack", "wrong instant", "no fresh vacancy", "stale vacancy", "prior count"):
            variant = deepcopy(states)
            variant[5].pop("inventory_v1")
            point(variant[5], 94 if change == "wrong instant" else 95, 2 if change == "same stack" else 0,
                  index=3 if change == "obscured" else 1, tag="inventory_v1", panel="currency", guard="Reading")
            if change in ("no fresh vacancy", "stale vacancy"):
                variant[6]["inventory_probe_v1"].pop(0)
            if change == "stale vacancy":
                point(variant[3], 79, 0, index=2)
            if change == "prior count":
                variant[4].pop("inventory_probe_v1")
                point(variant[4], 81, 3)
                point(variant[4], 82, 3)
            with self.subTest(change=change):
                self.assertEqual(replay(variant), ([], []))
                self.assertEqual(replay(variant, settled=True), ([gain(199, 3)], []))
