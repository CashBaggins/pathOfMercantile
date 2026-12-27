"""Opening check with a saved split but no quantity event. All evidence synthetic."""
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import area_evidence as ae
import area_items as ai
import inventory_value as iv
import monitor_data as md
import session_review as sr
from test_area_items import NAME, OTHER, RATES, gain, journey, point, show, stamp, state, tile


def ledger(before=10, after=12, *, partial=False, remaining=0):
    audit = dict(at=stamp(98), before={NAME: before}, stash={NAME: after - remaining},
                 bag={NAME: remaining}, carried={NAME: remaining})
    if partial:
        audit.update(source="currency_partial", last_clear=stamp(2), coverage=dict(
            panel="currency_partial", partial_at=stamp(98), confirmed=[NAME], deferred=[OTHER]))
    else:
        audit.update(beforeAt=stamp(2), coverage=page(98))
    return [(-10, {NAME: before} if before else {}, {}), (99, {NAME: after}, audit)]


def page(t, **fields):
    return dict(panel="currency", views={"currency": dict(at=stamp(t), stacks={})}, **fields)


def checkpoint(db, *, t=1, checked=2, carried=0, scope=None):
    db.execute("INSERT INTO currency_checks VALUES(?,?,?,?)", (
        stamp(t), stamp(checked), json.dumps({NAME: carried} if carried else {}),
        json.dumps(scope if scope is not None else page(t))))


class Rechecked(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE currency_checks(first_utc,confirmed_utc,bag,coverage)")
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def anchors(self, receipts):
        return iv.anchors(self.db, receipts, 0, 100, [])[1]

    def test_valid_opening_is_never_a_financial_edit(self):
        checkpoint(self.db, t=0.5, checked=0.7)
        checkpoint(self.db)
        states = journey()
        point(states[1], 45, 2)
        for partial in (False, True):
            for before in (0, 10):
                receipts = ledger(before, before + 2, partial=partial)
                source = deepcopy(receipts)
                prefix = self.anchors(receipts[:1])
                self.assertIsNone(ae._wallet_at(prefix, 0, 1, NAME))
                self.assertFalse(list(ai._windows(NAME, prefix, 90)))
                checks = self.anchors(receipts)
                self.assertNotIn("rechecked", checks[0][3])
                self.assertIsNone(checks[1][1])
                self.assertEqual(ae._wallet_at(checks, 0, 1, NAME), {NAME: before})
                self.assertIsNone(ae._wallet_at(checks, 0, 1, OTHER))
                self.assertEqual(next(ai._windows(NAME, checks, 100))[:6],
                                 (1, 99, before, before + 2, 0, 0))
                for live in (True, False):
                    rows = sr.earning_times(self.db, receipts, states, 0, 100, live, RATES)
                    original = deepcopy(rows)
                    movements, extras = ae.display(self.folder, "s", 0, states, rows, checks, RATES)
                    self.assertEqual(rows, original)
                    self.assertEqual(receipts, source)
                    self.assertFalse(extras)
                    m, = movements
                    self.assertEqual((m["delta"], m["confirmed"], m["t"], m["div"]), (2, 99, 99, .04))
                    self.assertTrue(m["inferred"])
                    board, = md.area_rows(states, (), movements, (), False, settled=False)
                    report, = sr.area_projection(states, movements, settled=True)["area_rates"]
                    self.assertEqual((report["div"], board.div, board.focus), (.04, .04, 75))
                    self.assertAlmostEqual(report["focused_rate"], .04 * 3600 / 75)

    def test_no_borrowing_a_total_from_another_visit_or_future_balance(self):
        checkpoint(self.db, scope=page(1, rechecked={NAME: 10}))
        for change in (dict(beforeAt=stamp(1)), dict(beforeAt=stamp(0)),
                       dict(beforeAt=None), dict(before={}), dict(before={NAME: 9}),
                       dict(at=stamp(2), coverage=page(2)), dict(at=stamp(101), coverage=page(101)),
                       dict(coverage=page(98, held=[NAME])), dict(bag={NAME: 3}),
                       dict(stash={OTHER: 12}, bag={OTHER: 0})):
            receipts = ledger()
            receipts[-1][2].update(change)
            checks = self.anchors(receipts)
            self.assertIsNone(ae._wallet_at(checks, 0, 1, NAME), change)
            self.assertFalse(any(lo == 1 for lo, *_ in ai._windows(NAME, checks, 100)))
        # A new session with no prior book, an intervening edit or a more
        # recent check that the receipt does not reference cannot supply proof.
        for receipts in (ledger()[1:], [ledger()[0], (4, {NAME: 10}, None), ledger()[1]]):
            self.assertIsNone(ae._wallet_at(self.anchors(receipts), 0, 1, NAME))
        checkpoint(self.db, t=3, checked=4)
        self.assertIsNone(ae._wallet_at(self.anchors(ledger()), 0, 3, NAME))

    def test_sibling_failure_and_zero_are_item_local(self):
        checkpoint(self.db)
        receipts = ledger(0, 2)
        audit = receipts[-1][2]
        audit["before"][OTHER] = 0
        audit["bag"][OTHER] = 1  # fails the other comparison only
        audit["stash"][OTHER] = 0
        checks = self.anchors(receipts)
        self.assertEqual(ae._wallet_at(checks, 0, 1, NAME), {NAME: 0})
        self.assertIsNone(ae._wallet_at(checks, 0, 1, OTHER))
        self.assertIsNone(checks[-1][2])
        self.assertEqual(ae.bag_units(checks[-1], NAME), 0)
        self.assertIsNone(ae.bag_units(checks[-1], OTHER))

    def test_earlier_exchange_deposit_and_later_map_share_one_confirmation(self):
        checkpoint(self.db)
        states = [state(0, 2.5), state(2.5, 3.5, panel="exchange"),
                  state(3.5, 4.5, panel="stash"), state(4.5, 5), *journey()[1:]]
        point(states[4], 45, 2)
        checks = self.anchors(ledger(10, 14))
        steps = [tile(4, 10, 12), tile(95, 12, 14)]
        rows, extra = show(states, [gain(99, 4)], checks, steps * 2)
        self.assertFalse(extra)
        self.assertEqual(len(rows), 1)
        parts = list(ae.area_parts(rows))
        self.assertEqual([(p["area"], p["delta"]) for p in parts], [("East", 2), (None, 2)])
        self.assertAlmostEqual(sum(p["div"] for p in parts), rows[0]["div"])
        self.assertEqual(ae.summary(rows)["gross"], .04)

    def test_two_returns_and_one_wallet_row(self):
        checkpoint(self.db)
        states = [state(0, 5), state(5, 35, "East"), state(35, 45),
                  state(45, 49, panel="vendor"), state(49, 50), state(50, 80, "East"),
                  state(80, 90), state(90, 100, panel="stash")]
        point(states[1], 6, 0)
        for t in (36, 37):
            point(states[2], t, 2)
        point(states[4], 49.5, 0, index=3)
        for t in (55, 56):
            point(states[5], t, 1, index=3)
        rows, extra = show(states, [gain(99, 3)], self.anchors(ledger(10, 13)),
                           [tile(93, 10, 12), tile(95, 12, 13)])
        self.assertFalse(extra)
        m, = rows
        self.assertEqual(m["area"], "East")
        self.assertEqual([a["units"] for a in m["allocation"]], [2, 1])
        self.assertEqual(len(list(ae.area_parts(rows))), 1)

    def test_transfer_carried_stack_and_intervening_actions(self):
        checkpoint(self.db)
        for panel in ("merchant", "exchange", "salvage", "purchase", "crafting"):
            states = journey()
            states[2]["panel"] = panel
            rows, extra = show(states, [gain(99, 2)], self.anchors(ledger()))
            self.assertFalse(extra or rows[0]["area"], panel)
        states = journey()
        states[2]["login"] = True
        self.assertFalse(show(states, [gain(99, 2)], self.anchors(ledger()))[0][0]["area"])
        self.db.execute("UPDATE currency_checks SET bag=?", (json.dumps({NAME: 2}),))
        states = journey()
        self.assertEqual(show(states, [], self.anchors(ledger(10, 10)), [tile(95, 8, 10)]), ([], []))
        rows, extra = show(states, [gain(99, 2)], self.anchors(ledger()), [tile(95, 8, 12)])
        self.assertFalse(extra or rows[0]["area"])

    def test_pre_map_alternative_needs_a_fresh_boundary_for_that_item(self):
        checkpoint(self.db)
        for panel in ("merchant", "exchange", "salvage"):
            for witness in ("repeat", "clear", "new cell", "carried"):
                with self.subTest(panel=panel, witness=witness):
                    states = [state(0, 2), state(2, 4, panel=panel), state(4, 5), *journey()[1:]]
                    if witness != "new cell":
                        states[3]["inventory_probe_v1"].pop(0)
                    if witness in ("clear", "carried"):
                        counts = {NAME: 2} if witness == "carried" else {}
                        states[2]["bag"] = json.dumps(dict(counts=counts, stash=False))
                    point(states[3], 45, 2)
                    with patch("area_recovery.recent_tabs", return_value=[tile(95, 10, 12)]):
                        rows, extra = ae.display(self.folder, "s", 0, states, [gain(99, 2)],
                                                 self.anchors(ledger()), RATES)
                    self.assertFalse(extra)
                    expected = "East" if witness in ("clear", "new cell") else None
                    self.assertEqual(rows[0]["area"], expected)

    def test_later_independent_map_after_a_partial_deposit_and_focus_change(self):
        checkpoint(self.db)
        states = [state(0, 5), state(5, 35, "East"), state(35, 36, focus="background"),
                  state(36, 50, panel="stash"), state(50, 80, "West"), state(80, 100, panel="stash")]
        for i, t, n in ((1, 6, 2), (4, 52, 3)):
            point(states[i], t, 0)
            point(states[i], t + 15, n)
        for complete in (True, False):
            steps = [tile(42, 10, 12)]
            if complete:
                steps.append(tile(94, 12, 15))
            rows, extra = show(states, [gain(99, 5)], self.anchors(ledger(10, 15)), steps)
            self.assertFalse(extra)
            self.assertEqual([(p["area"], p["delta"]) for p in ae.area_parts(rows)],
                             [("East", 2), ("West" if complete else None, 3)])

    def test_one_carried_increment_is_not_two_portal_pickups(self):
        checkpoint(self.db, carried=3)
        states = [state(0, 5), state(5, 35, "East"), state(35, 50),
                  state(50, 80, "East"), state(80, 90), state(90, 100, panel="stash")]
        checks = self.anchors(ledger(10, 11, remaining=4))
        for t in (36, 37):
            point(states[2], t, 4)
        rows, _ = show(states, [gain(99, 1)], checks, [])
        self.assertEqual(rows[0]["allocation"][0]["units"], 1)
        for t in (55, 56):
            point(states[3], t, 4)
        rows, extra = show(states, [gain(99, 1)], checks, [])
        self.assertFalse(extra)
        self.assertEqual(sum(x["delta"] for x in ae.area_parts(rows)), 1)
