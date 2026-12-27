"""Synthetic closed-review cases. No profile, capture or trade service."""
from copy import deepcopy
import json
import math
import unittest

from area_evidence import area_parts
from area_items import Stack
import historical_analysis as history
import report_origin
import session_economy as economy


def state(i, panel=None, counts=None, *, field=False):
    s = dict(a=i, b=i+1, focus="foreground", code="M" if field else "H",
             kind="map" if field else "hideout", panel=panel, seed="x", wallet="visible")
    if counts is not None:
        s["bag"] = json.dumps(dict(stash=panel == "stash", counts=counts))
    return s


def movement(i, amount, closing):
    return dict(seq=i, a=i+.2, b=i+.7, balance=closing, net=amount, kind="hideout",
                panels=["exchange"], label="Exchange visible", code="H", visibility="visible",
                mixed=False, away=False, movement=[], trade=None)


def report(states, changes):
    lines = []
    for g in changes:
        category, basis = history.infer(g)
        lines.append(dict(seq=g["seq"], amount=g["net"], category=category, basis=basis,
                          measured=True, comparable=True, campaign="Unknown"))
    cash = history.totals_for(lines, changes)
    return dict(currency=[], states=states, changes=changes, end=states[-1]["b"], ended=True,
                history=dict(cash=cash, focus=[3600, 1800]), warnings=[])


class ChargeTests(unittest.TestCase):
    def setUp(self):
        self.states = [state(1, "exchange"), state(2), state(3, "exchange")]
        self.events = [movement(1, -70, 30), movement(3, 40, 70)]

    def test_return_reduces_spending_and_receipts_once_without_a_scan(self):
        d = report(self.states, self.events)
        before = deepcopy(d)
        view = economy.project(None, d, [])
        self.assertEqual(d, before)
        cash = view["cash"]
        self.assertEqual((cash["receipts"], cash["costs"], cash["net"]), (0, 30, -30))
        self.assertEqual(cash["totals"], {"Other exchange fees": -70, "Exchange returns": 40})
        self.assertEqual(view["rates"], [0, 0])
        self.assertEqual([l["amount"] for l in cash["lines"]], [-70, 40])
        self.assertFalse(economy._cash(dict(cash=cash), [], self.events, self.states))
        d["enrichment"] = {"pinned": True}
        self.assertNotIn("cash", economy.project(None, d, []))

    def test_competing_activity_or_bad_bridge_preserves_independent_debit(self):
        for change in (dict(panel="vendor"), dict(panel="stash"), dict(focus="background"),
                       dict(login=True), dict(wallet="hidden"), dict(code="elsewhere"),
                       dict(a=2.1), dict(unreliable=True)):
            with self.subTest(change=change):
                states = deepcopy(self.states)
                states[1].update(change)
                d = report(states, self.events)
                q = economy.project(None, d, [])
                self.assertEqual(q["cash"]["totals"], {"Other exchange fees": -70, "Other gains": 40})
                self.assertEqual(q["rates"], [40, 80])
        for replacement in (movement(3, 40, 71), movement(3, 71, 101),
                            dict(self.events[1], visibility="gap"), dict(self.events[1], mixed=True)):
            d = report(self.states, [self.events[0], replacement])
            self.assertNotIn("Exchange returns", economy.project(None, d, [])["cash"]["totals"])

    def test_unmatched_reviewed_and_duplicate_debits(self):
        for events in (self.events[1:], self.events[:1] + self.events):
            self.assertFalse(economy.project(None, report(self.states, events), []))
        for patch in (dict(reviewed=True), dict(links=[2]), dict(trade_match=True), dict(note="Other")):
            d = report(self.states, self.events)
            d["history"]["cash"]["lines"][0].update(patch)
            self.assertFalse(economy.project(None, d, []))


def stack(at, units):
    return Stack(at-1, "M", "x", "Island", at, units, 0, False, at-.5, True, False, 4,
                 carry_reset=at-2)


def case(conversion):
    states = [state(i) for i in range(10)]
    if conversion:
        old, close, middle = 10, 24, 12
        states[2] = state(2, field=True)
        states[3] = state(3, counts={"Token": 1})
        states[4] = state(4, "stash", {"Token": 1})
        states[5] = state(5, "exchange", {"Token": 1})
        states[6] = state(6, counts={"Coin": 12})
        changes = [movement(5, -7, 40)]
        stacks = {"Token": [stack(3, 1)]}
        exposure = {"Token": {3: {4: 1}, 5: {None: 1}}, "Coin": {6: {None: 12}}}
        level = 4
    else:
        old, close, middle = 50, 35, 30
        states[1] = state(1, "exchange", {})
        states[3] = state(3, "stash", {})
        states[4] = state(4, field=True)
        states[5] = state(5, counts={"Coin": 3})
        changes = [movement(1, -7, 40)]
        stacks = {"Coin": [stack(5, 3)]}
        exposure = {"Coin": {1.8: {3: 2}, 2: {3: 2}, 5: {4: 3}},
                    "Other": {1.8: {2: 1}, 2: {2: 1}}}
        level = 2
    states[8] = state(8, "stash", {})
    row = dict(t=9, confirmed=9, seen="Wallet check", item="Coin", delta=close-old,
               area=None, div=(close-old)/10)
    if conversion:
        row["allocation"] = [dict(area="M", scene="Island", units=2, tab_at=4),
                             dict(area=None, scene="Unassigned", units=12)]
    series = {level: ("a", (10, 20), middle, None), 8: ("b", (10, 20), close, None)}
    return (report(states, changes), [row],
            dict(anchors=[(0, {"Coin": old}, {}, None), (9, {"Coin": close}, {}, None)],
                 paired={"Coin": series}, tabs={"Coin": dict(series)}, stacks=stacks, exposure=exposure))


def project(d, rows, proof, **extra):
    view = economy.project(None, d, [])
    view.update(extra)
    return report_origin.reconcile(d, rows, view, **proof)


class OriginTests(unittest.TestCase):
    def test_spend_and_returned_principal_do_not_hide_later_pickups(self):
        d, rows, proof = case(False)
        original = deepcopy((d, rows, proof))
        (p,), result = project(d, rows, proof)
        self.assertEqual((p["units"], p["outflow"], p["low"]), (3, 18, 32))
        self.assertEqual([r["delta"] for r in result], [-18, 3])
        self.assertEqual(sum(r["delta"] for r in result), -15)
        self.assertAlmostEqual(math.fsum(r["div"] for r in result), -1.5)
        self.assertEqual((d, rows, proof), original)
        self.assertEqual(project(d, rows, proof), ([p], result))
        self.assertFalse(project(d, result, proof)[0])

    def test_zero_principal_requires_a_complete_view(self):
        d, rows, proof = case(False)
        for feed in ("tabs", "paired"):
            proof[feed]["Coin"][2] = ("a", (10, 20), 32, None)
        proof["exposure"]["Coin"] = {5: {4: 3}}
        self.assertFalse(project(d, rows, proof)[0])
        d["states"][2] = state(2, counts={"Other": 1})
        self.assertEqual(project(d, rows, proof)[0][0]["units"], 3)
        d["states"][2] = state(2, counts={"Other": 1, "Coin": 1})
        self.assertFalse(project(d, rows, proof)[0])

    def test_low_stash_or_fee_alone_never_proves_spending(self):
        for missing in ("Other", "Coin"):
            d, rows, proof = case(False)
            del proof["exposure"][missing]
            self.assertFalse(project(d, rows, proof)[0])
        d, rows, proof = case(False)
        proof["exposure"]["Coin"][3.5] = {7: 3}
        self.assertFalse(project(d, rows, proof)[0])
        d, rows, proof = case(False)
        d["states"][5].pop("bag")
        self.assertFalse(project(d, rows, proof)[0])
        d, rows, proof = case(False)
        rows[0]["area_offset"] = 18
        self.assertFalse(project(d, rows, proof)[0])

    def test_conversion_only_uses_residual_and_one_mark(self):
        d, rows, proof = case(True)
        (p,), result = project(d, rows, proof)
        self.assertEqual((p["units"], p["source"], p["area"]), (12, "Token", "M"))
        self.assertEqual([r["delta"] for r in area_parts(result)], [2, 12])
        self.assertAlmostEqual(sum(r["div"] for r in area_parts(result)), rows[0]["div"])
        self.assertEqual(rows[0]["allocation"][-1]["area"], None)
        self.assertFalse(project(d, result, proof)[0])
        rows[0]["div"] = None
        self.assertIsNone(project(d, rows, proof)[0][0]["div"])

    def test_sale_supported_but_origin_unknown_or_already_counted(self):
        for what in ("missing", "booked", "mixed", "retrieval"):
            d, rows, proof = case(True)
            if what == "missing":
                proof["stacks"].clear()
            elif what == "booked":
                rows.append(dict(t=3, item="Token", confirmed=4, area="M", delta=1))
            elif what == "mixed":
                proof["exposure"]["Token"][4] = {4: 1, 5: 1}
            else:
                d["states"][4] = state(4, "stash", {})
            (p,), result = project(d, rows, proof)
            self.assertNotIn("area", p)
            self.assertEqual(result, rows)

    def test_no_matching_deposit_or_several_orders_stay_unresolved(self):
        for conversion in (True, False):
            d, rows, proof = case(conversion)
            self.assertFalse(project(d, rows, dict(proof, paired={}, tabs={}))[0])
            extra = movement(7, -3, 37)
            multi = report(d["states"], [*d["changes"], extra])
            multi["states"][7] = state(7, "exchange")
            self.assertFalse(project(multi, rows, proof)[0])
            d, rows, proof = case(conversion)
            self.assertFalse(project(d, rows * 2, proof)[0])
            d["area_estimates"] = [dict(item="Coin", provisional=True)]
            self.assertFalse(project(d, rows, proof)[0])
            d.pop("area_estimates")
            proof["anchors"][0][2]["Coin"] = 1
            self.assertFalse(project(d, rows, proof)[0])

    def test_no_credit_for_unsold_transfer_competing_source_or_prior_claim(self):
        for replacement in (state(6, counts={"Token": 1, "Coin": 12}),
                            state(6, "stash", {"Coin": 12}), state(6, counts={"Coin": 11}),
                            state(6, "merchant", {"Coin": 12}), state(6, "exchange", {})):
            d, rows, proof = case(True)
            d["states"][6] = replacement
            self.assertFalse(project(d, rows, proof)[0])
        for conversion in (True, False):
            d, rows, proof = case(conversion)
            self.assertFalse(project(d, rows, proof, merchant=[dict(index=0)])[0])
            self.assertFalse(project(d, rows, proof, windows=[dict(indices=[0])])[0])
            d["states"][7]["panel"] = "exchange"
            self.assertFalse(project(d, rows, proof)[0])
            d["states"][7] = state(7)
            proof["tabs"]["Coin"][8] = ("b", (10, 20), 21, None)
            self.assertFalse(project(d, rows, proof)[0])
            proof["tabs"].clear()
            d["changes"] = []
            self.assertFalse(project(d, rows, proof)[0])
