"""Exercise official vs shadow ownership only in disposable synthetic profiles."""
import csv
import json
import os
from unittest import TestCase
from unittest.mock import patch

import execution_performance as measured
from session_review import trading_results
from test_execution_pending import one
from test_execution_outcome import demo
from test_execution_performance import evaluate
from test_execution_replay import t
import test_execution_shadow as fixtures
import test_execution_pending as witnesses
import trade_log


def charge(at, segment="g", net=-42):
    return {"gold": [dict(segment=segment, observed_utc=t(at), net=net)]}


class Ownership(TestCase):
    worker = fixtures.PrivateSession.worker
    packets = fixtures.PrivateSession.packets
    write_health = witnesses.Witnesses.write_health
    panel = witnesses.Witnesses.panel

    def setUp(self):
        fixtures.PrivateSession.setUp(self)
        self.plan["rates"] = {"A": 1, "B": 0.25}
        self.plan_path.write_text(json.dumps(self.plan))
        self.packets(0, 25)

    def save(self, evidence, *, same=False, **fields):
        alert = (
            self.plan if same else dict(self.plan, session="second", timestamp=t(4.05))
        )
        row = dict(
            ScanID=alert["scan_id"],
            Session=alert["session"],
            AlertUTC=alert["timestamp"],
            Status="Matched",
            Prediction=json.dumps(alert),
            ActualNet=json.dumps({"A": 2, "B": 2}),
            Charged=102,
            Refunded=20,
            Evidence=json.dumps(evidence),
        )
        before = self.ledger.stat().st_mtime_ns if self.ledger.exists() else 0
        with self.ledger.open("w", newline="") as f:
            writer = csv.DictWriter(f, trade_log.FIELDS)
            writer.writeheader()
            writer.writerow(dict(row, **fields))
        stamp = max(before, self.ledger.stat().st_mtime_ns) + 1_000_000_000
        os.utime(self.ledger, ns=(stamp, stamp))
        return self.ledger.read_bytes()

    def verify(self, worker, at, *, withheld):
        saved = self.ledger.read_bytes() if self.ledger.exists() else None
        raw = one(worker, at)
        self.assertEqual(
            saved, self.ledger.read_bytes() if self.ledger.exists() else None
        )
        self.assertEqual(raw["status"], "reconciled")
        self.assertEqual(raw["totals"]["net"], {"A": 2, "B": 2})
        self.assertEqual(len(raw["collection"]["withdrawals"]), 6)
        aid = raw["attempt_id"]
        published = json.loads((worker.root / f"{aid}.json").read_bytes())
        self.assertEqual(published["orders"], raw["orders"])
        self.assertEqual(published["collection"], raw["collection"])
        report = json.loads((worker.root / "cohort.json").read_bytes())
        self.assertEqual(report["priced_settlements"], 0 if withheld else 1)
        self.assertEqual(report["settled_mark_div"], None if withheld else 2.5)
        self.assertEqual(report["settled_net_gold"], 0 if withheld else 82)
        self.assertEqual(
            report["trading_earnings"]["settled_count"], 0 if withheld else 1
        )
        (row,) = report["opportunities"]
        self.assertEqual(row.get("earnings_withheld", False), withheld)
        self.assertEqual(row["earnings"] is None, withheld)
        self.assertEqual(trading_results(self.profile, "g") is None, withheld)
        self.assertEqual(
            worker.j.db.execute("SELECT count(*) FROM claims").fetchone()[0], 0
        )
        summary = (worker.root / "Journal.md").read_text(encoding="utf8")
        if withheld:
            self.assertIn("earnings withheld for ledger review", summary)
            self.assertNotIn("Div included", summary)
            self.assertNotIn("Div vs forecast", summary)
            self.assertTrue(published["earnings_withheld"])
            with self.assertRaises(ValueError):
                measured.receipt(published)
            self.assertIsNone(measured.cohort({aid: published})["settled_mark_div"])
        else:
            self.assertIn("2.5000 Div included", summary)
            self.assertEqual(measured.receipt(published)["attempt_id"], aid)
        return row.get("log_trade", "")

    def test_owners_remain_distinct_across_restart_and_resolution(self):
        evidence = dict(charge(6), at=t(23))
        self.save(evidence, same=True)
        with self.worker() as worker:
            self.assertIn("count once", self.verify(worker, 25, withheld=False))
            self.save(evidence)
            self.assertIn("also claimed", self.verify(worker, 26, withheld=True))
        with self.worker() as worker:
            self.assertIn("also claimed", self.verify(worker, 27, withheld=True))
            self.save(evidence, same=True, Refunded=0)
            self.assertIn("amounts disagree", self.verify(worker, 28, withheld=True))
            self.save(evidence, same=True)
            self.assertIn("count once", self.verify(worker, 29, withheld=False))

    def test_busy_comparison_does_not_clear_known_conflict(self):
        self.save(charge(9, net=16))
        with self.worker() as worker:
            self.verify(worker, 25, withheld=True)
        with self.worker() as worker:
            with patch.object(trade_log, "history", side_effect=PermissionError):
                self.assertIn("unavailable", self.verify(worker, 26, withheld=True))
            self.assertIn("also claimed", self.verify(worker, 27, withheld=True))
            self.save(charge(9, net=16), same=True)
            self.verify(worker, 28, withheld=False)

    def test_disagreement_survives_pending_reopen_and_busy_source(self):
        for status in ("Confirmed", "Matched", "Verified"):
            with self.subTest(status=status):
                self.save(charge(6), same=True, Status=status, Refunded=0)
                with self.worker() as worker:
                    self.assertIn(
                        "amounts disagree", self.verify(worker, 25, withheld=True)
                    )
                    at = 22 - ("Confirmed", "Matched", "Verified").index(status) / 10
                    path = self.write_health(at)
                    view = one(worker, 26)
                    self.assertEqual(view["confidence"], "pending")
                    self.assertEqual(len(view["collection"]["withdrawals"]), 6)
                    (row,) = json.loads((worker.root / "cohort.json").read_bytes())[
                        "opportunities"
                    ]
                    self.assertTrue(row["earnings_withheld"])
                    self.panel(at)
                    path.unlink()
                with self.worker() as worker:
                    with patch.object(
                        trade_log, "history", side_effect=PermissionError
                    ):
                        self.verify(worker, 27, withheld=True)
                    self.assertIn(
                        "amounts disagree", self.verify(worker, 28, withheld=True)
                    )
                    self.save(charge(6), same=True, Status=status, ActualGold=82)
                    self.assertIn(status, self.verify(worker, 29, withheld=False))

    def test_known_owner_needs_comparable_resolution(self):
        self.save(charge(9, net=16))
        with self.worker() as worker:
            self.verify(worker, 25, withheld=True)
            self.ledger.rename(self.ledger.with_suffix(".saved"))
        with self.worker() as worker:
            self.verify(worker, 26, withheld=True)
            self.ledger.write_bytes(b"")
            self.verify(worker, 27, withheld=True)
            self.ledger.write_text(",".join(trade_log.FIELDS) + "\n")
            self.verify(worker, 28, withheld=True)
            self.save(charge(20), Session="unrelated")
            self.verify(worker, 29, withheld=True)
            self.save({"at": t(30)})
            self.verify(worker, 30, withheld=True)
            self.save(charge(20), Status="Pending")
            self.verify(worker, 31, withheld=True)
            self.save(charge(20), same=True)
            self.verify(worker, 32, withheld=True)
            self.save(charge(20), ActualNet="")
            self.verify(worker, 33, withheld=True)
            self.save(charge(6), same=True)
            self.verify(worker, 34, withheld=True)
            # A different debit alone cannot account for the still-reported refund.
            self.save(charge(20))
            self.verify(worker, 35, withheld=True)
            self.save(charge(20), Charged=42, Refunded=0)
            self.verify(worker, 36, withheld=False)

    def test_missing_charge_or_refund_is_not_a_replacement_after_reopen(self):
        def save(movements, fees=(-33, 16)):
            self.save(
                dict(gold=movements, fees=fees), Status="Confirmed", Charged=33, Refunded=16
            )

        for at, shared, other, replaced in (
            (25, charge(18, net=-33), charge(27, net=16), charge(25, net=-33)),
            (40, charge(9, net=16), charge(25, net=-33), charge(27, net=16)),
        ):
            contested, unrelated = shared["gold"][0], other["gold"][0]
            with self.worker() as worker:
                save([contested, unrelated])
                self.verify(worker, at, withheld=True)
                for i, field in enumerate(("observed_utc", "segment", "net"), 1):
                    partial = contested.copy()
                    partial.pop(field)
                    save([partial, unrelated])
                    self.verify(worker, at + i, withheld=True)
                save([unrelated])
                self.verify(worker, at + 4, withheld=True)
                one(worker, at + 5, final=True)
            with self.worker() as worker:
                self.verify(worker, at + 6, withheld=True)
                save([unrelated], fees=[unrelated["net"]])
                self.verify(worker, at + 7, withheld=True)
                save([unrelated, dict(net=0), *replaced["gold"]])
                self.verify(worker, at + 8, withheld=False)
                self.verify(worker, at + 9, withheld=False)

    def test_repeated_fees_need_distinct_receipts_and_signed_amounts(self):
        def save(a, b, fees=(-33, -33, 16)):
            self.save(
                dict(gold=[a, b, *charge(29, net=16)["gold"]], fees=fees),
                Charged=66, Refunded=16,
            )

        first, new, other = [charge(at, net=-33)["gold"][0] for at in (18, 25, 26)]
        with self.worker() as worker:
            save(first, other)
            self.verify(worker, 25, withheld=True)
            save(new, dict(new, observed_utc=t(25).replace("+00:00", "Z")))
            self.verify(worker, 26, withheld=True)
            save(new, other, fees=[-30, -36, 16])
            self.verify(worker, 27, withheld=True)
            save(new, other, fees=[16, -33, -33])
            self.verify(worker, 28, withheld=False)

    def test_partial_gold_does_not_block_unrelated_or_wallet_only_correction(self):
        partial = dict(charge(27, net=16), fees=[-33, 16])
        with self.worker() as worker:
            self.save(partial)
            self.verify(worker, 25, withheld=False)
            self.save(dict(partial, at=t(23)))
            self.verify(worker, 26, withheld=True)
            self.save(dict(partial, at=t(28)))
            self.verify(worker, 27, withheld=False)

    def test_reassignment_must_cover_all_previously_shared_receipts(self):
        debit = charge(18, net=-33)["gold"][0]
        refund = charge(9, net=16)["gold"][0]
        self.save(dict(gold=[debit, refund], fees=[-33, 16]), Charged=33, Refunded=16)
        with self.worker() as worker:
            self.verify(worker, 25, withheld=True)
            self.save(dict(gold=[refund], fees=[-33, 16]), Charged=33, Refunded=16)
            self.verify(worker, 26, withheld=True)
            self.save(dict(gold=[refund]), same=True)
            self.verify(worker, 27, withheld=True)
        with self.worker() as worker:
            self.save(dict(gold=[debit]), same=True)
            self.verify(worker, 28, withheld=True)
            self.save(dict(gold=[debit, refund]), same=True)
            self.assertIn("count once", self.verify(worker, 29, withheld=False))

    def test_own_disagreement_not_cleared_by_incomplete_or_different_entry(self):
        self.save(charge(6), same=True, Status="Confirmed", ActualGold=500)
        with self.worker() as worker:
            self.verify(worker, 25, withheld=True)
            self.save(charge(6), same=True, Status="Review")
            self.verify(worker, 26, withheld=True)
            self.save(charge(6), same=True, Status="Confirmed", ActualNet="")
            self.verify(worker, 27, withheld=True)
            self.save(charge(20))
            self.verify(worker, 28, withheld=True)
            self.save(charge(6), same=True, Status="Confirmed", ActualGold=82)
            self.verify(worker, 29, withheld=False)

    def test_empty_or_unavailable_without_prior_dispute_does_not_block(self):
        self.ledger.rename(self.ledger.with_suffix(".saved"))
        with self.worker() as worker:
            self.verify(worker, 25, withheld=False)
            self.ledger.write_bytes(b"")
            self.verify(worker, 26, withheld=False)
            self.save({}, same=True, Status="Pending")
            self.verify(worker, 27, withheld=False)
        with self.worker() as worker, patch.object(
            trade_log, "history", side_effect=PermissionError
        ):
            self.verify(worker, 28, withheld=False)

    def test_one_hold_keeps_unrelated_earnings_and_survives_missing_report(self):
        self.save({"at": t(23)})
        with self.worker() as worker:
            view = one(worker, 25)
            case = demo(retry=True)
            case["forecast"]["rates"] = {"A": 1, "B": 0.25}
            other = worker.j.start(worker.scope, case["forecast"])
            views = {
                view["attempt_id"]: view,
                other: evaluate(dict(case, attempt_id=other)),
            }
            worker.render(views)
            report = trading_results(self.profile, "g")
            self.assertEqual([e["attempt_id"] for e in report["rows"]], [other])
            self.assertEqual(report["marked_div"], 3)
            (worker.root / "cohort.json").rename(worker.root / "saved.json")
            self.ledger.rename(self.ledger.with_suffix(".saved"))
        with self.worker() as worker:
            self.verify(worker, 26, withheld=True)
            self.save({"at": t(27)})
            self.verify(worker, 27, withheld=False)

    def test_each_receipt_is_exclusive_including_returned_fees(self):
        with self.worker() as worker:
            for at, evidence in enumerate(
                (
                    {"at": t(23).replace("+00:00", "Z")},
                    charge(6),
                    charge(9, net=16),
                    charge(13, net=4),
                    charge(18, net=-3),
                ),
                25,
            ):
                with self.subTest(evidence=evidence):
                    self.save(evidence)
                    self.assertIn(
                        "also claimed", self.verify(worker, at, withheld=True)
                    )

    def test_similar_terms_or_unrelated_receipts_do_not_claim_an_order(self):
        with self.worker() as worker:
            for at, evidence in enumerate(
                (
                    {},
                    {"at": t(4)},
                    {"at": t(22.999)},
                    charge(6, segment="another"),
                    charge(6.001),
                    charge(6, net=0),
                    charge(9, segment="another", net=16),
                ),
                25,
            ):
                with self.subTest(evidence=evidence):
                    self.save(evidence)
                    self.assertFalse(self.verify(worker, at, withheld=False))
