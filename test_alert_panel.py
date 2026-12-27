"""Offline trade overlay tests. No hotkeys, desktop capture or live profile."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import alert_panel
import trade_log


DIV, CHAOS, EX = "Divine Orb", "Chaos Orb", "Exalted Orb"
ORDERS = [dict(give=DIV, take=CHAOS, offered=1, requested=19, fee=3040),
          dict(give=CHAOS, take=EX, offered=19, requested=288, fee=34560),
          dict(give=EX, take=DIV, offered=259, requested=1, fee=800)]
ALERT = dict(scan_id=10, session="live", timestamp="2026-12-19T08:34:28+00:00",
             oldest_utc="2026-12-19T08:33:33+00:00", profitable=True,
             rates={DIV: 1, CHAOS: .05, EX: .11134/29},
             best_loop=dict(start_currency=DIV, investment=1, investment_benchmark=1,
                            profit_benchmark=.11134, gold_cost=38400, efficiency=2.90,
                            path_string=" → ".join((DIV, CHAOS, EX, DIV)),
                            orders=ORDERS, surplus={EX: 29}))


def outcome(exact=True):
    forecast = trade_log.prediction(ALERT)
    data = dict(clean=True, fresh=True, started_at=ALERT["timestamp"], exact=exact,
                net={DIV: 0, CHAOS: 0, EX: 29 if exact else 25},
                fees=[-3040, -34560, -800] if exact else [-3040, -34560, 320, -800])
    return trade_log.classify(forecast, data)


class ReceiptTests(unittest.TestCase):
    def test_scan_ten_summary_uses_actuals(self):
        row = outcome()
        metrics, note = alert_panel.receipt(row)
        self.assertEqual([v for _, v in metrics], ["+29 Exalted", "38,400", "+0.1113 Div"])
        self.assertIn("logged automatically", alert_panel.TITLES[row["Status"]])
        self.assertIn("No action needed", note)
        self.assertFalse(row["ActualOrders"])

    def test_review_distinguishes_observed_from_forecast(self):
        row = outcome(False)
        metrics, note = alert_panel.receipt(row)
        self.assertEqual(metrics[0], ("Observed change", "+25 Exalted"))
        self.assertEqual(metrics[2], ("Forecast", "+29 Exalted"))
        self.assertIn("320", note)
        self.assertFalse(row["ActualNet"])
        row["Evidence"] = json.dumps(dict(json.loads(row["Evidence"]), clean=False))
        self.assertEqual(alert_panel.receipt(row)[0][1][1], "Unclear")


@unittest.skipUnless(sys.platform == "win32", "Windows desktop overlay")
class OverlayTests(unittest.TestCase):
    def setUp(self):
        import gui
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = folder = Path(temp.name)
        self.settings = SimpleNamespace(profile=folder, session="live")
        self.enterContext(patch.multiple(gui, SETTINGS=self.settings, PROFILE=folder,
                                         BASE_SHARED_DIR=folder, ARBITRAGE_ALERT_FILE=folder/"alert.json"))
        self.write_alert(ALERT)
        # Construct only the alert's widgets and keep them withdrawn throughout.
        root = gui.tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        with patch.object(gui.ArbitrageOverlay, "update_loop"):
            self.window = w = gui.ArbitrageOverlay(root)
            w.withdraw()
        w.open_trades = Mock()
        self.read()

    def read(self):
        # Drain the real read without running any system-wide hooks or Tk dialogs.
        import time
        w = self.window
        with patch.object(w, "after"):
            w.begin_read()
            until = time.monotonic() + 3
            while w.poller.answers.empty() and time.monotonic() < until:
                time.sleep(.005)
            self.assertFalse(w.poller.answers.empty())
            w.deliver_read()

    def write_alert(self, alert):
        (self.folder/"alert.json").write_text(json.dumps(alert))
        (self.folder/"run_state.json").write_text(json.dumps(
            dict(session=alert["session"], last_scan_id=alert["scan_id"])))

    def test_wallet_match_replaces_quote_and_done_keeps_record(self):
        w = self.window
        self.assertEqual(w.dismiss_button["text"], "Skip trade")
        self.assertEqual(w.log_trade_button.winfo_manager(), "pack")
        with patch.object(trade_log, "automatic_candidate", return_value=outcome()):
            row = w.check_trade()
        w.open_trades.assert_not_called()
        self.assertEqual(w.saved_trade, row)
        self.assertIsNone(w.current_alert_data)
        self.assertEqual(w.log_trade_button.winfo_manager(), "")
        self.assertEqual(w.history_button["text"], "View trade")
        self.assertEqual(w.dismiss_button["text"], "Done")
        w.history_button.invoke()
        w.open_trades.assert_called_once_with(row)
        w.dismiss_button.invoke()
        self.read()
        self.assertFalse(w.dismiss_button.winfo_manager())
        self.assertEqual(w.history_button["text"], "Trade history")
        self.assertIsNone(w.check_trade())
        self.assertEqual(trade_log.history(self.folder), [row])
        self.write_alert(dict(ALERT, scan_id=11))
        self.read()
        self.assertIsNone(w.saved_trade)
        self.assertEqual(w.dismiss_button["text"], "Skip trade")
        self.assertEqual(w.log_trade_button.winfo_manager(), "pack")
        w.show_trade(row)
        self.assertIsNone(w.saved_trade)

    def test_dismissal_survives_incomplete_alert_and_identical_recovery(self):
        w = self.window
        w.on_dismiss()
        (self.folder / "alert.json").write_text('{"scan_id":')
        self.read()
        self.assertTrue(w.link)
        self.write_alert(ALERT)
        self.read()
        self.assertFalse(w.link)
        self.assertIsNone(w.current_alert_data)
        self.assertFalse(w.log_trade_button.winfo_manager())
        self.assertEqual(w.dismissed_timestamp, ALERT["timestamp"])

    def test_changed_or_failed_post_click_read_never_logs_or_retries(self):
        w = self.window
        with patch.object(trade_log, "reconcile") as reconcile:
            w.begin_read()
            w.on_log_trade()
            self.write_alert(dict(ALERT, scan_id=11))
            self.read()  # Any response to the pre-click read is discarded.
            self.read()
            self.assertEqual(w.alert_record["scan_id"], 11)
            self.assertIsNone(w.log_request)
            self.assertTrue(w.current_alert_data)
            (self.folder / "alert.json").write_text("{")
            w.on_log_trade()
            self.read()
            self.assertTrue(w.link)
            self.assertIsNone(w.current_alert_data)
            self.write_alert(dict(ALERT, scan_id=11))
            self.read()
            self.assertFalse(w.link)
            self.assertTrue(w.current_alert_data)
            reconcile.assert_not_called()

    def test_skipping_does_not_create_a_trade(self):
        w = self.window
        w.dismiss_button.invoke()
        with patch.object(trade_log, "reconcile") as reconcile:
            w.check_trade()
            reconcile.assert_not_called()
        self.assertFalse(trade_log.history(self.folder))

    def test_done_on_pending_still_allows_review_and_confirmation(self):
        w = self.window
        w.log_trade_button.invoke()
        self.assertIsNone(w.saved_trade)
        self.read()
        self.assertEqual(w.saved_trade["Status"], "Pending")
        w.dismiss_button.invoke()
        with patch.object(trade_log, "reconcile", return_value=outcome(False)):
            w.check_trade()
        self.assertEqual(w.history_button["text"], "Review trade")
        self.assertEqual(w.dismiss_button.winfo_manager(), "pack")
        w.show_trade(dict(outcome(), Status="Confirmed"))
        self.assertEqual(w.history_button["text"], "View trade")
        self.assertEqual(w.saved_trade["Status"], "Confirmed")

    def test_relaunch_restores_only_the_saved_receipt(self):
        w = self.window
        import desk_poll
        self.settings.session = "new"
        w.cursor = desk_poll.Cursor()  # new GUI session
        self.read()
        w.restore_trade(w.packet)
        self.assertIsNone(w.current_alert_data)
        self.assertIsNone(w.saved_trade)
        row = trade_log.store(self.folder, outcome())
        w.restore_trade(w.packet)
        self.read()
        self.assertEqual(w.saved_trade, row)
        self.assertIsNone(w.current_alert_data)
        self.assertEqual(w.history_button["text"], "View trade")
        self.assertFalse(w.log_trade_button.winfo_manager())
        self.write_alert(dict(ALERT, session="other", scan_id=11))
        self.read()
        w.restore_trade(w.packet)
        self.assertIsNone(w.saved_trade)
        self.assertIsNone(w.current_alert_data)
