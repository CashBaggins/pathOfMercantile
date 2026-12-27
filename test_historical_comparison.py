"""Synthetic historical review inputs only."""
from copy import deepcopy
from decimal import Decimal
import json
import unittest

import historical_comparison as hc

REV = "base"


def source():
    movement = dict(item="Token", t=5, confirmed=6, delta=2, area=None, div=2.0, seen="Wallet check")
    cash = dict(lines=[dict(seq=4, category="Other", amount=-5)], totals={"Other": -5}, net=-5)
    v = dict(id="a", eligibility=dict(included=True), ended=True, start=0, end=20,
             opening=10, changes=[dict(seq=4, balance=5, net=-5, a=2, b=3)],
             history=dict(cash=cash), earnings=[movement], between_sessions=[],
             currency=[dict(t=6, event="Inventory", fixed=7)])
    return dict(review=v, located=[dict(movement)], activity={"market": 4, "unknown": 16},
                rates={"Token": 1}, refs={"gold/4": {"wallet_id": "receipt"},
                                          "currency/0": {"csv_rows": [3]}})


def paired():
    right = source()
    right["review"].update(id="b", start=30, end=50, changes=[], earnings=[],
                           between_sessions=[dict(t=33, items={"Token": -3})],
                           currency=[dict(t=33, event="Inventory", fixed=8)])
    right.update(located=[], rates={"Token": 2})
    left = dict(session="a", start=5, mark=0, open=0, delta=2, stop=7,
                carry_qty={"Token": 5}, close_qty={"Token": 7}, opening_qty={}, performance_qty={"Token": 2})
    other = dict(session="b", start=7, mark=7, open=-6, delta=0, stop=8,
                 carry_qty={"Token": 7}, close_qty={"Token": 4}, opening_qty={"Token": -3}, performance_qty={})
    event = dict(session="a", asset="Token", qty=-2, capture="poll", utc=hc._utc(9),
                 method="crafting", posting=False, gold_added=0, income_added=0, confidence="review")
    pair = dict(kind="paired", posting=False, session_id="a", following="b", decisions=[event],
                amounts={"Token": -2}, previous=[left, other])
    spend = dict(kind="purchase", posting=False, session_id="b", from_session="a", quantity=-1,
                 opening_residual=-1, asset="Token", evidence=["purchase"], confidence="review",
                 fee_sequences=[])
    return right, pair, spend


def packet(sources, *rows):
    return dict(revision=REV, entries=[hc.pin(sources, row, REV) for row in rows])


class Compare(unittest.TestCase):
    def setUp(self):
        self.sources = {"a": source()}
        self.gold = dict(session_id="a", kind="gold", posting=False, channel="review", confidence="split",
                         asset="Gold", signed_qty=-5, at_utc=hc._utc(3), previous_utc=hc._utc(2),
                         wallet_id="receipt", balance=5, seq=4, native=[["Other", -5]],
                         proposed=[["Fees", -8], ["Vendor", 3]])
        self.area = dict(session_id="a", kind="currency", posting=False, channel="review", index=0,
                         asset="Token", at_utc=hc._utc(5), confirmed_utc=hc._utc(6), signed_qty=2,
                         csv_rows=[3], closing_div=2., confidence="inferred", native={},
                         proposed={"East": 1, "West": 1})

    def apply(self, *rows, purchases=False):
        return hc.project(self.sources, packet(self.sources, *rows), revision=REV, purchases=purchases)

    def test_split_conservation_duplicates_disable_and_reapply(self):
        base = deepcopy(self.sources)
        p = packet(base, self.gold, self.area, self.gold, self.area)
        out = hc.project(self.sources, p, revision=REV)
        self.assertEqual(hc.project(out, p, revision=REV), out)
        self.assertEqual(hc.project(out, revision=REV), base)
        self.assertEqual(hc.project(out, p, revision="other"), base)
        self.assertEqual(self.sources, base)
        self.assertEqual(len(out["a"]["comparison"]["area"]), 1)
        totals = hc.summary(out["a"])
        self.assertEqual(totals["gold"]["net"], -5)
        self.assertEqual(totals["gold"]["categories"]["Fees"], -8)
        self.assertEqual((totals["additional_inferred"], totals["unassigned"]), (2, 0))
        self.assertEqual(hc.summary(base["a"])["unassigned"], 2)

    def test_newer_origin_is_not_replaced(self):
        p = packet(self.sources, self.gold, self.area)
        self.sources["a"]["review"]["gold_returns"] = {"4": {"basis": "new interpretation"}}
        out = hc.project(self.sources, p, revision=REV)
        self.assertEqual(list(out["a"]["comparison"]), ["area"])

    def test_one_stale_link_is_local(self):
        for key, value in (("asset", "B"), ("session_id", "b"), ("index", -1), ("signed_qty", -2),
                           ("confirmed_utc", hc._utc(7)), ("at_utc", hc._utc(4)), ("csv_rows", [9])):
            p = packet(self.sources, deepcopy(self.area), self.gold)
            p["entries"][0]["row"][key] = value
            out = hc.project(self.sources, p, revision=REV)
            self.assertEqual(list(out["a"]["comparison"]), ["gold"], key)
        p = packet(self.sources, self.area, self.gold)
        self.sources["a"]["refs"]["gold/4"]["wallet_id"] = "other"
        self.assertEqual(list(hc.project(self.sources, p, revision=REV)["a"]["comparison"]), ["area"])

    def test_mixed_sources_or_conflicts_do_not_create_credit(self):
        for change in (dict(merchant_evidence=["sale", "collection"]), dict(attempt_id="trade"),
                       dict(proposed={"East": 3}), dict(conflicts=["transfer"]), dict(posting=True)):
            self.assertEqual(self.apply(dict(self.area, **change)), self.sources)
        self.assertEqual(self.apply(self.gold, dict(self.gold, proposed=[["Fees", -5]])), self.sources)
        self.assertEqual(self.apply(dict(self.gold, proposed=[["Vendor", 3]])), self.sources)
        for flag in ("area", "allocation", "area_offset", "non_field"):
            self.sources["a"]["located"][0][flag] = True
            self.assertEqual(self.apply(self.area), self.sources)
            self.sources["a"]["located"][0][flag] = None

    def test_stale_estimate_and_interruption(self):
        p = packet(self.sources, self.area)
        self.sources["a"]["located"][0]["confirmed"] = None
        out = hc.project(self.sources, p, revision=REV)
        self.assertNotIn("unassigned", hc.summary(out["a"]))
        self.assertEqual(out, self.sources)
        p = packet(self.sources, self.gold)
        self.sources["a"]["review"]["ended"] = False
        self.assertEqual(hc.project(self.sources, p, revision=REV), self.sources)
        activity = dict(kind="activity", posting=False, session_id="a", before={"unknown": 20},
                        source="clock", seconds=self.sources["a"]["activity"])
        self.assertEqual(self.apply(activity)["a"]["comparison"]["activity"]["seconds"]["market"], 4)
        self.assertEqual(self.apply(dict(activity, before={"unknown": 24})), self.sources)
        overlap = [(hc._utc(2), hc._utc(6), 1), (hc._utc(5), hc._utc(8), 2)]
        self.assertEqual(self.apply(dict(activity, spans=overlap)), self.sources)

    def test_trade_is_an_annotation_no_automatic_settlement(self):
        link = dict(source_id="x", attempt_id="try", scanner_session="s", scan_key="one", scan=3,
                    alert_utc=hc._utc(1), at=hc._utc(5))
        self.sources["a"]["refs"]["currency/0"]["attempt"] = link
        row = dict(self.area, scan=3, attempt_id="try", trade=dict(
            link, settlement=False, credit=False, footage="review", expected_rows=2))
        out = self.apply(row, row, self.area)
        self.assertEqual(hc.summary(out["a"])["reviewed_attempts"], {"try": "partial evidence"})
        self.assertEqual(hc.summary(out["a"])["unassigned"], 2)
        for key in ("settlement", "credit", "scanner_session", "source_id", "attempt_id", "at"):
            self.assertEqual(self.apply(dict(row, trade=dict(row["trade"], **{key: True}))), self.sources)

    def test_pair_offset_and_optional_purchase(self):
        self.sources["b"], pair, expense = paired()
        out = self.apply(pair, pair, expense)
        first = out["a"]["comparison"]["wallet"]["adjusted"]
        second = out["b"]["comparison"]["wallet"]["adjusted"]
        self.assertEqual(tuple(map(Decimal, [first["stop"], second["start"], second["mark"],
                                             second["open"], second["delta"], second["stop"]])),
                         (5, 5, 5, -2, 0, 8))
        adjusted = self.apply(pair, expense, expense, purchases=True)
        json.dumps(adjusted, allow_nan=False)
        other = adjusted["b"]["comparison"]["wallet"]["adjusted"]
        self.assertEqual(tuple(Decimal(other[k]) for k in ("open", "delta", "stop")), (0, -2, 8))
        self.assertEqual(self.apply(expense, purchases=True), self.sources)
        wrong = self.apply(pair, dict(expense, quantity=-2), purchases=True)
        self.assertEqual(wrong, out)

    def test_pair_fails_together_without_suppressing_independent_sources(self):
        self.sources["b"], pair, _ = paired()
        p = packet(self.sources, self.gold, pair)
        for key in ("rates", "review"):
            inputs = deepcopy(self.sources)
            if key == "rates":
                inputs["b"]["rates"]["Token"] = 3
            else:
                inputs["b"]["review"]["ended"] = False
            out = hc.project(inputs, p, revision=REV)
            self.assertNotIn("comparison", out["b"])
            self.assertEqual(list(out["a"]["comparison"]), ["gold"])
        self.assertEqual(self.apply(dict(pair, decisions=pair["decisions"] * 2)), self.sources)
        self.assertEqual(self.apply(dict(pair, amounts={"Token": 9})), self.sources)
        for k, val in (("method", "deposit"), ("income_added", 2), ("utc", hc._utc(4))):
            event = dict(pair["decisions"][0], **{k: val})
            self.assertEqual(self.apply(dict(pair, decisions=[event])), self.sources)
