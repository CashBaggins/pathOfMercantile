"""Synthetic signed receipts, no profile or recorder required."""
from copy import deepcopy
import unittest
from unittest.mock import MagicMock, patch

import area_evidence as area
import session_economy as economy
from test_gui_evidence import span, move, bag, ITEM


def home(t, n=None, panel="exchange", **other):
    return span(t, kind="hideout", panel=panel, bag=bag(n) if n is not None else None, **other)


def trip():
    return [home(0, 0), span(1), home(2, 0), home(3, 4), home(4, panel="stash")]


def located(states, after=0, delta=1):
    row = move(t=4.5, confirmed=4.5, delta=delta)
    anchors = [(0.1, {ITEM: 6}, {}, None), (4.5, {ITEM: 6 + delta}, {ITEM: after}, None)]
    original = dict(row)
    result, = area.classify(states, [row], anchors)
    assert original == row
    return result


def wallet():
    return [
        dict(event="Scan", scan="7", t=2),
        dict(event="Inventory", scan="7", lower=1, t=5, observed=4.8, items={ITEM: 1}),
    ]


def movements():
    return [dict(move(t=5, confirmed=5), non_field="exchange interval")]


def gold():
    return [dict(seq=i, a=i-0.25, b=i, net=n, mixed=False, away=False,
                 kind="hideout", panels=["exchange"], label="unresolved",
                 movement=[], trade=None) for i, n in [(3, -90), (4, 20)]]


def window(markers=None, rows=None, changes=None, states=None):
    return list(economy._windows(markers or wallet(), rows or movements(),
                                 changes or gold(), states or trip()))


class ExchangeTests(unittest.TestCase):
    def test_larger_pickup_is_not_net_profit(self):
        for states, after in ((trip(), 0), ([home(0), home(1, 0), home(2, 0),
                                              home(3, 4), home(4, 4)], 4)):
            m = located(states, after)
            self.assertEqual(m["non_field"], "exchange interval")
            self.assertEqual((m["delta"], m["div"], m["t"]), (1, 0.31, 4.5))
            self.assertEqual(m["exchange_observation"]["seen"], 3)
            self.assertIsNone(m["area"])
            self.assertEqual(area.summary([m])["hub_gross"], 0.31)
        self.assertFalse(located(trip(), delta=0).get("non_field"))

    def test_competition_still_matters_after_return(self):
        for i, s in [(0, home(0, panel="merchant")), (1, span(1, bag=bag(1))),
                     (1, span(1, bag_items={ITEM: 1})), (1, span(1, login=True)),
                     (1, span(1, focus="unobserved")), (1, span(1, b=1.5)),
                     (2, home(2, 0, panel="stash")), (2, home(2)), (2, home(2, 1)),
                     (3, home(3, 4, panel=None)), (3, home(3, 4, focus="background")),
                     (4, home(4, 0, panel=None))]:
            states = trip()
            states[i] = s
            with self.subTest(i=i, s=s):
                self.assertFalse(located(states).get("non_field"))

    def test_one_window_for_same_scan_id_and_first_check_only(self):
        markers = wallet()
        markers.append(dict(markers[-1], lower=5, observed=7.8, t=8))
        rows = movements() + [dict(movements()[0], t=8, confirmed=8)]
        flow, = window(markers, rows)
        self.assertEqual(flow["indices"], [0])
        self.assertEqual((flow["paid"], flow["returned"], flow["value"]), (90, 20, 0.31))
        self.assertEqual(window(markers[1:]), [])
        self.assertEqual(window(rows=[move(t=5, confirmed=5)]), [])
        self.assertEqual(window(rows=rows[:1]*2), [])
        self.assertEqual(window(rows=[dict(rows[0], exchange_observation={"seen": 1})]), [])
        self.assertEqual(window(states=[home(1, 1), home(2, 0), home(3, 0)]), [])
        self.assertTrue(window(changes=[dict(gold()[0], visibility="gap")])[0]["gap"])
        self.assertEqual(window(rows=[dict(rows[0], area="Held")]), [])
        self.assertEqual(window(changes=gold()*2), [])
        self.assertEqual(window(changes=[gold()[0], dict(gold()[1], net=91)]), [])
        self.assertEqual(window(changes=[dict(gold()[0], mixed=True)]), [])
        self.assertEqual(window(changes=[dict(gold()[0], trade="Scan 8 · Review")]), [])
        self.assertEqual(window(states=[home(3, panel="merchant")]), [])

    def test_mixed_window_is_not_an_item_assignment(self):
        markers = wallet()
        markers[1].update(items={ITEM: 1, "Transit": -2}, partial=True)
        rows = movements() + [move(item="Transit", delta=-2, div=-0.25, t=5, confirmed=5)]
        original = deepcopy(rows)
        flow, = window(markers, rows, states=[home(2, 0), home(3, 1), home(4)])
        self.assertTrue(flow["partial"])
        self.assertEqual(flow["indices"], [0, 1])
        self.assertEqual(flow["exchange"], [0])
        self.assertAlmostEqual(flow["value"], 0.06)
        self.assertEqual(rows, original)
        self.assertFalse(window(markers, rows[:1]))

    def test_signed_statement_independent_of_valuation_and_protected_splits(self):
        lines = [dict(seq=g["seq"], amount=g["net"], basis="unresolved",
                      category="Other gains" if g["net"] > 0 else "Unassigned costs",
                      measured=True, comparable=True, campaign=None) for g in gold()]
        h = dict(cash=dict(lines=lines), focus=[20, 20])
        original = deepcopy(h)
        flow, = window(rows=[dict(movements()[0], div=None)])
        self.assertIsNone(flow["value"])
        detail = economy._cash(h, [flow], gold())
        self.assertEqual(h, original)
        self.assertEqual(detail["cash"]["net"], -70)
        self.assertEqual(detail["cash"]["costs"], 70)
        self.assertEqual(detail["cash"]["receipts"], 0)
        self.assertEqual(detail["rates"], [0, 0])
        lines[0]["reviewed"] = True
        lines[1]["links"] = [2]
        self.assertIsNone(economy._cash(h, [flow], gold()))
        lines[1]["links"] = []
        lines[1]["amount"] = 5
        lines.append(dict(lines[1], amount=15))
        self.assertIsNone(economy._cash(h, [flow], gold()))


class MerchantTests(unittest.TestCase):
    def setUp(self):
        self.event = dict(id="receipt", kind="collection", status="review", t=4,
                          merchant_before={ITEM: 2}, merchant_after={ITEM: 1},
                          bag_before={ITEM: 7}, bag_after={ITEM: 8},
                          evidence=dict(earliest=3, confirmed=4.2, reason="partial"))
        self.notice = dict(id="notice", kind="sale", t=2.5, amount=1, currency=ITEM)

    def pair(self, *events):
        return list(economy._merchant(wallet(), [move(t=5, confirmed=5)], events))

    def test_notice_repeats_single_credit(self):
        pair, = self.pair(self.event, self.notice, dict(self.notice, id="again", t=2.6))
        self.assertTrue(pair["review"])
        self.assertEqual(len(pair["notices"]), 2)
        self.assertEqual(pair["index"], 0)
        self.assertFalse(self.pair(dict(self.event, status="clear"))[0]["review"])

    def test_conflicts_mixed_time_and_missing_receipts(self):
        self.assertFalse(self.pair(self.notice))
        self.assertFalse(self.pair(self.event))
        self.assertFalse(self.pair(self.event, self.event, self.notice))
        self.assertFalse(self.pair(dict(self.event, bag_before={}), self.notice))
        self.assertFalse(list(economy._merchant(wallet()*2, [move(t=5, confirmed=5)],
                                                 [self.event, self.notice])))
        self.assertFalse(self.pair(self.event, dict(self.notice, t=0)))
        self.assertFalse(self.pair(self.event, dict(self.notice, amount=2)))
        self.assertFalse(self.pair(dict(self.event, bag_after={ITEM: 7}), self.notice))
        self.assertFalse(self.pair(dict(self.event, evidence=dict(earliest=0, confirmed=4.1)), self.notice))
        self.assertFalse(list(economy._merchant(wallet(), movements(), [self.event, self.notice])))

    def test_bad_merchant_archive_does_not_discard_trade_evidence(self):
        data = dict(currency=wallet(), changes=gold(), states=trip(), ended=True, id="id", warnings=[])
        with patch.object(economy, "_merchant_events", side_effect=ValueError()):
            result = economy.project(None, data, movements() + [move(t=7, confirmed=7)])
        self.assertEqual(result["windows"][0]["paid"], 90)
        self.assertEqual(len(data["warnings"]), 1)
        self.assertNotIn("merchant", result)

    def test_late_recognition_deferred(self):
        with patch.object(economy, "LiveFeed") as feed:
            producer = feed.return_value
            producer.db.execute.return_value.fetchall.return_value = [("id", "closed")]
            producer.pending = 1
            self.assertFalse(economy._merchant_events(MagicMock(), "id"))
            producer.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
