"""Offline, synthetic comparisons. No engine install, shared folder or Tk display required."""
from pathlib import Path
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import desk_goal as goal
import market_search
import scan_desk
import scan_planner as planner
from ascan_settings import PROFILE, PRESETS, read_json

D, E, C = planner.ANCHORS
T = "2026-01-01T00:00:00+00:00"


def order(give, take, n, m, fee):
    return dict(give=give, take=take, offered=n, requested=m, fee=fee, stock=m,
                utc=T, without_top=0, extra_input_without_top=2)


def example():
    direct = dict(label="Chaos", acquired=2, shortfall=0, posts=1, gold=800, after_gold=9200,
                  gold_delta=0, after={D: 1, E: 100, C: 20}, liquid_div=2.5, cost_div=2,
                  orders=[order(C, D, 40, 2, 800)], pairs=[[D, C]], oldest_utc=T, warnings=[],
                  fallback=False, consumed={C: 40})
    via = dict(direct, label="Chaos via Ex", posts=2, gold=4400, after_gold=5600, gold_delta=3600,
               consumed={C: 39}, cost_div=1.95, liquid_div=2.55, after={D: 1, C: 21, E: 100},
               orders=[order(C, E, 39, 360, 3600), order(E, D, 360, 2, 800)],
               pairs=[[D, C], [C, E], [D, E]], warnings=["No price cushion"])
    return dict(status="review", currency=D, amount=4, spend=3, free=2, need=2, shortfall=0,
                gold=10000, scan_id=10, wallet_utc=T, warnings=["Saved only"], missing=[], pairs=[[D, C]],
                plans=[direct, via], fallback=[], requires_check=True)


def actions(v):
    image, hits, fields = goal.render(v)
    assert image.size == (800, 366)
    return [key for _, key in hits]


class Target(unittest.TestCase):
    def setUp(self):
        self.d = d = scan_desk.Desk()
        d.wallet = {E: 100, C: 60, D: 2}
        d.previous, d.baseline = 10, read_json(PROFILE / PRESETS["alchemy-capped"])
        d.use_search(market_search.document("Original", [(D, E)]))
        d.goal = g = goal.Goal()
        self.addCleanup(g.reader.close)
        d.action("portfolio")
        d.action(("asset", E))
        self.v = v = goal.Review(d, Path("unused"))
        g.amount, g.spend = "4", "3"
        v.action(("mode", E, "exclude"))
        v.before, v.result = goal.snapshot(d), example()

    def test_optional_picker_and_rules_per_goal(self):
        v = self.v
        self.assertIn("target_goal", [k for _, k in scan_desk.render(self.d)[1]])
        v.action("edit")
        self.assertIn(("mode", C, "if_needed"), actions(v))
        v.goal.floors[C] = "8"
        v.action(("mode", C, "if_needed"))
        goal_input = v.goal.inputs()
        self.assertEqual(goal_input["rules"][E], {"mode": "exclude", "floor": 0})
        self.assertEqual(goal_input["rules"][C], {"mode": "if_needed", "floor": 8})
        self.assertTrue(goal_input["fallback"])
        self.assertIn(E, self.d.supported)
        v.goal.spend = "5"
        v.action("compare")
        self.assertFalse(v.busy)
        self.assertIn("positive", v.error)
        v.goal.spend = "1.2"
        self.assertRaises(ValueError, v.goal.inputs)
        v.action("reset")
        self.assertFalse(v.goal.modes)
        self.assertFalse(v.goal.floors)
        self.assertEqual(self.d.draft["title"], "Original")
        self.d.goal = None
        self.assertNotIn("target_goal", [k for _, k in scan_desk.render(self.d)[1]])

    def test_manual_bridge_only_stages_named_markets(self):
        v = self.v
        self.assertIn("stage", actions(v))
        v.action(("plan", 1))
        self.assertIsNone(self.d.request)
        a, b = v.choices()
        self.assertEqual(goal.benchmark(v.choices(), b), a)
        self.assertIn("+3,600 gold", goal.tradeoff(b, a))
        self.assertIn("1 Chaos less", goal.tradeoff(b, a))
        self.assertIn("362 Ex", goal.risk(b["orders"][-1]))
        v.action("details")
        self.assertIn("stage", actions(v))
        draft = v.action("stage")
        self.assertEqual(self.d.picker, E)
        self.assertEqual(self.d.wallet[E], 100)
        self.assertIsNone(self.d.request)
        self.d.use_search(draft)
        self.assertEqual(self.d.request["mode"], "discovery")
        self.assertIsNone(self.d.request["selected"])
        self.assertNotIn("orders", self.d.request)
        self.assertEqual(planner.normalize(self.d.request["pairs"]), planner.normalize(b["pairs"]))
        self.assertIsNone(self.d.active)
        self.assertEqual(v.goal.staged[3], 1)

    def test_partial_missing_or_changed_evidence(self):
        v = self.v
        a = v.selected()
        a.update(shortfall=1, after=None, liquid_div=None, acquired=1)
        v.result.update(coverage="partial", missing=[[C, E]], status="shortfall")
        self.assertIsNone(goal.benchmark(v.choices(), a))
        self.assertIn("stage", actions(v))
        v.result["plans"] = []
        self.assertIn("stage", actions(v))
        self.assertEqual(v.action("stage")["pairs"], [[D, C]])
        v.result.update(status="unknown", pending_collection=True)
        self.assertNotIn("stage", actions(v))
        self.assertIsNone(v.action("stage"))
        v.result.update(status="met", free=4, need=0, pairs=[], pending_collection=False)
        self.assertNotIn("stage", actions(v))

    def test_no_substituted_markets_or_racing_funds(self):
        v = self.v
        v.action(("plan", 1))
        v.selected()["pairs"] = [[D, C]]
        self.assertNotIn("stage", actions(v))
        self.assertIsNone(v.action("stage"))
        v.result = example()
        self.d.supported.remove(C)
        self.assertNotIn("stage", actions(v))
        self.d.supported.add(C)
        self.d.wallet[E] = 1
        self.assertNotIn("stage", actions(v))
        self.d.wallet[E] = 100
        self.d.funds_for = self.d.wallet
        self.d.free = {C: 50}
        v.result["balances"] = self.d.wallet
        self.assertNotIn("stage", actions(v))
        self.d.free = self.d.wallet.copy()
        self.assertIn("stage", actions(v))
        self.d.previous += 1
        self.assertIsNone(v.action("stage"))
        self.assertIsNone(self.d.request)

    def test_fallback_explicit_and_no_automatic_reselection(self):
        v = self.v
        alt = v.result["plans"].pop()
        alt["fallback"] = True
        v.result["fallback"] = [alt]
        self.assertIn("fallback", actions(v))
        self.assertIsNot(v.selected(), alt)
        v.action("fallback")
        self.assertIs(v.selected(), alt)
        v.action("stage")
        changes = dict(comparisons=[dict(group="fallback", index=0, same_terms_index=None)])
        reply = SimpleNamespace(value=(dict(example(), changes=changes), ""), error=None)
        with patch.object(v.goal, "reader", Mock()) as reader:
            reader.request.return_value = True
            reader.take.return_value = reply
            v.action("compare")
            self.assertEqual(actions(v), ["back"])
            v.sync()
            self.assertFalse(v.soft)
            self.assertIn("unavailable", v.change)
            self.assertIsNone(self.d.request)

    def test_worker_handles_closed_view_and_rejects_delayed_reply(self):
        v = self.v
        started, release = Event(), Event()

        def wait_for_worker(*args):
            started.set()
            release.wait(3)
            return example()

        reader = v.goal.reader
        with patch.dict("sys.modules", target_snapshot=SimpleNamespace(review=wait_for_worker)):
            v.action("compare")
            try:
                self.assertTrue(started.wait(2))
                self.assertTrue(v.busy)
                self.assertFalse(v.sync())
                self.assertFalse(reader.request(v.profile, v.goal.inputs(), None))
                v.close()
            finally:
                release.set()
                reader.close()
                reader.thread.join(2)
            self.assertIsNone(reader.take())
        self.assertIsNone(self.d.request)

    def test_unavailable_mismatch_and_empty(self):
        v = self.v
        for bad in (dict(example(), spend=0), dict(example(), requires_check=False)):
            with patch.dict("sys.modules", target_snapshot=SimpleNamespace(review=Mock(return_value=bad))):
                result, reason = goal.compare(Mock(), v.profile, v.goal.inputs())
                self.assertFalse(result)
                self.assertIn("match", reason)
        v.result.update(status="unknown", free=None, gold=None, plans=[], pairs=[], warnings=[])
        self.assertNotIn("stage", actions(v))
        v.action("details")
        self.assertNotIn("stage", actions(v))
