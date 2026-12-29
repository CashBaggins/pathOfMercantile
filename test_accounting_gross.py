"""Synthetic wallet, bag and location comparisons. No live profile."""
from copy import deepcopy
from types import SimpleNamespace
import unittest

import area_evidence
import inventory_value as iv
import monitor_data as board
import session_review as review
from test_inventory_value import E, state
from test_wallet_transfers import view


FIELD, HOME, OTHER = "MapNorth", "HideoutBase", "Chaos Orb"


def bag(t, n, area=FIELD, **kw):
    return dict(state(t, n, area=area, **kw), kind="map" if area == FIELD else "hideout")


def held(t, n, *, stored=True, at=None):
    locations = dict(stash={E: n} if stored else {}, bag={} if stored else {E: n})
    return (t, None, None, dict(panel="currency_partial", blocked=[E], confirmed=[],
                               scoped_bag={}, visible_at=t if at is None else at, visible=locations))


class Gross(unittest.TestCase):
    def test_larger_fall_retracts_only_the_unsupported_rise(self):
        for opening in ({}, {E: 0}, {E: 1}):
            for series in ((2, 5, 0), (3, 6, 1), (7, 9, 13, 5, 6),
                           (8, 2, 8, 14, 3, 9, 6), (8, 10, 1, 7, 2, 7)):
                with self.subTest(opening=opening, series=series):
                    spans = [view(t, {E: n, OTHER: int(t >= 2)}) for t, n in enumerate(series, 1)]
                    original = deepcopy(spans)
                    receipt = (20, {E: 50, OTHER: 1}, {})
                    for live, checks in ((True, []), (True, [receipt]), (False, [receipt])):
                        moves = list(iv.replay(spans, opening, checks, live=live, first={20: {E}}))
                        self.assertEqual([(m["item"], m["delta"], m["t"]) for m in moves],
                                         [(OTHER, 1, 2)])
                        self.assertEqual(iv.adjusted(opening, moves).get(E, 0), opening.get(E, 0))
                    self.assertEqual(spans, original)

    def test_decline_with_recorded_stock_can_still_be_a_real_net_spend(self):
        spans = [bag(1, 2), bag(2, 5), bag(3, 1)]
        for observed in (False, True):
            checks = [(4, {E: 4}, {})] if observed else []
            move, = iv.replay(spans, {E: 5}, checks, live=True)
            self.assertEqual((move["delta"], move["area"], move["net_only"]), (-1, None, True))
            self.assertEqual(move["confirmed"], 4 if observed else None)
        self.assertFalse(list(iv.replay(spans, {}, [(4, {E: 42}, {})], live=False, first={4: {E}})))

    def test_recovery_is_measured_from_the_supported_count_not_the_low_or_peak(self):
        for series in ((7, 11, 1, 4, 10), (7, 0, 7, 10), (7, 10, 5, 8, 2, 10)):
            spans = [bag(t, n) for t, n in enumerate(series)]
            moves = list(iv.replay(spans, {}, [(12, {E: 40}, {})], live=False, first={12: {E}}))
            self.assertEqual([(m["t"], m["delta"]) for m in moves], [(len(series) - 1, 3)])

    def test_unobserved_gap_or_deposit_ends_only_the_current_comparison(self):
        first = [bag(1, 2), bag(2, 5)]
        reset = bag(3, 0, HOME, stash=True, panel="stash")
        for spans in (first, first + [reset, bag(4, 8), bag(5, 11), bag(6, 0)],
                      first + [bag(4, 8), bag(5, 11), bag(6, 0)]):
            for checks in ([], [(8, {E: 20}, {})]):
                moves = list(iv.replay(spans, {}, checks, live=True, first={8: {E}}))
                self.assertEqual([(m["t"], m["delta"]) for m in moves], [(2, 3)])
        for boundary in ([], [reset]):
            spans = [bag(0, 2), bag(1, 5), bag(2, 0), *boundary, bag(4, 0), bag(5, 3)]
            moves = list(iv.replay(spans, {}, [(8, {E: 20}, {})], live=False, first={8: {E}}))
            self.assertEqual([(m["t"], m["delta"]) for m in moves], [(5, 3)])

    def test_receipts_survive_later_reversal_and_wallet_gain_is_not_automatically_map_loot(self):
        spans = [bag(1, 2), bag(2, 5), bag(3, 0, HOME, stash=True),
                 bag(4, 5, HOME), bag(5, 1, HOME),
                 bag(7, 8), bag(8, 11), bag(9, 0)]
        checks = [(2.5, {E: 5}, {E: 5}), (5.5, {E: 1}, {E: 1}), (10, {E: 1}, {})]
        moves = list(iv.replay(spans, {E: 2}, checks, live=False))
        self.assertEqual([(m["t"], m["delta"], m["confirmed"]) for m in moves],
                         [(2, 3, 2.5), (5, -4, 5.5)])

        for opening in ({}, {E: 20}):
            close = {E: opening.get(E, 0) + 3}
            receipt = (10, close, {})
            moves = list(iv.replay(spans[-3:], opening, [receipt], live=False))
            ledger = iv.performance([(0, opening, None), receipt], moves, {})
            self.assertEqual([(m["delta"], m["area"], m["t"]) for m in ledger], [(3, None, 10)])

    def test_single_peak_books_only_observed_net_on_both_paths(self):
        for initial, middle, final in [(0, 10, 2), (20, 2, 18), (20, 2, 20)]:
            states = [bag(1, initial), bag(2, middle), bag(3, final), bag(4, 0, HOME, stash=True)]
            source = deepcopy(states)
            before, after = {E: initial}, {E: final}
            delta = final - initial
            anchors = [(0.9, before, before, None), (4.5, after, {}, None)]
            receipts = [(-1, before, None), (4.5, after, {})]
            for live in (True, False):
                moves = list(iv.replay(states, before, anchors[1:], live=live))
                self.assertEqual([m["delta"] for m in moves], [delta] if delta else [])
                prices = {E: 0.01}
                rows = review.partition_receipts(receipts, moves, 0, 5, prices)
                mark = dict(SessionID="run", rates=prices, ChangedAt=4.5, SessionEx=delta,
                            TotalEx=final, TotalDiv=final * 0.01, Priced=1, Held=1)
                b = board.Board(live=dict(id="run"), periods=dict(Session=board.Row("Session")))
                live_view = SimpleNamespace(receipts=receipts, movements=moves, mark=mark)
                self.assertEqual(board.attach_wallet(b, live_view, {}, 0, 5), rows)
                self.assertEqual(b.wallet["session_ex"], delta)
                located = area_evidence.classify(states, rows, anchors)
                self.assertFalse(any(m["area"] for m in located))
                self.assertIsNone(review.area_performance(states, located, settled=True)[0]["div"])
                if delta:
                    self.assertTrue(rows[0]["net_only"])
                    self.assertEqual(rows[0]["t"], 4.5)
                    self.assertAlmostEqual(area_evidence.summary(located)["gross"], max(0, delta) * 0.01)
            self.assertEqual(states, source)

    def test_provisional_round_trips_leave_independent_pickup_intact(self):
        states = [view(i, {E: n, OTHER: int(i >= 2)}) for i, n in enumerate([20, 2, 20, 2, 20])]
        for tail in ([], [view(5, {E: 22, OTHER: 1})]):
            moves = list(iv.replay(states + tail, {E: 20}, (), live=True))
            self.assertEqual([m["delta"] for m in moves if m["item"] == E], [2] if tail else [])
            self.assertEqual([(m["delta"], m["t"]) for m in moves if m["item"] == OTHER], [(1, 2)])
            self.assertTrue(all(m["confirmed"] is None for m in moves))
            self.assertEqual(iv.adjusted({E: 20}, moves), {E: 22 if tail else 20, OTHER: 1})

    def test_real_receipts_survive_even_if_only_one_name_was_checked(self):
        events = [(2.5, {E: 10}, None, dict(panel="currency_partial", confirmed=[E],
                                          scoped_bag={E: 10}, blocked=[OTHER])),
                  (5, {E: 2, OTHER: 1}, {}, None)]
        states = [bag(1, 0), dict(view(2, {E: 10, OTHER: 1}), code=FIELD, scene=FIELD),
                  bag(3, 10, HOME), bag(4, 2, HOME)]
        moves = list(iv.replay(states, {}, events, live=False))
        self.assertEqual([(m["delta"], m["area"], m["confirmed"]) for m in moves if m["item"] == E],
                         [(10, FIELD, 2.5), (-8, HOME, 5)])
        self.assertEqual([m["delta"] for m in moves if m["item"] == OTHER], [1])

    def test_corroborated_opposite_legs_and_competing_sources(self):
        for opening, a, b, c, first, last in (
                (0, 10, 10, 2, FIELD, HOME), (13, 8, 0, 2, HOME, FIELD)):
            end = a + c - b
            states = [bag(1, opening, first), bag(2, a, first),
                      bag(3, 0, HOME, panel="stash", stash=True),
                      bag(4, b, last), bag(5, c, last)]
            for live in (True, False):
                def replay(points, spans=states):
                    events = points if live else points + [(6, {E: end}, {}, None)]
                    return list(iv.replay(spans, {E: opening}, events, live=live))

                self.assertEqual([(m["delta"], m["area"]) for m in replay([held(3, a)])],
                                 [(a - opening, first), (c - b, last)])
                for uncertain in ([], [held(3, a, at=1)], [held(3, a, stored=False)],
                                  [held(3, a - 1)], [held(3, a), held(3.5, a + 1)]):
                    row, = replay(uncertain)
                    self.assertEqual((row["delta"], row["area"]), (end - opening, None))
                    self.assertTrue(row["net_only"])
                trade = states[:3] + [bag(3.5, None, HOME, panel="exchange")] + states[3:]
                self.assertTrue(replay([held(3, a)], trade)[0]["net_only"])

    def test_repeated_exchange_collections_are_one_wallet_change(self):
        # Card declines, inventory fills, a failed pickup, and a final trip.
        # Quotes, Done and the order balance never generate wallet events.
        amounts = [3, 14, 80, 80, 60, 0, 4]
        states = []
        for i, n in enumerate(amounts):
            states.extend([bag(2*i, n, HOME, panel="exchange"),
                           bag(2*i+1, 0, HOME, panel="stash", stash=True)])
        states.extend([bag(14, None, HOME, panel="exchange"), bag(15, 0, HOME, panel="stash")])
        delta = sum(amounts) - 41
        moves = list(iv.replay(states, {}, [(15.5, {E: delta}, {})], live=False))
        self.assertEqual(moves, [])
        rows = review.partition_receipts([(-1, {}, None), (15.5, {E: delta}, {})],
                                         moves, 0, 16, {E: 0.01})
        self.assertEqual([(m["delta"], m["area"]) for m in rows], [(200, None)])

    def test_trade_window_does_not_own_a_separate_map_gain(self):
        states = [bag(0, 0, HOME, panel="exchange"), bag(1, 0), bag(2, 1),
                  bag(3, 1, HOME, panel="vendor"), bag(4, 7, HOME, panel="exchange"),
                  bag(5, 0, HOME, panel="stash", stash=True)]
        events = [(5.5, {E: 7}, {})]
        moves = list(iv.replay(states, {}, events, live=False))
        rows = review.partition_receipts([(-1, {}, None), *events], moves, 0, 6, {E: 0.01})
        self.assertEqual([(m["delta"], m["area"]) for m in rows], [(1, FIELD), (6, None)])
        self.assertAlmostEqual(sum(m["div"] for m in rows), 0.07)
