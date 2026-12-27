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
    def test_scope_receipt_does_not_appear_as_a_panel_clock(self):
        feed = CurrencyFeed("test", buffer=bytearray(CurrencyFeed.SIZE))
        tabs = {"currency": STAMP, "currency_partial": STAMP}
        feed.publish(REPORT, "Partial · Alchemy held", STAMP, tabs=tabs)
        self.assertEqual(feed.read()["tabs"], {"currency": STAMP})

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
        p = Mock(w=1008, h=145)
        rows = {k: monitor.Row(k, div=v) for k,v in feed.read()["periods_ex"].items()}
        monitor.draw_periods(p,monitor.Board(periods=rows),False,monitor.SHORT)
        calls = [c.args for c in p.text.call_args_list]
        x = next(a[0] for a in calls if a[2] == "DIV")
        self.assertEqual([a[2] for a in calls if a[0]==x], ["DIV","—","—","0.00","2.50","—"])

    def test_only_display_data_shared_and_stale_reader_is_visible(self):
        buf = bytearray(CurrencyFeed.SIZE)
        writer, reader = CurrencyFeed("x", buffer=buf), CurrencyFeed("x", buffer=buf)
        self.assertEqual(reader.read()["state"], "No feed")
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
            self.assertEqual(reader.read()["state"], "Feed stale")
            self.assertEqual(reader.read()["last_read"], sample["last_read"])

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

    def test_layout_and_interval_controls(self):
        def panel(owner, name, rect):
            return Mock(rect=rect, w=rect[2], h=rect[3])
        with (patch.object(monitor, "Panel", side_effect=panel),
              patch.object(monitor, "RangeShortcut"), patch.object(monitor, "CurrencyFeed"),
              patch.object(monitor.tkfont, "families", return_value=[]), patch.object(monitor.Monitor, "tick")):
            m = monitor.Monitor(Mock(), (0,0,1024,560))
        self.assertEqual(len(m.panels), 7)
        self.assertEqual(m.wallet.rect[1::2], m.currency.rect[1::2])
        self.assertEqual(m.xp.w, 1008)
        self.assertEqual(m.activity.rect[2], 1008)
        for i, widget in enumerate(m.panels):
            x,y,w,h = widget.rect
            self.assertTrue(x >= 0 and y >= 0 and x+w <= 1024 and y+h <= 560)
            for prev in m.panels[:i]:
                a,b,c,d = prev.rect
                self.assertTrue(x+w<=a or y+h<=b or x>=a+c or y>=b+d)
        m.choose_step(15)
        self.assertTrue(m.intervals)
        self.assertEqual(m.step, 15)
        self.assertEqual(m.next_read, 0)

    def test_status_dots_face_each_other_and_timestamps_are_outside(self):
        left, right = Mock(w=502, h=104), Mock(w=501, h=104)
        left.c.bbox.return_value = (441, 76, 477, 96)
        right.c.bbox.return_value = (25, 76, 150, 96)
        now = datetime.now()
        monitor.reading_footer(left, now, now.timestamp(), "Away", monitor.SUB)
        monitor.reading_footer(right, now, now.timestamp(), "Check Exalted Orb", monitor.AMBER, currency=True)
        self.assertEqual(left.c.create_oval.call_args.args, (483, 83, 489, 89))
        self.assertEqual(right.c.create_oval.call_args.args, (13, 83, 19, 89))
        for p, xs in [(left, (476, 433, 13)), (right, (26, 158, 488))]:
            state, age, updated = p.text.call_args_list
            self.assertEqual(tuple(c.args[0] for c in (state, age, updated)), xs)
            self.assertEqual(state.args[1], age.args[1])
            self.assertEqual(state.args[5], age.args[5])
            self.assertEqual(age.args[2], "0s ago")
            self.assertEqual(updated.args[2], now.strftime("Updated  %H:%M"))

    def test_no_read_and_uncertain_price(self):
        p = Mock(w=501, h=104)
        p.c.bbox.return_value = (25, 76, 112, 96)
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
                    session_div=.1858, change_div=-.000001, changed_at=stamp, state="Checked",
                    session_ex=51.142, change_ex=-.000275)
        p = Mock(w=501, h=104)
        p.c.bbox.return_value = (25, 76, 82, 96)
        monitor.draw_currency(p, data, datetime.fromtimestamp(stamp+40), "gold1")
        labels = [c.args[2] for c in p.text.call_args_list]
        for text in ("2.37 Div", "652.62 Ex", "0.19", "(<0.0001)", "51.1 Ex", "(<0.001) Ex",
                     datetime.fromtimestamp(stamp).strftime("CHANGE %H:%M")):
            self.assertIn(text, labels)
        self.assertFalse(any(t.startswith(("+", "≈", "=")) for t in labels))
        self.assertTrue(any("10s ago" in text for text in labels))
        p.reset_mock()
        monitor.draw_currency(p, data, datetime.fromtimestamp(stamp+40), "gold2")
        self.assertEqual([c.args[2] for c in p.text.call_args_list
                          if c.args[0] in (361, 488) and c.args[1] in (36, 62)], ["—"] * 4)
        self.assertEqual(monitor.number(0,2), "0.00")
        self.assertEqual(monitor.number(None,2), "—")

    def test_equivalents_follow_the_confirmed_divine_columns(self):
        p = Mock(w=501, h=104)
        data = dict(session="s", session_ex=126.87, change_ex=-9.41)
        monitor.draw_currency(p, data, datetime.now(), "s")
        self.assertEqual([c.args[2] for c in p.text.call_args_list
                          if c.args[0] in (361, 488) and c.args[1] == 62], ["—", "—"])
        p.reset_mock()
        monitor.draw_currency(p, dict(data, session_div=.4212, change_div=-.0312), datetime.now(), "s")
        for x, div, ex, ink in ((361, "0.42", "127 Ex", monitor.SUB),
                                (488, "(0.0312)", "(9.4) Ex", monitor.RED)):
            values = [c.args for c in p.text.call_args_list if c.args[0] == x and c.args[1] < 75]
            _, primary, secondary = values
            self.assertEqual((primary[2], secondary[2]), (div, ex))
            self.assertEqual(secondary[4:6], (ink, "e"))
            self.assertLess(secondary[3], primary[3])
            self.assertGreater(secondary[1], primary[1])
        self.assertEqual(monitor.exalted(0), "0 Ex")
        self.assertEqual(monitor.exalted(.385), "0.39 Ex")
        self.assertEqual(monitor.exalted(.0026), "0.003 Ex")
