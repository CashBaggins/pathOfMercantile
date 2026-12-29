"""Session performance and the historical wealth bridge share the same boundaries."""
from datetime import datetime, timezone
import json
import sqlite3
import unittest
from unittest.mock import patch

import earnings_history
import inventory_value as iv
from monitor_data import Board, Row, attach_wallet
import session_review
from test_inventory_value import stamp, state
import wealth

E, C, J = wealth.EX, "Chaos Orb", "Lesser Jeweller's Orb"
RATES = {E: .01, C: .1, J: .02}


class SessionWallet(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE gold_sessions(id,start,seen,ended);
            INSERT INTO gold_sessions VALUES ('now',100,4000,NULL);
            CREATE TABLE gold_states(session,start,stop,focus,wallet_state,area,scene,panel,bag);
            CREATE TABLE currency_checks(first_utc,confirmed_utc,bag,coverage);
        """)
        self.rows = []
        self.states = []
        self.changes = wealth._Changes(("now", 100, None), datetime.fromtimestamp(4000, timezone.utc))

    def record(self, t, wallet, kind="Inventory", **audit):
        row = dict(Timestamp=stamp(t), Event=kind, TotalEx="", ReferenceUTC="", ScanID="", **wallet)
        if kind == "Inventory":
            row["BalanceRead"] = json.dumps(dict(at=stamp(t), stash=wallet, bag={}) | audit)
        self.rows.append(row)
        self.changes.observe(row)

    def bag(self, t, n, **kwargs):
        s = state(t, n, **kwargs)
        self.states.append(s)
        self.db.execute("""INSERT INTO gold_states VALUES
            ('now',:a,:b,:focus,:wallet,:code,:scene,:panel,:bag)""", s)

    def read(self, rates=RATES):
        c = self.changes
        moves = iv.recent_in_snapshot(self.db, c)
        mark = wealth.value_wallet(iv.adjusted(c.current, moves), rates, {})
        mark.update(c.totals(c.current, rates, moves))
        view = wealth.WalletReport(c.current, "", mark, None, None, None, None, (),
                                   tuple(c.receipts), tuple(moves), c.between)
        board = Board(live=dict(id="now"), periods={"Session": Row("Session")})
        live = attach_wallet(board, view, dict(session="now", last_read=4000), 100, 4000)
        self.assertFalse(board.warning)
        between = {}
        review = session_review.earning_times(self.db, c.receipts, self.states, 100, 4000,
                                               True, rates, between=between)
        self.assertEqual(live, review)
        self.assertEqual(between, {t: v for t, v in c.between.items() if t >= 100})
        return mark, review

    def partial(self, t, wallet, checked, held):
        self.record(t, wallet, source="currency_partial", stash=checked, bag=dict.fromkeys(checked, 0),
                    coverage=dict(panel="currency_partial", confirmed=list(checked),
                                  partial_at=stamp(t), deferred=held), blocked=held)

    def test_cold_partial_keeps_ownership_but_only_books_changes_from_known_quantities(self):
        self.partial(110, {C: 4}, {C: 4, J: 0}, [E])
        self.partial(120, {C: 6}, {C: 6}, [E, J])
        self.record(130, {C: 6, E: 52, J: 3})
        mark, rows = self.read()
        self.assertEqual([(m["item"], m["delta"], m["t"]) for m in rows], [(C, 2, 120), (J, 3, 130)])
        self.assertEqual(self.changes.between, {130: {E: 52}})
        self.assertAlmostEqual(mark["TotalDiv"], 1.18)
        self.assertEqual(mark["SessionEx"], 26)
        self.assertEqual(mark["PeriodEx"]["League"], 26)
        # Reopen the same history with no in-memory state.
        self.changes = wealth._Changes(("now", 100, None), datetime.fromtimestamp(4000, timezone.utc))
        for row in self.rows:
            self.changes.observe(row)
        self.assertEqual(self.read(), (mark, rows))
        self.record(140, {C: 6, E: 47, J: 3})
        self.assertEqual(self.read()[0]["SessionEx"], 21)

    def test_empty_cold_hold_and_neutral_resolution_have_different_meanings(self):
        self.partial(110, {}, {}, [E, C])
        # Only E was checked at zero. An uncovered C is not a known zero.
        scope = dict(panel="currency", deferred=[C])
        self.db.execute("INSERT INTO currency_checks VALUES (?,?,?,?)",
                        (stamp(120), stamp(121), "{}", json.dumps(scope)))
        self.record(130, {C: 6, E: 5})
        mark, rows = self.read()
        self.assertEqual(self.changes.between, {130: {C: 6}})
        self.assertEqual([(m["item"], m["delta"]) for m in rows], [(E, 5)])
        self.assertEqual(mark["SessionEx"], 5)

    def test_first_partial_after_map_keeps_independent_gain_before_later_deposit(self):
        self.bag(101, 5)
        self.bag(102, 7)
        self.partial(110, {C: 1}, {C: 1}, [E])
        self.assertEqual(self.read()[0]["SessionEx"], 2)
        self.record(150, {C: 1, E: 12})
        mark, rows = self.read()
        self.assertEqual([(m["delta"], m["t"], m["confirmed"], m["area"]) for m in rows],
                         [(2, 102, 150, "Map A")])
        self.assertEqual(self.changes.between, {150: {E: 10}})
        self.assertEqual((mark["SessionEx"], mark["ChangedAt"]), (2, 102))

    def test_held_stock_rebound_and_gap_do_not_erase_independent_pickup(self):
        self.partial(110, {C: 1}, {C: 1}, [E])
        for t, n in enumerate((20, 2, 20, 2), 115):
            self.bag(t, n)
            self.assertFalse(self.read()[1])
        # The gap must also end the earlier comparison.
        self.bag(150, 0)
        self.bag(151, 2)
        self.record(160, {C: 1, E: 22})
        mark, rows = self.read()
        self.assertEqual([(m["t"], m["delta"]) for m in rows], [(151, 2)])
        self.assertEqual(self.changes.between, {160: {E: 20}})
        self.assertEqual(mark["SessionEx"], 2)

    def test_dedicated_first_and_transfer_then_spend_and_gain(self):
        essence = "Lesser Essence of Ice"
        rates = {**RATES, essence: .01}
        self.record(110, {essence: 2}, stash={essence: 2}, opening={essence: 2},
                    coverage=dict(panel="essence", confirmed=[essence]))
        self.partial(120, {essence: 2, E: 13}, {E: 13}, [C])
        self.record(130, {essence: 2, E: 13, C: 3}, stash={E: 9, C: 3}, bag={E: 4},
                    coverage=dict(panel="currency"))
        mark, rows = self.read(rates)
        self.assertFalse(rows)
        self.assertIsNone(mark["ChangedAt"])
        self.assertEqual(self.changes.between, {120: {E: 13}, 130: {C: 3}})
        self.bag(140, 4)
        self.bag(141, 1)
        self.record(150, {essence: 2, E: 10, C: 3})
        self.record(160, {essence: 2, E: 13, C: 3})
        mark, rows = self.read(rates)
        self.assertEqual([(m["delta"], m["t"]) for m in rows], [(-3, 141), (3, 160)])
        self.assertEqual(mark["SessionEx"], 0)

    def test_catalogue_growth_does_not_create_a_zero_from_legacy_columns(self):
        self.record(20, {C: 1}, "Reference")
        self.record(115, {C: 1, J: 0})
        # A repeated page from that older catalogue has no record of E.
        self.db.execute("INSERT INTO currency_checks VALUES (?,?,?,NULL)",
                        (stamp(120), stamp(121), "{}"))
        self.record(125, {C: 1, J: 2, E: 8})
        self.record(130, {C: 1, J: 2, E: 11})
        mark, rows = self.read()
        self.assertEqual([(r["item"], r["delta"]) for r in rows], [(J, 2), (E, 3)])
        self.assertEqual(self.changes.between, {125: {E: 8}})
        self.assertAlmostEqual(mark["SessionEx"], 7)

    def test_unknown_then_clear_is_not_a_trade_or_wallet_interval(self):
        self.partial(110, {C: 2}, {C: 2}, [E])
        self.record(125, {C: 2, E: 73})
        mark, rows = self.read()
        self.assertFalse(rows)
        self.assertIsNone(mark["ChangedAt"])
        self.assertEqual(mark["SessionEx"], 0)
        self.assertAlmostEqual(mark["TotalDiv"], .93)
        session = dict(start=100, seen=4000, id="now")
        review = dict(earnings=rows, between_sessions=[
            dict(t=t, items=d) for t, d in self.changes.between.items()])

        def fixed(*args, prices):
            prices.update(RATES)

        with patch.object(session_review, "fixed_prices", fixed):
            marks, receipts = earnings_history.timeline(None, self.rows, session, review)
        self.assertEqual((marks[-1]["quantity_ex"], marks[-1]["unobserved_ex"]), (0, 73))
        self.assertFalse(any(r["asset"] == E for r in
                             earnings_history.wallet_intervals({}, session, receipts, [E])))

    def test_opening_spend_preserved_in_wealth_only_then_current_spending_counts(self):
        self.record(10, {E: 80, C: 2, J: 3}, "Reference")
        self.bag(120, 0)
        self.record(140, {E: 60, C: 0, J: 2})
        self.db.execute("INSERT INTO currency_checks VALUES (?,?,?,NULL)", (stamp(140), stamp(157), "{}"))
        self.record(180, {E: 999}, "Scan")
        mark, events = self.read()
        self.assertEqual(mark["SessionEx"], 0)
        self.assertFalse(events)
        self.assertAlmostEqual(mark["TotalDiv"], .64)
        self.assertEqual(self.changes.between, {140: {E: -20, C: -2, J: -1}})
        self.record(200, {E: 57, C: 0, J: 2})
        mark, events = self.read()
        self.assertEqual([(e["t"], e["delta"]) for e in events], [(200, -3)])
        self.assertEqual(mark["SessionEx"], -3)
        self.assertEqual(mark["PeriodEx"]["League"], -3)
        self.assertEqual(self.read({E: .001})[0]["SessionEx"], -3)

    def test_early_pickups_survive_offsetting_spending_and_retain_their_time(self):
        self.record(10, {E: 80}, "Reference")
        self.bag(2198, 4)  # Already in hand. Only subsequent increases count.
        self.bag(2199, 6)
        self.bag(2200, 7)
        self.assertEqual(self.read()[0]["SessionEx"], 3)
        self.bag(2201, 0, panel="stash", stash=True)
        self.record(3000, {E: 63})
        mark, events = self.read()
        self.assertEqual(self.changes.between, {3000: {E: -20}})
        self.assertEqual(mark["SessionEx"], 3)
        self.assertEqual(mark["PeriodEx"]["30 min"], 1)
        self.assertEqual((mark["ChangeEx"], mark["ChangedAt"]), (1, 2200))
        self.assertEqual([(m["t"], m["delta"], m["area"]) for m in events],
                         [(2199, 2, "Map A"), (2200, 1, "Map A")])
        self.assertEqual(self.read()[0], mark)  # Re-reading never accumulates adjustments.

    def test_unchanged_scope_opens_only_verified_names(self):
        self.record(10, {E: 10, C: 1}, "Reference")
        scope = dict(panel="currency", deferred=[C])
        self.db.execute("INSERT INTO currency_checks VALUES (?,?,?,?)",
                        (stamp(110), stamp(120), "{}", json.dumps(scope)))
        self.record(300, {E: 12, C: 3})
        self.assertEqual(self.read()[0]["SessionEx"], 2)
        self.assertEqual(self.changes.between, {300: {C: 2}})

    def test_offset_to_same_balance_requires_support_from_the_bag(self):
        self.record(10, {E: 20}, "Reference")
        self.bag(110, 0)
        self.bag(111, 3)
        self.db.execute("INSERT INTO currency_checks VALUES (?,?,?,NULL)",
                        (stamp(150), stamp(155), json.dumps({E: 3})))
        mark, events = self.read()
        self.assertEqual(mark["SessionEx"], 3)
        self.assertEqual(mark["ChangedAt"], 111)
        self.assertAlmostEqual(mark["TotalDiv"], .2)
        self.assertEqual(self.changes.between, {150: {E: -3}})
        self.assertEqual(len(events), 1)

    def test_bag_first_sighting_is_never_a_pickup_and_earlier_credit_survives_new_coverage(self):
        self.record(10, {C: 4}, "Reference")
        self.bag(115, 2)
        self.bag(116, 3)
        self.record(200, {C: 4, E: 8}, opening={E: 6})
        mark, events = self.read()
        self.assertEqual(mark["SessionEx"], 1)
        self.assertEqual(self.changes.between, {200: {E: 2}})
        self.assertEqual([(m["delta"], m["t"]) for m in events], [(1, 116)])

    def test_first_ever_wallet_keeps_observed_increment_only(self):
        self.bag(105, 7)
        self.bag(106, 9)
        self.record(120, {E: 22})
        mark, events = self.read()
        self.assertEqual(mark["SessionEx"], 2)
        self.assertEqual(len(events), 1)
        self.assertFalse(self.changes.between)

    def test_earlier_closed_session_and_manual_edit_do_not_reopen_gaps(self):
        self.db.execute("INSERT INTO gold_sessions VALUES ('prior',20,80,80)")
        self.record(10, {E: 3}, "Reference")
        self.record(25, {E: 15})
        self.record(26, {E: 17})
        self.record(120, {E: 14})
        self.record(122, {E: 13}, "Edit")
        mark, events = self.read()
        self.assertEqual(mark["SessionEx"], -1)
        self.assertEqual(mark["PeriodEx"]["League"], 1)
        self.assertEqual(self.changes.between, {25: {E: 12}, 120: {E: -3}})
        self.assertEqual([m["seen"] for m in events], ["Edit"])

    def test_bag_read_after_interruption_is_only_a_new_baseline(self):
        self.record(10, {E: 10}, "Reference")
        self.bag(110, 0)
        self.bag(111, None, panel="vendor")
        self.bag(112, 4)
        self.record(180, {E: 14})
        mark, events = self.read()
        self.assertEqual(mark["SessionEx"], 0)
        self.assertFalse(events)
        self.assertIsNone(mark["ChangedAt"])

    def test_dedicated_discovery_does_not_claim_other_balances(self):
        self.record(10, {E: 10}, "Reference")
        self.record(130, {E: 10, J: 2}, stash={J: 2}, opening={J: 2},
                    coverage=dict(panel="essence", confirmed=[J]))
        self.record(170, {E: 15, J: 2}, stash={E: 15}, coverage=dict(panel="currency", deferred=[]))
        self.record(270, {E: 16, J: 2})
        mark, events = self.read()
        self.assertEqual(self.changes.between, {170: {E: 5}})
        self.assertEqual(mark["SessionEx"], 1)
        self.assertEqual(len(events), 1)

    def test_price_bridge_retains_raw_cross_session_interval(self):
        self.record(10, {E: 40}, "Reference")
        self.bag(120, 0)
        self.bag(121, 3)
        self.record(140, {E: 28})
        self.record(200, {E: 30})
        mark, events = self.read()
        self.assertEqual(mark["SessionEx"], 5)
        session = dict(start=100, seen=4000, id="now")
        review = dict(earnings=events, between_sessions=[
            dict(t=t, items=d) for t, d in self.changes.between.items()])

        def fixed(*args, prices):
            prices.update(RATES)

        with patch.object(session_review, "fixed_prices", fixed):
            marks, receipts = earnings_history.timeline(None, self.rows, session, review)
        self.assertEqual([r["session_ex"] for r in marks], [3, 5])
        self.assertEqual(marks[0]["unobserved_ex"], -15)
        self.assertAlmostEqual(marks[0]["quantity_ex"], 3)
        self.assertAlmostEqual(marks[0]["balance_ex"], 28)
        intervals = list(earnings_history.wallet_intervals({}, session, receipts, [E]))
        self.assertEqual([o["delta"] for o in intervals], [-12, 2])
        self.assertTrue(intervals[0]["crosses_start"])
