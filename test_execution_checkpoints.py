"""An interrupted comparison is independent of fills, disposition and accounting."""
import json
import unittest

import execution_lifecycle as lifecycle
from test_execution_shadow import complete
from test_execution_replay import t, find


class Visits(unittest.TestCase):
    def setUp(self):
        self.report = complete()
        self.report["player_activity"] = True
        self.ledger = find(self.report, 3, "ledger")
        self.rows = self.report["evidence"] = [self.ledger]

    def point(self, when, bag, stash, held=None, scan=1):
        audit = dict(at=t(when), bag=bag, stash=stash, warnings=[])
        if held:
            audit.update(source="currency_partial",
                         coverage=dict(panel="currency_partial", confirmed=list(bag), held=held))
        amounts = {k: int(v) + stash[k] for k, v in bag.items()}
        row = dict(Event="Inventory", ScanID=scan, BalanceRead=json.dumps(audit), **amounts)
        self.rows.append(dict(source="wealth_log", kind="inventory", id=f"visit-{when}", at=t(when),
                              facts=dict(row=row, baseline_join=False)))

    def trail(self):
        view = lifecycle.interpret(self.report, t(5000))
        self.assertIsNone(view["totals"])
        self.assertEqual(view["orders"], [])
        return view.get("account_observations")

    def test_no_cards_missing_bags_deposits_and_partial_then_later_check(self):
        self.point(1, dict(A=0, B=0), dict(A=10, B=0))
        self.point(17, dict(B=7), dict(B=0), ["A"])
        self.point(19, dict(B=0), dict(B=7), ["A"])
        self.rows.append(self.rows[-1])
        self.point(3600, dict(A=1, B=0), dict(A=11, B=2))
        self.point(4000, dict(A=1, B=9), dict(A=13, B=4), scan=2)
        trail = self.trail()
        self.assertTrue(trail["observations_only"])
        self.assertIsNone(trail["first_post_bounds"])
        self.assertEqual(trail["opening"]["B"]["total"], 0)
        first, second, last = trail["visits"]
        self.assertEqual(first["observed"]["B"]["bag"], 7)
        self.assertEqual(second["observed"]["B"]["bag"], 0)
        self.assertEqual(first["account_change"], {"B": 7})
        self.assertEqual(second["account_change"], {"B": 7})
        self.assertEqual(last["account_change"], {"A": 2, "B": 2})
        self.rows.reverse()
        self.assertEqual(self.trail(), trail)
        self.ledger["facts"]["sizing_matches"] = False
        self.assertIsNone(self.trail())

    def test_no_assumption_of_zero_or_crossing_an_edit(self):
        self.point(1, dict(A=0), dict(A=10))
        self.point(8, dict(A=0, B=5), dict(A=5, B=0))
        self.rows.append(dict(id="edit", source="wealth_log", at=t(9), kind="ledger",
                              facts=dict(baseline_join=False, row=dict(Event="Edit", ScanID=1))))
        self.point(23, dict(A=0, B=9), dict(A=12, B=0))
        trail = self.trail()
        self.assertEqual(trail["missing_opening"], ["B"])
        visit, = trail["visits"]
        self.assertEqual(visit["observed"]["B"]["bag"], 5)
        self.assertEqual(visit["account_change"], {"A": -5})
        self.rows.append(dict(self.rows[1], at=t(40)))
        self.assertIsNone(self.trail())

    def test_latest_pair_before_first_charge_not_discovery_and_not_a_later_match(self):
        report = complete()
        # A pre-post observation is newer than sizing. Only the evidence
        # comparison uses this update, never a replacement settlement basis.
        self.point(5, dict(A=0, B=0), dict(A=11, B=0))
        report["evidence"].append(self.rows[-1])
        result = lifecycle.interpret(report, t(40))
        trail = result["account_observations"]
        self.assertEqual(trail["opening"]["A"]["total"], 11)
        self.assertEqual(trail["first_post_bounds"][1], t(6))
        self.assertIsNone(result["totals"])

    def test_user_activity_does_not_change_cancel_relist_refund_or_release(self):
        report = complete()
        original = lifecycle.interpret(report, t(40))
        reported = lifecycle.interpret(dict(report, player_activity=True), t(40))
        self.assertEqual(reported, original)
        self.assertEqual(reported["totals"], dict(net=dict(A=2, B=2), gross=102, credits=20, net_gold=82))
        self.assertEqual(reported["orders"][2]["returned"], 17)
        self.assertEqual(reported["orders"][1]["relisted_from"], reported["orders"][0]["order_id"])
        point, = reported["account_observations"]["visits"]
        self.assertEqual(point["account_change"], {"A": 2, "B": 2})
        self.assertEqual(point["at"], t(23))

