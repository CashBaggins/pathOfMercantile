"""Route corroboration is independent of receipt authority. Synthetic observations only."""
from copy import deepcopy
import json
from unittest import TestCase

import execution_lifecycle as lc
import execution_shadow as shadow
import trade_log
from test_execution_progress import badges, point, repeat
from test_execution_displays import relisted, changed
from test_execution_replay import t, find


def demo(age=0, retry=False):
    case = relisted() if retry else changed()
    case["forecast"]["best_loop"]["orders"][0].update(requested=7, fee=70)
    row = find(case, 15, "inventory")["facts"]["row"]
    audit = json.loads(row["BalanceRead"])
    audit["beforeAt"] = t(-age)
    row["BalanceRead"] = json.dumps(audit)
    if retry:
        repeat(case, 5.1, 5.9, "panel")
        repeat(case, 5.1, 5.9, "card").update(sell_badge=0)
        find(case, 6.2, "gold")["facts"].update(previous_utc=t(5.6))
        point(case, 7.6, 6, [("B", 7)])
    return case


def overlay(age=1200):
    case = demo(age)
    find(case, 5.1, "card")["facts"].update(occluded=True, reasons=["incomplete_view"])
    return case


def project(case, when=16):
    return lc.interpret(case, t(when))


def check(view):
    return (lc.review_evidence(view) or {}).get("route_check")


class RouteComparison(TestCase):
    def test_two_reductions_and_uncounted_transit(self):
        # Six A offered. Sell two at a time, return four then two. One B
        # remains after exchanging the other eight for an unreadable count of C.
        c = demo()
        c["forecast"]["best_loop"]["orders"] = [
            dict(give="A", take="B", offered=6, requested=9, fee=90),
            dict(give="B", take="C", offered=8, requested=2, fee=20),
            dict(give="C", take="A", offered=2, requested=8, fee=80),
        ]
        find(c, 1, "ledger")["facts"]["row"].update(A=6, C=0)
        close = find(c, 15, "inventory")["facts"]["row"]
        a = json.loads(close["BalanceRead"])
        a["before"].update(A=6, C=0)
        a["bag"].update(B=1, C=0)
        a["stash"].update(C=0)
        close.update(B=1, C=0, BalanceRead=json.dumps(a))
        find(c, 5, "gold")["facts"].update(net=-90, balance=410)
        find(c, 5.1, "card")["facts"].update(offered=6, requested=9)
        find(c, 10.1, "card")["facts"].update(give="C", offered=2)
        badges(c, 5.1, 3, 4)
        c["evidence"] = [
            r
            for r in c["evidence"]
            if not (r["kind"] == "context" or (r["kind"] == "inventory_point" and r["at"] < t(10)))
        ]
        find(c, 10, "gold")["facts"]["balance"] = 310
        # The relists appear between the original 5 and 10 second cards.
        for when, amount, balance in [
            (5.6, 60, 470),
            (6.1, -60, 410),
            (6.7, 30, 440),
            (7.1, -30, 410),
            (8.6, -20, 390),
        ]:
            repeat(c, 5, when, "gold").update(net=amount, balance=balance, previous_utc=t(when - 0.2))
        for when, offered, wanted, left in [(6.2, 4, 6, 2), (7.2, 2, 3, 0)]:
            repeat(c, 5.1, when, "panel")
            repeat(c, 5.1, when, "card").update(offered=offered, requested=wanted)
            badges(c, when, 3, left)
        for when in [5.7, 6.8]:
            repeat(c, 5.1, when, "panel")
            repeat(c, 5.1 if when < 6 else 6.2, when, "card").update(sell_badge=0)
        for when in (7, 8.5):
            repeat(c, 6, when, "panel")
        repeat(c, 5.1, 8.7, "panel")
        repeat(c, 5.1, 8.7, "card").update(give="B", take="C", offered=8, requested=2)
        badges(c, 8.7, None, 0)
        for when, counts in [
            (5.5, [("A", 4), ("B", 3)]),
            (6.6, [("A", 2), ("B", 6)]),
            (7.6, [("B", 9)]),
            (8.8, [("B", 1), ("C", None)]),
        ]:
            point(c, when, when, counts)
        v = project(c)
        outcome = check(v)
        self.assertEqual(outcome["wallet_delta"], {"A": 2, "B": 1, "C": 0})
        self.assertEqual([r["residual"] for r in outcome["replacements"]], [4, 2])
        self.assertEqual(outcome["net_gold_spent"], 190)
        self.assertEqual(outcome["indirect"][0]["asset"], "C")
        self.assertFalse(v["totals"])

    def test_replacement_and_credit_do_not_close_a_hold(self):
        case = demo(retry=True)
        view = project(case)
        result = check(view)
        self.assertEqual(result["status"], "wallet_corroborated")
        self.assertEqual(result["wallet_delta"], {"A": 3, "B": 0})
        self.assertEqual(result["net_gold_spent"], 150)
        self.assertEqual([r["residual"] for r in result["replacements"]], [1])
        self.assertEqual(result["replacements"][0]["credit_id"], find(case, 6.2, "gold")["id"])
        self.assertFalse(result["settled"] or view["totals"])
        self.assertTrue(view["route"]["watch"] and view["route"]["outstanding"])
        self.assertEqual(len(view["orders"]), 1)
        packet = trade_log.review_packet(view, case["forecast"])
        self.assertIn("Route corroborated", " ".join(packet["lines"]))
        self.assertEqual(len(set(map(tuple, packet["receipts"]))), 5)

    def test_replacement_requires_independent_credit_stack_and_residual(self):
        for issue in ("no credit", "late", "wrong stack", "still present", "different retry", "cancelled"):
            with self.subTest(issue=issue):
                case = demo(retry=True)
                credit = find(case, 6.2, "gold")
                if issue == "no credit":
                    case["evidence"].remove(credit)
                if issue == "late":
                    credit["facts"]["previous_utc"] = t(6)
                if issue == "wrong stack":
                    find(case, 5.8, "inventory_point")["facts"]["point"]["items"][-1][2] = 2
                if issue == "still present":
                    badges(case, 5.9, 6, 1)
                if issue == "different retry":
                    find(case, 7.1, "card")["facts"]["offered"] = 2
                if issue == "cancelled":
                    find(case, 7.1, "card")["facts"]["label"] = "cancelled"
                view = project(case)
                self.assertIsNone(check(view))
                self.assertIsNone(view["totals"])

    def test_transit_requires_explicit_endpoints_and_named_stack(self):
        case = demo()
        badges(case, 5.1, None, 0)
        for when in (5.4, 5.8):
            find(case, when, "inventory_point")["facts"]["point"].update(
                items=[[0, "B", None, 1]], mask="q".ljust(60, ".")
            )
        v = project(case)
        self.assertEqual(check(v)["indirect"][0]["required"], 7)
        self.assertNotIn("buy_badge", v["review_window"]["cards"][0]["counters"])
        self.assertIn("inferred only", " ".join(trade_log.review_packet(v, case["forecast"])["lines"]))
        for failure in ("missing", "less", "other", "opening", "zero", "partial excess"):
            alt = deepcopy(case)
            if failure == "opening":
                del find(alt, 1, "ledger")["facts"]["row"]["B"]
            if failure == "zero":
                badges(alt, 5.1, 0, 0)
            for when in (5.4, 5.8):
                probe = find(alt, when, "inventory_point")
                if failure == "missing":
                    alt["evidence"].remove(probe)
                if failure == "less":
                    probe["facts"]["point"].update(items=[[0, "B", 5, 1]], mask="+".ljust(60, "."))
                if failure == "partial excess":
                    probe["facts"]["point"].update(
                        items=[[0, "B", 7, 1], [1, "B", None, 1]], mask="+q".ljust(60, ".")
                    )
                if failure == "other":
                    probe["facts"]["point"]["items"][0][1] = "C"
            self.assertIsNone(check(project(alt)), failure)

    def test_late_duplicate_and_reordered_probes(self):
        case = demo(retry=True)
        probe = find(case, 10.3, "inventory_point")
        probe["facts"]["available"] = t(20)
        self.assertIsNone(check(project(case)))
        expected = check(project(case, 21))
        self.assertTrue(expected)
        case["evidence"] += deepcopy(case["evidence"])
        case["evidence"].reverse()
        self.assertEqual(check(project(case, 21)), expected)
        # Same identity with different facts cannot take precedence by arrival.
        probe["facts"]["point"]["items"][0][2] = 6
        self.assertIsNone(check(project(case, 21)))

    def test_adverse_evidence(self):
        for issue in (
            "wrong balance",
            "unrelated spend",
            "pending",
            "uncollected",
            "early stack",
            "ignored balance",
            "foreign session",
            "map",
            "partial",
            "other card",
            "later trade",
        ):
            with self.subTest(issue=issue):
                c = demo(retry=True)
                row = find(c, 15, "inventory")["facts"]["row"]
                a = json.loads(row["BalanceRead"])
                if issue == "wrong balance":
                    row["A"] = a["bag"]["A"] = 9
                if issue == "unrelated spend":
                    find(c, 1, "ledger")["facts"]["row"]["Z"] = a["before"]["Z"] = 3
                if issue == "pending":
                    find(c, 10.1, "card")["facts"]["label"] = "listed"
                if issue == "uncollected":
                    c["evidence"].remove(find(c, 10.3, "inventory_point"))
                if issue == "early stack":
                    find(c, 10.15, "inventory_point")["facts"]["point"].update(
                        items=[[0, "A", 8, 1]], mask="+".ljust(60, ".")
                    )
                if issue == "ignored balance":
                    a["coverage"]["held"] = ["A"]
                if issue == "foreign session":
                    find(c, 7.1, "card")["facts"]["session"] = "other"
                if issue == "map":
                    find(c, 7, "context")["facts"]["area"] = "MapHidden"
                if issue == "partial":
                    find(c, 10.3, "inventory_point")["facts"]["point"]["items"][0][2] = 6
                if issue == "other card":
                    repeat(c, 7.1, 7.3, "panel")
                    repeat(c, 7.1, 7.3, "card").update(take="C")
                if issue == "later trade":
                    repeat(c, 1, 9, "ledger").update(baseline_join=False, row=dict(Event="Scan", ScanID=2))
                row["BalanceRead"] = json.dumps(a)
                self.assertIsNone(check(project(c)))

    def test_older_check_never_becomes_a_fresh_opening(self):
        c = overlay()
        v = project(c)
        self.assertEqual(check(v)["status"], "historical_comparison")
        self.assertNotIn("delta", v["observed_sequence"]["wallet"])
        self.assertFalse(v["orders"] or v["totals"])
        self.assertEqual(shadow._evidence_cutoff(v, t(32)), t(15))
        self.assertEqual(check(project(overlay(0)))["status"], "wallet_corroborated")
        self.assertEqual(shadow._evidence_cutoff(project(demo(1200, True)), t(32)), t(32))
        lc.dispute(v, "source catch-up pending")
        self.assertIsNone(check(v))
        self.assertIsNone(trade_log.review_packet(v, c["forecast"]))

    def test_later_sightings_do_not_extend_bounded_personal_displays(self):
        case = overlay()
        original = project(case)
        for at in (30, 31):
            repeat(case, 10.1, at, "panel")
            repeat(case, 10.1, at, "card")
        find(case, 30, "card")["facts"]["offered"] = 6
        v = project(case, 32)
        self.assertEqual(v["unassigned_cards"], original["unassigned_cards"])
        self.assertEqual(check(v), check(original))
        self.assertEqual(len(v["later_sightings"]), 2)
        self.assertFalse(any(g["attributed"] for g in v["later_sightings"]))
        self.assertTrue(v["route"]["watch"])

    def test_reused_stack_and_stronger_claims_withdraw_only_proposal(self):
        for clash in ("source", "charge", "inventory"):
            v = project(demo(retry=True))
            other = dict(orders=[])
            if clash == "source":
                other["collection"] = dict(claims=check(v)["stack_keys"][:1])
            if clash == "charge":
                other["first_debit_id"] = check(v)["replacements"][0]["credit_id"]
            if clash == "inventory":
                other["bounds"] = dict(end=t(15))
            self.assertEqual(lc.conflicts({"one": v, "two": other})["one"], {"two"})
            self.assertIsNone(check(v))
            self.assertTrue(lc.review_evidence(v)["disputed"])
            self.assertNotIn("status", other)
