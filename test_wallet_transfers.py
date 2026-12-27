"""Synthetic replay of transfer boundaries and timestamped lower bounds."""
from contextlib import closing
from copy import deepcopy
import json
import sqlite3
import unittest

import inventory_value as iv
from test_inventory_value import stamp, state


BOOK, ALLOY = "Expedition Logbook", "Adaptive Alloy"
X, C, D = "Exalted Orb", "Chaos Orb", "Divine Orb"


def view(t, bag, *, paired=False):
    return dict(state(t), panel="stash" if paired else None,
                bag=json.dumps(dict(stash=paired, counts=bag)))


def page(t, stash, bag, *held):
    return dict(panel="currency", held=list(held), paired_items=[], storage_revision=2,
                views={"currency": dict(at=stamp(t), stacks=stash, bag=bag)})


def blocked(t, stash, bag):
    at = stamp(t)
    names = sorted(stash.keys() | bag.keys())
    return dict(source="currency_partial", at=at, unidentified=True,
                stash={}, bag={}, blocked=names,
                coverage=dict(panel="currency_partial", partial_at=at, confirmed=[], deferred=names),
                visible=dict(stash=stash, bag=bag))


class Transfers(unittest.TestCase):
    def test_repeat_withdrawal_even_when_changed_panel_frame_is_missing(self):
        for name in (BOOK, ALLOY, "Exotic Coinage", "Greater Essence of Ice", X):
            for old in (0, 2):
                with self.subTest(name=name, old=old):
                    held = [] if name == X and old else [name]
                    wallet = {C: 4, **({name: old} if old else {})}
                    states, checks = [], []
                    for t in (1, 7):
                        stash = {name: 2, C: 4}
                        checks.append((t, None, {}, page(t, stash, {}, *held)))
                        states.extend([view(t, {}, paired=True), state(t+1), view(t+2, {name: 1})])
                        self.assertFalse(list(iv.replay(states, wallet, checks, live=True)))
                        carry = {name: 1}
                        checks.append((t+3, wallet, carry, page(t+3, {name: 1, C: 4}, carry, *held)))
                        states.extend([view(t+3, carry, paired=True), state(t+4), view(t+5, {})])
                        checks.append((t+6, None, {}, page(t+6, stash, {}, *held)))
                        for live in (True, False):
                            self.assertEqual(list(iv.replay(states, wallet, checks, live=live)), [])

    def test_held_check_keeps_actual_bag_pickup_once_and_settles_sibling(self):
        wallet = {C: 5}
        checks = [(1, None, {}, page(1, {C: 5, BOOK: 1}, {}, BOOK))]
        states = [view(1, {}, paired=True), view(2, {BOOK: 1}), view(3, {BOOK: 2, C: 2})]
        after = {C: 7}
        checks.extend([(4, after, {}, page(4, {C: 7, BOOK: 2}, {}, BOOK)),
                       (6, None, {}, page(6, {C: 7, BOOK: 2}, {}, BOOK))])
        states.extend([view(4, {}, paired=True), view(5, {BOOK: 1})])
        live = list(iv.replay(states, wallet, checks, live=True))
        self.assertEqual([(m["item"], m["delta"], m["t"], m["confirmed"]) for m in live],
                         [(C, 2, 3, 4), (BOOK, 1, 3, None)])
        self.assertEqual(iv.adjusted(after, live), {C: 7, BOOK: 1})
        self.assertEqual(list(iv.replay(states, wallet, checks, live=False)), live[:1])
        self.assertEqual(list(iv.replay([*states, dict(state(7), login=True)], wallet,
                                        checks, live=True)), live[:1])

    def test_unbooked_carried_item_does_not_hide_a_proven_empty_sibling(self):
        # No units of X in this measured stash. The held bag item has no
        # corresponding wallet entry. It cannot defeat the independent X split.
        wallet = {C: 12}
        checks = [(1, None, {BOOK: 1}, page(1, {C: 12, X: 0}, {BOOK: 1}, BOOK))]
        states = [view(1, {BOOK: 1}, paired=True), view(2, {X: 4, C: 1})]
        moves = list(iv.replay(states, wallet, checks, live=True))
        self.assertEqual([(m["item"], m["delta"]) for m in moves], [(X, 4)])
        checks.append((3, {C: 12, X: 4}, {}, page(3, {C: 12, X: 4}, {}, BOOK)))
        self.assertEqual(list(iv.replay(states, wallet, checks, live=False)),
                         [dict(moves[0], confirmed=3)])

    def test_hold_without_cached_views_and_interruption(self):
        for scope in (dict(panel="ritual", confirmed=[C]), dict(panel="currency", held=[X]),
                      dict(panel="currency", blocked=[X]), dict(panel="currency", deferred=[X])):
            first = [(1, None, {}, scope)]
            states = [view(1, {}, paired=True), view(2, {X: 1}), view(3, {X: 2})]
            inc = list(iv.replay(states, {X: 7}, first, live=True))
            self.assertEqual([(m["t"], m["delta"]) for m in inc], [(3, 1)])
            self.assertFalse(list(iv.replay(states[::2], {X: 7}, first, live=True)))


class MinimumAnchors(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(sqlite3.connect(":memory:")))
        self.db.execute("CREATE TABLE currency_checks(first_utc, confirmed_utc, coverage, bag)")

    def events(self, rows, start=1):
        return iv.anchors(self.db, rows, start, 100, [])[1]

    def test_unidentified_sibling_preserves_locations_only_until_clear(self):
        before, after = {D: 4, X: 16}, {D: 6, X: 20}
        a = blocked(10, {D: 4, X: 16}, {})
        b = blocked(20, {D: 6, X: 18}, {X: 2})
        rows = [(0, before, None), (11, before, a), (21, before, b)]
        original = deepcopy(rows)
        for prefix in (True, False):
            if not prefix:
                rows.append((32, after, dict(at=stamp(31), source="currency",
                             coverage=page(31, after, {}), stash=after, bag={D: 0, X: 0})))
            events = self.events(rows)
            for (t, w, bag, scope), (_, _, audit) in zip(events[:2], original[1:]):
                self.assertIsNone(bag)
                self.assertEqual(w, before)
                self.assertEqual(scope["visible_at"], t-1)
                self.assertEqual(scope["visible"], audit["visible"])
                self.assertFalse(iv.covered({D, X}, scope))
                self.assertFalse(scope["scoped_bag"])
                self.assertEqual(set(scope["blocked"]), {D, X})
            moves = list(iv.replay([view(23, {D: 2})], before, events, live=True))
            self.assertFalse(moves)
            self.assertEqual([(m["item"], m["delta"]) for m in iv.performance(rows, moves, {})],
                             [] if prefix else [(D, 2), (X, 4)])
        self.assertEqual(rows[:3], original)

    def test_fences_duplicates_prior_session_edits_future_and_intervening_check(self):
        self.db.execute("INSERT INTO currency_checks VALUES (?, ?, ?, ?)",
                        (stamp(15), stamp(17), json.dumps(page(15, {D: 4}, {})), "{}"))
        rows = [(t, {D: 4}, blocked(at, {D: 6}, {})) for t, at in
                ((3, 1), (6, 60), (8, 7), (9, 7), (13, 9), (16, 14), (18, 17))]
        rows.insert(4, (11, {D: 4}, None))
        self.assertEqual([s["visible_at"] for _, _, _, s in self.events(rows)
                          if s and "visible" in s], [7, 17])

    def test_bad_claim_does_not_become_a_minimum_or_destroy_siblings(self):
        audit = blocked(10, {X: 10, C: 4, D: 6, BOOK: 1}, {})
        audit.update(unidentified=False, stash={X: 10, C: 4}, bag={X: 2, C: 0},
                     blocked=[D, BOOK], ownership_conflicts=[BOOK])
        audit["coverage"].update(confirmed=[C], deferred=[D, BOOK])
        s = self.events([(11, {X: 16, C: 4}, audit)])[0][3]
        self.assertEqual(s["visible"], dict(stash={D: 6}, bag={}))
        self.assertIn(X, s["blocked"])
        self.assertEqual(s["confirmed"], [C])
        for bad in (dict(audit, unidentified=True), dict(audit, source="essence"),
                    dict(audit, partial_edit=True), dict(audit, unidentified=None),
                    dict(audit, bag=None), dict(audit, ownership_conflicts=True)):
            self.assertNotIn("visible", self.events([(11, {X: 16, C: 4}, bad)])[0][3])

    def test_unchanged_and_ledger_check_keep_only_current_nonconflicting_surface(self):
        for t in (5, 9, 15):
            sc = page(t, {X: 16, BOOK: 1}, {ALLOY: 1}, BOOK, ALLOY)
            sc.update(visible_at=123, visible={"stash": {ALLOY: 17}})
            if t == 5:
                audit = dict(source="currency", at=stamp(t), coverage=sc,
                             carried={ALLOY: 1}, stash={X: 16}, bag={X: 0})
                continue
            self.db.execute("INSERT INTO currency_checks VALUES (?, ?, ?, ?)",
                            (stamp(t), stamp(t+1 if t == 9 else t-1), json.dumps(sc), "{}"))
        events = self.events([(6, {X: 16}, audit)])
        self.assertEqual(events[0][3]["visible"], dict(stash={BOOK: 1}, bag={ALLOY: 1}))
        self.assertEqual(events[1][3]["visible"], dict(stash={BOOK: 1}, bag={}))
        self.assertNotIn("visible", events[2][3])
        self.assertNotIn("visible_at", events[2][3])
        self.assertEqual(audit["coverage"]["visible_at"], 123)
