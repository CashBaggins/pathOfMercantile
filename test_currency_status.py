import sys
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import gold_monitor as monitor
from currency_status import CurrencyFeed

REPORT = SimpleNamespace(mark={"TotalDiv": 2.318288, "Held": 24, "Priced": 24})
STAMP = "2026-12-19T05:01:49+00:00"


class DisplayTest(unittest.TestCase):
    def test_bag_is_scoped_to_current_opening_and_does_not_advance_wallet_time(self):
        buf = bytearray(CurrencyFeed.SIZE)
        writer, reader = CurrencyFeed("x", buffer=buf), CurrencyFeed("x", buffer=buf)
        bag = dict(counts={"Divine Orb":1}, stash=False)
        with patch("currency_status.time.monotonic", return_value=100):
            writer.publish(REPORT, "Bag +1 Divine", STAMP, bag=bag)
            self.assertEqual(reader.fresh_bag(99), bag)
            self.assertIsNone(reader.fresh_bag(101))
            self.assertEqual(reader.read()["last_read"], datetime.fromisoformat(STAMP).timestamp())
        with patch("currency_status.time.monotonic", return_value=102):
            self.assertIsNone(reader.fresh_bag(99))
            writer.publish(REPORT, "Bag checked", STAMP, bag=dict(counts={}, stash=False))
            self.assertEqual(reader.fresh_bag(101)["counts"], {})
            writer.publish(REPORT, "Away", STAMP)
            self.assertIsNone(reader.fresh_bag(101))

    def test_new_session_waits_for_a_clear_read_without_erasing_last_change(self):
        feed = CurrencyFeed("test", buffer=bytearray(CurrencyFeed.SIZE))
        start = datetime.fromisoformat(STAMP).timestamp()
        report = SimpleNamespace(mark=dict(TotalEx=3, SessionID="gold1", SessionStart=start,
                                           SessionEx=0, ChangeEx=1, ChangedAt=start-50))
        feed.publish(report, "Watching", None)
        self.assertIsNone(feed.read()["session_ex"])
        feed.publish(report, "Checked", STAMP)
        self.assertEqual(feed.read()["session_ex"], 0)
        self.assertEqual(feed.read()["change_ex"], 1)
        self.assertEqual(feed.read()["changed_at"], start-50)

    def test_performance_hides_periods_without_wallet_confirmation(self):
        feed = CurrencyFeed("test", buffer=bytearray(CurrencyFeed.SIZE))
        start = datetime.fromisoformat(STAMP).timestamp()
        report = SimpleNamespace(mark=dict(PeriodEx={"30 min":0, "1 hour":2.5, "Today":None},
            PeriodStarts={"30 min":start+1, "1 hour":start-1, "Today":start-60}))
        feed.publish(report, "Watching", STAMP)
        self.assertEqual(feed.read()["periods_ex"], {"1 hour":2.5, "Today":None})
        feed.publish(report, "Checked", datetime.fromtimestamp(start+1).isoformat())
        self.assertEqual(feed.read()["periods_ex"]["30 min"], 0)
        p = Mock(w=500, h=208)
        from gold_sessions import Period
        monitor.draw_periods(p, dict.fromkeys(monitor.SHORT, Period()), False, monitor.SHORT,
                             True, feed.read()["periods_ex"])
        self.assertEqual([c.args[2] for c in p.text.call_args_list if c.args[0]==276],
                         ["NET EX","0.00","+2.50","—","—"])

    def test_only_display_data_shared_and_stale_reader_is_visible(self):
        buf = bytearray(CurrencyFeed.SIZE)
        writer, reader = CurrencyFeed("x", buffer=buf), CurrencyFeed("x", buffer=buf)
        self.assertEqual(reader.read()["state"], "ascan offline")
        with patch("currency_status.time.monotonic", return_value=200):
            writer.publish(REPORT, "Checked", STAMP)
            sample = reader.read()
            self.assertEqual(sample["total"], REPORT.mark["TotalDiv"])
            self.assertEqual(sample["state"], "Checked")
            writer.publish(REPORT, "Move cursor", STAMP)
            self.assertEqual(reader.read()["last_read"], sample["last_read"])
            self.assertEqual(reader.read()["state"], "Move cursor")
            buf[4:8] = b"{{{{"
            self.assertEqual(reader.read()["state"], "Move cursor")
        with patch("currency_status.time.monotonic", return_value=206):
            self.assertEqual(reader.read()["state"], "ascan offline")

    @unittest.skipUnless(sys.platform == "win32", "Windows session mapping")
    def test_both_open_orders(self):
        for writer_first in (True, False):
            name = uuid4().hex
            first = CurrencyFeed(name)
            if writer_first:
                first.publish(REPORT, "Watching", STAMP)
            second = CurrencyFeed(name)
            if not writer_first:
                second.publish(REPORT, "Watching", STAMP)
            self.assertEqual(first.read(), second.read())
            self.assertEqual(first.read()["state"], "Watching")
            first.buffer.close()
            second.buffer.close()

    def test_layout_and_reading_scroll(self):
        def panel(owner, name, rect):
            return Mock(rect=rect, w=rect[2], h=rect[3])
        with (patch.object(monitor, "Panel", side_effect=panel),
              patch.object(monitor, "RangeShortcut"), patch.object(monitor, "CurrencyFeed"),
              patch.object(monitor.Monitor, "tick")):
            m = monitor.Monitor(Mock(), (0,0,1024,560))
        self.assertEqual(len(m.panels), 5)
        self.assertEqual(m.wallet.rect[1:], m.currency.rect[1:])
        self.assertEqual(m.activity.rect[2], 1008)
        for i, widget in enumerate(m.panels):
            x,y,w,h = widget.rect
            self.assertTrue(x >= 0 and y >= 0 and x+w <= 1024 and y+h <= 560)
            for prev in m.panels[:i]:
                a,b,c,d = prev.rect
                self.assertTrue(x+w<=a or y+h<=b or x>=a+c or y>=b+d)
        m.data = ([None]*6, None, {"Today":None})
        with patch.object(monitor,"draw_ledger"):
            for _ in range(4):
                m.scroll_readings(SimpleNamespace(delta=-120))
            self.assertEqual(m.first,2)
            m.scroll_readings(SimpleNamespace(delta=120))
            self.assertEqual(m.first,1)

    def test_status_dots_face_each_other_and_timestamps_are_outside(self):
        left, right = Mock(w=500,h=161), Mock(w=500,h=161)
        now = datetime.now()
        monitor.reading_footer(left, now, now.timestamp(), "Away", monitor.SUB)
        monitor.reading_footer(right, now, now.timestamp(), "Check Exalted Orb", monitor.AMBER, currency=True)
        for a,b in zip(left.c.create_oval.call_args_list, right.c.create_oval.call_args_list):
            self.assertEqual(a.args[0]+b.args[2], 500)
            self.assertEqual(a.args[1], b.args[1])
        for a,b in zip(left.text.call_args_list, right.text.call_args_list):
            self.assertEqual(a.args[0]+b.args[0],500)
            self.assertEqual(a.args[1],b.args[1])
        self.assertGreater(left.text.call_args_list[0].args[0], 250)
        self.assertLess(left.text.call_args_list[1].args[0], 250)

    def test_no_read_and_uncertain_price(self):
        p = Mock(w=510, h=161)
        monitor.draw_currency(p, {}, datetime.now())
        labels = [c.args[2] for c in p.text.call_args_list]
        self.assertIn("ascan offline", labels)
        self.assertIn("Waiting for currency tab", labels)
        p.reset_mock()
        stamp = datetime.fromisoformat(STAMP).timestamp()
        monitor.draw_currency(p, dict(total=2.318288, last_read=stamp, priced=20, held=24,
                                      state="Check reading"), datetime.fromtimestamp(stamp+25))
        labels = [c.args[2] for c in p.text.call_args_list]
        self.assertIn("2.32 Div", labels)
        self.assertIn("20/24 priced", labels)
        self.assertTrue(any("25s ago" in value for value in labels))

    def test_distinguish_small_changes_from_unchanged_checks_and_old_sessions(self):
        stamp = datetime.fromisoformat(STAMP).timestamp()
        data = dict(total=2.371, total_ex=652.617, last_read=stamp+30, session="gold1",
                    session_ex=52.0458, change_ex=-.001, changed_at=stamp, state="Checked")
        p = Mock(w=500, h=221)
        monitor.draw_currency(p, data, datetime.fromtimestamp(stamp+40), "gold1")
        labels = [c.args[2] for c in p.text.call_args_list]
        for text in ("2.37 Div", "≈ 652.62 Ex", "+52.05 Ex", "−<0.01 Ex",
                     datetime.fromtimestamp(stamp).strftime("%H:%M:%S")):
            self.assertIn(text, labels)
        self.assertTrue(any("10s ago" in text for text in labels))
        p.reset_mock()
        monitor.draw_currency(p, data, datetime.fromtimestamp(stamp+40), "gold2")
        self.assertNotIn("+52.05 Ex", [c.args[2] for c in p.text.call_args_list])
        self.assertEqual(monitor.ex_change(0), "0.00 Ex")
        self.assertEqual(monitor.ex_change(None), "—")
