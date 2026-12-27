"""Offline item-level area comparisons, with real wallet parsing and synthetic evidence."""
from contextlib import closing
from copy import deepcopy
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import area_evidence as ae
import inventory_value as iv
import monitor_data as md
import session_review as sr
import test_area_attribution as examples
from test_review_sources import rows as traces, tab
from test_area_flow import pair
from test_area_items import NAME, OTHER, RATES, anchor, gain, journey, point, show, state, tile
from test_gui_evidence import ITEM, bag, move


def check(t, total, carried=0, *, item=NAME, partial=True):
    audit = dict(at=t, stash={item: total - carried}, bag={item: carried})
    if partial:
        audit.update(
            source="currency_partial", warnings=["Unrelated quantity unclear"],
            coverage=dict(panel="currency_partial", confirmed=[item], deferred=[OTHER]),
        )
    return t, {item: total, OTHER: 7}, audit


def anchors(*receipts):
    with closing(sqlite3.connect(":memory:")) as db:
        return iv.anchors(db, receipts, 0, 200, [])[1]


class ScopedAreas(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_coverage_is_per_name_and_never_upgrades_the_whole_bag(self):
        for units in (0, 4):
            receipt = check(1, 10, units)
            a, = anchors(receipt)
            self.assertIsNone(a[2])
            self.assertEqual(ae.bag_units(a, NAME), units)
            self.assertIsNone(ae.bag_units(a, OTHER))
            self.assertIsNone(ae.bag_units(a, "Never checked"))
            for field in ("held", "overlap", "manual", "deferred"):
                self.assertIsNone(ae.bag_units((*a[:3], dict(a[3], **{field: [NAME]})), NAME))
            self.assertIsNone(ae.bag_units((*a[:3], receipt[2]["coverage"]), NAME))
            # An unaudited positive sighting or inconsistent sum is not a split.
            receipt[2]["visible"] = dict(bag={NAME: 10})
            receipt[2]["stash"][NAME] += 1
            self.assertIsNone(ae.bag_units(anchors(receipt)[0], NAME))

    def test_partial_clear_and_unchanged_checks_board_and_review(self):
        states = journey()
        point(states[1], 45, 2)
        for first, last in ((True, True), (False, True), (True, False), (False, False)):
            with self.subTest(opening=first, closing=last):
                receipts = [check(1, 10, partial=first), check(3, 10, partial=first),
                            check(97, 12, partial=last), check(99, 12)]
                receipts[1][2]["unchanged"] = receipts[3][2]["unchanged"] = True
                with closing(sqlite3.connect(":memory:")) as db:
                    ledger = sr.earning_times(db, receipts, states, 0, 100, True, RATES)
                original = deepcopy(ledger)
                rows, extras = ae.display(self.root, "s", 0, states, ledger, anchors(*receipts), RATES)
                self.assertEqual(ledger, original)
                self.assertEqual(len(rows), 1)
                self.assertFalse(extras)
                m, = rows
                self.assertEqual((m["item"], m["area"], m["delta"], m["confirmed"], m["t"], m["div"]),
                                 (NAME, "East", 2, 97, 97, 0.04))
                self.assertTrue(m["inferred"])
                self.assertEqual(ae.summary(rows)["inferred_gross"], 0.04)
                board, = md.area_rows(states, (), rows, (), False, settled=False)
                report, = sr.area_projection(states, rows, settled=True)["area_rates"]
                self.assertEqual((report["div"], board.div, board.focus), (0.04, 0.04, 75))
                self.assertAlmostEqual(report["focused_rate"], 0.04 * 3600 / 75)
                self.assertEqual(report["elapsed_rate"], board.rates(elapsed=True)[1])

    def test_same_item_hold_duplicate_and_intermediate_transfer(self):
        start, end = anchors(check(1, 10), check(99, 12))
        s = journey()
        point(s[1], 45, 2)
        for held in [NAME, OTHER]:
            page = (3, {NAME: 10}, None, dict(panel="currency_partial", confirmed=[],
                                              deferred=[held], scoped_bag={}))
            rows, _ = show(s, [gain(99, 2)], [start, page, end], [])
            self.assertEqual(rows[0]["area"], "East" if held == OTHER else None)
        for checks in ([start, end, end], [start, anchor(92, 10, 2), end],
                       [start, (3, {NAME: 10}, None, None), end]):
            rows, extra = show(s, [gain(99, 2)], checks, [])
            self.assertFalse(extra or rows[0]["area"])
        # A split can move two carried units into stash without changing wealth.
        same = anchors(check(1, 10, 2), check(98, 10), check(99, 10))
        self.assertEqual(show(s, [], same, [tile(95, 8, 10)]), ([], []))

    def test_carried_growth_only_and_later_stash_move(self):
        s = journey()
        s[1]["inventory_probe_v1"].clear()
        point(s[1], 40, 5)
        point(s[1], 50, 5)
        for remaining in (0, 1, 5):
            checks = anchors(check(1, 10, 3), check(96, 12, remaining), check(99, 12))
            rows, extra = show(s, [gain(96, 2)], checks, [])
            self.assertFalse(extra)
            self.assertEqual([(m["area"], m["delta"]) for m in ae.area_parts(rows)], [("East", 2)])
        # Five visible could instead include a withdrawal from an unknown opening.
        rows, _ = show(s, [gain(96, 2)], anchors(check(1, 10), check(96, 12)), [])
        self.assertIsNone(rows[0]["area"])

    def test_estimate_replaced_or_withdrawn_on_check(self):
        s = journey()
        opening = check(1, 10)
        steps = [tile(95, 10, 12)] * 2
        rows, extra = show(s, [], anchors(opening), steps)
        self.assertFalse(rows)
        self.assertEqual([m["delta"] for m in extra if m["provisional"]], [2])
        rows, extra = show(s, [gain(98, 2)], anchors(opening, check(98, 12)), steps)
        self.assertFalse(extra)
        self.assertEqual(rows[0]["area"], "East")
        self.assertEqual(show(s, [], anchors(opening, check(98, 10)), steps), ([], []))
        corrected = gain(98, 2, seen="Edit")
        rows, extra = show(s, [corrected], anchors(opening, check(98, 12)), steps)
        self.assertEqual((rows, extra), ([corrected], []))

    def test_witness_required_and_competing_claims(self):
        checks = anchors(check(1, 10), check(99, 12))
        for change in (dict(login=True), dict(focus="unobserved"), dict(unreliable=True),
                       *(dict(panel=p) for p in ("exchange", "purchase", "merchant", "salvage", "crafting"))):
            with self.subTest(change=change):
                s = journey()
                s[2].update(change)
                rows, extra = ae.display(self.root, "s", 0, s, [gain(99, 2)], checks, RATES)
                self.assertFalse(extra or rows[0]["area"] or rows[0].get("allocation"))
        s = journey()
        s[1].pop("inventory_probe_v1")
        self.assertIsNone(ae.classify(s, [gain(99, 2)], checks)[0]["area"])
        s = journey()
        s[1:2] = [state(5, 18, "West"), state(18, 20), dict(s[1], a=20)]
        s[3]["inventory_probe_v1"].pop(0)
        point(s[3], 44, 2)
        rows, extra = ae.display(self.root, "s", 0, s, [gain(99, 2)], checks, RATES)
        self.assertFalse(extra or rows[0]["area"])

    def test_multiple_areas_share_one_confirmation_only_with_evidence(self):
        checks = anchors(check(0.5, 8, item=ITEM), check(15.5, 11, item=ITEM))
        m = move(t=15.5, confirmed=15.5, delta=3, div=0.75)
        rows = ae.classify(pair(), [m], checks)
        self.assertEqual([(p["area"], p["div"]) for p in ae.area_parts(rows)], [("A", 0.25), ("B", 0.5)])
        self.assertEqual(ae.summary(rows)["inferred_gross"], m["div"])
        self.assertEqual(ae.classify(pair(), rows, checks), rows)

    def test_exchange_is_context_only_and_held_currency_is_never_zero(self):
        states = [state(0, 5), state(5, 80, panel="exchange"), state(80, 100, panel="stash")]
        for t in (6, 7):
            point(states[1], t, 2, panel="exchange")
        first, last = anchors(check(1, 10, partial=False), check(99, 12))
        m = gain(99, 2)
        rows = ae.classify(states, [m], [first, last])
        self.assertTrue(rows[0]["non_field"])
        self.assertEqual((ae.summary(rows)["hub_gross"], ae.summary(rows)["inferred_gross"]), (0.04, 0))
        blocked = (*last[:3], dict(last[3], deferred=[NAME]))
        self.assertEqual(ae.classify(states, [m], [first, blocked]), [m])

    def test_vendor_after_field_signal_and_background_return(self):
        states = examples.visit()
        states[4]["bag_items"] = {ITEM: 1}
        checks = anchors(check(0.5, 2, item=ITEM), check(8.5, 3, item=ITEM))
        m = move(t=8.5, confirmed=8.5)
        result, = ae.classify(states, [m], checks)
        self.assertEqual((result["area"], result["observed_at"]), ("A", 4))
        self.assertEqual(result["t"], 8.5)
        self.assertTrue(result["inferred"])

    def test_repeat_visit_field_and_tab_share_one_receipt_across_both_paths(self):
        # First trip has a competing market interaction. Only the later
        # independent stack and tab step can explain the settled rise.
        s = [state(0, 5), state(5, 10, "East"), state(10, 13, panel="market"),
             state(13, 80, "East"), state(80, 90, panel="vendor"), state(90, 100, panel="stash")]
        point(s[3], 20, 0)
        point(s[3], 40, 2)
        point(s[3], 50, 2)
        first = tab(1, 91, 10)
        step = tab(2, 94, 12, opening="second")
        s[-1]["inventory_v1"] = [first, step]
        checks = anchors(check(1, 10), check(99, 12))
        ledger = [gain(99, 2)]
        for raw in (None, traces(first, step, step)):
            projected, extra = ae.display(self.root, "test", 0, s, ledger, checks, RATES, review_rows=raw)
            self.assertFalse(extra)
            row, = projected
            p, = row["allocation"]
            self.assertEqual((p["area"], p["units"], p["observed_at"], p["tab_at"]), ("East", 2, 40, 94))
            self.assertEqual(row["t"], row["confirmed"])
            self.assertEqual(row["t"], 99)
            self.assertEqual(ae.summary(projected)["inferred_gross"], 0.04)
        self.assertEqual(ledger, [gain(99, 2)])
        # Only a pre-market sighting survives. Don't bridge a competing source.
        s[1]["inventory_probe_v1"] = []
        point(s[1], 6, 0)
        point(s[1], 7, 2)
        point(s[1], 8, 2)
        del s[3]["inventory_probe_v1"]
        self.assertEqual(ae.display(self.root, "test", 0, s, ledger, checks, RATES), (ledger, []))

    def test_unavailable_is_not_zero_and_prior_direct_credit_survives(self):
        s = journey()
        checks = anchors(check(1, 10), check(99, 10))
        self.assertEqual(ae.display(self.root, "s", 0, s, [], checks, RATES), ([], []))
        row, = sr.area_performance(s, [], settled=True)
        self.assertIsNone(row["div"])
        self.assertIsNone(row["focused_rate"])
        s[1:2] = [state(5, 10, "East", bag=bag(), wallet="visible"),
                  state(10, 50, "East"), state(50, 80, "East", bag=bag(), wallet="visible")]
        row, = sr.area_performance(s, [], settled=True)
        self.assertEqual((row["div"], row["focused_rate"]), (0, 0))
        direct = gain(40, 2, area="East", scene="East", seen="East", confirmed=99)
        rows, extra = show(journey(), [direct], anchors(check(1, 10), check(99, 12)))
        self.assertEqual((rows, extra), ([direct], []))
        self.assertEqual(ae.summary(rows)["direct_gross"], 0.04)

    def test_support_is_local_even_with_two_movements_on_one_receipt(self):
        s = journey()
        point(s[1], 45, 2)
        end = check(99, 12)
        # A second item is confirmed at the same instant, but has no
        # field stack. Reconciliation of its balance supplies no location.
        end[2]["coverage"].update(confirmed=[NAME, "Other"], deferred=[OTHER])
        end[2]["stash"]["Other"] = end[1]["Other"] = 2
        end[2]["bag"]["Other"] = 0
        rows = [gain(99, 2), gain(99, 2, item="Other", div=None)]
        actual, extra = ae.display(self.root, "s", 0, s, rows, anchors(check(1, 10), end), RATES)
        self.assertFalse(extra)
        self.assertEqual([m["area"] for m in actual], ["East", None])
        self.assertEqual(ae.summary(actual)["unpriced"], 1)
        self.assertIsNone(ae.summary(actual)["gross"])

    def test_sparse_zero_requires_confirmed_pair_and_independent_field_evidence(self):
        opening = check(0.5, 0, item=ITEM)
        opening[1].clear()
        end = check(8.5, 1, item=ITEM)
        states = examples.FieldDeposit.run_states()
        movement = move(t=8.5, confirmed=8.5)
        row, = ae.classify(states, [movement], anchors(opening, end))
        self.assertEqual((row["area"], row["observed_at"]), ("A", 4.5))
        # Remove actual confirmation, keeping the very same wallet totals.
        opening[2]["bag"].clear()
        self.assertEqual(ae.classify(states, [movement], anchors(opening, end)), [movement])

    def test_optional_recovery_requires_confirmed_empty_target_only(self):
        opening = check(0.5, 2, item=ITEM)
        row = move(t=8.5, confirmed=8.5)
        cell = dict(source="bag", paired=False, reader="r", origin=[1, 2],
                    item=ITEM, value=1, icon_score=0.99)
        frames = [(4.6, cell), (7.5, dict(cell, paired=True, source="tab", origin=[8, 9], value=3)),
                  (7.5, dict(cell, paired=True, item=None, value=0, previous=[ITEM, 1, None]))]
        with patch("area_recovery._samples", return_value=frames):
            for held in (0, 1):
                end = check(8.5, 3, held, item=ITEM)
                projected, = ae.project(self.root, "s", 0, examples.visit(), [row], anchors(opening, end))
                self.assertEqual(projected.get("observed_at"), None if held else 4.6)
