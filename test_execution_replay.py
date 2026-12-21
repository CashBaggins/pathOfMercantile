"""Counterexamples, multi-post recovery and an optional private replay. All committed data is invented."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import execution_replay as replay
from execution_evidence import Journal
from execution_sources import import_wallet
import trade_log


def t(n):
    return (datetime(2025, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=n)).isoformat(
        timespec="microseconds"
    )


def example():
    a = dict(give="A", take="B", offered=10, requested=21, fee=42)
    b = dict(give="B", take="A", offered=20, requested=11, fee=33)
    alert = dict(
        best_loop=dict(orders=[a, b]),
        gold_read=dict(session="g", balance=500),
        timestamp=t(4),
        scan_timestamp=t(3),
        scan_id=1,
        session="desk",
    )
    r = dict(attempt_id="example", forecast=alert, evidence=[])

    def add(sec, kind, source, **facts):
        r["evidence"].append(
            dict(at=t(sec), id=str(len(r["evidence"])), kind=kind, source=source, facts=facts)
        )

    def bag(sec, x, y):
        add(
            sec,
            "context",
            "gold_states",
            session="g",
            panel="exchange",
            focus="foreground",
            start=t(sec),
            stop=t(sec + 0.25),
            bag=dict(counts={"A": x, "B": y}),
        )

    def card(sec, leg, offered, requested, label, buy, sell):
        add(
            sec,
            "card",
            "order_cards",
            give=leg["give"],
            take=leg["take"],
            offered=offered,
            requested=requested,
            label=label,
            buy_badge=buy,
            sell_badge=sell,
            session="s",
        )

    gold = 500

    def charge(sec, amount):
        nonlocal gold
        gold += amount
        add(
            sec,
            "gold",
            "wallet",
            balance=gold,
            segment="g",
            net=amount,
            context="hideout",
            visibility="visible",
            previous_utc=t(sec - 0.3),
            crossed_areas=[],
        )

    add(
        3,
        "ledger",
        "wealth_log",
        baseline_join=True,
        sizing_matches=True,
        row=dict(Event="Scan", A=10, B=0, ScanID=1),
    )
    bag(5, 0, 0)
    charge(6, -42)
    card(6, a, 10, 21, "listed", 0, 10)
    card(7, a, 10, 21, "listed", 3, 9)
    card(8, a, 10, 21, "completed", 13, 4)
    charge(9, 16)
    bag(10, 4, 13)
    charge(11, -18)
    bag(12, 0, 13)
    card(12, a, 4, 9, "completed", None, None)
    charge(13, 4)
    bag(14, 1, 20)
    charge(15, -9)
    bag(16, 1, 3)
    card(16, b, 17, 3, "listed", 0, 17)
    card(17, b, 17, 3, "cancelled", 0, 17)
    charge(18, -33)
    bag(19, 1, 0)
    card(19, b, 17, 3, "cancelled", 0, None)
    card(19, b, 18, 11, "completed", 11, 0)
    bag(20, 1, 17)
    bag(21, 12, 17)
    for sec, x in [(23, 12), (29, 19)]:
        audit = dict(
            before={"A": 10, "B": 0},
            at=t(sec),
            beforeAt=t(1),
            bag=dict(A=0, B=0),
            stash=dict(A=x, B=2),
            warnings=[],
        )
        add(
            sec,
            "inventory",
            "wealth_log",
            baseline_join=False,
            row=dict(Event="Inventory", ScanID=1, A=x, B=2, BalanceRead=json.dumps(audit)),
        )
    return r


def find(r, sec, kind):
    return next(e for e in r["evidence"] if e["at"] == t(sec) and e["kind"] == kind)


class Recovery(unittest.TestCase):
    def test_recovery_and_overlapping_cancellation(self):
        report = example()
        snapshot = json.dumps(report)
        r = replay.reconstruct(report)
        self.assertEqual(r["status"], "corroborated_candidate", r)
        self.assertTrue(r["requires_review"])
        self.assertEqual(r["totals"], dict(net={"A": 2, "B": 2}, gross=102, credits=20, net_gold=82))
        one, two, three, four = r["orders"]
        self.assertEqual(two["relisted_from"], one["order_id"])
        self.assertEqual(four["replaces"], three["order_id"])
        self.assertEqual(three["returned"], 17)
        self.assertEqual(three["credit"], 0)
        self.assertEqual(two["received"], 7)
        self.assertEqual(len(one["partials"]), 1)
        self.assertEqual(r["bounds"]["end"], t(23))
        self.assertEqual(json.dumps(report), snapshot)

    def test_contradictions_require_review(self):
        for sec, kind, k, v in [
            (13, "gold", "visibility", "interrupted"),
            (6, "gold", "crossed_areas", ["other"]),
            (12, "card", "sell_badge", 4),
            (8, "card", "label", "listed"),
            (7, "card", "buy_badge", 2),
            (6, "gold", "balance", 0),
            (17, "card", "label", "completed"),
            (12, "card", "requested", None),
            (12, "card", "occluded", True),
            (3, "ledger", "sizing_matches", False),
            (10, "context", "session", "new"),
            (20, "context", "panel", "stash"),
        ]:
            with self.subTest(sec=sec, field=k):
                r = example()
                find(r, sec, kind)["facts"][k] = v
                res = replay.reconstruct(r)
                self.assertEqual(res["status"], "review")
                self.assertIsNone(res["totals"])

    def test_false_starts_are_never_bound(self):
        r = example()
        r["forecast"]["best_loop"]["orders"][0]["offered"] = 11
        self.assertIn("first posting differs", replay.reconstruct(r)["issues"][0])

        r = example()
        before = dict(find(r, 6, "card"), id="old", at=t(4.5))
        r["evidence"].append(before)
        self.assertIn("predates", replay.reconstruct(r)["issues"][0])

        r = example()
        for sec, delta, balance in [(3.35, -4, 496), (3.8, 4, 500)]:
            movement = dict(find(r, 6, "gold"), id=str(sec), at=t(sec))
            movement["facts"] = dict(
                movement["facts"], net=delta, balance=balance, previous_utc=t(sec - 0.2)
            )
            r["evidence"].append(movement)
        self.assertIn("before delayed alert", replay.reconstruct(r)["issues"][0])

    def test_credit_timing_and_amount(self):
        for field, x in [("net", 5), ("at", t(9.5))]:
            r = example()
            credit = find(r, 13, "gold")
            if field == "net":
                credit["facts"]["net"] = x
                for e in r["evidence"]:
                    if e["kind"] == "gold" and e["at"] >= t(13):
                        e["facts"]["balance"] += 1
            else:
                credit["at"] = x
                credit["facts"]["previous_utc"] = t(9.1)
                credit["facts"]["balance"] += 18
                find(r, 11, "gold")["facts"]["balance"] += 4
            self.assertEqual(replay.reconstruct(r)["status"], "review")

    def test_first_pair_cannot_be_replaced_by_better_later_match(self):
        r = example()
        find(r, 23, "inventory")["facts"]["row"]["A"] = 11
        self.assertIsNone(replay.reconstruct(r)["totals"])

    def test_duplicate_order_and_absence_not_execution(self):
        r = example()
        r["evidence"].append(dict(find(r, 7, "card"), id="duplicate"))
        self.assertIsNone(replay.reconstruct(r)["totals"])
        r = example()
        r["evidence"] = [e for e in r["evidence"] if e["kind"] != "card"]
        self.assertIsNone(replay.reconstruct(r)["totals"])

    def test_specialty_tab_preserves_prior_age_only_for_unchanged_quantities(self):
        import csv

        with tempfile.TemporaryDirectory() as tmp:
            for changed in (False, True):
                ledger = Path(tmp) / "input.csv"
                with ledger.open("w", newline="") as s:
                    w = csv.writer(s)
                    w.writerow(["Timestamp", "Event", "ScanID", "A", "B", "BalanceRead"])
                    w.writerow(
                        [
                            t(1),
                            "Inventory",
                            0,
                            10,
                            0,
                            json.dumps(
                                dict(at=t(1), bag=dict(A=0, B=0), stash=dict(A=10, B=0), warnings=[])
                            ),
                        ]
                    )
                    w.writerow(
                        [
                            t(2),
                            "Inventory",
                            0,
                            11 if changed else 10,
                            0,
                            json.dumps(dict(source="other")),
                        ]
                    )
                    w.writerow([t(3), "Scan", 1, 10, 0, ""])
                with Journal(Path(tmp) / f"{changed}.sqlite") as j:
                    a = example()["forecast"]
                    a["sizing_wallet_id"] = trade_log.wallet_id(dict(A=10))
                    aid = j.start("test", a)
                    import_wallet(j, aid, ledger, t(6))
                    rows = j.export(aid)["evidence"]
                    self.assertEqual(
                        [z["at"] for z in rows if z["kind"] == "inventory"], [] if changed else [t(1)]
                    )

    def test_integer_diagnostic_is_not_a_completion_rule(self):
        mid = replay.integer_limits(15, 36, 1, 3)
        self.assertFalse(mid["all_feasible"])
        self.assertTrue(mid["exact_lot_fits"])
        end = replay.integer_limits(15, 36, 12, 30)
        self.assertFalse(end["all_feasible"])
        self.assertFalse(end["exact_lot_fits"])
        self.assertEqual(end["maximum_feasible"], 2)
        for a in range(1, 15):
            for b in range(1, 25):
                for s in range(a + 1):
                    for y in range(b + 1):
                        x = replay.integer_limits(a, b, s, y)
                        ok = [i for i in range(a - s + 1) if i * b <= a * (b - y)]
                        self.assertEqual(x["maximum_feasible"], max(ok))
                        self.assertEqual(x["exact_lot_fits"], any(i > 0 and i * b % a == 0 for i in ok))


@unittest.skipUnless(os.environ.get("EXECUTION_REPLAY_CASE"), "optional private regression fixture")
class PrivateReplay(unittest.TestCase):
    def test_pinned_replay(self):
        replay.verify_case(Path(os.environ["EXECUTION_REPLAY_CASE"]))


if __name__ == "__main__":
    unittest.main()
