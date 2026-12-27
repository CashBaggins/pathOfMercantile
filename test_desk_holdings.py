"""Synthetic saved stacks, delayed reservations and read-only manual choices."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import desk_holdings as panel
import scan_desk
import scan_planner
import wealth

D, E, C = scan_planner.ANCHORS
WHEN = datetime(2026, 1, 2, tzinfo=timezone.utc)
NOW = WHEN.timestamp()


def report(wallet, prices, reference=None):
    projected = {**wallet, E: 5000, "Unconfirmed": 100}
    return wealth.WalletReport(wallet, WHEN.isoformat(), wealth.value_wallet(projected, reference or {}, prices),
                               wealth.Market("Scan", 1, WHEN.isoformat(), prices),
                               WHEN.isoformat() if reference else None, None, None, ())


def actions(d):
    image, hits = scan_desk.render(d, NOW)
    assert image.size == (800, 366)
    return [a for box, a in hits]


class Holdings(unittest.TestCase):
    def setUp(self):
        self.d = d = scan_desk.Desk()
        d.wallet = {D: 1, E: 300, C: 2, "Unpriced": 3, "No selector": 1}
        self.view = report(d.wallet, {E: 1/300, C: .50001}, {"No selector": 2})
        d.wallet_report = lambda: self.view
        d.action("portfolio")

    def test_use_saved_not_projected_and_sort_before_rounding(self):
        d = self.d
        rows, mark, saved = panel.ranked(d, NOW + 86400)
        self.assertEqual([r.name for r in rows], ["No selector", C, D, E, "Unpriced"])
        self.assertAlmostEqual(mark["TotalDiv"], 5.00002)
        self.assertEqual((rows[0].price, rows[1].price, saved), ("poe.ninja  1d", "Scan  1d", "1d"))
        self.assertEqual(rows[3].ex, 300)
        self.assertIsNone(rows[4].div)
        self.assertIsNone(rows[2].free)
        d.action(("asset", "No selector"))
        self.assertFalse(any(isinstance(a, tuple) and a[0] == "convert" for a in actions(d)))

    def test_held_is_not_unknown_or_unpriced(self):
        d = self.d
        self.view = report(d.wallet, {E: 0.01})
        d.free, d.funds_for = {C: 1, E: 260}, d.wallet
        d.crosses = {("A", "B")}
        d.action(("asset", C))
        self.assertIn(("convert", D), actions(d))
        d.action(("asset", D))
        self.assertNotIn(("convert", E), actions(d))
        self.assertIn(("convert", None), actions(d))
        d.action(("convert", E))
        self.assertIsNone(d.target)
        d.action(("asset", E))
        self.assertNotIn(("convert", E), actions(d))
        self.assertIn(("convert", C), actions(d))
        self.assertEqual(d.available(E), 260)
        d.action("cancel")
        self.assertIsNone(d.picker)
        self.assertIsNone(d.active)

    def test_repricing_paging_and_removal(self):
        d = self.d
        d.wallet = {C: 1, **{"Very long currency name " * 3 + str(i): 1 for i in range(11)}}
        self.view = report(d.wallet, dict.fromkeys(d.wallet, 2))
        d.action(("asset", C))
        self.assertIn("more", actions(d))
        self.view = report(d.wallet, {**dict.fromkeys(d.wallet, 2), C: 1})
        self.assertIn("back", actions(d))
        self.assertEqual((d.page, d.picker), (1, C))
        d.action("back")
        self.assertNotIn(("convert", D), actions(d))
        d.action("more")
        d.action(("asset", C))
        d.wallet = {E: 1}
        self.assertNotIn(("convert", D), actions(d))
        self.assertEqual((d.page, d.picker), (0, ""))

    def test_no_journal_pending_and_races(self):
        d = self.d
        with tempfile.TemporaryDirectory() as temp, patch.object(scan_desk.desk_journal, "read", return_value=([], {})):
            def read():
                return scan_desk.read_journal(None, Path(temp), d.journal_identity(), d.wallet)
            with patch("desk_journal.stash_coverage.latest", return_value={"held": [C]}):
                stale = read()
                d.action("cancel")
                d.action("portfolio")
                self.assertFalse(d.apply_journal(stale))
                self.assertIsNone(d.available(C))
                d.apply_journal(read())
                self.assertEqual(d.available(C), 0)
                self.assertEqual(d.available(E), 300)
                late = read()
                d.wallet = {**d.wallet, C: 4}
                d.apply_journal(late)
                self.assertIsNone(d.available(C))
            with patch("desk_journal.free_balances", side_effect=OSError):
                d.apply_journal(read())
                self.assertIsNone(d.available(E))
                self.assertIn(("asset", E), actions(d))

    def test_reserved_external_inputs_and_delayed_wallet_read(self):
        d = self.d
        prediction = {"best_loop": {"orders": [dict(give=E, take=D, offered=110, requested=1)]}}
        pending = {"Status": "Pending", "Prediction": json.dumps(prediction)}
        with tempfile.TemporaryDirectory() as temp, patch("desk_journal.trade_log.history", return_value=[pending]):
            home = Path(temp)
            pending_read = scan_desk.read_journal(None, home, d.journal_identity(), d.wallet)
            d.apply_journal(pending_read)
            self.assertEqual((d.available(E), d.available(D)), (190, 1))
            with patch.object(d, "observations"):
                d.poll(home, home, {}, None, None, False, failure="No link")
            self.assertFalse(d.apply_journal(pending_read))
            self.assertIsNone(d.available(E))
            self.assertEqual(d.wallet[E], 300)

    def test_price_unavailable_and_unknown_age(self):
        d = self.d
        d.wallet_report = lambda: None
        rows, mark, saved = panel.ranked(d, NOW)
        self.assertEqual(mark["items"], {D: 1.0})
        self.assertEqual(saved, "?")
        self.assertTrue(all(r.ex is None for r in rows))
        self.assertEqual(panel.age(WHEN.isoformat(), NOW-2), "?")
        self.assertEqual(panel.amount(.00001, 3), "<0.001")
        self.assertIn(("asset", E), actions(d))
