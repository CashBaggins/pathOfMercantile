"""Independent item histories across page echoes, portal returns and later checks."""
from copy import deepcopy
import json
import unittest

import area_evidence as ae
import monitor_data as md
import session_review as sr
from test_area_items import NAME, OTHER, anchor, gain, point, show, stamp, state, tile
from test_area_held import held, route


def deferred(t, page="ritual"):
    scope = dict(panel=page, confirmed=[OTHER], blocked=[NAME], deferred=[NAME],
                 unresolved={NAME: stamp(1)}, views={page: dict(at=stamp(t - .1))})
    return anchor(t, 10, scope=scope)


def visits():
    return [anchor(1.1, 10, scope=dict(panel="currency_partial", confirmed=[NAME],
                                       scoped_bag={}, visible_at=1)), held(), deferred(97)]


class Echo(unittest.TestCase):
    def test_carry_without_funding_then_settle_once(self):
        checks = visits() + [deferred(98, "essence")]
        before = deepcopy(checks)
        for cut in (2, 3, 4):
            rows, pending = show(route(), anchors=checks[:cut])
            self.assertEqual(rows, [])
            self.assertEqual([(e["area"], e["delta"], e["tab_at"]) for e in pending], [("East", 2, 95)])
            self.assertTrue(pending[0]["provisional"])
            self.assertIsNone(ae.opening_for(checks[:cut], 99, NAME))
            self.assertIsNone(ae.bag_units(checks[cut - 1], NAME))
        out, pending = show(route(), [gain(99, 2)], [*checks, anchor(99, 12)])
        self.assertEqual(before, checks)
        self.assertFalse(pending)
        self.assertEqual((out[0]["area"], out[0]["confirmed"]), ("East", 99))
        self.assertEqual(ae.summary(out)["inferred_gross"], .04)
        self.assertEqual(show(route(), out, [*checks, anchor(99, 12)]), (out, []))

    def test_earlier_echo_does_not_invalidate_an_independent_item_or_undo_a_failure(self):
        for change in (dict(held=[NAME]), dict(confirmed=[NAME]), dict(overlap=[NAME]),
                       dict(corrections=[NAME]), dict(invalid=True), dict(manual=[NAME]),
                       dict(portable=[NAME]), dict(bag_aliases=[NAME]), dict(panel="currency"),
                       dict(unresolved={NAME: None}), dict(unresolved={NAME: stamp(95)}),
                       dict(views={"ritual": dict(at=stamp(97), unknown=[NAME])}),
                       dict(views={"ritual": dict(at=stamp(100))})):
            checks = visits()
            checks[-1][3].update(change)
            checks.extend([deferred(98), anchor(99, 12)])
            self.assertEqual(show(route(), [gain(99, 2)], checks), ([gain(99, 2)], []), change)
        checks = visits()
        checks[-1][3].update(held=[OTHER])
        self.assertTrue(show(route(), anchors=checks)[1])
        for fresh in (held(97.5, visible=None), held(97.5, visible=11), anchor(97.5, 10),
                      anchor(97.5, 11, scope=deferred(97.5)[3]),
                      anchor(97.5, 10, 1, scope=deferred(97.5)[3])):
            self.assertFalse(show(route(), anchors=checks + [fresh, deferred(98)])[1])

    def test_unchanged_checkpoint_carries_only_a_known_hold(self):
        checks = visits()
        t, _, bag, scope = checks[-1]
        checks[-1] = t, None, bag, scope
        self.assertTrue(show(route(), anchors=checks)[1])
        self.assertFalse(show(route(), anchors=checks[::2])[1])
        checks[0] = anchor(1.1, 10, scope=dict(panel="currency", views={"currency": {"at": stamp(1)}}))
        self.assertTrue(show(route(), anchors=checks)[1])
        checks[0] = anchor(1.1, 10)
        self.assertFalse(show(route(), anchors=checks)[1])

    def test_missing_prior_hold_transfer_and_partial_settlement(self):
        checks = visits()
        self.assertFalse(show(route(), anchors=checks[::2])[1])
        self.assertFalse(show(route(), anchors=checks + [anchor(99, 10)])[1])
        self.assertFalse(show(route(), anchors=checks, samples=[tile(95, 10, 12), tile(98, 12, 10)])[1])
        for n, expected in ((1, [(None, 1)]), (3, [("East", 2), (None, 1)])):
            rows, pending = show(route(), [gain(99, n)], checks + [anchor(99, 10 + n)])
            self.assertEqual([(x["area"], x["delta"]) for x in ae.area_parts(rows)], expected)
            self.assertFalse(pending)


def retained(start=0):
    states = [
        state(0, 5), state(5, 20, "East"), state(20, 24, panel="vendor"),
        state(24, 26), state(26, 28, panel="stash"), state(28, 50, "East"),
        state(50, 55), state(55, 64, panel="vendor"), state(64, 68, panel="market"),
        state(68, 75), state(75, 90, panel="stash"),
    ]
    states[2].update(bag=json.dumps(dict(counts={NAME: start} if start else {}, stash=False)))
    point(states[3], 25, start)
    if start:
        point(states[1], 9, start)
    for t in (51, 52):
        point(states[6], t, start + 2)
    point(states[9], 69, start + 2)
    point(states[10], 85, start + 2, tag="inventory_v1", panel="currency", guard="Reading")
    return states


def compare(states, start=0, *, receipt=None, samples=(), closing=None):
    return show(states, [receipt or gain(88, 2)],
                [anchor(1, 10, start), closing or anchor(88, 12, start + 2)], samples)


class KeptStack(unittest.TestCase):
    def test_trips_either_side_of_a_vendor_then_price_search_then_deposit(self):
        for n in (0, 4):
            states = retained(n)
            self.assertEqual(show(states, [], [anchor(1, 10, n)], samples=[]), ([], []))
            rows, pending = compare(states, n)
            self.assertFalse(pending)
            self.assertEqual([(x["observed_at"], x["delta"], x["area"]) for x in rows], [(51, 2, "East")])
            self.assertEqual(rows[0]["t"], 88)
            self.assertTrue(rows[0]["inferred"])
            board, = md.area_rows(states, (), rows, (), True, limit=None)
            report, = sr.area_performance(states, rows, settled=True)
            self.assertEqual(board.div, .04)
            self.assertEqual(board.rates()[1], report["focused_rate"])
            posted, extra = show(states, [gain(88, 2)], [anchor(1, 10, n), anchor(88, 12, n + 2),
                                                         anchor(89, 12)], samples=[])
            self.assertFalse(extra)
            self.assertEqual(posted, rows)

    def test_actual_competitors_and_inconsistent_history(self):
        for idx, change in [(4, dict(panel="exchange")), (5, dict(login=True)),
                            (6, dict(panel="vendor")), (6, dict(focus="unobserved")),
                            (8, dict(panel="merchant")), (8, dict(panel="purchase")),
                            (8, dict(panel="crafting")), (8, dict(panel="salvage")),
                            (8, dict(bag_items={NAME: 1})), (9, dict(bag='{"counts":{},"stash":false}')),
                            (10, dict(inventory_v1=[]))]:
            s = retained()
            s[idx].update(change)
            self.assertEqual(compare(s), ([gain(88, 2)], []), change)
        for n in (0, 4):
            for amount, slot in ((0, 1), (2, 2), (1, 1)):
                s = retained(n)
                point(s[9], 72, amount, index=slot)
                self.assertEqual(compare(s, n), ([gain(88, 2)], []))
            s = retained(n)
            self.assertEqual(compare(s, n, samples=[tile(27, 10 - n, 9 - n)]), ([gain(88, 2)], []))
            self.assertEqual(compare(s, n, closing=anchor(88, 12, n + 1)), ([gain(88, 2)], []))
            for m in (gain(88, 2, non_field="exchange interval"), gain(88, 3), gain(88, -2)):
                self.assertEqual(compare(s, n, receipt=m), ([m], []))

    def test_only_relevant_panel_changes_break_the_link(self):
        for idx, amount in ((4, 2), (7, 0), (8, 3)):
            s = retained()
            point(s[idx], s[idx]["a"] + .1, amount, panel=s[idx]["panel"])
            self.assertEqual(compare(s), ([gain(88, 2)], []))
        s = retained()
        point(s[7], 56, 9, index=11, item="Orb of Transmutation", panel="vendor")
        point(s[8], 65, 2, panel="market")
        self.assertEqual(compare(s)[0][0]["area"], "East")
        s[8]["bag_cells"] = [dict(utc=stamp(64), cursor_filtered=False,
                                    items=[dict(row=1, column=2, item=NAME, quantity=1, icon_score=.99)])]
        self.assertEqual(compare(s), ([gain(88, 2)], []))

    def test_no_baseline_no_link_or_income_from_transfer(self):
        s = retained()
        s[2].pop("bag")
        self.assertEqual(compare(s), ([gain(88, 2)], []))
        s = retained(2)
        self.assertEqual(show(s, [], [anchor(1, 10, 2), anchor(88, 10, 4)], []), ([], []))
        s[3]["inventory_probe_v1"].clear()
        self.assertEqual(compare(s, 2), ([gain(88, 2)], []))

    def test_same_instance_gap_growth_then_other_map_retains_stack(self):
        s = retained(4)
        s[5:7] = [state(28, 30, "East"), state(30, 33, "", kind="unknown", focus="unobserved"),
                  state(33, 50, "East"), state(50, 55)]
        point(s[7], 40, 6)
        point(s[7], 45, 6)
        s[10].update(panel="exchange")
        s[11].update(code="West", kind="map")
        s[11]["inventory_probe_v1"] = []
        point(s[11], 70, 6)
        point(s[11], 72, 6)
        rows, pending = compare(s, 4)
        self.assertEqual([(m["area"], m["delta"]) for m in ae.area_parts(rows)], [("East", 2)])
        self.assertFalse(pending)
        s[5].update(seed="different")
        self.assertEqual(compare(s, 4), ([gain(88, 2)], []))
