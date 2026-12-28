"""Synthetic receipts shared by the Log Trade and shadow paths."""
import csv
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

import execution_shadow

from execution_evidence import Journal
import execution_replay as replay
from execution_sources import import_starting_checks, import_wallet
from test_trade_log import ALERT, A, C, E, BEFORE, at
import trade_log
import trade_wallet
import wealth


def visit(first=-620, last=-610, panel="currency", bag=None, **fields):
    scope = dict(panel=panel, views={panel: dict(at=at(first))}, paired_items=list(BEFORE), **fields)
    return dict(
        first_utc=at(first),
        confirmed_utc=at(last),
        coverage=json.dumps(scope),
        bag=json.dumps({A: 3} if bag is None else bag),
    )


def receipt(t, amounts=BEFORE, event="Inventory", **extra):
    audit = dict(at=at(t), stash={**amounts, A: amounts[A] - 3}, bag={A: 3, C: 0, E: 0}, warnings=[])
    audit.update(extra)
    return dict(amounts, Event=event, Timestamp=at(t), BalanceRead=json.dumps(audit))


class StartingWallet(unittest.TestCase):
    def opening(self, checks=(), history=None, before=BEFORE, direct=None):
        return trade_wallet.opening(
            [receipt(-990)] if history is None else history,
            checks,
            BEFORE,
            BEFORE,
            before,
            direct,
            at(-2),
            at(0),
        )

    def test_no_date_from_price_specialty_future_or_bad_scope(self):
        for check in (
            visit(panel="ritual"),
            visit(panel="essence"),
            visit(last=-1),
            visit(last=-621),
            visit(bag={}),
            dict(visit(), coverage="broken"),
            dict(visit(), coverage='{"panel":"currency"}'),
            visit(last=-901, first=-902),
        ):
            with self.subTest(check=check):
                self.assertEqual(self.opening([check])["status"], "stale")
        self.assertEqual(self.opening([visit(first=-920, last=-900)])["status"], "fresh")
        self.assertEqual(self.opening([visit()], [])["status"], "missing")
        self.assertEqual(self.opening([visit()], [receipt(-990, bag={A: 3, C: 0})])["status"], "missing")

    def test_held_or_changed_name_cannot_be_repaired_by_later_duplicate(self):
        valid = visit()
        for key in ("unresolved", "manual", "held", "overlap", "deferred", "blocked"):
            check = visit(-400, -380, **{key: [E]})
            self.assertEqual(self.opening([check, valid, valid])["conflicts"], [E])
        self.assertEqual(self.opening([visit(bag={E: 99})])["conflicts"], [E])
        for event in ("Edit", "Inventory"):
            row = receipt(-300, {**BEFORE, E: 19}, event, source="ritual", stash={}, bag={})
            self.assertEqual(self.opening([valid], [receipt(-990), row])["conflicts"], [E])
        self.assertEqual(self.opening([valid], direct=at(1))["status"], "conflict")

    def test_only_affected_partial_fences_route(self):
        common = dict(source="currency_partial", bag={}, stash={}, warnings=["one unreadable"])
        for name in ("Unrelated", A):
            row = receipt(
                -410, **common, blocked=[name], coverage=dict(panel="currency_partial", confirmed=[])
            )
            opening = self.opening([visit()], [receipt(-990), row])
            self.assertEqual(opening["status"], "fresh" if name != A else "conflict")

    def test_must_measure_a_zero_on_both_sides_of_opening(self):
        baseline = {**BEFORE, C: 0}
        for explicit in (True, False):
            bag = {A: 3, E: 0}
            if explicit:
                bag[C] = 0
            opening = trade_wallet.opening(
                [receipt(-980, baseline, bag=bag)], [visit()], baseline, BEFORE, {}, None, at(-2), at(0)
            )
            self.assertEqual(opening["status"], "fresh" if explicit else "missing")

    def test_direct_receipt_needs_no_check_table(self):
        self.assertTrue(self.opening([], [], direct=at(-12))["direct_fresh"])
        self.assertFalse(self.opening([visit()])["direct_fresh"])
        self.assertEqual(self.opening([visit()], direct=at(-1000))["status"], "conflict")


class BothPaths(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.folder = Path(d.name)
        self.ledger = wealth.ledger(self.folder)
        self.ledger.parent.mkdir(exist_ok=True)
        self.snapshot = self.folder / "observations.sqlite3"
        self.alert = dict(ALERT, scan_timestamp=at(-2), sizing_wallet_id=trade_log.wallet_id(BEFORE))
        self.db = sqlite3.connect(self.snapshot)
        self.addCleanup(self.db.close)
        with self.db as db:
            db.execute(
                "CREATE TABLE currency_checks(first_utc TEXT PRIMARY KEY,confirmed_utc,bag,coverage)"
            )
            db.execute(
                "CREATE TABLE wallet(observed_utc,previous_utc,segment,area,context,visibility,net,balance)"
            )
            balance = 9000
            for i, n in enumerate([0, -3120, -160, -1800], 1):
                balance += n
                db.execute(
                    "INSERT INTO wallet VALUES (?,?,?,?,?,?,?,?)",
                    (
                        at(i * 9),
                        at(i * 9 - 0.1),
                        "s",
                        "HideoutShoreline",
                        "hideout",
                        "visible",
                        n,
                        balance,
                    ),
                )
        self.journal = self.enterContext(Journal(":memory:"))
        self.aid = self.journal.start("test", self.alert)

    def save(self, *checks, change=None, prior=None, wallet=BEFORE):
        with self.db as db:
            db.executemany(
                "INSERT INTO currency_checks VALUES(:first_utc,:confirmed_utc,:bag,:coverage)", checks
            )
        final = {A: 9, E: 18, C: wallet[C]}
        with self.ledger.open("w", newline="") as stream:
            fields = ["Timestamp", "Event", "ScanID", "BalanceRead", *BEFORE]
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerow(prior or receipt(-980, wallet))
            writer.writerow(receipt(-500, change or wallet, source="ritual", stash={}, bag={}))
            writer.writerow(dict(wallet, Timestamp=at(-2), Event="Scan", ScanID=5))
            before = {k: v for k, v in wallet.items() if v}
            writer.writerow(dict(receipt(70, final, before=before), ScanID=5))

    def log(self):
        row = trade_log.prediction(self.alert)
        obs = trade_log.observation(self.folder, row)
        self.assertIsNotNone(obs)
        return obs, trade_log.classify(row, obs)

    def report(self):
        import_wallet(self.journal, self.aid, self.ledger, at(100))
        import_starting_checks(self.journal, self.aid, self.snapshot, self.alert["scan_timestamp"])
        return self.journal.export(self.aid)

    def test_recheck_and_specialty_preserve_age_without_promoting_trade(self):
        self.save(visit(), visit(-490, -450, "essence"), visit(-10, 10))
        obs, row = self.log()
        self.assertTrue(obs["fresh"] and obs["clean"])
        self.assertEqual(obs["opening"]["checked"], at(-610))
        self.assertEqual(row["Status"], "Review")
        self.assertFalse(row["ActualNet"])
        self.assertIn("recheck", " ".join(trade_log.details(row)))
        self.report()
        report = self.report()
        self.assertEqual(sum(e["kind"] == "currency_check" for e in report["evidence"]), 2)
        bounds = replay._boundaries(report, set(BEFORE))
        self.assertEqual(bounds["opening"], obs["opening"])
        self.assertEqual(bounds["delta"], obs["net"])

    def test_explicit_opening_zero_survives_sparse_before_for_review_only(self):
        wallet = dict(BEFORE, **{C: 0})
        self.alert["sizing_wallet_id"] = trade_log.wallet_id(wallet)
        self.aid = self.journal.start("zero", self.alert)
        self.save(visit(), wallet=wallet)
        obs, row = self.log()
        self.assertEqual(row["Status"], "Review")
        self.assertTrue(obs["fresh"])
        self.assertEqual(obs["net"][C], 0)
        self.assertEqual(replay._boundaries(self.report(), set(BEFORE))["opening"], obs["opening"])
        with patch.object(trade_wallet, "starting_checks", return_value=[]):
            self.assertIsNone(trade_log.observation(self.folder, trade_log.prediction(self.alert)))
        self.save(wallet=wallet, prior=receipt(-980, wallet, bag={A: 3, E: 0}))
        self.assertIsNone(trade_log.observation(self.folder, trade_log.prediction(self.alert)))

    def test_no_usable_check_both_keep_old_clock(self):
        self.save(visit(-120, -100, "essence"))
        obs, row = self.log()
        self.assertEqual(obs["opening"]["status"], "stale")
        self.assertIn("15 minutes", " ".join(trade_log.details(row)))
        with self.assertRaisesRegex(replay.Incomplete, "stale sizing wallet"):
            replay._boundaries(self.report(), set(BEFORE))

    def test_retry_preserves_wallet_links_and_skips_repeat_lookback(self):
        self.save(visit())
        worker = execution_shadow.Shadow.__new__(execution_shadow.Shadow)
        worker.j = self.journal
        worker.profile = self.folder
        worker.live = self.ledger.parent
        worker.starting_checks = set()
        worker.health = dict(last_sequence=0)
        worker.cache = {}
        worker.errors = []
        worker.editor = Mock()
        db = self.journal.db
        db.executescript(
            "CREATE TABLE queue(seq, payload); CREATE TABLE consumer(attempt,through,dirty);"
        )

        def poll():
            # A current forward cursor should not suppress the starting receipt.
            with db, patch.object(execution_shadow, "import_telemetry", return_value=None):
                db.execute("BEGIN")
                worker._inputs(self.aid, self.alert, 0, at(100), at(100), {})
            worker.cache[self.aid] = (0, {}, [])

        with patch.object(trade_wallet, "starting_checks", side_effect=sqlite3.OperationalError("busy")):
            poll()
        self.assertEqual(len(worker.errors), 1)
        with self.assertRaisesRegex(replay.Incomplete, "stale sizing wallet"):
            replay._boundaries(self.journal.export(self.aid), set(BEFORE))
        with patch.object(trade_wallet, "starting_checks", wraps=trade_wallet.starting_checks) as lookup:
            poll()
            poll()
            self.assertEqual(lookup.call_count, 1)
        bounds = replay._boundaries(self.journal.export(self.aid), set(BEFORE))
        self.assertEqual(bounds["checked"], at(-610))

    def test_legacy_and_changed_debit_details(self):
        self.save(visit())
        self.db.execute("UPDATE wallet SET net=net-20 WHERE observed_utc=?", (at(27),))
        self.db.execute("UPDATE wallet SET balance=balance-20 WHERE observed_utc>=?", (at(27),))
        self.db.commit()
        obs, row = self.log()
        self.assertIn("Debit 2 was 180 vs 160", " ".join(trade_log.details(row)))
        del obs["opening"]
        obs["fresh"] = False
        row["Evidence"] = json.dumps(obs)
        self.assertIn("not verified", " ".join(trade_log.details(row)))

    def test_intervening_route_change_and_mismatched_sizing(self):
        self.save(visit(), change={**BEFORE, C: 7})
        obs, row = self.log()
        self.assertEqual(obs["opening"]["status"], "conflict")
        self.assertIn("conflict", " ".join(trade_log.details(row)))
        with self.assertRaisesRegex(replay.Incomplete, "conflicting"):
            replay._boundaries(self.report(), set(BEFORE))
        self.alert["sizing_wallet_id"] = "wrong"
        self.assertIsNone(trade_log.observation(self.folder, trade_log.prediction(self.alert)))
