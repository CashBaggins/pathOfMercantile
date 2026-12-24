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
