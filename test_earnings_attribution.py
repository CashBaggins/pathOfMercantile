"""Synthetic cash statements and native wallet projections. No personal records."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from earnings_history import assemble
from earnings_summary import aggregate
from earnings_attribution import vendor_evidence, attach_stock

SCOPE = dict(v=1, session="s", league="league", account="wallet")


def observation(seq, n, asset="Gold"):
    row = dict(
        SCOPE,
        id=str(seq) + asset,
        t=seq,
        start=seq - 1,
        balance=999 + n,
        delta=n,
        asset=asset,
    )
    if asset == "Gold":
        row.update(seq=seq, wallet_id=f"wallet{seq}")
    return row


def event(seq, kind="spend", **fields):
    key = fields.pop("id", f"wallet{seq}")
    return dict(SCOPE, id=key, t=seq, status="clear", kind=kind, proof=[key], **fields)


def report(rows, events, parts=None):
    if parts is None:
        parts = [
            dict(
                seq=x["seq"],
                t=x["t"],
                amount=x["delta"],
                category="Unassigned costs" if x["delta"] < 0 else "Other gains",
                basis="No label",
            )
            for x in rows
            if x["asset"] == "Gold" and x["delta"]
        ]
    s = dict(
        id="s", gold_statement=dict(lines=parts, net=sum(x["amount"] for x in parts))
    )
    r = assemble(events, rows, [s], [])
    return r["sessions"][0]["gold_statement"], aggregate(r, "s"), r


class TestAttribution(unittest.TestCase):
    def test_separate_fee_is_a_cost_detail_not_a_new_flow(self):
        rows = [observation(1, -9, "A"), observation(2, -8), observation(3, -5)]
        order = event(1, "acquisition", item="Bundle", units=2, costs={"A": 9})
        f = event(2, category="Fee", flows={"Gold": -8}, fee_for=order["id"])
        other = event(3, category="Fee", flows={"Gold": -5})
        cash, s, r = report(rows, [order, f, f, other])
        self.assertEqual(cash["debits"], 13)
        self.assertEqual(s["acquisition_fees"], {order["id"]: 8})
        self.assertEqual(s["assets"]["Gold"]["spent"], -13)
        self.assertEqual(len(r["ledger"]), 3)

    def test_receipts_acquisitions_fees_and_partial_coverage(self):
        rows = [
            observation(i, n) for i, n in enumerate((320, -60, -60, -12, -7, -19), 1)
        ]
        events = [
            event(1, "income", category="Rewards", flows={"Gold": 320}),
            event(2, "acquisition", item="Axe", units=2, costs={"Gold": 60}),
            event(3, "acquisition", item="Axe", units=2, costs={"Gold": 60}),
            event(4, category="Fee", flows={"Gold": -12}),
            event(5, category="Repair", flows={"Gold": -7}, confidence="inferred"),
        ]
        original = deepcopy((rows, events))
        cash, summary, r = report(rows, events)
        self.assertEqual((rows, events), original)
        self.assertEqual(
            cash["totals"],
            {
                "Rewards": 320,
                "Axe": -120,
                "Fee": -12,
                "Repair": -7,
                "Unassigned costs": -19,
            },
        )
        self.assertEqual(
            (cash["debits"], cash["unknown_out"], cash["unknown_in"]), (158, 19, 0)
        )
        self.assertEqual(cash["net"], 162)
        self.assertEqual(cash["lines"][4]["status"], "inferred")
        self.assertEqual(cash["lines"][1]["units"], 2)
        self.assertEqual(summary["assets"]["Gold"]["residual"], -19)
        self.assertEqual(summary["assets"]["Gold"]["purchases"], -120)
        self.assertEqual(len(r["ledger"]), 5)

    def test_concordant_claims_and_conflicting_claims(self):
        row = observation(1, -19)
        a = event(1, "acquisition", item="Book", units=1, costs={"Gold": 19})
        b = dict(a, id="observer", wallet_id=row["wallet_id"], proof=["second"])
        cash, _, r = report([row], [a, a, b])
        self.assertEqual(len(r["ledger"]), 1)
        self.assertEqual(r["ledger"][0]["proof"], ["second", "wallet1"])
        self.assertEqual(cash["totals"], {"Book": -19})
        self.assertEqual(r["wallet"][0]["residual"], 0)
        c = event(
            1,
            id="other",
            wallet_id=row["wallet_id"],
            category="Fee",
            flows={"Gold": -19},
        )
        cash, _, r = report([row], [a, c])
        self.assertFalse(r["ledger"])
        self.assertEqual(len(r["exceptions"]), 2)
        self.assertEqual(cash["unknown_out"], 19)

    def test_no_match_on_value_alone_or_stale_reference(self):
        row = observation(2, -15)
        e = event(2, id="different", category="Toll", flows={"Gold": -15})
        cash, _, r = report([row], [e])
        self.assertEqual(cash["unknown_out"], 15)
        self.assertEqual(r["wallet"][0]["residual"], 0)
        for change in (
            dict(session="other"),
            dict(t=1),
            dict(flows={"Gold": -4}),
            dict(wallet_id="other"),
            dict(status="review"),
        ):
            with self.subTest(change=change):
                cash, _, r = report([row], [dict(e, wallet_id="wallet2") | change])
                self.assertEqual(cash["unknown_out"], 15)
                self.assertFalse(r["ledger"])

    def test_linked_buyback_reverses_income_without_hiding_either_side(self):
        rows = [observation(1, 23), observation(2, -23)]
        e = event(2, category="Buyback", flows={"Gold": -23})
        cash, _, _ = report(rows, [e])
        self.assertEqual((cash["costs"], cash["receipts"]), (23, 23))
        cash, _, _ = report(rows, [dict(e, reverses="wallet1")])
        self.assertEqual((cash["costs"], cash["receipts"]), (0, 0))
        self.assertEqual((cash["debits"], cash["credits"]), (23, 23))
        self.assertEqual(cash["totals"], {"Buybacks": -23, "Reversed sales": 23})
        self.assertEqual(cash["lines"][0]["links"], [2])

    def test_reviewed_split_and_exchange_return_preserved(self):
        rows = [observation(1, -4), observation(2, 2)]
        parts = [
            dict(seq=i, t=i, amount=n, category=category, reviewed=True)
            for i, n, category in [
                (1, -10, "Equipment fees"),
                (1, 6, "Rewards"),
                (2, 2, "Exchange returns"),
            ]
        ]
        e = event(1, category="Combined", flows={"Gold": -4})
        cash, _, _ = report(rows, [e], parts)
        self.assertEqual(cash["net"], -2)
        self.assertEqual((cash["credits"], cash["debits"]), (8, 10))
        self.assertEqual((cash["costs"], cash["receipts"]), (8, 6))
        self.assertNotIn("Combined", cash["totals"])

    def test_native_exchange_transfer_acquisition_and_income(self):
        rows = [
            observation(1, -10, "A"),
            observation(1, 2, "B"),
            observation(2, 3, "B"),
            observation(3, -1, "B"),
            observation(3, -21),
        ]
        events = [
            event(1, "exchange", category="Swap", flows={"A": -10, "B": 2}),
            event(2, "income", category="Loot", flows={"B": 3}),
            event(3, "acquisition", item="Sword", units=1, costs={"Gold": 21, "B": 1}),
            event(
                4, "transfer", currency="B", amount=4, **{"from": "Bag", "to": "Stash"}
            ),
        ]
        cash, summary, r = report(rows, events)
        self.assertEqual(cash["costs"], 21)
        a, b = (summary["assets"][k] for k in ("A", "B"))
        self.assertNotIn("spent", a)
        self.assertEqual(a["exchange_out"], -10)
        self.assertEqual(
            (b["spent"], b["exchange_in"], b["income"], b["transfers"]), (-1, 2, 3, 4)
        )
        self.assertEqual(b["explained"], 4)
        self.assertFalse(r["pending"])
        self.assertFalse(any(x["residual"] for x in r["wallet"]))
        self.assertEqual(
            next(x for x in summary["sources"] if x["kind"] == "exchange")["events"],
            ["wallet1"],
        )

    def test_checked_receipts_win_and_incomplete_or_validation_rows_never_add(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            (base / "Auto").mkdir()
            (base / "sales.csv").write_text(
                "session,receipt,gold,base,receipt_total,confidence\n"
                "s,wallet1,14,Mail,20,tooltip + wallet group\n"
                "s,wallet1,6,Hat,20,tooltip + wallet group\n"
                "s,wallet2,7,Bow,40,tooltip + wallet group\n",
                encoding="utf8",
            )
            (base / "Auto" / "sales.csv").write_text(
                "session,receipt,price,tooltip,receipt_net,status\n"
                "s,wallet1,20,Bow,20,automatic candidate\n"
                "s,wallet2,40,Bow,40,validation only\n"
                "s,wallet3,40,Ring,40,automatic candidate\n"
                "s,wallet4,11,Blade,11,automatic candidate\n",
                encoding="utf8",
            )
            vendor = vendor_evidence(base, {"s"})
        rows = [observation(i, n) for i, n in enumerate((20, 40, 40, 10), 1)]
        for o in rows:
            o["vendor"] = vendor.get(("s", o["wallet_id"]))
        cash, s, _ = report(rows, [])
        self.assertEqual(cash["totals"], {"Vendor receipts": 60, "Other gains": 50})
        self.assertEqual(
            [x["status"] for x in cash["lines"]],
            ["confirmed", "unknown", "inferred", "unknown"],
        )
        self.assertEqual(s["assets"]["Gold"]["residual"], 50)
        self.assertEqual(cash["credits"], 110)
        self.assertEqual(len(cash["lines"][0]["items"]), 2)

    def test_stock_requires_batch_count_and_entire_receipt_set(self):
        rows = [observation(1, -12), observation(2, -24), observation(3, -12)]
        with TemporaryDirectory() as folder:
            base = Path(folder)
            (base / "Auto").mkdir()
            (base / "Auto" / "stones.csv").write_text(
                "session,match,cost,expected,observed_increase,wallet_ids\n"
                "s,matched,36,3,3,wallet1 wallet2\n"
                "s,matched,12,1,0,wallet3\n",
                encoding="utf8",
            )
            attach_stock(base, rows)
        e = event(1, "acquisition", item="Stock", units=1, costs={"Gold": 12})
        cash, s, r = report(rows, [e])
        self.assertEqual(
            [x["status"] for x in cash["lines"]], ["confirmed", "inferred", "unknown"]
        )
        self.assertEqual(sum(x["units"] for x in r["ledger"]), 3)
        self.assertEqual(s["assets"]["Gold"]["purchases"], -36)
        self.assertEqual(cash["unknown_out"], 12)
