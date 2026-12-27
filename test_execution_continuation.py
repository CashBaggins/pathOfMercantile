"""Offline regressions for interrupted posts and per-currency wallet recovery."""
from copy import deepcopy
import json
from tempfile import TemporaryDirectory
from unittest import TestCase

from execution_shadow import Shadow
from execution_lifecycle import conflicts, interpret
from execution_replay import _boundaries, Incomplete
from test_execution_replay import find, t
from test_execution_routes import triangle, event


def partial(report, sec=16, b=1, before_b=3):
    audit = dict(
        source="currency_partial",
        at=t(sec),
        last_clear=t(1),
        before=dict(A=3, B=before_b),
        warnings=["digits"],
        blocked=["A"],
        coverage=dict(
            panel="currency_partial",
            partial_at=t(sec),
            confirmed=["B"],
            deferred=["A"],
            unresolved={"A": t(1)},
        ),
        stash={"B": b},
        bag={"B": 0},
    )
    return event(
        report,
        sec,
        "inventory",
        "wealth_log",
        baseline_join=False,
        row=dict(Event="Inventory", ScanID=9, A=3, B=b, BalanceRead=json.dumps(audit)),
    )


def recover(report, b):
    row = find(report, 17, "inventory")["facts"]["row"]
    audit = json.loads(row["BalanceRead"])
    audit.pop("beforeAt", None)
    audit["stash"]["B"] = audit["before"]["B"] = row["B"] = b
    row["BalanceRead"] = json.dumps(audit)


def interrupted():
    # Anonymous analogue. A residual shrinks, proceeds are visible, then
    # focus breaks. Bag cells are sightings only. No full bag transition.
    report = triangle()
    report["evidence"] = [r for r in report["evidence"] if r["kind"] not in ("context", "decision")]
    for sec in (6, 10, 14):
        event(
            report,
            sec - 0.1,
            "panel",
            "order_cards",
            session="run",
            cards=[],
            visible_count=0,
            empty_counter=True,
        )
        find(report, sec + 0.3, "card")["facts"]["slot"] = "left"
    second = find(report, 10.3, "card")["facts"]
    second.update(
        buy_badge=None, sell_badge=1, ambiguous=True, reasons=["buy_badge", "terminal_counters"]
    )
    event(report, 10.8, "card", "order_cards", **dict(second, sell_badge=0))
    event(
        report,
        11,
        "inventory_point",
        "bag_cells",
        session="run",
        focus="foreground",
        host_area="HideoutTest",
        host_panel="exchange",
        available=t(11.1),
        point=dict(
            items=[
                dict(item="Superior A", quantity=3, row=1, column=1),
                dict(item="B", quantity=1, row=2, column=1),
            ]
        ),
    )
    event(report, 11.5, "gap", "exchange_spool", reason="panel_closed", start=t(11.2), stop=t(11.5))
    event(report, 12, "gap", "exchange_spool", reason="away", start=t(11.7), stop=t(12))
    third = find(report, 14.3, "card")["facts"]
    third.update(sell_badge=None, ambiguous=True, reasons=["sell_badge"])
    for i in range(1, 7):
        event(report, 14.3 + i * 0.2, "card", "order_cards", **third)
    partial(report)
    recover(report, 1)
    return report


class Continuation(TestCase):
    def test_spool_gaps_between_charges_and_during_debit(self):
        r = interrupted()
        event(
            r,
            4,
            "gold",
            "wallet",
            net=None,
            visibility="initial",
            segment="run",
            context="hideout",
            crossed_areas=[],
            balance=200,
        )
        self.assertEqual(interpret(r, t(18))["support"]["verified_net_gold"], 47)
        for start in (t(13.95), None):
            other = deepcopy(r)
            event(
                other, 14.1, "gap", "exchange_spool", reason="sampling_gap", start=start, stop=t(14.1)
            )
            v = interpret(other, t(18))
            self.assertIsNone(v["support"]["verified_net_gold"])
            self.assertEqual(v["observed_charges"], 47)
            self.assertIsNone(v["totals"])

    def test_journal_restart_redelivery_and_late_staging(self):
        r = interrupted()
        profile = self.enterContext(TemporaryDirectory())
        for step in (0, 1, 2):
            with Shadow(profile, now=t(30 + step)) as worker:
                aid = worker.j.start("private", r["forecast"])
                for row in r["evidence"]:
                    if step == 0 and row["kind"] == "inventory_point":
                        continue
                    worker.j.observe(
                        aid, row["kind"], row["at"], row["source"], row["id"], row["facts"]
                    )
                view = worker._project(aid, t(25))
                self.assertIsNone(view["totals"])
                if step == 0:
                    self.assertEqual(len(view["orders"]), 2)
                    self.assertEqual(view["unassigned_cards"][0]["samples"], 7)
                    self.assertEqual(view["unlinked_debits"][0]["amount"], 20)
                elif step == 1:
                    self.assertEqual(len(view["orders"]), 3)
                    orders = view["orders"]
                else:
                    self.assertEqual(view["orders"], orders)
                    self.assertEqual(
                        worker.j.db.execute("SELECT COUNT(*) FROM readings").fetchone()[0],
                        len(r["evidence"]),
                    )

    def test_missing_debit_shows_order_without_inventing_a_charge(self):
        r = interrupted()
        r["evidence"].remove(find(r, 14, "gold"))
        v = interpret(r, t(18))
        self.assertEqual(v["unassigned_cards"][0]["samples"], 7)
        self.assertEqual(v["observed_charges"], 27)
        self.assertIsNone(v["totals"])

    def test_one_post_seven_samples_and_improved_wallet(self):
        r = interrupted()
        r["evidence"] *= 2
        view = interpret(r, t(18))
        self.assertEqual(len(view["orders"]), 3, view["issues"])
        self.assertEqual(view["observed_charges"], 47)
        last = view["orders"][-1]
        self.assertEqual(last["continuation"]["staged"], find(r, 11, "inventory_point")["id"])
        self.assertIsNone(last["first_display"]["sell_badge"])
        self.assertEqual(last["state"], "completed")
        self.assertEqual(view["collection"]["withdrawals"], [])
        support = view["support"]
        self.assertEqual(support["conversions"], "supported_conversions", support["issues"])
        self.assertFalse(support["wallet_exact"])
        self.assertEqual(support["wallet"]["delta"], {"A": 2, "B": -2, "Superior A": 0})
        self.assertEqual(support["residual_consistent"]["quantity"], 1)
        self.assertIsNone(view["totals"])
        self.assertIsNone(support["realized_profit"])

    def test_first_hold_delayed_receipt_and_later_bad_read(self):
        r = interrupted()
        partial(r, 16.5, before_b=1)
        partial(r, 19)
        before = interpret(r, t(16.6))
        self.assertEqual(len(before["orders"]), 3)
        self.assertNotIn("support", before)
        later = interpret(r, t(20))
        self.assertEqual(later["orders"][-1]["order_id"], before["orders"][-1]["order_id"])
        bounds = later["support"]["wallet"]
        self.assertEqual(bounds["end"], t(17))
        self.assertEqual(len(bounds["partial_checks"]), 2)
        self.assertEqual(bounds["checked"], t(1))

    def test_receipts_can_still_settle_when_all_pickups_observed(self):
        r = triangle()
        partial(r, b=0)
        recover(r, 0)
        view = interpret(r, t(18))
        self.assertEqual(view["status"], "reconciled", view["issues"])
        self.assertEqual(view["totals"]["net_gold"], 47)

    def test_partial_cannot_launder_a_conflict(self):
        for case in (
            "bad_sum",
            "carried",
            "warning",
            "earlier",
            "before",
            "different",
            "hold",
            "edit",
            "intervening",
            "mapping",
            "merchant",
            "reopened",
            "no_opening",
            "other",
            "manual",
            "bad_zero",
        ):
            with self.subTest(case=case):
                r = interrupted()
                row = find(r, 16, "inventory")["facts"]["row"]
                audit = json.loads(row["BalanceRead"])
                if case == "bad_sum":
                    audit["bag"]["B"] = 2
                if case == "carried":
                    row["A"] = 5
                if case == "warning":
                    audit.pop("source")
                if case == "earlier":
                    partial(r, 15.9, b=2)
                if case == "before":
                    audit["before"]["B"] = 0
                if case == "different":
                    recover(r, 2)
                if case == "hold":
                    audit["coverage"]["held"] = ["B"]
                if case == "edit":
                    event(r, 16.5, "ledger", "wealth_log", baseline_join=False, row=dict(Event="Edit"))
                if case == "intervening":
                    event(r, 16.6, "gold", "wallet", net=-2)
                if case in ("mapping", "merchant", "reopened"):
                    event(
                        r,
                        18,
                        "context",
                        "gold_states",
                        start=t(16.5),
                        stop=t(18),
                        session="next" if case == "reopened" else "run",
                        area="MapTower" if case == "mapping" else "HideoutTest",
                        panel="vendor" if case == "merchant" else None,
                    )
                if case == "no_opening":
                    r["evidence"].remove(find(r, 1, "inventory"))
                if case == "other":
                    row["C"] = 9
                if case == "manual":
                    audit["coverage"]["corrections"] = ["B"]
                if case == "bad_zero":
                    audit["stash"]["B"] = True
                row["BalanceRead"] = json.dumps(audit)
                with self.assertRaises((Incomplete, ValueError)):
                    _boundaries(r, {"A", "B", "Superior A"})

    def test_ambiguous_post_retains_sightings_and_prefix(self):
        for case in (
            "empty",
            "stale",
            "other",
            "stack",
            "map",
            "same_fee",
            "new_session",
            "no_repeat",
            "closed",
            "two",
            "editor",
            "gold_gap",
            "another_slot",
            "unrelated",
            "expired",
            "moved",
        ):
            with self.subTest(case=case):
                r = interrupted()
                f = find(r, 11, "inventory_point")["facts"]
                if case == "empty":
                    r["evidence"].remove(find(r, 13.9, "panel"))
                if case == "stale":
                    find(r, 13.9, "panel")["at"] = t(11.2)
                if case == "other":
                    f["point"]["items"][0]["item"] = "A"
                if case == "stack":
                    f["point"]["items"][0]["quantity"] = 4
                if case == "map":
                    f["host_area"] = "MapTower"
                if case == "same_fee":
                    event(r, 13.1, "gold", "wallet", **find(r, 14, "gold")["facts"])
                if case == "new_session":
                    find(r, 14, "gold")["facts"]["segment"] = "next"
                if case == "no_repeat":
                    r["evidence"] = [
                        e for e in r["evidence"] if e["kind"] != "card" or e["at"] <= t(14.3)
                    ]
                if case == "closed":
                    event(r, 12.5, "decision", "desk", decision="pass")
                if case == "two":
                    event(
                        r,
                        14.4,
                        "panel",
                        "order_cards",
                        session="run",
                        visible_count=2,
                        cards=[None, None],
                    )
                if case == "editor":
                    event(
                        r,
                        13,
                        "editor",
                        "editor_feed",
                        state="stable",
                        ready=True,
                        session="run",
                        observed={"give": "alien"},
                    )
                if case == "gold_gap":
                    find(r, 14, "gold")["facts"]["visibility"] = "interrupted"
                if case == "another_slot":
                    find(r, 14.5, "card")["facts"]["slot"] = "right"
                if case == "unrelated":
                    event(
                        r,
                        12.4,
                        "card",
                        "order_cards",
                        session="run",
                        label="completed",
                        give="Y",
                        take="X",
                    )
                if case == "expired":
                    event(r, 12.5, "gap", "exchange_spool", reason="expired")
                if case == "moved":
                    event(
                        r,
                        12.5,
                        "context",
                        "gold_states",
                        area="MapTest",
                        panel=None,
                        session="run",
                        start=t(12),
                        stop=t(12.5),
                        focus="foreground",
                    )
                v = interpret(r, t(18))
                self.assertIsNone(v["totals"])
                self.assertNotEqual(v.get("support", {}).get("conversions"), "supported_conversions")
                if case != "expired":
                    self.assertLessEqual(len(v["orders"]), 2)
                if case in ("empty", "stack", "unrelated"):
                    self.assertEqual(len(v["orders"]), 2)
                    self.assertEqual(v["unassigned_cards"][0]["possible_legs"], [3])

    def test_competing_attempts_and_mismatch(self):
        r = interrupted()
        a = interpret(r, t(18))
        b = interpret(dict(r, attempt_id="other"), t(18))
        conflicts({"a": a, "b": b})
        for v in a, b:
            self.assertEqual(v["confidence"], "conflict")
            self.assertEqual(v["support"]["conversions"], "disputed")
        for case in ("no_clear", "larger", "extra", "cancelled", "partial"):
            with self.subTest(case=case):
                bad = deepcopy(r)
                if case == "no_clear":
                    bad["evidence"].remove(find(bad, 10.8, "card"))
                if case == "larger":
                    find(bad, 10.3, "card")["facts"]["sell_badge"] = 2
                if case == "extra":
                    event(bad, 16.7, "gold", "wallet", net=7)
                if case == "cancelled":
                    find(bad, 10.8, "card")["facts"]["label"] = "cancelled"
                if case == "partial":
                    find(bad, 10.3, "card")["facts"].update(label="listed", sell_badge=3, buy_badge=2)
                v = interpret(bad, t(18))
                self.assertNotEqual(v.get("support", {}).get("conversions"), "supported_conversions")
                self.assertIsNone(v["totals"])
