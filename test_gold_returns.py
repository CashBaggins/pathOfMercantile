"""Synthetic session replays. No recorder, user profile or recording needed."""
from copy import deepcopy
import unittest

import earnings_attribution
from gold_activities import activity
import gold_returns
from gold_sessions import iso
import historical_analysis
from monitor_data import area_rows, total
from session_review import differences


MAP, HOME = "MapNorth", "HideoutBase"


def span(a, b, zone=MAP, panel=None, **extra):
    s = dict(a=a, b=b, code=zone, kind=activity(zone), focus="foreground", panel=panel,
             scene=zone, seed="A" if zone == MAP else "B", level=70, number=None, wallet="visible")
    return dict(s, **extra)


def events(*points):
    result = []
    balance = 100
    for i, (at, code, delta) in enumerate(points):
        balance += delta or 0
        result.append(dict(seq=i, session="run", balance=balance, net=delta, area=code, scene=code,
                           previous_utc=iso(points[max(0, i-1)][0]), observed_utc=iso(at),
                           visibility="gap", crossed_areas="[]", context=""))
    return result


def resolve(states, rows):
    return gold_returns.links(states, list(differences(rows, states)), rows=rows)


class MapReturns(unittest.TestCase):
    def test_two_portals_field_hub_sales_and_flat_confirmations(self):
        states = [span(0, 90), span(90, 92, HOME), span(92, 97, HOME, "vendor"),
                  span(97, 100, HOME, "stash"), span(100, 111),
                  span(111, 114, focus="background"), span(114, 190),
                  span(190, 195, HOME), span(195, 200, HOME, "vendor")]
        rows = events((60, MAP, None), (91, HOME, 0), (95, HOME, 17), (99, HOME, 0),
                      (170, MAP, 30), (192, HOME, 50), (194, HOME, 0), (198, HOME, 9))
        changes = list(differences(rows, states))
        before = deepcopy((states, rows, changes))
        result = resolve(states, rows)
        self.assertEqual([(k, v["source"]) for k, v in result.items()],
                         [(2, "vendor"), (4, "map"), (5, "map"), (7, "vendor")])
        self.assertEqual({v["seed"] for v in result.values()}, {"A"})
        self.assertEqual(sum(v["amount"] for v in result.values()), 106)
        row, = area_rows(states, changes, [], [], False, wallet_rows=rows)
        # The final sales have no turnaround time in this clock.
        self.assertEqual((row.gold, row.vendor_gold, row.home, row.focus), (97, 26, 10, 187))
        self.assertAlmostEqual(row.rates()[0], 97 * 3600 / 187)
        self.assertTrue(row.gold_estimated and total([row], "All").gold_estimated)
        self.assertEqual(before, (states, rows, changes))
        cash = historical_analysis.statement(changes, {}, states, [])
        self.assertEqual(cash["net"], 106)
        self.assertEqual(gold_returns.links(states, changes, cash=cash, rows=rows), result)
        # Re-entry into a new seed cannot add the first visit's NPC money to the clock.
        later = [dict(s, seed="C") if s["code"] == MAP and s["a"] >= 100 else s for s in states]
        self.assertEqual(area_rows(later, changes, [], [], False)[0].gold, 80)

    def test_return_wallet_visible_then_unreadable_during_possible_first_sale(self):
        rows = events((70, MAP, None), (93, HOME, 12), (96, HOME, 23))
        states = [span(0, 90), span(90, 91, HOME), span(91, 92, HOME, wallet="unreadable"),
                  span(92, 94, HOME), span(94, 100, HOME, "vendor")]
        self.assertEqual(set(resolve(states, rows)), {2})
        states[1:3] = [span(90, 92, HOME, wallet="hidden")]
        self.assertEqual(set(resolve(states, rows)), {1, 2})

    def test_only_one_played_seed_without_a_competing_explanation(self):
        rows = events((1, MAP, None), (49, HOME, 20))
        for step in (span(20, 30, "MapSouth"), span(20, 30, seed="new"), span(20, 30, seed=None),
                     span(20, 30, "Abyss_Depths1"), span(20, 30, login=True), span(20, 30, unreliable=True),
                     span(20, 30, focus="unobserved"), span(20, 30, HOME, "purchase"),
                     span(20, 30, HOME, "exchange"), span(20, 30, HOME, "vendor"),
                     span(20, 30, HOME, "buyback"), span(20, 30, HOME, wallet="obscured")):
            with self.subTest(step=step):
                self.assertFalse(resolve([span(0, 20), step, span(30, 50, HOME)], rows))
        self.assertFalse(resolve([span(0, 20), span(30, 50, HOME)], rows))
        self.assertFalse(resolve([span(0, 30, focus="background"), span(30, 50, HOME)], rows))
        states = [span(0, 30), span(30, 50, HOME)]
        rows[1]["crossed_areas"] = '[["MapSouth",70]]'
        self.assertFalse(resolve(states, rows))
        rows[1]["crossed_areas"] = "[]"
        rows[0]["session"] = "previous"
        self.assertFalse(resolve(states, rows))
        self.assertFalse(resolve(states, rows[1:]))
        rows[0].update(session="run", balance=2)
        self.assertFalse(resolve(states, rows))

    def test_old_bag_and_actual_retrieval_veto_only_vendor_association(self):
        def bag(at, flag):
            return dict(utc=iso(at), area=HOME, seed="B", mask=flag + "."*59)

        rows = events((20, MAP, None), (31, HOME, 34), (36, HOME, 56))
        states = [span(0, 10, HOME), span(10, 30), span(30, 32, HOME),
                  span(32, 34, HOME), span(34, 37, HOME, "vendor")]
        self.assertEqual(set(resolve(states, rows)), {1, 2})
        # Old gear delivered asynchronously. Unknown cells don't clear it.
        states[2]["inventory_probe_v1"] = [bag(2, "g"), bag(4, "?")]
        self.assertEqual(set(resolve(states, rows)), {1})
        states[0]["inventory_v1"] = [bag(6, ".")]
        self.assertEqual(set(resolve(states, rows)), {1, 2})
        states[3].update(panel="stash", inventory_v1=[bag(33, "g")])
        self.assertEqual(set(resolve(states, rows)), {1})
        states[3] = span(32, 34, HOME, "exchange")
        self.assertEqual(set(resolve(states, rows)), {1})
        # An unrelated later visit cannot undo the already supported map link.
        self.assertEqual(set(resolve(states + [span(37, 40, "MapWest")], rows)), {1})

    def test_vendor_needs_a_direct_return_not_an_arbitrary_last_map(self):
        rows = events((170, HOME, None), (175, HOME, 23))
        states = [span(0, 90), span(90, 173, HOME), span(173, 176, HOME, "vendor")]
        self.assertFalse(resolve(states, rows))
        states = [span(0, 130), span(130, 169, "MapEast"), span(169, 173, HOME),
                  span(173, 176, HOME, "vendor")]
        self.assertFalse(resolve(states, events((30, MAP, None), (170, HOME, 17), (175, HOME, 23))))
        self.assertFalse(resolve(states[2:], rows))
        # Even a clean reading inside the second instance cannot identify
        # which run provided equipment subsequently sold at the NPC.
        self.assertFalse(resolve(states, events((30, MAP, None), (140, "MapEast", 17),
                                                (170, HOME, 0), (175, HOME, 23))))

    def test_focus_transition_needs_vendor_evidence_on_both_sides(self):
        states = [span(0, 90), span(90, 91, HOME), span(91, 94, HOME, "vendor"),
                  span(94, 95, HOME, focus="background"), span(95, 99, HOME, "vendor"),
                  span(99, 102, HOME, "buyback")]
        rows = events((92, HOME, None), (98, HOME, 35))
        changes = list(differences(rows, states))
        self.assertTrue(changes[0]["away"])
        self.assertEqual(resolve(states, rows)[1]["source"], "vendor")
        cash = historical_analysis.statement(changes, {}, states, [])
        self.assertEqual(gold_returns.links(states, changes, cash=cash), resolve(states, rows))
        self.assertEqual(cash["lines"][0]["category"], "Other gains")
        self.assertFalse(resolve(states, events((92, HOME, None), (98, HOME, 35), (101, HOME, -35))))
        states[4]["panel"] = None
        self.assertFalse(resolve(states, rows))
        states[4]["panel"] = "purchase"
        self.assertFalse(resolve(states, rows))

    def test_reversal_and_separate_sale(self):
        states = [span(0, 30), span(30, 32, HOME), span(32, 38, HOME, "vendor"),
                  span(38, 44, HOME, "buyback")]
        rows = events((31, HOME, None), (33, HOME, 20), (36, HOME, 18), (39, HOME, -20))
        changes = list(differences(rows, states))
        cash = historical_analysis.statement(changes, {}, states, [])
        self.assertEqual((cash["net"], cash["receipts"]), (18, 18))
        self.assertEqual(set(resolve(states, rows)), {2})
        self.assertEqual(set(gold_returns.links(states, changes, cash=cash)), {2})

    def test_disjoint_direct_receipt_and_transition(self):
        states = [span(0, 71), span(71, 75, HOME)]
        rows = events((1, MAP, None), (50, MAP, 11), (74, HOME, 20))
        changes = list(differences(rows, states))
        self.assertEqual(set(resolve(states, rows)), {2})
        self.assertEqual(area_rows(states, changes, [], [], False)[0].gold, 31)
        self.assertFalse(gold_returns.links(states, changes + [changes[1]]))
        changes[1]["trade"] = "verified return"
        self.assertFalse(gold_returns.links(states, changes))

    def test_prior_components_and_later_corroboration_cannot_multiply_credit(self):
        states = [span(0, 70), span(70, 75, HOME)]
        rows = events((30, MAP, None), (73, HOME, 20))
        changes = list(differences(rows, states))
        for override in [dict(parts={"Vendor receipts": 27, "Loop fees": -7}),
                         dict(parts={"Other gains": 20}), dict(parts={"Exchange returns": 20})]:
            cash = historical_analysis.statement(changes, {1: dict(basis="Reviewed", **override)}, states, [])
            self.assertFalse(gold_returns.links(states, changes, cash=cash))
        wallet = [dict(seq=1, wallet_id="a", delta=20, t=73, balance=120, links=[], residual=20)]
        for manual in (False, True):
            annotation = {1: dict(basis="map evidence", parts={"Field residual": 20}, inferred=not manual)}
            cash = historical_analysis.statement(changes, annotation, states, [])
            link = gold_returns.links(states, changes, cash=cash)[1]
            self.assertEqual(link["confidence"], "inferred")
            cash["gold_returns"] = {"1": link}
            out = earnings_attribution.statement(cash, wallet, {})
            self.assertEqual(out["lines"][0]["map_link"], link)
            self.assertEqual((out["net"], out["receipts"]), (20, 20))
        cash = historical_analysis.statement(changes, {}, states, [])
        cash["gold_returns"] = {"1": link}
        wallet[0]["vendor"] = dict(amount=20, items=["equipment"], status="confirmed")
        out = earnings_attribution.statement(cash, wallet, {})
        self.assertEqual((out["lines"][0]["category"], out["net"]), ("Vendor receipts", 20))
        self.assertNotIn("map_link", out["lines"][0])


class VendorContinuity(unittest.TestCase):
    def setUp(self):
        # One reading on each side has a vendor panel. Two intervening sales
        # lack that panel while the wallet is repeatedly readable.
        self.states = [
            span(0, 40), span(40, 41, HOME), span(41, 42, HOME, "vendor"),
            span(42, 43, HOME, wallet="unreadable"), span(43, 45, HOME),
            span(45, 46, HOME, "vendor"), span(46, 50, HOME), span(50, 75),
        ]
        self.rows = events((41, HOME, None), (42, HOME, 7), (43.5, HOME, 11),
                           (44.5, HOME, 13), (46, HOME, 17))

    def test_delayed_right_sale_and_one_credit_in_board_and_review(self):
        states, rows = self.states, self.rows
        self.assertEqual(set(resolve(states, rows[:-1])), {1})
        self.assertEqual(set(resolve(states, rows[1:])), {4})
        changes = list(differences(rows, states))
        cash = historical_analysis.statement(changes, {}, states, [])
        original = deepcopy((states, changes, cash, rows))
        links = resolve(states, rows)
        self.assertEqual(set(links), {1, 2, 3, 4})
        self.assertEqual(links, gold_returns.links(states, changes, rows=rows, cash=cash))
        self.assertEqual(links[2]["confidence"], "inferred")
        self.assertIn("#1 and #4", links[2]["basis"])
        self.assertEqual((links[2]["source"], links[3]["amount"]), ("vendor", 13))
        row, = area_rows(states, changes, [], [], False, wallet_rows=rows)
        self.assertEqual((row.gold, row.vendor_gold, row.home), (48, 48, 10))
        # Without a timed return these are still associated, outside the rate.
        row, = area_rows(states[:-1], changes, [], [], False, wallet_rows=rows)
        self.assertIsNone(row.gold)
        self.assertEqual(row.vendor_gold, 48)
        wallet = [dict(seq=c["seq"], wallet_id=str(c["seq"]), t=c["b"], balance=c["balance"],
                       delta=c["net"], links=[], residual=c["net"]) for c in changes]
        signed = dict(cash, gold_returns={str(k): v for k, v in links.items()})
        projected = earnings_attribution.statement(signed, wallet, {})
        self.assertEqual(projected["net"], 48)
        self.assertEqual(projected["totals"], cash["totals"])
        self.assertEqual(sum(x["map_link"]["amount"] for x in projected["lines"]), 48)
        self.assertEqual(original, (states, changes, cash, rows))

    def test_panel_or_wallet_ambiguity_is_local(self):
        for index, patch in [
            (2, dict(wallet="unreadable")), (5, dict(panel=None)), (2, dict(panel=None)),
            (3, dict(wallet="hidden")), (4, dict(wallet="obscured")),
            (4, dict(focus="background")), (3, dict(login=True)), (4, dict(entry=True)),
            (3, dict(panel="stash")), (3, dict(panel="purchase")), (4, dict(panel="exchange")),
            (3, dict(panel="buyback")), (4, dict(a=43.1)),
            (3, dict(code=MAP, kind="map", seed="new")),
        ]:
            with self.subTest(patch=patch):
                states = deepcopy(self.states)
                states[index].update(patch)
                r = resolve(states, self.rows)
                self.assertFalse(any(r.get(k, {}).get("source") == "vendor" for k in (2, 3)))
                if index >= 3:
                    self.assertIn(1, r)
        for index, patch in [(1, dict(visibility="interrupted")), (2, dict(context="mixed")),
                             (3, dict(balance=999)), (4, dict(crossed_areas='[["MapB",70]]'))]:
            rows = deepcopy(self.rows)
            rows[index].update(patch)
            self.assertTrue({2, 3}.isdisjoint(resolve(self.states, rows)))
        # A series of adjacent changes cannot extend a bracket indefinitely.
        rows = events((41, HOME, None), (42, HOME, 7), (43, HOME, 11),
                      (47, HOME, 13), (49, HOME, 17))
        states = self.states[:4] + [span(43, 48, HOME), span(48, 50, HOME, "vendor")]
        self.assertEqual(set(resolve(states, rows)), {1, 4})

    def test_old_panel_at_start_of_a_long_interval_is_not_a_fresh_anchor(self):
        states = self.states[:3] + [span(42, 52, HOME), span(52, 53, HOME, "vendor")]
        rows = events((41, HOME, None), (50, HOME, 7), (51, HOME, 11), (53, HOME, 17))
        self.assertEqual(set(resolve(states, rows)), {1, 3})

    def test_unchanged_confirmation_does_not_hide_a_restart_or_change_of_scene(self):
        rows = events((41, HOME, None), (42, HOME, 7), (43.1, HOME, 0),
                      (43.5, HOME, 11), (44.5, HOME, 13), (46, HOME, 17))
        self.assertEqual(set(resolve(self.states, rows)), {1, 3, 4, 5})
        for patch in [dict(context="mixed"), dict(visibility="interrupted"), dict(net=None),
                      dict(area=MAP), dict(crossed_areas='[["MapB",70]]')]:
            other = deepcopy(rows)
            other[2].update(patch)
            self.assertEqual(set(resolve(self.states, other)), {1, 5})
        self.assertEqual(set(resolve(self.states, rows[:2] + rows[3:])), {1, 5})
        for row in rows[2:]:
            row["session"] = "restart"
        self.assertEqual(set(resolve(self.states, rows)), {1, 5})

    def test_late_capture_can_retract_only_the_unsupported_bridge(self):
        def point(t, flag, **extra):
            return dict(dict(utc=iso(t), area=HOME, seed="B", mask=flag + "?" * 59, opening="one"), **extra)
        # A repeated observation or cursor gap does not refill an empty slot.
        states = deepcopy(self.states)
        states[-1]["inventory_probe_v1"] = [
            point(44, "?"), point(41.3, "g"), point(42.2, "."), point(42.2, "."),
            dict(gap="Move cursor"), point(47, "g"),
        ]
        self.assertEqual(set(resolve(states, self.rows)), {1, 2, 3, 4})
        for evidence in [point(44.3, "g"), point(44.3, ".", opening="two"),
                         dict(utc=iso(44.3), area=HOME, panel="stash"),
                         point(44.3, "?", panel="stash"), point(44.3, "?", tab_v1={})]:
            other = deepcopy(states)
            other[-1]["inventory_probe_v1"].insert(0, evidence)
            self.assertEqual(set(resolve(other, self.rows)), {1, 4})
        other = deepcopy(states)
        other[-1]["inventory_v1"] = [point(43.5, "g")]
        self.assertEqual(set(resolve(other, self.rows)), {1, 4})

    def test_preserve_reviewed_splits_reversals_and_trades(self):
        changes = list(differences(self.rows, self.states))
        def review(k, parts, **extra):
            claims = {k: dict(parts=parts, basis="separate evidence", **extra)}
            cash = historical_analysis.statement(changes, claims, self.states, [])
            return gold_returns.links(self.states, changes, rows=self.rows, cash=cash)
        self.assertEqual(set(review(2, {"Vendor receipts": 14, "Loop fees": -3})), {1, 4})
        self.assertEqual(set(review(2, {"Other gains": 11})), {1, 4})
        self.assertEqual(set(review(2, {"Vendor receipts": 11}, link_seq=[7])), {1, 4})
        self.assertEqual(set(review(1, {"Vendor receipts": 7})), {1, 4})
        self.assertEqual(set(review(2, {"Vendor receipts": 11}, inferred=True)), {1, 2, 3, 4})
        combined = changes + [changes[2]]
        self.assertEqual(set(gold_returns.links(self.states, combined, rows=self.rows)), {1, 4})
        changes[1]["trade"] = "known fee refund"
        self.assertEqual(set(gold_returns.links(self.states, changes, rows=self.rows)), {1})
        for debit, held in [(11, {2}), (24, {2, 3}), (17, {2, 3, 4}), (18, {1, 2}), (30, {3, 4})]:
            states = deepcopy(self.states)
            states[6]["panel"] = "buyback"
            rows = events((41, HOME, None), (42, HOME, 7), (43.5, HOME, 11),
                          (44.5, HOME, 13), (46, HOME, 17), (48, HOME, -debit))
            self.assertEqual(set(resolve(states, rows)), {1, 2, 3, 4} - held)


class ReturnInventory(unittest.TestCase):
    @staticmethod
    def point(t, mask, **kw):
        return dict(utc=iso(t), area=HOME, seed="B", mask=mask.ljust(60, "?"), **kw)

    def setUp(self):
        self.states = [span(0, 40), span(40, 41, HOME), span(41, 42, HOME, "vendor"),
                       span(42, 45, HOME), span(45, 46, HOME, "vendor"), span(46, 50, HOME)]
        self.rows = events((41, HOME, None), (42, HOME, 7), (42.5, HOME, 10),
                           (43, HOME, 11), (44, HOME, 12), (44.5, HOME, 13), (46, HOME, 17))

    def test_empty_before_first_sale_then_repeated_equipment_in_both_feeds(self):
        # The first vacancy can precede the entire first wallet interval.
        # The later equipment can be delivered after the final receipt.
        for empty_at in (40.3, 41.1):
            for panel in ("other_stash", "essence", "bag"):
                with self.subTest(empty_at=empty_at, panel=panel):
                    s = deepcopy(self.states)
                    s[1]["wallet"] = "hidden"
                    s[2]["inventory_v1"] = [self.point(empty_at, "......", panel=panel)]
                    s[-1]["inventory_probe_v1"] = [
                        self.point(41.8, "gggggg"), self.point(41.5, "gggggg")]
                    changes = list(differences(self.rows, s))
                    cash = historical_analysis.statement(changes, {}, s, [])
                    self.assertFalse(resolve(s, self.rows))
                    self.assertFalse(gold_returns.links(s, changes, rows=self.rows, cash=cash))
                    self.assertEqual((cash["net"], cash["receipts"]), (70, 70))
                    self.assertEqual(len(cash["lines"]), 6)
                    row, = area_rows(s, changes, [], [], False, wallet_rows=self.rows)
                    self.assertIsNone(row.vendor_gold)

    def test_withdrawal_can_straddle_first_sale_but_needs_positive_support(self):
        s = deepcopy(self.states)
        s[1]["inventory_v1"] = [self.point(40.6, "..", panel="other_stash")]
        s[3]["inventory_v1"] = [self.point(42.1, "gg"), self.point(42.7, "gg")]
        self.assertFalse(resolve(s, self.rows))
        # Without evidence of transfer access, keep the separately seen
        # first sale preceding the change. Repeated gear stops later links.
        s[1]["inventory_v1"][0]["panel"] = "bag"
        self.assertEqual(set(resolve(s, self.rows)), {1})
        s[3]["inventory_v1"] = [self.point(t, "gg", id="same-frame") for t in (42.1, 42.7)]
        self.assertEqual(set(resolve(s, self.rows)), {1, 6})
        # No earlier vacancy in this return. Opening a tab by itself
        # does not establish a withdrawal.
        s[1]["inventory_v1"] = [self.point(40.6, "gg", panel="other_stash")]
        self.assertEqual(set(resolve(s, self.rows)), set(range(1, 7)))

    def test_no_new_source_from_unreadable_cells_or_bag_reorganization(self):
        for before, after in [("????", "gggg"), ("gg..", "gg??"), ("gg..", "..gg"),
                              ("gg..", "gg.."), ("ou?~", "gggg")]:
            with self.subTest(before=before, after=after):
                s = deepcopy(self.states)
                s[1]["inventory_v1"] = [self.point(40.5, before)]
                s[3]["inventory_v1"] = [self.point(42.2, after), self.point(42.7, after)]
                self.assertEqual(set(resolve(s, self.rows)), set(range(1, 7)))
        # A slot change across a transfer opportunity cannot be explained
        # away as a bag translation. A different seed cannot contaminate it.
        s = deepcopy(self.states)
        s[2]["inventory_v1"] = [self.point(41.4, "..gg")]
        for panel in ("other_stash", "essence"):
            s[1]["inventory_v1"] = [self.point(40.2, "gg..", panel=panel)]
            self.assertFalse(resolve(s, self.rows))
        s[2]["inventory_v1"][0]["seed"] = "unrelated"
        self.assertEqual(set(resolve(s, self.rows)), set(range(1, 7)))

    def test_obscured_stash_does_not_move_the_refill_boundary(self):
        # The positive reveal arrives after the first sale. Inserting a
        # delayed view with no information about these slots changes nothing.
        for flag in "o?ui~":
            for when in (40.8, 42.05):
                with self.subTest(flag=flag, when=when):
                    s = deepcopy(self.states)
                    s[1]["inventory_v1"] = [self.point(40.4, "..gg", panel="other_stash")]
                    s[3]["inventory_v1"] = [self.point(42.1, "gggg"), self.point(42.7, "gggg")]
                    s[-1]["inventory_probe_v1"] = [
                        self.point(when, flag * 2 + "gg", panel="other_stash")]
                    changes = list(differences(self.rows, s))
                    cash = historical_analysis.statement(changes, {}, s, [])
                    original = deepcopy(cash)
                    self.assertFalse(resolve(s, self.rows))
                    self.assertFalse(gold_returns.links(s, changes, rows=self.rows, cash=cash))
                    row, = area_rows(s, changes, [], [], False, wallet_rows=self.rows)
                    self.assertIsNone(row.vendor_gold)
                    self.assertEqual(cash, original)
                    self.assertEqual((cash["net"], len(cash["lines"])), (70, 6))
                    # Retained equipment supports the later independent sale.
                    s[3]["inventory_v1"].append(self.point(44.2, "..gg"))
                    self.assertEqual(set(resolve(s, self.rows)), {6})

    def test_slot_specific_clearance_and_new_access_bound_the_hold(self):
        for initial, later, mask, expected in [
                ("currency", "bag", "..gg", {1, 6}), ("currency", "bag", "++gg", {1, 6}),
                ("currency", "bag", ".?gg", {6}), ("currency", "bag", "o.gg", {6}),
                # New access only after the first sale. No backdating.
                ("bag", "other_stash", "??gg", {1, 6})]:
            with self.subTest(initial=initial, later=later, mask=mask):
                s = deepcopy(self.states)
                s[1]["inventory_v1"] = [self.point(40.4, "..gg", panel=initial)]
                s[-1]["inventory_probe_v1"] = [
                    self.point(44.2, "..gg"), self.point(42.7, "gggg"),
                    self.point(42.1, "gggg"), self.point(42.05, mask, panel=later)]
                self.assertEqual(set(resolve(s, self.rows)), expected)

    def test_rearrangement_needs_fresh_bag_support_on_both_sides(self):
        for before, expected in [("gg..", set(range(1, 7))), ("gg??", set()), ("??..", set())]:
            with self.subTest(before=before):
                s = deepcopy(self.states)
                s[1]["inventory_v1"] = [self.point(40.1, "gg..", panel="other_stash")]
                s[3]["inventory_v1"] = [self.point(42.1, "..gg"), self.point(42.7, "..gg")]
                s[-1]["inventory_probe_v1"] = [
                    self.point(40.4, before, panel="bag"), self.point(40.6, before, panel="bag"),
                    self.point(40.7, "oooo", panel="bag")]
                self.assertEqual(set(resolve(s, self.rows)), expected)

    def test_new_access_before_or_at_the_move_including_delayed_probe(self):
        s = deepcopy(self.states)
        s[1]["inventory_v1"] = [self.point(40.1, "gg..", panel="bag")]
        s[2]["inventory_v1"] = [self.point(41.2, "..gg"), self.point(41.4, "..gg")]
        for t in (40.7, 41.2):
            with self.subTest(t=t):
                s[-1]["inventory_probe_v1"] = [self.point(t, "oooo", tab_v1={})]
                self.assertFalse(resolve(s, self.rows))
                s[-1]["inventory_probe_v1"][0]["seed"] = "unrelated"
                self.assertEqual(set(resolve(s, self.rows)), set(range(1, 7)))

    def test_partial_views_cannot_be_stitched_into_a_witnessed_move(self):
        s = deepcopy(self.states)
        s[1]["inventory_v1"] = [self.point(40.4, "gg??"), self.point(40.6, "??..")]
        s[3]["inventory_v1"] = [self.point(42.2, "..gg"), self.point(42.7, "..gg")]
        self.assertEqual(set(resolve(s, self.rows)), {1})

    def test_occupancy_ends_the_old_vacancy_even_for_the_same_slot(self):
        s = deepcopy(self.states)
        # Refill and return before the first sale. A fresh single sighting
        # later can block interpolation but has no transfer evidence of its own.
        s[1]["inventory_v1"] = [self.point(40.1, "gg..", panel="other_stash"),
                                 self.point(40.3, "ggg."), self.point(40.6, "gg..")]
        s[3]["inventory_v1"] = [self.point(42.7, "ggg.")]
        self.assertEqual(set(resolve(s, self.rows)), {1, 6})

    def test_joint_view_survives_cursor_and_tooltip_on_either_footprint(self):
        def mask(full, hidden, flag="o"):
            return "".join(flag if j in hidden else ch for j, ch in enumerate(full))

        for start, step in [(0, 3), (9, -4), (26, 4)]:
            source = {start + x for x in (0, 1, 12, 13, 24, 25)}
            target = {j + step for j in source}
            before = "".join("g" if j in source else "." for j in range(60))
            after = "".join("g" if j in target else "." for j in range(60))
            cursor = [mask(before, {j}, "c!~o?-"[k % 6]) for k, j in enumerate(sorted(source | target))]
            tooltip = [mask(before, {j for j in range(60) if x <= j % 12 < x + 8})
                       for x in (1, 2, 3, 2, 0)]
            unrelated = mask(before, set(range(60)) - {59})
            for access in ("bag", "other_stash"):
                s = deepcopy(self.states)
                s[1]["inventory_v1"] = [self.point(40.1, before, panel=access),
                                       self.point(40.2, before)]
                s[2]["inventory_v1"] = [self.point(41.1, after), self.point(41.2, after)]
                expected = resolve(s, self.rows)
                self.assertEqual(set(expected), set(range(1, 7)))
                variants = [[v] for v in cursor] + [[unrelated], cursor, tooltip, tooltip[::-1] * 2]
                for index, middle in enumerate(variants):
                    with self.subTest(start=start, access=access, variant=index):
                        points = [self.point(40.3 + k * .04, v, id=str(k)) for k, v in enumerate(middle)]
                        s[-1]["inventory_probe_v1"] = points[::-1] + points
                        self.assertEqual(resolve(s, self.rows), expected)

    def test_joint_support_is_local_to_cells_and_one_capture(self):
        # Both views are useful. Neither must crowd out the other or
        # become evidence for a move between cells never seen together.
        for initial, earlier, later, end, supported in [
                ("g.g.", "g.??", "??g.", ".gg.", True), ("g.g.", "g.??", "??g.", "g..g", True),
                ("g.g.", "g.??", "??g.", "..gg", False), ("gg..", "g?..", "?g..", "..gg", False),
                ("gg..", "gg..", "?g?.", "g.g.", True), ("gg..", "gg..", ".g?.", "..gg", False),
                ("gg..", "gg..", ".g??", "..g.", True), ("gg..", "gg..", "ggg?", "..gg", False)]:
            with self.subTest(earlier=earlier, later=later, end=end):
                s = deepcopy(self.states)
                s[1]["inventory_v1"] = [self.point(40.1, initial, panel="other_stash"),
                                       self.point(40.3, earlier)]
                s[-1]["inventory_probe_v1"] = [self.point(40.6, later)]
                s[2]["inventory_v1"] = [self.point(41.2, end), self.point(41.4, end)]
                self.assertEqual(set(resolve(s, self.rows)), set(range(1, 7)) if supported else set())

    def test_witness_cannot_cross_reopening_or_reappear_from_a_duplicate(self):
        s = deepcopy(self.states)
        first = self.point(40.2, "gg..", opening="first", id="original")
        moved = [self.point(t, "..gg", opening="next") for t in (41.3, 41.4)]
        s[1]["inventory_v1"] = [first]
        s[2]["inventory_v1"] = moved
        self.assertFalse(resolve(s, self.rows))
        s[1]["inventory_v1"].extend([self.point(40.4, "???.", opening="next"),
                                    dict(first, utc=iso(40.5), opening="next")])
        self.assertFalse(resolve(s, self.rows))
        s[1]["inventory_v1"].append(self.point(40.7, "gg..", opening="next"))
        self.assertEqual(set(resolve(s, self.rows)), set(range(1, 7)))

    def test_partial_disposal_and_later_retention_bound_a_mixed_batch(self):
        s = deepcopy(self.states)
        s[1]["inventory_v1"] = [self.point(40.1, "gg..g", panel="other_stash"),
                               self.point(40.3, "gg..g")]
        s[3]["inventory_v1"] = [self.point(42.1, "gg..g"), self.point(42.6, "..ggg"),
                               self.point(43, "..ggg"), self.point(44, "??oog")]
        # A covered departure still permits the independently witnessed move.
        s[-1]["inventory_probe_v1"] = [self.point(42.3, "o???g")]
        self.assertEqual(set(resolve(s, self.rows)), set(range(1, 7)))
        # One observed departure before the move contradicts that explanation.
        # Seeing the original region alone cannot discharge the mixed gear.
        s[-1]["inventory_probe_v1"] = [self.point(42.3, ".???g")]
        self.assertEqual(set(resolve(s, self.rows)), {1})
        s[-1]["inventory_probe_v1"].append(self.point(44.2, "??..g"))
        self.assertEqual(set(resolve(s, self.rows)), {1, 6})

    def test_replayed_clearance_does_not_dispose_of_new_carried_gear(self):
        # Replay of the old event must be ignored even before the trip.
        old = self.point(1, ".", id="already-seen")
        states = [span(0, 10, HOME, inventory_v1=[old, self.point(2, "g")]),
                  span(10, 40), *deepcopy(self.states[1:])]
        states[-1]["inventory_probe_v1"] = [dict(old, utc=iso(3))]
        self.assertFalse(resolve(states, self.rows))

    def test_routine_stash_requires_actual_retention_and_a_separate_sale(self):
        rows = events((40, HOME, None), (42, HOME, 0), (43, HOME, 0), (44, HOME, 52))
        for before, after, expected in [
                ("gg..", "gg..", True), ("gg..", "g?..", True), ("gg..", "g...", True),
                ("....", "gg..", False), ("??..", "gg..", False), ("gg..", "....", False),
                ("gg..", "????", False), ("gg..", "gggg", False), ("gg..", "..gg", False)]:
            s = [span(0, 40), span(40, 41, HOME, inventory_v1=[self.point(40.4, before)]),
                 span(41, 42, HOME, "stash"), span(42, 43, HOME, inventory_v1=[self.point(42.5, after)]),
                 span(43, 45, HOME, "vendor")]
            with self.subTest(before=before, after=after):
                self.assertEqual(set(resolve(s, rows)), {3} if expected else set())
                self.assertFalse(resolve(s, rows[:-1]))
        # A withdrawal replacing gear even in the same cells.
        s[2]["inventory_v1"] = [self.point(41.4, "....", panel="other_stash")]
        s[3]["inventory_v1"] = [self.point(42.3, "gg..")]
        self.assertFalse(resolve(s, rows))

    def test_mixed_source_only_holds_the_affected_intervals(self):
        # Pre-existing map batch. One sale, then an observed refill, then
        # only original gear remains. A partial read cannot clear the hold.
        s = [span(0, 40), span(40, 41, HOME), span(41, 49, HOME, "vendor")]
        rows = events((41, HOME, None), (42, HOME, 7), (44, HOME, 11),
                      (46, HOME, 13), (47, HOME, 0), (48, HOME, 17))
        s[2]["inventory_v1"] = [
            self.point(40.3, "gg.."), self.point(42.2, "g...", panel="other_stash"),
            self.point(43.3, "g.gg"), self.point(45, "g.??"), self.point(46.5, "g...")]
        self.assertEqual(set(resolve(s, rows)), {1, 5})
        # If the last read covers disposal and another sale, don't split it.
        together = events((41, HOME, None), (42, HOME, 7), (44, HOME, 11),
                          (46, HOME, 13), (48, HOME, 17))
        self.assertEqual(set(resolve(s, together)), {1})
        # No retained original remains. Merely becoming empty cannot restore it.
        s[2]["inventory_v1"][-1] = self.point(46.5, "....")
        self.assertEqual(set(resolve(s, rows)), {1})
        rows = events((41, HOME, None), (42, HOME, 7), (45, HOME, -8), (48, HOME, 12))
        self.assertEqual(set(resolve(s, rows)), {1})
