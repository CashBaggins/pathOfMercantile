"""Synthetic wallet visits through both asynchronous displays. No real mapping or input."""
from contextlib import closing
from datetime import datetime, timezone
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import campaign_gold
import display_refresh
import gold_monitor as ui
import monitor_data as md
import test_display_refresh as fixtures
import wealth
from currency_status import CurrencyFeed
from gold_sessions import iso
from wallet_feedback import full_currency, latest_partial


def visit(t, **overrides):
    names = {wealth.DIV: 2, "Chaos Orb": 0}
    scope = dict(panel="currency_partial", partial_at=iso(t), confirmed=list(names))
    audit = dict(source="currency_partial", coverage=scope, at=iso(t), blocked=["Regal Orb"],
                 stash=names, bag=dict.fromkeys(names, 0), unidentified=False,
                 warnings=["Tab (Regal Orb)"], last_clear=iso(95))
    audit.update(overrides)
    return t + .4, {wealth.DIV: 2}, audit


def labels(reading, at=130):
    panel = Mock(w=501, h=104)
    ui.draw_currency(panel, reading, datetime.fromtimestamp(at, timezone.utc), "s")
    return [c.args[2] for c in panel.text.call_args_list]


class PartialClocks(unittest.TestCase):
    def test_neutral_revisit_from_ledger_through_worker_feed_and_replay(self):
        # Exercise the existing temporary recorder, independently of the live feed.
        fixture = fixtures.DisplayTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        writer = CurrencyFeed("test", buffer=bytearray(CurrencyFeed.SIZE))
        for at in (112.5, 124.25):
            written, wallet, audit = visit(at, unchanged=True)
            wealth.record(fixture.folder, wallet, "Inventory", when=datetime.fromtimestamp(written, timezone.utc),
                          audit=audit)
            with patch("display_refresh.time", return_value=130):
                _, report = display_refresh._wallet(None, fixture.folder, True, 110)
            writer.publish(report, "Partial · Regal held", iso(95), tabs={"currency": iso(95)})
            sample = writer.read()
            self.assertEqual(sample["last_read"], 95)
            self.assertEqual(sample["tabs"], {"currency": iso(95)})
            self.assertIsNone(sample["session_ex"])
            self.assertFalse(sample["periods_ex"])
            self.assertEqual(sample["currency_partial"], dict(at=at, checked=2, held=1,
                                                               detail="Tab · Unclear · Regal Orb slot"))
            self.assertEqual(report.wallet, wallet)
            self.assertFalse(report.history)  # unchanged receipts omitted from visible history
        board = md.read_board(fixture.path, datetime.fromtimestamp(131, timezone.utc), {}, [(90, 63)])
        self.assertEqual(board.wallet["recorded_partial"], sample["currency_partial"])
        reading, _ = ui.currency_reading(sample, board, None)
        self.assertIn("Stash 5s · 2 confirmed · 1 held", labels(reading))
        self.assertIn("Feed stale", " ".join(labels(dict(reading, state="Feed stale"))))
        self.assertIn("Partial stash 5s", " ".join(labels(dict(reading, state="Feed stale"))))

    @unittest.skipUnless(sys.platform == "win32", "Windows desktop loop")
    def test_changed_hold_and_full_recovery_through_reader_poll(self):
        import gui
        import test_wallet_scope as scope

        # Real reader and BalanceSync with synthetic slot decisions and a temporary ledger.
        scope.IndependentWallet.setUpClass()
        f = scope.IndependentWallet()
        self.addCleanup(f.doCleanups)
        f.setUp()
        with closing(sqlite3.connect(f.db)) as db, db:
            campaign_gold.initialize(db)
            db.execute("INSERT INTO gold_sessions VALUES('s',100,131,NULL,130)")
        f.check()
        original = f.sync.last_read
        f.items.update({scope.ct.FIXED[scope.A]: scope.UNREAD, scope.ct.FIXED[scope.V]: scope.stack(scope.V, 6)})
        reader = Mock(status="Reading", evidence=None, after_publication=None, sightings=None, cells=None)
        reader.poll.return_value = f.read()
        ui_feed = CurrencyFeed("test", buffer=bytearray(CurrencyFeed.SIZE))
        window = SimpleNamespace(source=reader, sync=f.sync, currency_feed=ui_feed, audit_window=None,
                                 bag_tracker=Mock(), on_balance_change=None, report=None, redraw=Mock(),
                                 reader_status="", update_wealth_display=Mock())
        window.bag_tracker.observe.return_value = None
        for _ in range(3):
            gui.WealthTrackerWindow._poll_reader(window, None)
        window.update_wealth_display.assert_called_once()
        self.assertEqual(f.saved(), {**f.initial, scope.V: 6})
        self.assertNotIn(scope.A, f.funding())
        _, window.report = display_refresh._wallet(None, f.root, True, 100)
        gui.WealthTrackerWindow._poll_reader(window, None)
        sample = ui_feed.read()
        self.assertEqual(sample["currency_partial"]["at"], datetime.fromisoformat(f.sync.audit["at"]).timestamp())
        self.assertEqual(sample["currency_partial"]["held"], 1)
        self.assertEqual(sample["last_read"], datetime.fromisoformat(original).timestamp())
        self.assertIsNone(sample["bag"])
        # Full recovery is quantity neutral. Keep the prior report to exercise the race.
        f.items[scope.ct.FIXED[scope.A]] = scope.stack(scope.A, f.initial[scope.A])
        reader.poll.return_value = f.read()
        for _ in range(3):
            gui.WealthTrackerWindow._poll_reader(window, None)
        sample = ui_feed.read()
        self.assertGreater(sample["last_read"], datetime.fromisoformat(original).timestamp())
        self.assertIsNone(ui.stash_update(sample, ui.currency_clocks(sample)[1]))
        self.assertFalse(f.sync.pending)

    @unittest.skipUnless(sys.platform == "win32", "Windows fonts")
    def test_wallet_keeps_both_clocks_and_price_warning_at_minimum_height(self):
        from PIL import ImageDraw
        import wallet_panel
        from wallet_feedback import partial_check

        t = 100000
        written, wallet, audit = visit(t)
        check = partial_check(audit, wallet, written=written, after=None)
        mark = dict(TotalDiv=2, TotalEx=400, missing=["x"],
                    CurrencyPartial=latest_partial([(written, wallet, audit)], 100, t + 1))
        view = wealth.WalletReport(wallet, iso(t), mark, None, None, None, None, ())
        for height in (wallet_panel.HEIGHT, wallet_panel.MIN_HEIGHT):
            with patch.object(ImageDraw.ImageDraw, "text", autospec=True) as draw:
                wallet_panel.render(view, height=height, full_stash=t - 30, check=check)
                shown = [c.args[2] for c in draw.call_args_list]
                self.assertIn("Partial " + datetime.fromtimestamp(t).strftime("%H:%M:%S"), shown)
                self.assertIn("Full " + datetime.fromtimestamp(t - 30).strftime("%H:%M:%S"), shown)
                self.assertTrue({"2 confirmed", "1 held", "1 unpriced"} <= set(shown))
                draw.reset_mock()
                wallet_panel.render(view, height=height, full_stash=t + 1)
                self.assertFalse(any(c.args[2].startswith("Partial") for c in draw.call_args_list))

    def test_uncertain_and_shared_icons_are_distinct(self):
        from wallet_feedback import checked_hold, hold_reason
        from wallet_panel import reader_caption

        warning = "Bag R2 C4 (Token · unverified unit)"
        partial = latest_partial([visit(120, warnings=[warning])], 100, 130)
        self.assertEqual(partial["detail"], "Bag R2 C4 · Icon uncertain · Token?")
        self.assertIn(partial["detail"], labels(dict(currency_partial=partial, bag_at=None, state="Watching")))
        self.assertIn("1 more", hold_reason([warning, "Extra 2 (unknown stack)"]))
        self.assertIn("Count unclear", hold_reason(["Tab (Regal Orb · count)"]))
        item = SimpleNamespace(bag_aliases=("Token",), unknown=(),
                               diagnostics=("Bag R2 C4 Token · shared quest artwork",))
        sync = SimpleNamespace(pending=True, matches=3, handled=item, audit=dict(warnings=[warning]))
        self.assertNotIn("Token", reader_caption("Partial · Token held", "Reading", sync, item, False))
        self.assertIsNone(checked_hold(sync, item, "Checked · 1 held"))
        sync.pending = False
        caption = "Checked · 1 held"
        note = checked_hold(sync, item, caption)
        feed = CurrencyFeed("test", buffer=bytearray(CurrencyFeed.SIZE))
        feed.publish(SimpleNamespace(mark=dict(SessionID="s")), caption, iso(125), tabs={"currency": iso(125)},
                     checked_note=note)
        shown = " ".join(labels(feed.read()))
        self.assertIn("Bag R2 C4 · Token · Shared quest icon · No action needed", shown)
        self.assertIn("1 excluded", shown)
        feed.publish(None, "Watching", iso(126))
        self.assertNotIn("checked_note", feed.read())

    def test_only_accepted_currency_visits_can_advance(self):
        good = visit(115)
        other = visit(120, source="ritual", coverage=dict(panel="ritual"))
        for failure in (visit(120, unidentified=True), visit(120, partial_edit=True),
                        visit(120, invalid=True), visit(120, coverage={}), visit(120, at=iso(130)),
                        visit(120, stash={}), visit(120, bag={}), visit(120, last_clear=iso(121)),
                        visit(120, blocked=None), (120, {}, None), other):
            with self.subTest(row=failure):
                self.assertIsNone(latest_partial([failure], 100, 125))
                self.assertEqual(latest_partial([good, failure], 100, 125)["at"], 115)
        self.assertIsNone(latest_partial([good], 116, 125))
        self.assertIsNone(latest_partial([good], 100, 115))
        full = visit(120, source="currency", coverage=dict(panel="currency"), warnings=[])
        self.assertIsNone(latest_partial([good, full], 100, 125))

    def test_newer_complete_checkpoint_wins_regardless_of_worker_order(self):
        earlier = latest_partial([visit(110)], 100, 130)
        later = latest_partial([visit(120)], 100, 130)
        board = md.Board(live={"id": "s"}, wallet=dict(recorded_tab={"currency": 105}))
        feed = dict(state="Partial · Regal held", session="s", bag_at=129, tabs={"ritual": iso(127)})
        for a, b in ((earlier, later), (later, earlier)):
            board.wallet["recorded_partial"] = a
            feed["currency_partial"] = b
            reading, _ = ui.currency_reading(feed, board, None)
            self.assertIn("Stash 10s · 2 confirmed · 1 held", labels(reading))
            self.assertIn("Bag 1s", labels(reading))
            for target in (feed["tabs"], board.wallet["recorded_tab"]):
                target["currency"] = iso(126) if target is feed["tabs"] else 126
                reading, _ = ui.currency_reading(feed, board, None)
                self.assertIn("Stash 4s", labels(reading))
                self.assertNotIn("Partial", " ".join(labels(reading)))
                target.pop("currency")
        sync = SimpleNamespace(last_read=iso(127), coverage=dict(panel="ritual",
                               views={"currency": {"at": iso(105)}}))
        self.assertEqual(full_currency(sync), 105)
        sync.coverage["panel"] = "currency"
        self.assertEqual(full_currency(sync), 127)

    def test_session_change_legacy_and_unknown_fields(self):
        feed = dict(session="old", currency_partial=latest_partial([visit(110)], 100, 125),
                    state="Partial · Regal held", bag_at=None)
        reading, _ = ui.currency_reading(feed, md.Board(live={"id": "new"}), None)
        self.assertNotIn("Partial", " ".join(labels(reading)))
        for optional in (None, {}, {"at": "invalid"}, dict(at=122, checked=0, held=1)):
            self.assertIsNone(ui.stash_update(dict(currency_partial=optional), {}))
        self.assertIn("Stash —", labels(dict(state="Watching", bag_at=None)))
