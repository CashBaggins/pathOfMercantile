"""Clock mutations on synthetic receipts. Only in-memory wallet and area evidence."""
from contextlib import closing
from copy import deepcopy
import json
import sqlite3
import unittest
from unittest.mock import patch

import area_evidence as ae
import earnings_history as eh
import inventory_value as iv
from test_area_items import NAME, OTHER, gain, journey, point, show, stamp
from test_area_receipts import check
from test_inventory_value import E, state


def partial(written, captured, amount=10, *, carried=0, name=NAME):
    _, wallet, audit = check(captured, {name: carried}, {name: amount - carried})[:3]
    return written, wallet, audit


def read(rows, start=0, db=None):
    with closing(sqlite3.connect(":memory:")) as memory:
        _, anchors = iv.anchors(db or memory, rows, start, 10000, [])
    ledger = [(*row, {}, "Inventory") for row in rows]
    series = list(eh.wallet_intervals({}, dict(start=start, seen=10000), ledger, [NAME, OTHER]))
    return anchors, series


class ReceiptTiming(unittest.TestCase):
    def test_bad_middle_cannot_reopen_area_or_refresh_the_ledger(self):
        states = journey()
        point(states[1], 41, 2)
        first, last = partial(1, 1), partial(99, 99, 12)
        moves = [gain(99, 2)]
        # Without any intervening comparison the field sightings would suffice.
        self.assertEqual(show(states, moves, read([first, last])[0])[0][0]["area"], "East")
        for clock, bag in ((0, 0), (1, 0), (1, 2), (93.000001, 0), (999, 0)):
            with self.subTest(captured=clock, bag=bag):
                rows = [first, partial(93, clock, carried=bag), last]
                original = deepcopy(rows)
                anchors, intervals = read(rows)
                self.assertIsNone(ae.opening_for(anchors, 99, NAME))
                self.assertEqual(show(states, moves, anchors), (moves, []))
                self.assertEqual([(x["start"], x["t"], x["delta"]) for x in intervals], [(1, 99, 2)])
                self.assertEqual(ae.opening_for(anchors, 100, NAME), anchors[-1])
                self.assertEqual(rows, original)

    def test_real_write_delay_and_repeated_absolute_instant(self):
        # Capture increased even though the previous write took minutes.
        rows = [partial(400, 5, 0), partial(800, 6, 3, carried=3)]
        duplicate = partial(850, 6, 3, carried=3)
        duplicate[2]["at"] = duplicate[2]["coverage"]["partial_at"] = "1969-12-31T18:00:06-06:00"
        rows.extend([duplicate, partial(900, 7, 3), partial(990, 8, 0)])
        anchors, intervals = read(rows)
        self.assertEqual([ae.bag_units(a, NAME) for a in anchors], [0, 3, None, 0, 0])
        self.assertEqual([(x["start"], x["t"], x["delta"]) for x in intervals],
                         [(400, 800, 3), (800, 900, 0), (900, 990, -3)])
        self.assertEqual([(m["t"], m["delta"]) for m in iv.performance(rows, [], {})],
                         [(800, 3), (990, -3)])

    def test_only_previously_covered_name_is_out_of_order(self):
        old = partial(3, 2, 0, name=OTHER)
        newer = partial(9, 8)
        _, wallet, audit = check(5, {NAME: 2, OTHER: 3}, {NAME: 9, OTHER: 0})[:3]
        for full in (False, True):
            with self.subTest(full=full):
                record = dict(at=5, stash=audit["stash"], bag=audit["bag"]) if full else audit
                rows = [old, newer, (11, wallet, record), partial(12, 10, 11)]
                anchors, series = read(rows, start=10)
                self.assertIsNone(anchors[0][2])
                self.assertEqual(anchors[0][3]["blocked"], [NAME])
                self.assertEqual(ae.bag_units(anchors[0], OTHER), 3)
                self.assertEqual([(r["asset"], r["start"], r["t"], r["delta"]) for r in series],
                                 [(OTHER, 3, 11, 3), (NAME, 9, 12, 1)])
                self.assertEqual([e[1] for e in anchors], [wallet, {NAME: 11}])

    def test_legacy_without_clock_and_late_copy_across_sessions(self):
        rows = [(3, {NAME: 10}, {}), partial(5, 4), partial(8, 4, 12), partial(9, 8, 12)]
        anchors, intervals = read(rows, start=6)
        self.assertEqual([ae.bag_units(a, NAME) for a in anchors], [None, 0])
        self.assertEqual([(r["start"], r["t"], r["delta"]) for r in intervals], [(5, 9, 2)])
        self.assertEqual([(m["t"], m["delta"]) for m in iv.performance(rows, [], {})], [(8, 2)])

    def test_future_whole_cannot_hide_an_actual_unchanged_check(self):
        at = stamp(18)
        bad = dict(at=at, bag={NAME: 1}, stash={NAME: 9}, carried={NAME: 1},
                   coverage=dict(panel="currency", views=dict(currency=dict(at=at))))
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE currency_checks(first_utc,bag)")
            db.execute("INSERT INTO currency_checks VALUES (?, '{}')", (at,))
            anchors, series = read([(1, {NAME: 10}, None), (8, {NAME: 10}, bad),
                                    partial(25, 20, 12)], db=db)
        self.assertEqual([a[0] for a in anchors], [1, 8, 18, 25])
        self.assertEqual([ae.bag_units(a, NAME) for a in anchors], [None, None, 0, 0])
        self.assertEqual([(x["start"], x["t"], x["delta"]) for x in series], [(1, 25, 2)])

    def test_replayed_confirmation_cannot_reverse_a_pickup_or_a_spend(self):
        for delta in (2, -2):
            for start in (0, 1):
                with self.subTest(delta=delta, start=start), closing(sqlite3.connect(":memory:")) as db:
                    states = [state(1, 3), state(2, 3 + delta)]
                    first = partial(0, 0, name=E)
                    close = partial(4, 4, 10 + delta, name=E)
                    rows = [first, close, deepcopy(close)]
                    between = {}
                    moves = iv.for_session(db, rows, states, start, 8, False, between=between)
                    self.assertEqual(between, {})
                    self.assertEqual([(m["t"], m["delta"]) for m in iv.performance(rows, moves, between)],
                                     [(2, delta)])

    def test_repeated_discovery_leaves_original_price_marks_and_opening_intact(self):
        for repeated in (4, 8):
            with self.subTest(repeated=repeated):
                audit = dict(at=stamp(4), opening={E: 5}, stash={E: 5}, bag={})

                def row(t, units, proof):
                    return dict(Timestamp=stamp(t), Event="Inventory", BalanceRead=json.dumps(proof),
                                ScanID="", ReferenceUTC="", TotalEx="", **{E: str(units)})

                history = [row(1, 0, {}), row(4, 5, audit), row(repeated, 5, audit),
                           row(9, 3, dict(at=stamp(9), stash={E: 3}, bag={}))]
                session = dict(id="sample", start=0, seen=10)

                def prices(*args, prices):
                    prices[E] = 1

                with patch.object(eh.sr, "fixed_prices", prices):
                    marks, receipts = eh.timeline(None, history, session, dict(earnings=[]))
                self.assertEqual([m.get("opening_ex") for m in marks], [None, 5, 0, 0])
                self.assertEqual([m.get("quantity_ex") for m in marks], [None, 0, 0, -2])
                self.assertEqual([(m["t"], m["delta"]) for m in iv.performance(
                    [r[:3] for r in receipts], [], {})], [(9, -2)])
                # The initial empty legacy row cannot establish a zero.
                interval, = eh.wallet_intervals({}, session, receipts, [E])
                self.assertEqual((interval["start"], interval["t"], interval["delta"]), (4, 9, -2))
