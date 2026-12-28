"""Compare detached wallet reads with the complete state replay, including late changes."""
from datetime import datetime, timezone
import sqlite3
import unittest
from unittest.mock import patch

import inventory_value as iv
from test_inventory_value import state, stamp
import wealth


ITEM = wealth.EX


def bag(n):
    return state(0, n)["bag"]


class WalletReplay(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE gold_sessions(id,start,seen,ended);
            CREATE TABLE gold_states(session,start,stop,focus,wallet_state,area,scene,panel,bag,trace);
            CREATE TABLE currency_checks(first_utc,confirmed_utc,bag,coverage);
            INSERT INTO gold_sessions VALUES ('one',100,130,NULL);
        """)
        self.receipts = [(50, {ITEM: 10}, None)]
        self.addCleanup(iv._contexts.clear)
        iv._contexts.clear()

    def point(self, t, n=None, trace="{}", session="one"):
        self.db.execute("""INSERT INTO gold_states VALUES
            (?,?,?,'foreground','visible','Map','Example',NULL,?,?)""",
                        (session, t, t + 1, None if n is None else bag(n), trace))

    def read(self, now=150, rate=.01):
        """Call the real wallet path and compare with fresh, fully decoded states."""
        rows = list(self.db.execute("SELECT * FROM gold_sessions ORDER BY start"))
        last = rows[-1]
        c = wealth._Changes((last["id"], last["start"], last["ended"]),
                            datetime.fromtimestamp(now, timezone.utc))
        c.receipts = self.receipts
        c.current = self.receipts[-1][1]
        actual = iv.recent_in_snapshot(self.db, c)
        expected, between = [], {}
        for row in rows:
            states = [iv.add_context(dict(s), s["trace"]) for s in self.db.execute("""
                SELECT start AS a, stop AS b, focus, wallet_state AS wallet, area AS code,
                       scene, panel, bag, trace FROM gold_states
                WHERE session=? AND start<=? ORDER BY start""", (row["id"], row["seen"]))]
            expected.extend(iv.for_session(self.db, c.receipts, states, row["start"], row["seen"],
                                           row["ended"] is None and row is last, between=between))
        self.assertEqual(actual, expected)
        self.assertEqual(c.between, between)
        return actual, c.between, c.totals(c.current, {ITEM: rate, wealth.DIV: 1}, actual)

    def test_same_boundaries_late_context_and_repair(self):
        self.point(110, 1)
        self.point(111, 3)
        moves, _, _ = self.read()
        self.assertEqual(moves[0]["area"], "Map")
        # Mutating a displayed movement must never corrupt the next read.
        moves[0]["delta"] = 900
        self.assertEqual(self.read()[0][0]["delta"], 2)
        for trace in ('{"events":[{"kind":"entry"}]}', '{"panels":false}', '{"seed":"different"}'):
            self.db.execute("UPDATE gold_states SET trace=? WHERE start=111", (trace,))
            self.assertIsNone(self.read()[0][0]["area"])
        for trace in ('{"events":[{"kind":"login"}]}', 'broken'):
            self.db.execute("UPDATE gold_states SET trace=? WHERE start=111", (trace,))
            self.assertFalse(self.read()[0])
        self.db.execute("UPDATE gold_states SET trace=NULL")
        self.assertEqual(self.read()[0][0]["area"], "Map")

    def test_no_bag_still_accounts_for_opening_and_check_correction(self):
        self.point(110)
        self.receipts.append((120, {ITEM: 13}, {"stash": {ITEM: 13}, "bag": {}}))
        self.assertEqual(self.read()[1], {120: {ITEM: 3}})
        self.db.execute("INSERT INTO currency_checks VALUES (?,?,'{}',NULL)", (stamp(105), stamp(106)))
        self.assertEqual(self.read()[2]["SessionEx"], 3)
        self.db.execute("UPDATE currency_checks SET coverage='broken'")
        self.assertEqual(self.read()[1], {120: {ITEM: 3}})
        self.db.execute("UPDATE gold_states SET bag=?", (bag(2),))
        self.point(111, 5)
        self.assertEqual(self.read()[0][0]["confirmed"], 120)

    def test_same_traces_changed_bag_panel_gap_and_coverage(self):
        self.point(110, 2)
        self.point(111, 3)
        self.assertEqual(self.read()[0][0]["delta"], 1)
        self.db.execute("UPDATE gold_states SET bag=? WHERE start=111", (bag(7),))
        self.assertEqual(self.read()[0][0]["delta"], 5)
        self.db.execute("UPDATE gold_states SET panel='stash' WHERE start=111")
        self.assertFalse(self.read()[0])
        self.db.execute("UPDATE gold_states SET panel=NULL, focus='unobserved' WHERE start=111")
        self.assertFalse(self.read()[0])
        self.db.execute("UPDATE gold_states SET focus='foreground', stop=110.5 WHERE start=110")
        self.db.execute("UPDATE gold_states SET focus='foreground' WHERE start=111")
        self.assertFalse(self.read()[0])
        self.db.execute("UPDATE gold_states SET stop=111 WHERE start=110")
        self.assertEqual(self.read()[0][0]["delta"], 5)

    def test_close_resume_new_session_and_late_confirmation(self):
        self.point(110, 1)
        self.point(111, 2)
        self.assertIsNone(self.read()[0][0]["confirmed"])
        self.db.execute("UPDATE gold_sessions SET ended=130")
        self.assertFalse(self.read()[0])
        self.db.execute("UPDATE gold_sessions SET ended=NULL")
        self.assertEqual(self.read()[0][0]["delta"], 1)
        self.receipts.append((120, {ITEM: 11}, {"stash": {ITEM: 11}, "bag": {}}))
        self.assertEqual(self.read()[0][0]["confirmed"], 120)
        self.db.execute("UPDATE gold_sessions SET ended=130")
        self.db.execute("INSERT INTO gold_sessions VALUES ('two',140,170,NULL)")
        self.point(150, 4, session="two")
        self.point(151, 7, session="two")
        moves, _, mark = self.read(now=180)
        self.assertEqual([m["delta"] for m in moves], [1, 3])
        self.assertEqual((mark["SessionID"], mark["SessionEx"]), ("two", 3))
        self.db.execute("UPDATE gold_states SET trace='bad' WHERE start=111")
        self.assertEqual([m["delta"] for m in self.read(now=180)[0]], [3])

    def test_partial_receipt_and_changed_rule_rechecked_on_warm_read(self):
        self.point(110, 1)
        self.point(111, 3)
        audit = dict(bag={}, stash={ITEM: 12})
        self.receipts.append((120, {ITEM: 12}, audit))
        self.assertTrue(self.read()[0])
        audit["partial_edit"] = True
        self.assertFalse(self.read()[0])
        audit.clear()
        audit.update(bag={}, stash={ITEM: 12})
        self.assertTrue(self.read()[0])
        with patch.object(iv, "settled", return_value=()):
            self.assertFalse(self.read()[0])
        self.assertTrue(self.read()[0])

    def test_wallet_correction_price_and_periods_recompute(self):
        self.point(110, 0)
        self.receipts.append((120, {ITEM: 10, wealth.DIV: 1}, None))
        first = self.read()[2]
        self.assertEqual(first["SessionEx"], 100)
        self.assertEqual(first["PeriodEx"]["15 min"], 100)
        later = self.read(now=1100, rate=.02)[2]
        self.assertEqual(later["SessionEx"], 50)
        self.assertEqual(later["PeriodEx"]["15 min"], 0)
        self.receipts[-1][1][wealth.DIV] = 3
        self.assertEqual(self.read()[2]["SessionEx"], 300)

    def test_replaced_decoder_cannot_reuse_old_interpretation(self):
        self.point(110, 1)
        self.point(111, 3)
        self.assertTrue(self.read()[0])
        with patch.object(iv, "add_context", lambda s, trace: dict(s, login=True)):
            self.assertFalse(self.read()[0])
        self.assertTrue(self.read()[0])

    def test_only_changed_block_decoded_and_legacy_trace_supported(self):
        for t in range(110, 115):
            self.point(t, t-110)
        c = wealth._Changes(("one", 100, None), datetime.fromtimestamp(150, timezone.utc))
        c.receipts = self.receipts
        with patch.object(iv, "_TRACE_ROWS", 2), patch.object(iv, "add_context", wraps=iv.add_context) as dec:
            before = iv.recent_in_snapshot(self.db, c)
            self.assertEqual(dec.call_count, 5)
            self.assertEqual(iv.recent_in_snapshot(self.db, c), before)
            self.assertEqual(dec.call_count, 5)
            self.db.execute("UPDATE gold_states SET trace='bad' WHERE start=112")
            self.assertEqual(len(iv.recent_in_snapshot(self.db, c)), 2)
            self.assertEqual(dec.call_count, 7)
            self.point(115, 5)
            self.assertEqual(len(iv.recent_in_snapshot(self.db, c)), 3)
            self.assertEqual(dec.call_count, 9)
        self.db.execute("ALTER TABLE gold_states DROP COLUMN trace")
        self.assertEqual(len(iv.recent_in_snapshot(self.db, c)), 5)

    def test_history_larger_than_capacity_reuses_tail_without_skipping_old_corrections(self):
        with patch.object(iv, "_TRACE_BLOCKS", 3), patch.object(iv, "add_context", wraps=iv.add_context) as dec:
            for pass_number in range(2):
                dec.reset_mock()
                for start in range(5):
                    trace = "bad" if start == 0 and pass_number else "{}"
                    (flags,) = iv._continuity("one", [(start, trace)])
                    self.assertEqual(flags[1], trace == "bad")
                self.assertEqual(dec.call_count, 5 if not pass_number else 2)

    def test_unusual_seeds_and_cache_limit_do_not_drop_movements(self):
        self.point(110, 1, '{"seed":[]}')
        self.point(111, 2, '{"seed":[]}')
        self.point(112, 4)
        self.point(113, 7)
        with patch.object(iv, "_TRACE_ROWS", 1), patch.object(iv, "_TRACE_BLOCKS", 1):
            for _ in range(2):
                self.assertEqual([m["delta"] for m in self.read()[0]], [1, 2, 3])
                self.assertEqual(len(iv._contexts), 1)
