"""Exercise official vs shadow ownership only in disposable synthetic profiles."""
import csv
import json
import os
from unittest import TestCase
from unittest.mock import patch

import execution_performance as measured
from session_review import trading_results
from test_execution_pending import one
from test_execution_replay import t
import test_execution_shadow as fixtures
import trade_log


def charge(at, segment="g", net=-42):
    return {"gold": [dict(segment=segment, observed_utc=t(at), net=net)]}


class Ownership(TestCase):
    worker = fixtures.PrivateSession.worker
    packets = fixtures.PrivateSession.packets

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
        before = self.ledger.stat().st_mtime_ns
        with self.ledger.open("w", newline="") as f:
            writer = csv.DictWriter(f, trade_log.FIELDS)
            writer.writeheader()
            writer.writerow(dict(row, **fields))
        stamp = before + 1_000_000_000
        os.utime(self.ledger, ns=(stamp, stamp))
        return self.ledger.read_bytes()

    def verify(self, worker, at, *, withheld):
        saved = self.ledger.read_bytes()
        raw = one(worker, at)
        self.assertEqual(saved, self.ledger.read_bytes())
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
