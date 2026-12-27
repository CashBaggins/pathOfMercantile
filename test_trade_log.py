import csv
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from ascan_settings import read_json
from currency_tab import BalanceSync, Reading
import trade_log as t
from trade_review import draft
import wealth

A, E, C = "Orb of Alchemy", "Exalted Orb", "Chaos Orb"
BEFORE = {A: 16, E: 7, C: 5}
PLAN = [dict(give=A, take=E, offered=16, requested=26, fee=3120),
        dict(give=E, take=C, offered=15, requested=1, fee=160),
        dict(give=C, take=A, offered=1, requested=9, fee=1800)]
RATES = {wealth.DIV: 1, A: .004188345805310852, E: .0036334159606664896, C: .0511677178057844}
STAMP = datetime(2026, 12, 19, 5, 12, 40, 152358, timezone.utc)


def at(seconds):
    return (STAMP + timedelta(seconds=seconds)).isoformat()


ALERT = dict(session="s", scan_id=5, timestamp=at(0), rates=RATES, profitable=True,
             best_loop=dict(orders=PLAN, start_currency=A, path_string=" → ".join([A, E, C, A]),
                            gold_cost=5080., investment=16, investment_benchmark=16*RATES[A],
                            profit_benchmark=11*RATES[E]-7*RATES[A], efficiency=2.09629))


class Trades(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        (self.root / "league.json").write_text("{}")
        self.wallet = self.root / "my_currency.json"
        self.wallet.write_text(json.dumps(BEFORE))
        self.market = wealth.Market("Scan", 5, at(0), RATES)
        wealth.record(self.root, BEFORE, "Scan", market=self.market)
        with (self.root/"live"/"robust_rates_log.csv").open("w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["scan_id", "currency", "value_in_benchmark", "benchmark_currency"])
            writer.writerows((5, k, v, wealth.DIV) for k, v in RATES.items())
        self.db = sqlite3.connect(self.root / "observations.sqlite3")
        self.addCleanup(self.db.close)
        self.db.execute("""CREATE TABLE wallet(observed_utc,previous_utc,segment,area,
                          context,visibility,net,balance)""")

    def events(self, fees=(-3120, -160, -1800)):
        balance = 188943
        with self.db:
            for i, n in enumerate((0, *fees), 1):
                balance += n
                self.db.execute("INSERT INTO wallet VALUES (?,?,?,?,?,?,?,?)",
                                (at(i*10), at(i*10-.2), "s", "HideoutShoreline",
                                 "hideout", "visible", n, balance))

    def inventory(self, a=9, e=18, age=30, seconds=120, **extra):
        after = {A:a, E:e, C:5, **extra}
        audit = dict(at=at(seconds), before=BEFORE, beforeAt=at(-age),
                     stash=after, bag=dict.fromkeys(after,0), warnings=[])
        wealth.record(self.root, after, "Inventory", audit=audit, when=datetime.fromisoformat(at(seconds)))

    def test_scan5_partial_return_cancel_retry_and_idempotence(self):
        self.events((-3120,480,-160,-2000,0,-1800))
        self.inventory(12,14)
        row = t.reconcile(self.root, ALERT)
        self.assertEqual(row["Status"], "Review")
        self.assertFalse(row["ActualNet"] or row["ActualGold"])
        self.assertEqual(json.loads(row["Evidence"])["net"], {A:-4, E:7, C:0})
        orders = draft(PLAN)
        orders[0].update(status="Partial", spent=13, received=22, refund=480)
        orders.insert(2,dict(orders[2], requested=10, fee=2000, received=0, spent=0, status="Cancelled"))
        before = wealth.ledger(self.root).read_bytes()
        saved = t.verify(self.root, row, orders)
        self.assertEqual([saved[k] for k in ("Charged","Refunded","ActualGold","GoldVariance")],
                         ["7080","480","6600","1520"])
        self.assertEqual(json.loads(saved["NetVariance"]), {A:3,E:-4,C:0})
        self.assertAlmostEqual(float(saved["MarkDiv"]), 7*RATES[E]-4*RATES[A])
        self.assertEqual(json.loads(saved["Prediction"]), ALERT)
        self.assertEqual(json.loads(saved["ActualOrders"]), orders)
        self.assertEqual(saved, t.reconcile(self.root, ALERT, requested=True))
        self.assertEqual(len(t.history(self.root)), 1)
        self.assertIn("shortfall", "\n".join(t.display_lines(self.root)))
        self.assertEqual(read_json(self.wallet), BEFORE)
        self.assertEqual(wealth.ledger(self.root).read_bytes(), before)
        with self.assertRaises(ValueError):
            t.verify(self.root, row, orders)

    def test_partial_wallet_with_matching_route_is_not_settlement(self):
        self.events()
        after = {A: 9, E: 18, C: 5}
        audit = dict(at=at(120), before=BEFORE, beforeAt=at(-30), source="currency_partial",
                     stash=after, bag=dict.fromkeys(after, 0), warnings=["Tab (Vaal Orb · count)"])
        wealth.record(self.root, after, "Inventory", audit=audit, when=datetime.fromisoformat(at(120)))
        self.assertIsNone(t.automatic_candidate(self.root, ALERT))

    def test_no_click_exact_match_only_verifies_aggregate(self):
        self.events()
        self.inventory()
        row = t.reconcile(self.root, ALERT)
        self.assertEqual(row["Status"], "Matched")
        self.assertEqual(row["NetVariance"], t.pack({A:0,E:0,C:0}))
        self.assertEqual(row["GoldVariance"], "0")
        self.assertFalse(row["ActualOrders"])

    def test_delayed_alert_requires_unchanged_baseline_and_no_prior_spend(self):
        self.events()
        self.inventory()
        delayed = dict(ALERT, scan_timestamp=at(0), timestamp=at(5),
                       sizing_wallet_id=t.wallet_id({**BEFORE, "Unused": 0}))
        self.assertEqual(t.automatic_candidate(self.root, delayed)["Status"], "Matched")
        for change in (dict(scan_timestamp=at(1)), dict(scan_timestamp=at(8)),
                       dict(sizing_wallet_id=t.wallet_id({**BEFORE, A: 17}))):
            self.assertIsNone(t.automatic_candidate(self.root, dict(delayed, **change)))
        with self.db:
            self.db.execute("INSERT INTO wallet VALUES (?,?,?,?,?,?,?,?)",
                            (at(2), at(1), "s", "HideoutShoreline", "hideout", "visible", -160, 188943))
        self.assertIsNone(t.automatic_candidate(self.root, delayed))

    def test_scan6_unattended_after_two_unchanged_focus_returns(self):
        div = wealth.DIV
        before = {div: 1, C: 3, A: 14}
        after = {**before, A: 75}
        plan = [dict(give=div, take=C, offered=1, requested=18, fee=2880),
                dict(give=C, take=A, offered=18, requested=216, fee=43200),
                dict(give=A, take=div, offered=155, requested=1, fee=800)]
        rates = {div: 1, A: .005057573935988185, C: .052644450748872196}
        alert = dict(ALERT, scan_id=6, timestamp=at(100), rates=rates,
                     best_loop=dict(orders=plan, start_currency=div, path_string=" → ".join([div,C,A,div]),
                                    gold_cost=46880, investment=1, investment_benchmark=1,
                                    profit_benchmark=61*rates[A], efficiency=6.58089))
        with (self.root/"live"/"robust_rates_log.csv").open("a", newline="") as f:
            csv.writer(f).writerows((6, k, v, div) for k, v in rates.items())
        wealth.record(self.root, before, "Scan", market=wealth.Market("Scan",6,at(100),rates))
        audit = dict(at=at(289), before=before, beforeAt=at(-40),
                     stash=after, bag=dict.fromkeys(after,0), warnings=[])
        wealth.record(self.root, after, "Inventory", audit=audit, when=datetime.fromisoformat(at(289)))
        with self.db:
            self.db.execute("ALTER TABLE wallet ADD COLUMN crossed_areas TEXT")
            for sec, prev, net, balance in [(115,39,0,168186), (126,125.7,-2880,165306),
                    (140,139.7,-43200,122106), (220,205,0,122106), (237,236.7,-800,121306)]:
                self.db.execute("INSERT INTO wallet VALUES (?,?,?,?,?,?,?,?,?)",
                                (at(sec),at(prev),"s","HideoutShoreline","hideout",
                                 "visible" if net else "interrupted",net,balance,"[]"))
        row = t.reconcile(self.root, alert)
        self.assertEqual(row["Status"], "Matched")
        self.assertEqual(json.loads(row["ActualNet"]), {div:0,C:0,A:61})
        self.assertEqual(row["ActualGold"], "46880")
        self.assertFalse(row["ActualOrders"])
        self.assertIn("unchanged", " ".join(t.details(row)))
        self.assertEqual(t.reconcile(self.root, alert, requested=True), row)
        self.assertEqual(t.history(self.root), [row])

    def test_interruption_needs_unchanged_gold_and_proof_of_no_travel(self):
        self.events((-3120,-160,0,-1800))
        self.inventory()
        with self.db:
            self.db.execute("UPDATE wallet SET visibility='interrupted' WHERE net=0")
        self.assertIsNone(t.reconcile(self.root, ALERT))  # Legacy schema
        with self.db:
            self.db.execute("ALTER TABLE wallet ADD COLUMN crossed_areas TEXT DEFAULT '[]'")
        original = self.db.execute("SELECT * FROM wallet").fetchall()
        for change in ["visibility='interrupted' WHERE net=-160", "segment='other' WHERE net=-160",
                       "crossed_areas='[[\"G5_2\",54]]' WHERE net=0", "previous_utc=NULL WHERE net=0",
                       "balance=balance+1 WHERE net=0", "context='mixed' WHERE net=0"]:
            with self.subTest(change=change):
                with self.db:
                    self.db.execute("DELETE FROM wallet")
                    self.db.executemany("INSERT INTO wallet VALUES (?,?,?,?,?,?,?,?,?)", original)
                    self.db.execute("UPDATE wallet SET " + change)
                self.assertIsNone(t.reconcile(self.root, ALERT))

    def test_focus_return_does_not_auto_accept_otherwise_inexact_evidence(self):
        self.events()
        with self.db:
            self.db.execute("ALTER TABLE wallet ADD COLUMN crossed_areas TEXT DEFAULT '[]'")
            self.db.execute("UPDATE wallet SET visibility='interrupted' WHERE net=0")
        self.inventory(a=8)
        self.assertIsNone(t.reconcile(self.root, ALERT))
        row = t.reconcile(self.root, ALERT, requested=True)
        self.assertEqual(row["Status"], "Review")
        self.assertFalse(row["ActualGold"] or row["ActualNet"])

    def test_new_tab_read_after_unchanged_baseline(self):
        self.events()
        sync = BalanceSync(self.root)
        def observe(balances, offset):
            with patch("currency_tab.datetime") as dt:
                dt.now.return_value = datetime.fromisoformat(at(offset))
                for _ in range(3):
                    sync.observe(Reading(balances,dict.fromkeys(balances,0),()))
            sync.observe(None)
        observe(BEFORE, -1300)
        observe(BEFORE, -20)
        observe({A:9,E:18,C:5}, 100)
        self.assertEqual(t.reconcile(self.root, ALERT)["Status"], "Matched")

    def test_log_first_no_assumed_fills_then_wallet_reconciles(self):
        self.assertIsNone(t.reconcile(self.root, ALERT))
        saved = t.reconcile(self.root, ALERT, requested=True)
        self.assertEqual(saved["Status"], "Pending")
        self.assertFalse(saved["ActualGold"] or saved["ActualNet"])
        self.events()
        self.inventory()
        self.assertEqual(t.reconcile(self.root, ALERT)["Status"], "Matched")
        self.assertEqual(len(t.history(self.root)), 1)

    def test_same_view_reopened_does_not_undo_manual_correction(self):
        sync = BalanceSync(self.root)
        reading = Reading(BEFORE,dict.fromkeys(BEFORE,0),())
        for _ in range(3):
            sync.observe(reading)
        corrected = {**BEFORE, A:15}
        wealth.save_balances(self.root, BEFORE, corrected)
        sync.observe(None)
        for _ in range(4):
            self.assertFalse(sync.observe(reading))
        self.assertEqual(read_json(self.wallet), corrected)

    def test_unrelated_edit_next_scan_or_missing_gold_never_auto_log(self):
        self.inventory()
        self.assertIsNone(t.reconcile(self.root, ALERT))
        self.events()
        self.assertIsNone(t.reconcile(self.root, dict(ALERT, timestamp=at(-120))))

    def test_edit_blocks_attribution(self):
        self.events()
        wealth.record(self.root, BEFORE, "Edit", when=datetime.fromisoformat(at(25)))
        self.inventory()
        self.assertIsNone(t.reconcile(self.root, ALERT))

    def test_next_scan_blocks_attribution(self):
        self.events()
        market = wealth.Market("Scan", 6, at(45), RATES)
        wealth.record(self.root, BEFORE, "Scan", market=market)
        self.inventory()
        self.assertIsNone(t.reconcile(self.root, ALERT))

    def test_extra_currency_blocks_attribution(self):
        self.events()
        self.inventory(other=1)
        self.assertIsNone(t.reconcile(self.root, ALERT))

    def test_timely_first_fee_keeps_long_fill_eligible_without_log_click(self):
        self.events()
        self.inventory(seconds=3600)
        self.assertFalse(t.history(self.root))
        row = t.reconcile(self.root, ALERT)
        self.assertEqual(row["Status"], "Matched")
        self.assertEqual(json.loads(row["Evidence"])["started_at"], at(20))
        self.assertEqual(t.history(self.root), [row])

    def test_late_first_fee_cannot_claim_a_later_trade(self):
        self.events()
        with self.db:
            for i in range(1,5):
                self.db.execute("UPDATE wallet SET observed_utc=?,previous_utc=? WHERE rowid=?",
                                (at(290+10*i), at(290+10*i-.2), i))
        self.inventory(seconds=3600)
        self.assertIsNone(t.reconcile(self.root, ALERT))
        self.assertFalse(t.history(self.root))

    def test_delayed_read_needs_a_visible_first_fee(self):
        self.events()
        with self.db:
            self.db.execute("UPDATE wallet SET visibility='gap' WHERE net=-3120")
        self.inventory(seconds=350)
        self.assertIsNone(t.reconcile(self.root, ALERT))
        self.assertEqual(t.reconcile(self.root, ALERT, requested=True)["Status"], "Pending")

    def test_credit_between_charges_and_unchanged_pauses_goes_to_review_without_pin(self):
        self.events((-3120, -160, 40, -1800, 0))
        with self.db:
            self.db.execute("ALTER TABLE wallet ADD COLUMN crossed_areas TEXT DEFAULT '[]'")
            self.db.execute("UPDATE wallet SET visibility='interrupted' WHERE net=0")
        self.inventory(seconds=3600)
        with patch.object(t, "history", side_effect=AssertionError("read trade ledger")):
            candidate = t.automatic_candidate(self.root, ALERT)
        self.assertEqual(candidate["Status"], "Review")
        data = json.loads(candidate["Evidence"])
        self.assertTrue(data["clean"])
        self.assertFalse(data["exact"])
        self.assertEqual(data["fees"], [-3120,-160,40,-1800])
        self.assertFalse(candidate["ActualNet"] or candidate["ActualOrders"] or candidate["ActualGold"])
        self.assertFalse(t.history(self.root))
        self.assertEqual(t.reconcile(self.root, ALERT)["Evidence"], candidate["Evidence"])

    def test_resume_after_relaunch_uses_only_saved_pending_prediction(self):
        self.events()
        self.assertIsNone(t.resume_pending(self.root))
        pin = t.reconcile(self.root, ALERT, requested=True)
        self.assertEqual(t.resume_pending(self.root), pin)
        self.inventory(seconds=3600)
        row = t.resume_pending(self.root)
        self.assertEqual(row["Status"], "Matched")
        self.assertEqual(t.key(row), t.key(pin))
        self.assertIsNone(t.resume_pending(self.root))
        self.assertEqual(t.history(self.root), [row])

    def hidden_transit(self, fees=(-300, -160, -1800), **changes):
        plan = [dict(give=A, take="Transit", offered=16, requested=3, fee=300),
                dict(give="Transit", take=C, offered=3, requested=1, fee=160),
                dict(give=C, take=A, offered=1, requested=9, fee=1800)]
        self.events(fees)
        audit = {"coverage": {"panel": "currency"}}
        audit.update(changes)
        after = dict(BEFORE, **{A: 9})
        audit.update(at=at(120), before=BEFORE, beforeAt=at(-10), warnings=[],
                     bag=dict.fromkeys(after, 0), stash=after)
        wealth.record(self.root, after, "Inventory", audit=audit, when=datetime.fromisoformat(at(120)))
        return dict(ALERT, gold_read=dict(session="s", balance=188943),
                    best_loop=dict(ALERT["best_loop"], orders=plan, gold_cost=2260))

    def test_hidden_transit_can_only_record_observed_subset_for_review(self):
        alert = self.hidden_transit((-300, -160, -1800, 200, -200))
        row = t.reconcile(self.root, alert)
        self.assertEqual(row["Status"], "Review")
        obs = json.loads(row["Evidence"])
        self.assertEqual(obs["unobserved"], ["Transit"])
        self.assertNotIn("Transit", obs["net"])
        self.assertFalse(row["ActualNet"] or row["ActualOrders"] or row["ActualGold"])
        self.assertIn("Transit", " ".join(t.details(row)))
        self.assertEqual(t.reconcile(self.root, alert), row)
        self.assertEqual(len(t.history(self.root)), 1)
        with self.assertRaises(ValueError):
            t.confirm_totals(self.root, row)

    def test_hidden_transit_preserves_pending_reservation(self):
        alert = self.hidden_transit()
        pending = t.store(self.root, t.prediction(alert))
        self.assertEqual(t.resume_pending(self.root), pending)
        self.assertEqual(t.history(self.root), [pending])

    def test_missing_currency_does_not_bridge_wrong_fees_or_session(self):
        alert = self.hidden_transit()
        self.assertEqual(t.automatic_candidate(self.root, alert)["Status"], "Review")
        self.assertIsNone(t.automatic_candidate(self.root, dict(alert, gold_read=dict(session="x"))))
        plan = alert["best_loop"]["orders"]
        plan[1]["offered"] = 4
        self.assertIsNone(t.automatic_candidate(self.root, alert))
        plan[1]["offered"] = 3
        plan[1]["fee"], plan[2]["fee"] = 1800, 160
        self.assertIsNone(t.automatic_candidate(self.root, alert))

    def test_competing_alert_cannot_reuse_a_receipt(self):
        self.events()
        self.inventory()
        first = t.reconcile(self.root, ALERT)
        other = dict(ALERT, session="other desk")
        self.assertIsNone(t.reconcile(self.root, other))
        self.assertEqual(t.history(self.root), [first])

    def test_automatic_retry_cannot_release_pending_from_wallet_alone(self):
        pin = t.reconcile(self.root, ALERT, requested=True)
        self.inventory()
        self.assertEqual(t.resume_pending(self.root), pin)
        self.events()
        self.assertEqual(t.resume_pending(self.root)["Status"], "Matched")

    def test_old_baseline_requires_review(self):
        self.events()
        self.inventory(age=950)
        row = t.reconcile(self.root, ALERT)
        self.assertEqual(row["Status"], "Review")
        self.assertFalse(row["ActualGold"])

    def test_same_total_wrong_fee_sequence_requires_review(self):
        self.events((-3120,-1800,-160))
        self.inventory()
        self.assertEqual(t.reconcile(self.root, ALERT)["Status"], "Review")

    def test_confirmation_can_accept_just_observed_totals(self):
        self.events((-3120,480,-160,-2000,0,-1800))
        self.inventory(12,14)
        row = t.confirm_totals(self.root, t.reconcile(self.root, ALERT))
        self.assertEqual(row["Status"], "Confirmed")
        self.assertEqual(row["ActualGold"], "6600")
        self.assertEqual(row["Refunded"], "480")
        self.assertEqual(json.loads(row["ActualNet"]), {A:-4,E:7,C:0})
        self.assertFalse(row["ActualOrders"])
        self.assertEqual(row, t.reconcile(self.root, ALERT))

    def test_missing_gold_keeps_requested_evidence_separate(self):
        self.inventory()
        row = t.reconcile(self.root, ALERT, requested=True)
        self.assertEqual(row["Status"],"Review")
        self.assertFalse(row["ActualGold"] or row["ActualNet"])
        self.assertIn("unavailable",t.evidence_text(row))
        with self.assertRaises(ValueError):
            t.confirm_totals(self.root, row)

    def test_correction_preserves_history(self):
        row = t.reconcile(self.root, ALERT, requested=True)
        first = t.verify(self.root, row, draft(PLAN), "first")
        corrected = draft(PLAN)
        corrected[0].update(spent=13, received=22, refund=480, status="Partial")
        final = t.verify(self.root, first, corrected, "correction")
        self.assertEqual(json.loads(final["Evidence"])["revisions"][0]["orders"],draft(PLAN))
        self.assertEqual(final["Prediction"], row["Prediction"])
        self.assertEqual(len(t.history(self.root)),1)

    def test_gap_or_other_activity_is_not_proof(self):
        self.events()
        self.inventory()
        with self.db:
            self.db.execute("UPDATE wallet SET visibility='gap' WHERE net=-160")
        self.assertIsNone(t.reconcile(self.root, ALERT))
        self.assertEqual(t.reconcile(self.root, ALERT, requested=True)["Status"],"Review")

    def test_replay_and_impossible_fills_rejected(self):
        with self.assertRaises(ValueError):
            t.reconcile(self.root, dict(ALERT, replay=True), requested=True)
        row = t.reconcile(self.root, ALERT, requested=True)
        for fields in (dict(refund=3121),dict(status="Cancelled"),dict(received=-1),
                       dict(spent=17),dict(leg=2),dict(give=C),dict(received=0),dict(fee=10.5)):
            orders = draft(PLAN)
            orders[0].update(fields)
            with self.assertRaises(ValueError):
                t.verify(self.root, row, orders)
        self.assertEqual(t.history(self.root),[row])

    def test_old_csv_and_extra_column_preserved(self):
        with t.ledger(self.root).open("w", encoding="utf-8",newline="") as f:
            csv.writer(f).writerows([t.LEGACY+["Custom"], [at(-60),4,"old",A,16,1,2,1024,3,"untouched"]])
        t.reconcile(self.root, ALERT, requested=True)
        old, new = t.history(self.root)
        self.assertEqual(old["Custom"], "untouched")
        self.assertFalse(old["ActualNet"])
        self.assertEqual(new["Status"], "Pending")

    def test_simulated_orders_including_restore(self):
        import arbitrage_opportunity as arb
        books = {A:{E:{"available_trades":[(3,30)]}}, E:{A:{"available_trades":[(.5,30)]}},
                 wealth.DIV:{A:{"competing_trades":[(2,1)]}}}
        plan = []
        portfolio, cost, lines = arb.simulate_path(
            [dict(have=A,want=E,type="buy"),dict(have=E,want=A,type="buy")],
            books,10,{E:120,A:200},orders=plan)
        restore = arb.recover_principal(portfolio,A,8,1,books,{wealth.DIV:800},lines,plan)
        self.assertEqual(restore,800)
        self.assertEqual(len(plan),3)
        self.assertEqual(t.totals(plan,actual=False),({A:3,E:0,wealth.DIV:1},cost+restore,0))
