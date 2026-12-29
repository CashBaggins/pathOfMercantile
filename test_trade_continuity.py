"""Exercise the ordinary ledger retry, including spendability after that retry."""
import json
import unittest
from datetime import datetime

import desk_journal
import test_trade_log as fixture
import trade_log as log
import wealth
from test_trade_log import A, ALERT, BEFORE, C, E, at


class WalletContinuity(unittest.TestCase):
    events = fixture.Trades.events

    def setUp(self):
        fixture.Trades.setUp(self)
        self.alert = dict(ALERT, scan_timestamp=at(0), timestamp=at(2),
                          sizing_wallet_id=log.wallet_id(BEFORE),
                          gold_read=dict(session="s", balance=188943))

    def record(self, audit, wallet, when=None):
        wealth.record(self.root, wallet, "Inventory", audit=audit,
                      when=datetime.fromisoformat(when or audit["at"]))

    def partial(self, second=24, other=0, **kw):
        scope = dict(panel="currency_partial", partial_at=at(second),
                     confirmed=["Other"], held=["Unclear"])
        return dict(at=at(second), source="currency_partial", before=BEFORE,
                    bag={"Other": 0}, stash={"Other": other}, coverage=scope,
                    warnings=["Unclear count"], **kw)

    def close(self, before=BEFORE, when=100, result=None, **kw):
        after = result or {**before, A: 9, E: 18}
        audit = dict(at=at(when), before=before, beforeAt=at(-30),
                     stash=after, bag=dict.fromkeys(after, 0), warnings=[])
        self.record(dict(audit, **kw), after)

    def free(self):
        return desk_journal.free_balances(self.root, BEFORE).get(A, 0)

    def test_exact_without_secondary_delta(self):
        self.events()
        self.record(self.partial(), BEFORE)
        self.assertIsNone(log.reconcile(self.root, self.alert))
        self.close()
        saved = log.reconcile(self.root, self.alert)
        self.assertEqual(saved["Status"], "Matched")
        self.assertFalse(saved["ActualOrders"])
        self.assertEqual(log.reconcile(self.root, self.alert), saved)

    def test_partial_then_other_tab_and_delayed_collection(self):
        pin = log.reconcile(self.root, self.alert, requested=True)
        self.events()
        other = {**BEFORE, "Other": 8}
        for _ in range(2):
            self.record(self.partial(other=8), other)
            self.assertEqual(log.resume_pending(self.root), pin)
            self.assertEqual(self.free(), 0)
        # Real independent change. A later header expansion adds historical zeroes.
        later = {**other, "Separate": 4}
        self.record(dict(at=at(60), source="ritual", before=other, stash={"Separate": 2},
                         bag={"Separate": 2}, coverage=dict(panel="ritual", confirmed=["Separate"])), later)
        self.close(before=later, when=3600)
        self.assertIsNone(log.automatic_candidate(self.root, dict(self.alert, sizing_wallet_id=log.wallet_id(later))))
        row = log.resume_pending(self.root)
        self.assertEqual(row["Status"], "Matched")
        self.assertEqual(self.free(), BEFORE[A])
        self.assertEqual(json.loads(row["ActualNet"]), {A: -7, E: 11, C: 0})
        checkpoints = json.loads(row["Evidence"])["checkpoints"]
        self.assertEqual([c["separate"] for c in checkpoints], [{"Other": 8}, {"Separate": 4}])
        self.assertEqual(log._receipts(row), {("wallet", at(3600)), *(("s", at(i)) for i in (20, 30, 40))})
        self.assertIsNone(log.resume_pending(self.root))
        self.assertIsNone(log.reconcile(self.root, dict(self.alert, session="other")))
        self.assertEqual(log.history(self.root), [row])

    def test_cross_tab_actual_anchor_no_closing_before_clock(self):
        # The producer drops beforeAt across panels. Use the original paired
        # audit, not the partial, as the clock and starting split.
        wealth.ledger(self.root).rename(self.root / "unused.csv")
        self.close(when=-40, result=BEFORE)
        wealth.record(self.root, BEFORE, "Scan", market=self.market)
        self.events()
        self.record(self.partial(), BEFORE)
        self.close(beforeAt=None)
        row = log.automatic_candidate(self.root, self.alert)
        self.assertEqual(row["Status"], "Matched")
        self.assertEqual(json.loads(row["Evidence"])["opening"]["checked"], at(-40))

    def test_held_unseen_contradicted_or_edited_cannot_be_laundered(self):
        self.events()
        p = wealth.ledger(self.root)
        initial = p.read_bytes()
        for issue in ("held", "manual", "overlap", "deferred", "corrections", "bag_aliases",
                      "unresolved", "unidentified", "blocked", "ownership_conflicts",
                      "unproved change", "changed route", "bad before", "wrong clock",
                      "unknown source", "wrong segment", "old capture", "excess carried",
                      "wrong sizing", "extra close", "edit", "scan"):
            with self.subTest(issue=issue):
                p.write_bytes(initial)
                audit, middle, alert = self.partial(), BEFORE, self.alert
                if issue in ("blocked", "ownership_conflicts"):
                    audit[issue] = [C]
                elif issue == "unidentified":
                    audit[issue] = True
                elif issue == "unproved change":
                    middle = {**BEFORE, "Other": 4}
                elif issue == "changed route":
                    middle = {**BEFORE, A: 8}
                    audit["coverage"]["confirmed"].append(A)
                    audit["stash"][A], audit["bag"][A] = 8, 0
                elif issue == "bad before":
                    audit["before"] = {**BEFORE, A: 2}
                elif issue == "wrong clock":
                    audit["coverage"]["partial_at"] = at(3)
                elif issue == "unknown source":
                    audit["source"] = "review"
                elif issue == "wrong segment":
                    alert = dict(alert, gold_read=dict(session="other"))
                elif issue == "old capture":
                    audit = self.partial(-10)
                elif issue == "excess carried":
                    audit["carried"] = {C: 12}
                elif issue == "wrong sizing":
                    alert = dict(alert, sizing_wallet_id="mismatch")
                elif issue not in ("extra close", "edit", "scan"):
                    audit["coverage"][issue] = [C]
                self.record(audit, middle)
                if issue == "edit":
                    wealth.record(self.root, middle, "Edit", when=datetime.fromisoformat(at(40)))
                if issue == "scan":
                    wealth.record(self.root, middle, "Scan", market=wealth.Market("Scan", 6, at(40), fixture.RATES))
                self.close(before=middle, result={A:9, E:18, C:5, "Extra":1} if issue == "extra close" else None)
                self.assertIsNone(log.automatic_candidate(self.root, alert))

    def test_unchanged_whole_read_seals_window_even_when_later_delta_agrees(self):
        self.events()
        pin = log.reconcile(self.root, self.alert, requested=True)
        self.record(self.partial(), BEFORE)
        self.close(result=BEFORE)
        self.close(when=4000)
        self.assertEqual(log.resume_pending(self.root), pin)
        self.assertEqual(self.free(), 0)

    def test_partial_fill_or_competing_charge_cannot_release_an_existing_pin(self):
        pin = log.reconcile(self.root, self.alert, requested=True)
        self.events((-3120, -160, 80, -1800))
        self.record(self.partial(), BEFORE)
        middle = {**BEFORE, A: 2, E: 12}
        self.close(result=middle)
        self.close(before=middle, when=180, result={**BEFORE, A: 9, E: 18})
        observed = log.observation(self.root, pin)
        self.assertEqual(observed["fees"], [-3120, -160, 80, -1800])
        self.assertEqual(observed["net"][A], -14)
        self.assertEqual(log.resume_pending(self.root), pin)
        self.assertEqual(log.reconcile(self.root, self.alert, requested=True), pin)
        self.assertEqual(self.free(), 0)

    def test_no_post_no_receipt_no_release(self):
        pin = log.reconcile(self.root, self.alert, requested=True)
        self.record(self.partial(), BEFORE)
        self.close()
        self.assertEqual(log.resume_pending(self.root), pin)
        self.assertEqual(self.free(), 0)

