"""Mixed receipts test allocation only. Settlement is already authoritative."""
from copy import deepcopy
import json
import unittest

import area_evidence as ae
import monitor_data as md
import session_review as sr
from test_area_items import NAME, OTHER, anchor, gain, point, show, state, tile


def bag(units):
    return json.dumps(dict(stash=False, counts={NAME: units} if units else {}))


def outing(base=0, extra=0, keep=0):
    # A repeated field stack, independent home bag, panel, storage and price check.
    s = [
        state(0, 3, panel="stash"),
        state(3, 6, bag=bag(base)),
        state(6, 10, "East"),
        state(10, 11, "", kind="unknown", focus="unobserved"),
        state(11, 30, "East"),
        state(30, 32),
        state(32, 35, panel="vendor"),
        state(35, 38, bag=bag(base + 2)),
        state(38, 47, panel="exchange"),
        state(47, 50, bag=bag(base + 2 + extra)),
        state(50, 55, panel="stash", bag=bag(keep)),
        state(55, 56, "", kind="unknown", focus="unobserved"),
        state(56, 58, "", kind="unknown", focus="unobserved"),
        state(58, 65, panel="market"),
        state(65, 80, panel="stash"),
    ]
    point(s[1], 4, base)
    point(s[4], 19, base + 2)
    point(s[4], 23, base + 2)
    point(s[5], 31, base + 2)
    return s


def project(s, amount=2, start=0, keep=0, samples=(), **changes):
    return show(
        s, [gain(75, amount, **changes)], [anchor(1, 15, start), anchor(75, 15 + amount, keep)], samples
    )


class Mixed(unittest.TestCase):
    def test_split_cannot_promote_later_bag_growth_or_retime_receipt(self):
        for inc in (1, 17, 45):
            s = outing(extra=inc)
            point(s[8], 40, 3, panel="exchange")
            original = deepcopy(s)
            rows, pending = project(s, 2 + inc)
            self.assertFalse(pending)
            self.assertEqual(s, original)
            self.assertEqual(show(s, rows, [anchor(1, 15), anchor(75, 17 + inc)], []), (rows, []))
            (m,) = rows
            self.assertIsNone(m["area"])
            self.assertEqual((m["delta"], m["confirmed"], m["t"]), (2 + inc, 75, 75))
            self.assertIn("exchange", m["allocation"][0]["basis"])
            landed, residual = ae.area_parts(rows)
            self.assertEqual((landed["area"], landed["delta"], landed["observed_at"]), ("East", 2, 19))
            self.assertEqual((residual["area"], residual["delta"], residual["t"]), (None, inc, 75))
            self.assertAlmostEqual(landed["div"] + residual["div"], m["div"])
            (board,) = md.area_rows(s, (), rows, (), True, limit=None)
            (report,) = sr.area_performance(s, rows, settled=True)
            self.assertAlmostEqual(board.div, 0.04)
            self.assertAlmostEqual(board.rates()[1], report["focused_rate"])
            self.assertAlmostEqual(ae.summary(rows)["inferred_gross"], 0.04)

    def test_increment_only_after_reserve_or_prior_bank_transfer(self):
        for base in (1, 5):
            rows, _ = project(outing(base, keep=base + 2), start=base, keep=base + 2)
            self.assertEqual((rows[0]["area"], rows[0]["delta"]), ("East", 2))
            s = outing()
            self.assertIsNone(project(s, start=base)[0][0]["area"])
            rows, _ = project(s, start=base, samples=[tile(2, 15 - base, 15)])
            self.assertEqual(rows[0]["area"], "East")
            self.assertIsNone(project(s, start=base, samples=[tile(2, 15 - base, 16)])[0][0]["area"])

    def test_conversion_residual_and_no_synthetic_income(self):
        s = outing()
        rows, _ = project(s, 3)
        self.assertEqual(
            [(p["area"], p["delta"]) for p in ae.area_parts(rows)], [("East", 2), (None, 1)]
        )
        for n in (-1, 1):
            self.assertEqual(project(s, n), ([gain(75, n)], []))
        self.assertEqual(show(s, [], [anchor(1, 15), anchor(75, 15)], []), ([], []))
        self.assertEqual(show(s, [], [anchor(1, 15)], []), ([], []))
        self.assertEqual(
            show(s, [gain(75, 2)], [anchor(1, None), anchor(75, 17)], []), ([gain(75, 2)], [])
        )
        for change in [dict(non_field=True), dict(area="West"), dict(seen="Inventory")]:
            self.assertEqual(project(s, **change), ([gain(75, 2, **change)], []))

    def test_reject_consumption_withdrawal_and_unsupported_legs(self):
        for idx, change in [
            (1, dict(bag=None)),
            (1, dict(bag=bag(2))),
            (2, dict(seed="other")),
            (3, dict(login=True)),
            (4, dict(panel="exchange")),
            (5, dict(bag=bag(0))),
            (6, dict(bag=bag(1))),
            (7, dict(bag=bag(3))),
            (8, dict(panel="merchant")),
            (8, dict(panel="purchase")),
            (8, dict(panel="crafting")),
            (8, dict(bag=bag(0))),
            (9, dict(bag=None)),
            (9, dict(bag=bag(1))),
            (9, dict(bag=bag(3))),
            (10, dict(bag=None)),
            (10, dict(bag=bag(3))),
            (12, dict(unreliable=True)),
            (13, dict(code="Other", kind="map")),
            (13, dict(bag=bag(1))),
            (13, dict(panel="exchange")),
        ]:
            s = outing()
            s[idx].update(change)
            with self.subTest(idx=idx, change=change):
                self.assertEqual(project(s), ([gain(75, 2)], []))
        for slot, count in [(1, 0), (1, 1), (4, 2)]:
            s = outing()
            point(s[8], 43, count, index=slot, panel="exchange")
            self.assertEqual(project(s), ([gain(75, 2)], []))
        self.assertEqual(project(outing(), samples=[tile(51, 15, 12)]), ([gain(75, 2)], []))

    def test_partial_cell_brackets_without_inventing_a_total(self):
        s = outing()
        s[7].pop("bag")
        s[9].pop("bag")
        # An unrelated slot alone cannot prove retention.
        point(s[9], 48, 1, item="Divine Orb", index=4)
        self.assertIsNone(project(s)[0][0]["area"])
        point(s[9], 49, 2)
        self.assertEqual(project(s)[0][0]["area"], "East")
        # The same slot vacant, or no observation before the exchange.
        for idx in (5, 9):
            changed = deepcopy(s)
            if idx == 5:
                changed[idx].pop("inventory_probe_v1")
            else:
                point(changed[idx], 49.5, 0)
            self.assertIsNone(project(changed)[0][0]["area"])
        s = outing(extra=5)
        s[9].pop("bag")
        point(s[9], 49, 6)
        self.assertIsNone(project(s, 7)[0][0]["area"])

    def test_neither_repetition_nor_deposit_can_multiply_or_move_credit(self):
        s = outing(extra=5)
        for section in s:
            if section.get("inventory_probe_v1"):
                section["inventory_probe_v1"] *= 2
        first = gain(75, 7)
        rows, pending = show(s, [first], [anchor(1, 15), anchor(75, 22), anchor(79, 22)], [])
        self.assertFalse(pending)
        self.assertEqual(
            [(x["delta"], x["area"]) for x in ae.area_parts(rows)], [(2, "East"), (5, None)]
        )
        self.assertIsNone(project(s, 7, div=None)[0][0]["div"])
        self.assertIsNone(project(s, 7, div=None)[0][0]["area"])
        # A genuine later observation can contradict what first looked like a deposit.
        point(s[13], 60, 1, panel="market")
        self.assertEqual(project(s, 7), ([first], []))

    def test_unrelated_hold_does_not_erase_supported_amount(self):
        for panel in ("vendor", "market", "exchange"):
            s = outing()
            s[8]["panel"] = panel
            point(s[8], 42, 5, item=OTHER, index=8, panel=panel)
            self.assertEqual(project(s)[0][0]["area"], "East")
        s = outing()
        point(s[8], 42, 0, panel="exchange")
        self.assertEqual(project(s), ([gain(75, 2)], []))
