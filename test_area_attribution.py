"""Offline area accounting. No desktop, observer or live profile required."""
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image, PngImagePlugin

import area_evidence as ae
import area_recovery
import inventory_value as iv
import monitor_data as md
from currency_status import CurrencyFeed
from test_gui_evidence import span, move, bag, ITEM


def home(t, **kwargs):
    return span(t, "Home", kind="hideout", **kwargs)


def visit():
    return [
        home(0, panel="stash"),
        home(1, focus="background", wallet="unknown"),
        home(2, bag=bag()),
        span(3, entry=True),
        span(4),
        home(5, entry=True),
        home(6, panel="vendor"),
        home(7, panel="stash"),
        home(8, panel="stash"),
    ]


OPEN = (0.5, {ITEM: 2}, {}, None)
CLOSE = (8.5, {ITEM: 3}, {}, None)


def project(states, *, anchors=(OPEN, CLOSE), recovery=None, movement=None):
    return ae.classify(states, [movement or move(t=8.5, confirmed=8.5)], anchors, recovery=recovery)[0]


class Attribution(unittest.TestCase):
    def test_delayed_check_after_focus_return_and_vendor_is_location_only(self):
        states = visit()
        iv.add_context(states[4], json.dumps(dict(bag_items={ITEM: 1}, seed=99)))
        before = move(t=8.5, confirmed=8.5)
        result = project(states, movement=before)
        self.assertTrue(result["inferred"])
        self.assertEqual((result["area"], result["observed_at"]), ("A", 4))
        self.assertIsNone(before["area"])
        for field in ("t", "confirmed", "div", "delta", "item"):
            self.assertEqual(result[field], before[field])
        self.assertEqual(ae.summary([result])["inferred_gross"], 0.31)
        # A different increase seen on the same check has no such evidence.
        other = project(states, movement=dict(before, item="Other", div=0.01))
        self.assertIsNone(other["area"])
        # The rate column requires at least one minute of focus.
        timed = [dict(s, a=s["a"] * 75, b=s["b"] * 75) for s in states]
        (row,) = md.area_rows(timed, [], [result, other], [], False)
        self.assertEqual(row.focus, 150)
        self.assertEqual((row.div, row.div_estimated, row.div_partial), (0.31, True, True))
        self.assertAlmostEqual(row.rates()[1], 0.31 * 3600 / 150)

    def test_hub_focus_break_requires_clean_baseline_and_field_evidence(self):
        states = visit()
        self.assertIsNone(project(states)["area"])
        states[6]["panel"] = None
        self.assertIsNone(project(states)["area"])
        states[4]["bag_items"] = {ITEM: 1}
        for i, change in (
            (1, dict(focus="unobserved")),
            (1, dict(kind="map")),
            (2, dict(bag=None)),
            (2, dict(bag=bag(1))),
            (2, dict(panel="exchange")),
            (2, dict(panel="vendor")),
            (2, dict(bag=None, bag_items={ITEM: 1})),
            (3, dict(focus="background")),
            (3, dict(unreliable=True)),
            (3, dict(code="B")),
            (4, dict(seed=123)),
            (4, dict(entry=True)),
            (4, dict(a=4.3)),
            (4, dict(bag_items={ITEM: 2})),
            (5, dict(login=True)),
            (6, dict(panel="exchange")),
        ):
            with self.subTest(change=change):
                altered = list(states)
                altered[i] = dict(states[i], **change)
                self.assertIsNone(project(altered)["area"])
        # A clean full comparison on return is also valid before a vendor opens.
        del states[4]["bag_items"]
        states[5]["bag"] = bag(1)
        self.assertEqual(project(states)["basis"], "return inventory")

    def test_transfer_is_not_income_or_an_additional_sighting(self):
        states = visit()
        states[4]["bag_items"] = {ITEM: 1}
        receipts = [(0.5, {ITEM: 2}, None), (8.5, {ITEM: 2}, dict(stash={ITEM: 2}, bag={}))]
        self.assertFalse(iv.performance(receipts, [], {}))
        for middle in ((1.5, None, None, None), (1.5, None, {}, dict(panel="currency", held=[ITEM]))):
            self.assertIsNone(project(states, anchors=(OPEN, middle, CLOSE))["area"])
        self.assertIsNone(project(states, anchors=(CLOSE,))["area"])
        self.assertIsNone(project(states, movement=move(t=8.5, confirmed=None))["area"])
        self.assertIsNone(project(states, movement=move(t=8.5, confirmed=8.5, delta=-1))["area"])

    def test_exchange_separate_from_genuinely_unplaced_and_direct(self):
        states = [home(0), home(1, panel="exchange", bag=bag(10)), home(2, panel="stash")]
        anchors = [(0, {}, {}, None), (0.2, None, {}, dict(panel="essence", confirmed=["Other"]))]
        rows = ae.classify(
            states, [move(t=2, confirmed=2), move(t=2, confirmed=2, item="Unknown")], anchors
        )
        self.assertEqual(rows[0]["non_field"], "exchange interval")
        self.assertNotIn("non_field", rows[1])
        totals = ae.summary(rows + [move(area="A", scene="Map")])
        self.assertEqual((totals["hub"], totals["hub_gross"]), (1, 0.31))
        self.assertEqual((totals["direct"], totals["direct_gross"]), (1, 0.31))
        self.assertEqual((totals["increases"], totals["gross"]), (1, 0.31))
        states[0] = span(0)
        self.assertNotIn("non_field", ae.classify(states, [move(t=2, confirmed=2)], anchors)[0])

    def test_direct_change_requires_continuity(self):
        self.assertFalse(
            list(
                ae.observations(
                    [span(0, bag=bag()), span(1, wallet="hidden"), span(2, seed=102, bag=bag())]
                )
            )
        )
        for kwargs in ({}, dict(unreliable=True), dict(seed=101), dict(entry=True)):
            states = [span(0, bag=bag()), span(1, bag=bag(1), **kwargs)]
            (event,) = iv.replay(states, {ITEM: 2}, [(2, {ITEM: 3}, {})], live=False)
            self.assertEqual(event["area"], None if kwargs else "A")
            self.assertEqual(event["delta"], 1)


class PointAttribution(unittest.TestCase):
    def test_capture_interface_through_inventory_close(self):
        buf = bytearray(CurrencyFeed.SIZE)
        writer = CurrencyFeed("test", buffer=buf)
        reader = CurrencyFeed("test", buffer=buf)
        states = self.transient()
        tick = states[5]
        frame = tick.pop("bag_cells")[0]
        with patch("currency_status.time.monotonic") as clock:
            clock.return_value = 4
            self.assertFalse(reader.take_cells(99))
            clock.return_value = 4.4
            writer.publish(None, "Bag unclear", None, cells=dict(frame, t=4.4))
            clock.return_value = 4.8
            writer.publish(None, "Watching", None)
            iv.add_context(tick, json.dumps(dict(seed=99, bag_cells=reader.take_cells(99))))
            self.assertFalse(reader.take_cells(99))
        result = project(states)
        self.assertEqual((result["basis"], result["observed_at"]), ("field cell", 4.4))

    @staticmethod
    def transient(*, t=4.4, cell=None, **changes):
        states = visit()
        states[4]["b"] = 4.8
        tick = span(4.8, b=5, wallet="hidden")
        frame = dict(
            utc=datetime.fromtimestamp(t, timezone.utc).isoformat(),
            cursor_filtered=True,
            items=[dict(row=1, column=2, item=ITEM, quantity=1, icon_score=0.99) | (cell or {})],
        )
        iv.add_context(tick, json.dumps(dict(seed=99, bag_cells=[frame, frame])))
        tick.update(changes)
        states.insert(5, tick)
        return states

    def test_delivery_on_close_is_only_a_location_clue_at_capture_time(self):
        states = self.transient()
        result = project(states)
        self.assertEqual((result["area"], result["basis"], result["observed_at"]), ("A", "field cell", 4.4))
        self.assertEqual((result["t"], result["confirmed"], result["delta"]), (8.5, 8.5, 1))
        self.assertNotIn("bag", states[5])
        self.assertNotIn("bag_items", states[5])
        self.assertFalse(list(iv.replay(states, OPEN[1], [CLOSE], live=True)))
        self.assertEqual(ae.classify(states, [], [OPEN, CLOSE]), [])
        self.assertIsNone(project(states, anchors=[OPEN])["area"])
        self.assertIsNone(project(states, anchors=[OPEN, (8.5, {ITEM: 3}, None, None)])["area"])
        held = dict(panel="currency", held=[ITEM])
        self.assertIsNone(project(states, anchors=[OPEN, (*CLOSE[:3], held)])["area"])
        self.assertIsNone(project(states, movement=move(t=8.5, confirmed=8.5, delta=2))["area"])

    def test_reject_stale_unreadable_and_interrupted_frames(self):
        for change in (
            dict(t=3),
            dict(t=4.9),
            dict(panel="exchange"),
            dict(unreliable=True),
            dict(entry=True),
            dict(focus="background"),
            dict(seed=14),
            dict(code="B"),
            dict(cell={"quantity": 2}),
            dict(cell={"quantity": True}),
            dict(cell={"icon_score": None}),
            dict(cell={"column": 0}),
            dict(bag_cells=[None, {}, dict(utc="bad", items=[{}])]),
        ):
            with self.subTest(change=change):
                self.assertIsNone(project(self.transient(**change))["area"])
        states = self.transient()
        states[4]["b"] = 4.6
        self.assertIsNone(project(states)["area"])
        states = self.transient()
        cells = states[5]["bag_cells"][0]["items"]
        cells.append(dict(cells[0], column=3))
        self.assertIsNone(project(states)["area"])

    def test_contradictory_complete_bag_breaks_deposit_link(self):
        states = self.transient()
        states[6]["bag"] = bag(0)
        self.assertIsNone(project(states)["area"])
        states[6]["bag"] = bag(1)
        self.assertEqual(project(states)["area"], "A")


class FieldDeposit(unittest.TestCase):
    @staticmethod
    def run_states():
        def sighting(t):
            cell = dict(item=ITEM, row=4, column=6, quantity=1, icon_score=.99)
            frame = dict(utc=datetime.fromtimestamp(t-.5, timezone.utc).isoformat(),
                         cursor_filtered=True, items=[cell])
            return span(t, bag_cells=[frame])

        return [home(0, panel="exchange"), span(1, code="Earlier"), span(2, bag=bag()),
                span(3, focus="background", wallet="unknown"), span(4), sighting(5),
                sighting(6), span(7), span(8, bag=json.dumps(dict(stash=True, counts={})))]

    def test_late_same_instance_stash_uses_local_full_baseline_and_repeated_points(self):
        original = move(t=8.5, confirmed=8.5)
        result = project(self.run_states(), movement=original)
        self.assertTrue(result["inferred"])
        self.assertEqual((result["area"], result["observed_at"]), ("A", 4.5))
        self.assertEqual(result["basis"], "field sightings before deposit")
        self.assertIsNone(original["area"])
        for key in ("item", "delta", "div", "t", "confirmed"):
            self.assertEqual(original[key], result[key])

    def test_incomplete_or_conflicting_local_evidence_stays_unplaced(self):
        for index, change in [
            (0, dict(bag=bag(1))), (2, dict(bag=None)), (2, dict(bag=bag(1))),
            (3, dict(focus="unobserved")), (3, dict(unreliable=True)), (4, dict(seed=100)),
            (4, dict(entry=True)), (4, dict(a=4.2)), (4, dict(panel="vendor")),
            (4, dict(panel="stash")), (5, dict(bag_cells=[])), (6, dict(bag_cells=[])),
            (7, dict(bag=bag())), (7, dict(login=True)), (7, dict(panel="exchange")),
            (8, dict(bag=bag())), (8, dict(kind="hideout")), (8, dict(code="B")),
        ]:
            with self.subTest(index=index, change=change):
                rows = self.run_states()
                rows[index].update(change)
                self.assertIsNone(project(rows)["area"])
        for opening, closing in [(OPEN, (8.5, {ITEM: 4}, {})), (OPEN, (8.5, None, {})),
                                 (OPEN, (8.5, {ITEM: 3}, {ITEM: 1})), ((.5, {}, {}), CLOSE),
                                 (OPEN, (*CLOSE[:3], dict(panel="currency", held=[ITEM])))]:
            self.assertIsNone(project(self.run_states(), anchors=[opening, closing])["area"])


    def test_single_map_cannot_fall_through_when_deposit_is_rejected(self):
        for index, change in (
            (6, dict(bag_cells=[])), (7, dict(focus="background")),
            (7, dict(bag_items={ITEM: 2})), (7, dict(panel="merchant")),
            (7, dict(login=True)), (7, dict(bag=bag())), (8, dict(bag_items={ITEM: 1})),
            (8, dict(bag=None)),
            (8, dict(bag=json.dumps(dict(stash=True, counts={ITEM: 1})))),
        ):
            with self.subTest(index=index, change=change):
                states = self.run_states()
                # No unrelated exchange, visit or pause to block the old first-hit rule.
                states[0], states[1], states[3] = home(0), span(1), span(3)
                states[index].update(change)
                self.assertIsNone(project(states)["area"])

    def test_duplicate_replay_or_differing_count_cannot_corroborate(self):
        states = self.run_states()
        first = states[5]["bag_cells"][0]
        states[6]["bag_cells"] = [first]
        self.assertIsNone(project(states)["area"])
        states = self.run_states()
        states[5]["bag_cells"].append(dict(first, items=[dict(first["items"][0], quantity=2)]))
        self.assertIsNone(project(states)["area"])


def frame(at, n):
    return dict(utc=datetime.fromtimestamp(at, timezone.utc).isoformat(),
                cursor_filtered=False,
                items=[dict(item=ITEM, row=2, column=6, quantity=n, icon_score=.99)])


class MapSettlement(unittest.TestCase):
    @staticmethod
    def trip():
        # Earlier unrelated trading and a second trip share this wallet interval.
        return [
            home(0, panel="exchange"), home(1, bag=bag()),
            span(2, entry=True), span(3, bag_cells=[frame(2.5, 1)]),
            span(4, bag_cells=[frame(3.5, 1)]), home(5, entry=True),
            home(6, bag_cells=[frame(5.5, 1)]), home(7, panel="stash"),
            home(8, bag=bag()), span(9, code="B", entry=True),
            home(10, entry=True), home(11, panel="stash"),
        ]

    @staticmethod
    def apply(states, moves=None, start=OPEN, end=None, extra=()):
        return ae.classify(states, moves or [move(t=11.5, confirmed=11.5)],
                           [start, *extra, end or (11.5, {ITEM: 3}, {}, None)])

    def test_focus_resumed_before_field_grabs_and_full_deposit(self):
        states = [
            home(0, panel="exchange"), home(1, bag=bag()), span(2, entry=True),
            span(3, focus="background", wallet="unknown"), span(4),
            span(5, bag_cells=[frame(4.5, 1)]), span(6, bag_cells=[frame(5.5, 1)]),
            home(7, entry=True), home(8, panel="vendor"), home(9, panel="stash"),
            home(10, panel="stash", bag=json.dumps(dict(stash=True, counts={}))),
            home(11, panel="stash"),
        ]
        ledger = move(t=11.5, confirmed=11.5)
        result, = self.apply(states, [ledger])
        self.assertEqual((result["area"], result["observed_at"]), ("A", 4.5))
        self.assertTrue(result["inferred"])
        for key in ("t", "confirmed", "delta", "div", "seen"):
            self.assertEqual(result[key], ledger[key])
        self.assertIsNone(ledger["area"])
        # Foreground capture continuity, no competing source, and a full
        # deposit are all necessary for this exception.
        for i, change in [
            (1, dict(bag=bag(1))), (1, dict(bag=None)), (2, dict(focus="background")),
            (3, dict(focus="unobserved")), (3, dict(seed=101)), (3, dict(entry=True)),
            (3, dict(panel="exchange")), (3, dict(bag=bag(1))), (3, dict(login=True)),
            (3, dict(unreliable=True)), (3, dict(bag_cells=[frame(2.5, 1)])),
            (4, dict(entry=True)), (4, dict(seed=102)), (4, dict(a=4.1)),
            (5, dict(focus="background")), (6, dict(bag_cells=[frame(4.5, 1)])),
            (7, dict(focus="background")), (8, dict(panel="merchant")),
            (10, dict(bag=None)), (10, dict(bag=bag(1))),
        ]:
            with self.subTest(i=i, change=change):
                altered = states.copy()
                altered[i] = dict(states[i], **change)
                self.assertIsNone(self.apply(altered)[0]["area"])

    def test_shared_confirmation_is_item_specific_and_does_not_create_income(self):
        gains = [move(t=11.5, confirmed=11.5), move(t=11.5, confirmed=11.5, item="Other")]
        states = self.trip()
        a, b = self.apply(states, gains, extra=[(.9, None, {}, None)])
        self.assertEqual((a["area"], a["basis"], a["observed_at"]), ("A", "map stack before deposit", 2.5))
        self.assertTrue(a["inferred"])
        self.assertIsNone(gains[0]["area"])
        self.assertEqual({k: a[k] for k in gains[0] if k not in ("area", "scene")},
                         {k: v for k, v in gains[0].items() if k not in ("area", "scene")})
        self.assertEqual(b, gains[1])

    def test_require_distinct_return_grabs_full_read_and_clean_visit(self):
        states = self.trip()
        states[3], states[4] = span(3), span(4)
        states[5]["bag"] = states[6]["bag"] = bag(1)
        self.assertIsNone(self.apply(states)[0]["area"])
        states[7]["bag_cells"] = [frame(6.5, 1)]
        # Delivery while a stash is open is not independent evidence.
        self.assertIsNone(self.apply(states)[0]["area"])
        states[7]["panel"] = None
        states[8].update(panel="stash", bag=json.dumps(dict(stash=True, counts={})))
        self.assertEqual(self.apply(states)[0]["basis"], "return bag before deposit")
        for index, change in [(3, dict(focus="background")), (4, dict(code="C")),
                              (5, dict(panel="vendor")), (6, dict(panel="exchange"))]:
            with self.subTest(index=index):
                altered = list(states)
                altered[index] = dict(states[index], **change)
                self.assertIsNone(self.apply(altered)[0]["area"])

    def test_partial_inventory_and_delayed_remainder_preserve_both_times(self):
        states = self.trip()
        states[4]["bag_cells"] = [frame(3.5, 2)]
        states[6]["bag_cells"] = [frame(5.5, 2)]
        gains = [move(t=3, confirmed=11.5, seen="A"), move(t=11.5, confirmed=11.5)]
        def assign(rows):
            return self.apply(states, rows, end=(11.5, {ITEM: 4}, {}, None))
        result = assign(gains)
        self.assertEqual([(m["t"], m["confirmed"], m["observed_at"]) for m in result],
                         [(3, 11.5, 2.5), (11.5, 11.5, 3.5)])
        self.assertEqual(ae.summary(result)["inferred_gross"], .62)
        for change in [dict(t=11.5), dict(t=1), dict(delta=-1), dict(seen="Edit"),
                       dict(seen="B"), dict(area="A"), dict(non_field="exchange interval")]:
            modified = [dict(gains[0], **change), gains[1]]
            self.assertEqual(assign(modified), modified)
        states[3]["bag_cells"] = []
        self.assertEqual(assign(gains), gains)

    def test_unchanged_stack_during_stash_access_and_same_instance_portal(self):
        states = self.trip()
        states[7]["bag"] = json.dumps(dict(stash=True, counts={ITEM: 1}))
        states[8]["bag"] = bag(1)
        states[9] = span(9, entry=True)
        states[10]["bag"] = bag()
        self.assertEqual(self.apply(states)[0]["area"], "A")
        states[9]["bag"] = bag(1)
        self.assertIsNone(self.apply(states)[0]["area"])
        states[9] = span(9, entry=True, seed=100)
        self.assertIsNone(self.apply(states)[0]["area"])

    def test_first_hit_does_not_win_after_clear_and_reappearance(self):
        states = self.trip()
        states[0]["panel"] = None
        self.assertEqual(self.apply(states)[0]["area"], "A")
        states[10].update(bag_cells=[frame(9.5, 1)], entry=False, kind="map",
                          code="B", scene="B")
        self.assertIsNone(self.apply(states)[0]["area"])

    def test_conflicts_are_not_resolved_by_picking_last_map(self):
        for index, change in (
            (0, dict(bag=bag(1))), (0, dict(bag_cells=[frame(.75, 1)])),
            (1, dict(bag=None)), (1, dict(panel="vendor")),
            (2, dict(focus="unobserved")), (3, dict(unreliable=True)),
            (3, dict(panel="exchange")), (3, dict(focus="background")), (3, dict(seed=111)),
            (3, dict(a=3.1)), (4, dict(panel="purchase")), (5, dict(bag=bag())),
            (5, dict(panel="market")), (6, dict(panel="merchant")), (7, dict(panel="buyback")),
            (8, dict(bag=None)), (9, dict(bag=bag(1))), (10, dict(login=True)),
            (10, dict(panel="exchange")), (11, dict(bag=bag(1))),
        ):
            with self.subTest(index=index, change=change):
                states = self.trip()
                states[index].update(change)
                self.assertIsNone(self.apply(states)[0]["area"])
        for kw in (dict(start=(-.5, {ITEM: 2}, {}, None)), dict(extra=[OPEN]),
                   dict(start=(.5, {ITEM: 2}, {ITEM: 1}, None)),
                   dict(end=(11.5, {ITEM: 3}, {ITEM: 1}, None)),
                   dict(end=(11.5, {ITEM: 2}, {}, None)),
                   dict(end=(11.5, {ITEM: 3}, {}, dict(panel="currency", held=[ITEM]))),
                   dict(extra=[(.8, None, {}, dict(panel="currency", deferred=[ITEM]))])):
            with self.subTest(options=kw):
                self.assertIsNone(self.apply(self.trip(), **kw)[0]["area"])


class Acquisition(unittest.TestCase):
    """A late confirmation localizes existing units, never an inferred deposit."""

    @staticmethod
    def trip():
        # A previous interval had other activity. Zero at home, idle time,
        # then two partial field grabs. The first return arrives on a vendor
        # tick. The first standalone zero is AFTER the settled wallet.
        return [
            home(0, panel="exchange"), home(1, bag=bag()), home(2, focus="background"),
            span(3, entry=True), span(4, bag_cells=[frame(3.5, 1)]),
            span(5, bag_cells=[frame(4.5, 1)]), home(6, entry=True),
            home(7, panel="vendor", bag_cells=[frame(6.5, 1)]),
            home(8, panel="stash"), home(9, panel="stash", bag=bag()),
        ]

    def test_origin_unchanged_by_clear_before_after_or_no_clear(self):
        states = self.trip()
        for tail in (states, states[:-1], states[:8] + [home(8, panel="stash", bag=bag())]):
            for held in (0, 1):
                if held and tail[-1]["a"] == 8 and tail[-1].get("bag"):
                    continue
                end = (8.5, {ITEM: 3}, {ITEM: 1} if held else {}, None)
                before = move(t=8.5, confirmed=8.5)
                result = project(tail, anchors=(OPEN, end), movement=before)
                self.assertEqual((result["area"], result["observed_at"]), ("A", 3.5))
                self.assertTrue(result["inferred"])
                self.assertEqual({k: result[k] for k in before if k not in ("area", "scene")},
                                 {k: v for k, v in before.items() if k not in ("area", "scene")})

    def test_exact_split_can_be_the_only_opening_and_deposit_can_be_partial(self):
        states = self.trip()
        states[:3] = [home(0, panel="stash"), home(1), home(2)]
        states[4]["bag_cells"] = [frame(3.5, 2)]
        states[5]["bag_cells"] = [frame(4.5, 2)]
        states[7]["bag_cells"] = [frame(6.5, 2)]
        # Late vendor delivery is not an extra vote. No full bag on any tick.
        end = (8.5, {ITEM: 4}, {ITEM: 1}, None)
        result = project(states[:-1], anchors=(OPEN, end), movement=move(t=8.5, confirmed=8.5, delta=2))
        self.assertEqual(result["area"], "A")
        self.assertTrue(result["inferred"])
        states[8]["bag"] = bag(1)
        self.assertIsNone(project(states, anchors=(OPEN, (8.5, {ITEM: 4}, {ITEM: 2}, None)),
                                  movement=move(t=8.5, confirmed=8.5, delta=2))["area"])

    def test_local_origin_rejects_replay_carry_spend_and_competing_sources(self):
        for index, change in (
            (1, dict(bag=bag(1))), (1, dict(bag=None)),
            (3, dict(seed=None)), (3, dict(kind="unknown")), (3, dict(focus="background")),
            (4, dict(panel="purchase")), (4, dict(panel="craft")), (4, dict(unreliable=True)),
            (4, dict(bag_cells=[frame(3.5, 2)])), (5, dict(entry=True)),
            (5, dict(seed=44)), (5, dict(bag_cells=[frame(3.5, 1)])),
            (5, dict(bag_cells=[])), (5, dict(bag_cells=[], bag=bag())),
            (6, dict(focus="background")), (6, dict(login=True)), (6, dict(bag=bag())),
            (7, dict(panel="merchant")), (7, dict(panel="exchange")), (7, dict(panel="buyback")),
            (7, dict(bag=bag(2))), (8, dict(panel="purchase")),
        ):
            with self.subTest(index=index, change=change):
                states = self.trip()
                states[index].update(change)
                self.assertIsNone(project(states)["area"])
        for anchors in ((OPEN,), (CLOSE,), (OPEN, OPEN, CLOSE),
                        (OPEN, (8.5, {ITEM: 2}, {}, None)),
                        (OPEN, (8.5, {ITEM: 3}, {ITEM: 2}, None)),
                        ((.5, {ITEM: 2}, {ITEM: 1}, None), CLOSE),
                        (OPEN, (8.5, {ITEM: 3}, {}, dict(panel="currency", held=[ITEM])))):
            self.assertIsNone(project(self.trip(), anchors=anchors)["area"])

    def test_early_shortcut_checks_unchanged_opening_against_ledger(self):
        states = self.trip()
        states[:3] = [home(0), home(1), home(2)]
        unchanged = (1.5, None, {}, None)
        self.assertEqual(project(states, anchors=(OPEN, unchanged, CLOSE))["area"], "A")
        for start in ((.5, {ITEM: 3}, {}, None), (.5, {ITEM: 1}, {}, None)):
            self.assertIsNone(project(states, anchors=(start, unchanged, CLOSE))["area"])
        self.assertIsNone(project(states, anchors=(unchanged, CLOSE))["area"])

    def test_early_shortcut_cannot_cross_uncleared_second_map(self):
        states = self.trip()
        states[:3] = [home(0), home(1), home(2)]
        states[7] = span(7, code="B", entry=True)
        self.assertIsNone(project(states)["area"])
        states[7] = span(7, entry=True, seed=123)
        self.assertIsNone(project(states)["area"])

    def test_native_gain_before_first_wallet_requires_independent_corroboration(self):
        states = self.trip()
        states[4]["bag"] = bag(1)
        states[6]["bag"] = bag(1)
        states[8]["bag"] = bag()
        movement = move(t=4, confirmed=8.5, seen="A")
        def run(items):
            return project(items, anchors=(CLOSE,), movement=movement)
        result = run(states)
        self.assertEqual((result["area"], result["observed_at"], result["confirmed"]), ("A", 4, 8.5))
        for index, change in ((1, dict(bag=None)), (4, dict(bag=None)), (5, dict(bag_cells=[])),
                              (5, dict(seed=77)), (6, dict(bag=None)), (8, dict(bag=None))):
            altered = list(states)
            altered[index] = dict(states[index], **change)
            self.assertIsNone(run(altered)["area"])
        self.assertIsNone(project(states, anchors=(CLOSE,))["area"])


class GuardedPoints(unittest.TestCase):
    @staticmethod
    def event(at, seq, **change):
        row = dict(id=f"publisher/{seq}", receipt=at + .25, repeated=seq - 1,
                   utc=datetime.fromtimestamp(at, timezone.utc).isoformat(),
                   guard="Bag unclear", panel="bag", held=False, cursor=False,
                   area="A", seed=99, panel_at_receipt=None, visibility_at_receipt="visible",
                   mask="+" + "?" * 59, items=[[0, ITEM, 1, .99]])
        return dict(row, **change)

    def pair(self, *events):
        states = Acquisition.trip()
        states[4].pop("bag_cells")
        states[5].pop("bag_cells")
        iv.add_context(states[4], json.dumps(dict(seed=99, inventory_v1=list(events))))
        return states

    def test_two_bracketed_frames_in_one_tick_ignore_unrelated_unknown_slots(self):
        first = self.event(3.25, 1)
        second = self.event(3.65, 2)
        states = self.pair(first, second)
        self.assertEqual((project(states)["area"], project(states)["observed_at"]), ("A", 3.25))
        self.assertEqual(project(states)["basis"], "repeated guarded map sightings and wallet")
        self.assertFalse(list(iv.replay(states, OPEN[1], [CLOSE], live=True)))
        self.assertEqual(ae.classify(states, [], [OPEN, CLOSE]), [])
        self.assertIsNone(project(states, anchors=[OPEN])["area"])

    def test_duplicate_or_ambiguous_capture_is_not_a_second_witness(self):
        first = self.event(3.25, 1)
        second = self.event(3.65, 2)
        for altered in (first, dict(first, id="publisher/3"), dict(second, id=first["id"]),
                        dict(second, area=None, seed=None), dict(second, seed=88),
                        dict(second, panel_at_receipt="vendor"), dict(second, held=True),
                        dict(second, receipt=6), dict(second, mask="." * 60),
                        dict(second, items=[[0, ITEM, None, .99]], mask="q" + "?" * 59),
                        dict(second, items=[[0, ITEM, 2, .99]]), dict(second, items=None),
                        dict(second, panel="other_stash"), dict(second, cursor=True)):
            with self.subTest(altered=altered):
                self.assertIsNone(project(self.pair(first, altered))["area"])
        for gap in ("Watching", "overrun", "source restarted"):
            self.assertIsNone(project(self.pair(first, dict(gap=gap), second))["area"])
        states = self.pair(first)
        states[4]["bag_cells"] = [frame(3.25, 1)]
        self.assertIsNone(project(states)["area"])


class ProjectionAccounting(unittest.TestCase):
    """Replay the actual accounting and display helpers without starting any live process."""

    def test_split_gain_preserves_ledger_and_all_reporting_windows(self):
        # An early full read timed one unit, then a paired check settled two.
        states = MapSettlement.trip()
        for s in states:
            s.update(a=60 * s["a"], b=60 * s["b"])
        for i, at, n in [(3, 150, 1), (4, 210, 2), (6, 330, 2)]:
            states[i]["bag_cells"] = [frame(at + 29.5, n)]
        receipts = [(30, {ITEM: 7, "Fee": 5}, {}), (690, {ITEM: 9, "Fee": 4}, {})]
        anchors = [(t, wallet, {}, None) for t, wallet, _ in receipts]
        early = move(t=180, confirmed=690, seen="A")
        ledger = iv.performance(receipts, [early], {})
        for row in ledger:
            row["div"] = row["delta"] * (.31 if row["item"] == ITEM else .01)
        snapshot = [dict(row) for row in ledger]
        projected = ae.classify(states, ledger, anchors)
        self.assertEqual(ledger, snapshot)
        self.assertEqual(len(projected), 3)
        self.assertEqual(ae.summary(projected)["inferred"], 2)
        self.assertEqual(iv.matched_units(projected), iv.matched_units(snapshot))
        for a, b in zip(snapshot, projected):
            for key in ("item", "delta", "div", "t", "confirmed", "seen"):
                self.assertEqual(a[key], b[key])
        for cutoff in (179, 180, 181, 689, 690, 691):
            wallet = receipts[int(cutoff > 690)][1]
            self.assertEqual(iv.adjusted(wallet, projected, cutoff), iv.adjusted(wallet, snapshot, cutoff))
        for minutes in (5, 10, 15):
            self.assertEqual(md.interval_rows(states, [], projected, 0, 720, minutes),
                             md.interval_rows(states, [], snapshot, 0, 720, minutes))
        self.assertAlmostEqual(sum(m["div"] for m in projected), .61)
        self.assertEqual(ae.classify(states, projected, anchors), projected)

    def test_spending_and_repeated_returns_cannot_create_gross_from_a_net_receipt(self):
        # Incomplete evidence supports a larger carried quantity than the
        # wallet difference. A transfer, spend or replacement could explain it.
        states = MapSettlement.trip()
        states[3]["bag_cells"] = [frame(2.5, 2)]
        states[4]["bag_cells"] = [frame(3.5, 2)]
        states[6]["bag_cells"] = [frame(5.5, 2)]
        states[10].update(bag=bag(1), panel="vendor")
        for delta in (-1, 0, 1):
            receipts = [(.5, {ITEM: 7}, {}), (11.5, {ITEM: 7 + delta}, {})]
            anchors = [(t, wallet, {}, None) for t, wallet, _ in receipts]
            ledger = iv.performance(receipts, [], {})
            result = ae.classify(states, ledger, anchors)
            self.assertEqual(result, ledger)
            self.assertEqual(sum(m["delta"] for m in result), delta)
            self.assertEqual(len(result), int(delta != 0))

    def test_repeated_cells_and_empty_bag_without_settlement_do_not_book_a_gain(self):
        states = MapSettlement.trip()
        self.assertEqual(ae.classify(states, [], [OPEN]), [])
        pending = move(t=3, seen="A", confirmed=None)
        self.assertEqual(ae.classify(states, [pending], [OPEN]), [pending])


class NativeRecovery(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ring = self.root / "live" / "capture-evidence" / "currency"
        self.ring.mkdir(parents=True)
        self.slot = dict(
            version="native-1",
            session=None,
            source="bag",
            paired=False,
            origin=[12, 30],
            item=ITEM,
            reason=None,
            value=1,
            reader="native",
            icon_score=0.99,
        )
        self.deposit = dict(self.slot, paired=True, source="tab", value=3, origin=[88, 88])
        self.empty = dict(self.slot, paired=True, item=None, value=0, previous=[ITEM, 1, None])

    def save(self, i, t, data):
        png = PngImagePlugin.PngInfo()
        meta = dict(data, utc=datetime.fromtimestamp(t, timezone.utc).isoformat())
        png.add_itxt("observation", json.dumps(meta))
        Image.new("RGB", (68, 68)).save(self.ring / f"{i:04d}.png", pnginfo=png)

    def read(self, spans=None, anchors=(OPEN, CLOSE)):
        lookup = area_recovery.lookup(self.root, "session", 0, anchors)
        return project(spans or visit(), anchors=anchors, recovery=lookup)

    def test_matching_native_crops_require_confirmed_deposit(self):
        self.save(1, 4.6, self.slot)
        self.save(2, 4.7, self.slot)
        self.save(3, 7.5, self.empty)
        self.save(4, 7.5, self.deposit)
        (self.ring / "0005.png").write_bytes(b"unfinished")
        result = self.read()
        self.assertEqual((result["area"], result["observed_at"], result["delta"]), ("A", 4.6, 1))
        self.assertIsNone(self.read(anchors=(OPEN,))["area"])
        self.assertIsNone(self.read(anchors=(OPEN, (8.5, {ITEM: 3}, {ITEM: 1}, None)))["area"])
        spans = visit()
        spans[4]["wallet"] = "hidden"
        self.assertIsNone(self.read(spans)["area"])
        spans[4].update(wallet="visible", bag=bag())
        self.assertIsNone(self.read(spans)["area"])

    def test_stale_unrelated_unpaired_or_ambiguous_crops_do_not_count(self):
        for index, (t, slot, empty, deposit) in enumerate(
            [
                (4.5, dict(reason="icon"), {}, {}),
                (4.5, dict(paired=True), {}, {}),
                (4.5, dict(session="old"), {}, {}),
                (4.5, dict(value=2), {}, {}),
                (4.5, {}, dict(origin=[91, 75]), {}),
                (4.5, {}, dict(previous=None), {}),
                (4.5, {}, {}, dict(reader="other")),
                (4.5, {}, {}, dict(value=4)),
                (4.5, dict(icon_score=None), {}, {}),
                (4.5, {}, {}, dict(previous=[ITEM, 1, None])),
                (4.5, {}, {}, dict(paired=False)),
                (5.1, {}, {}, {}),
                (-1, {}, {}, {}),
            ]
        ):
            with self.subTest(index=index):
                area_recovery._samples.cache_clear()
                self.save(1, t, self.slot | slot)
                self.save(2, 7.5, self.empty | empty)
                self.save(3, 7.5, self.deposit | deposit)
                self.assertIsNone(self.read()["area"])
