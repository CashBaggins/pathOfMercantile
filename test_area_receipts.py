"""Synthetic consumer checks. No live data, capture, credentials or recordings."""
from contextlib import closing
from copy import deepcopy
import json
import sqlite3
import unittest
from unittest.mock import patch

import area_evidence as ae
import earnings_history as eh
import inventory_value as iv
from test_area_attribution import CLOSE, OPEN, project, visit
from test_area_flow import pair
from test_area_items import NAME, OTHER, anchor, gain, journey, point, show, stamp, tile
from test_area_splits import anchors
from test_gui_evidence import ITEM, move


def intervals(events, requested=()):
    return list(eh.wallet_intervals({}, dict(start=1, seen=200), events, requested))


def check(at, bag, stash):
    audit = dict(source="currency_partial", at=stamp(at), bag=bag, stash=stash,
                 coverage=dict(panel="currency_partial", confirmed=sorted(bag), partial_at=stamp(at)),
                 warnings=["Other slot unreadable"], unidentified=False)
    counts = {key: bag[key] + stash[key] for key in bag if bag[key] + stash[key]}
    return at, counts, audit, {}, "Inventory"


def boundary(at, item, *, covered=()):
    # The validator has resolved the attempted names and omitted invalid
    # splits. Keep this test independent of how a capture failed.
    scope = dict(panel="currency_partial", confirmed=list(covered), scoped_bag={}, blocked=[item])
    return at, {ITEM: 2, NAME: 10}, None, scope


class IntervalEvidence(unittest.TestCase):
    def test_absent_request_and_later_first_sighting_never_backdate_zero(self):
        events = [(1, {NAME: 11}, None, {}, "Reference"),
                  (3, {NAME: 11}, {}, {}, "Inventory")]
        self.assertEqual([x["asset"] for x in intervals(events, [OTHER])], [NAME])
        events += [(4, {OTHER: 4}, None, {}, "Edit"),
                   (5, {OTHER: 6}, {}, {}, "Inventory")]
        result = intervals(events, [OTHER])
        self.assertEqual([(x["asset"], x["start"], x["t"], x["delta"]) for x in result],
                         [(NAME, 1, 3, 0), (OTHER, 4, 5, 2)])
        self.assertFalse(any("bag" in x or "stash" in x for x in result))

    def test_validator_controls_totals_splits_and_ownership_clock(self):
        # Deliberately different from the raw audit. The consumer must
        # use the shared result, never reconstruct a pair from these fields.
        raw = dict(bag={NAME: 8}, stash={NAME: 9}, warnings=["hold"])
        events = [(0, {NAME: 3, OTHER: 4}, None, {}, "Reference"),
                  (3, {NAME: 5, OTHER: 4}, raw, {}, "Inventory"),
                  (4, {NAME: 5, OTHER: 6}, raw, {OTHER: 1}, "Inventory")]
        visible = {NAME, OTHER}
        evidence = [dict(observed=visible, blocked=set(), splits={}),
                    dict(observed={NAME}, blocked={OTHER}, splits={NAME: (0, 5)}),
                    dict(observed=visible, blocked=set(), splits={NAME: (1, 4)})]
        with patch.object(iv, "receipt_evidence", side_effect=evidence) as validator:
            result = intervals(events)
        self.assertEqual(validator.call_count, 3)
        first, second = [x for x in result if x["asset"] == NAME]
        self.assertEqual((first["bag"], first["stash"], first["delta"]), (0, 5, 2))
        self.assertEqual((second["bag"], second["stash"], second["delta"]), (1, 4, 0))
        other, = [x for x in result if x["asset"] == OTHER]
        self.assertEqual((other["start"], other["t"], other["delta"]), (0, 4, 1))
        self.assertTrue(other["crosses_start"])
        self.assertFalse("bag" in other or "stash" in other)

    def test_every_changed_split_survives_once_including_sparse_zeros(self):
        names = ["Exalted Orb", "Divine Orb", "Orb of Alchemy", "Regal Orb", "Chaos Orb",
                 "Orb of Annulment", "Vaal Orb", "Orb of Augmentation", "Orb of Transmutation"]
        empty = dict.fromkeys(names, 0)
        carried = {key: i for i, key in enumerate(names)}
        stored = {key: len(names) - i for i, key in enumerate(names)}
        events = [check(1, empty, empty), check(2, carried, stored),
                  check(3, empty, dict.fromkeys(names, len(names))), check(4, empty, empty)]
        original = deepcopy(events)
        obs = intervals(events, ["Absent"])
        self.assertEqual(events, original)
        self.assertEqual(len(obs), 3 * len(names))
        for name in names:
            rise, deposit, spend = (r for r in obs if r["asset"] == name)
            self.assertEqual((rise["bag"], rise["stash"]), (carried[name], stored[name]))
            self.assertEqual((rise["delta"], deposit["delta"], spend["delta"]), (len(names), 0, -len(names)))
            self.assertEqual((spend["balance"], spend["bag"], spend["stash"]), (0, 0, 0))

    def test_intervening_bad_split_preserves_sibling_and_last_observed_time(self):
        events = [check(t, {NAME: 0, OTHER: 0}, {NAME: t, OTHER: 10 + t}) for t in (1, 2, 3)]
        del events[1][2]["bag"][NAME]
        result = intervals(events)
        self.assertEqual([(r["start"], r["t"], r["delta"]) for r in result if r["asset"] == OTHER],
                         [(1, 2, 1), (2, 3, 1)])
        only, = [r for r in result if r["asset"] == NAME]
        self.assertEqual((only["start"], only["t"], only["delta"]), (1, 3, 2))
        events[1][2]["coverage"]["partial_at"] = stamp(1)
        self.assertEqual({(r["start"], r["t"]) for r in intervals(events)}, {(1, 3)})


class ComparisonBoundaries(unittest.TestCase):
    def test_failed_middle_never_recovers_previously_excluded_sighting(self):
        s = journey()
        point(s[1], 41, 2)
        start, end = anchor(1, 10), anchor(99, 12)
        steps = [tile(95, 10, 12)]
        for mid in (anchor(93, 10), boundary(93, NAME), boundary(93, NAME, covered=[OTHER])):
            with self.subTest(mid=mid):
                moves = [gain(99, 2)]
                actual, pending = show(s, moves, [start, mid, end], steps)
                self.assertEqual((actual, pending), (moves, []))
                self.assertEqual(show(s, [], [start, mid], steps), ([], []))
        # Legacy unchanged checks still bound a comparison even when
        # a different name is on the validated rejection list.
        mid = boundary(93, OTHER)
        mid[3]["held"] = [NAME]
        self.assertEqual(show(s, moves, [start, mid, end], steps), (moves, []))
        # An unrelated failed page has no say in this comparison.
        rows, _ = show(s, [gain(99, 2)], [start, boundary(93, OTHER), end], steps)
        self.assertEqual(rows[0]["area"], "East")

    def test_real_anchor_path_distinguishes_missing_failed_and_unrelated(self):
        states = journey()
        point(states[1], 41, 2)
        start = check(1, {NAME: 0}, {NAME: 10})[:3]
        end = check(99, {NAME: 0}, {NAME: 12})[:3]
        moves = [gain(99, 2)]
        for mode in ("unrelated", "bad_sum", "missing_side", "clock", "held"):
            with self.subTest(mode=mode):
                name = OTHER if mode == "unrelated" else NAME
                middle = check(93, {name: 0}, {name: 10})[:3]
                audit = middle[2]
                if mode == "bad_sum":
                    audit["stash"][name] += 1
                elif mode == "missing_side":
                    del audit["bag"][name]
                elif mode == "clock":
                    audit["coverage"]["partial_at"] = stamp(92)
                elif mode == "held":
                    audit["coverage"]["held"] = [name]
                checks = anchors(start, middle, end)
                actual, pending = show(states, moves, checks, [tile(95, 10, 12)])
                self.assertEqual(pending, [])
                if mode == "unrelated":
                    self.assertEqual(actual[0]["area"], "East")
                else:
                    self.assertIsNone(ae.opening_for(checks, 99, NAME))
                    self.assertEqual(actual, moves)

    def test_clean_siblings_keep_their_own_boundaries(self):
        s = journey()
        point(s[1], 41, 2)
        mid = boundary(93, OTHER, covered=[NAME])
        start, end = anchor(1, 10), anchor(99, 12)
        self.assertEqual(ae.bag_units(mid, NAME), 0)
        self.assertIsNone(ae.bag_units(mid, OTHER))
        rows, _ = show(s, [gain(99, 2)], [start, mid, end])
        self.assertIsNone(rows[0]["area"])
        # A genuinely fresh covered baseline restores the next excursion.
        checks = [anchor(0, 10), boundary(.5, NAME), start, end]
        self.assertEqual(show(s, [gain(99, 2)], checks)[0][0]["area"], "East")

    def test_no_crossing_in_legacy_or_multi_visit_projection(self):
        s = visit()
        s[4]["bag_items"] = {ITEM: 1}
        middle = boundary(7.5, ITEM)
        self.assertIsNone(project(s, anchors=[OPEN, middle, CLOSE])["area"])
        self.assertEqual(project(s, anchors=[OPEN, boundary(7.5, OTHER), CLOSE])["area"], "A")
        direct = move(t=4, area="A", scene="A", seen="A", confirmed=8.5)
        self.assertEqual(ae.classify(s, [direct], [OPEN, middle, CLOSE]), [direct])
        checks = [(0.5, {ITEM: 8}, {}, None), (15.5, {ITEM: 11}, {}, None)]
        m = move(t=15.5, confirmed=15.5, delta=3, div=0.75)
        first = ae.classify(pair(), [m], checks)
        self.assertEqual(len(first[0]["allocation"]), 2)
        checks.insert(1, boundary(14.5, ITEM))
        self.assertEqual(ae.classify(pair(), [m], checks), [m])

    def test_failed_check_cannot_lend_balance_to_unchanged_bag_only_anchor(self):
        s = visit()
        s[4]["bag_items"] = {ITEM: 1}
        checks = [boundary(.1, ITEM), (.5, None, {}, None), CLOSE]
        self.assertIsNone(project(s, anchors=checks)["area"])
        checks.insert(1, (.3, {ITEM: 2}, {}, None))
        self.assertEqual(project(s, anchors=checks)["area"], "A")

    def test_corrupting_exclusions_cannot_restore_an_older_wallet(self):
        # A later unchanged check has no wallet of its own. Damaging
        # the held list must not let either path reuse a pre-hold total.
        states = visit()
        states[4]["bag_items"] = {ITEM: 1}
        trip = journey()
        point(trip[1], 41, 2)
        first = {ITEM: 2, NAME: 10}
        receipts = [(.1, first, dict(bag={}, stash=first))]
        held = json.dumps(dict(panel="currency", held=[ITEM, NAME]))
        for coverage, fresh, usable in ((None, False, True), (held, False, False),
                                         ("{", False, False), ("{", True, True)):
            with self.subTest(coverage=coverage, fresh=fresh), closing(sqlite3.connect(":memory:")) as db:
                db.execute("CREATE TABLE currency_checks(first_utc,bag,coverage)")
                db.executemany("INSERT INTO currency_checks VALUES (?,?,?)",
                               [(stamp(.2), "{}", coverage), (stamp(.5), "{}", None)])
                reset = [(.3, first, dict(bag={}, stash=first))] if fresh else []
                seq = iv.anchors(db, receipts + reset, 0, 100, [])[1]
                actual = project(states, anchors=[*seq, CLOSE])
                rows, pending = show(trip, [gain(99, 2)], [*seq, anchor(99, 12)])
                self.assertEqual(actual["area"], "A" if usable else None)
                self.assertEqual(rows[0]["area"], "East" if usable else None)
                self.assertEqual(pending, [])
