"""Offline held-visit presentation. Synthetic receipts only, no desktop access."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timezone
import sys
import unittest
from unittest.mock import MagicMock, patch

from PIL import ImageChops

from balance_audit import AuditWindow, audit_rows, observation_clocks
from wallet_feedback import current_check, partial_check, quote_source, quoted_labels
import wallet_scope
import wallet_panel
from wealth import HistoryEntry, Market, WalletReport


AT = "2026-01-01T21:00:00+00:00"
CLEAR = "2026-01-01T20:00:00+00:00"
A, B, C = "Orb of Alchemy", "Chaos Orb", "Regal Orb"


def historical(audit, saved):
    return partial_check(audit, saved, written=AT, after=None)


with_minimums = unittest.skipUnless(hasattr(wallet_scope, "visible_minimums"), "Wallet companion required")


class PartialFeedback(unittest.TestCase):
    def setUp(self):
        self.saved = {A: 6, B: 11, C: 0}
        self.audit = dict(source="currency_partial", at=AT, last_clear=CLEAR,
                          warnings=["Extra 7 (unknown stack)"], before=self.saved.copy(),
                          visible=dict(stash={A: 10, B: 13}, bag={B: 5, "Unseen": 1}),
                          unidentified=True, stash={}, bag={}, blocked=[A, B, C],
                          coverage=dict(panel="currency_partial", partial_at=AT, confirmed=[],
                                        views={"currency": {"at": CLEAR, "stacks": {}}},
                                        unresolved={A: CLEAR, B: CLEAR}))

        self.sync = SimpleNamespace(audit=self.audit, coverage=self.audit["coverage"],
                                    pending=True, last_read=CLEAR, folder=Path("."), automatic=True)
        self.visit = (datetime.fromisoformat(AT).timestamp(), {A: 6, B: 11}, self.audit)
        self.view = WalletReport(self.saved, CLEAR, dict(SessionStart=CLEAR, rates={B: .1}),
                                 None, CLEAR, None, None, (), (self.visit,))

    @with_minimums
    def test_minima_are_separate_never_input_or_income(self):
        before = deepcopy((self.audit, self.saved))
        for _ in range(4):
            check = historical(self.audit, self.saved)
            self.assertEqual(check.summary, "0 confirmed · 3 blocked")
            self.assertEqual(check.reason, "Extra 7 · unknown item")
            self.assertEqual(check.examples, ((A, "Stash", 10, 6), (B, "Seen", 18, 11)))
            self.assertEqual(check.cells(B), (13, 5, "≥18"))
            self.assertEqual(check.cells(C), (None, None, None))
            self.assertEqual(check.cells("Unseen"), (None, 1, "≥1"))
            self.assertEqual(list(audit_rows(self.saved, self.audit)),
                             [(n, None, None, None, None, q) for n, q in self.saved.items()])
        self.assertEqual(before, (self.audit, self.saved))
        recovered = dict(source="currency", at=AT, warnings=[], before=self.saved,
                         stash={A: 10, B: 18, C: 0}, bag={A: 0, B: 0, C: 0})
        self.assertIsNone(historical(recovered, recovered["stash"]))
        self.assertEqual(list(audit_rows(recovered["stash"], recovered))[1], (B, 18, 0, 18, 11, 18))

    @unittest.skipUnless(sys.platform == "win32", "Windows desktop loop")
    def test_same_warning_new_receipt_refreshes_once_without_another_poll(self):
        import gui

        sync = SimpleNamespace(last_read=CLEAR, pending=True, matches=0, audit=self.audit,
                               observe=MagicMock(return_value=False), display_status=lambda _: "Check Extra 7")
        ui = SimpleNamespace(sync=sync, audit_window=None, source=MagicMock(status="Watching"),
                             bag_tracker=MagicMock(), report=True, redraw=MagicMock(), currency_feed=None)
        ui.source.poll.return_value = ui.bag_tracker.observe.return_value = None
        gui.WealthTrackerWindow._poll_reader(ui, None)
        ui.redraw.reset_mock()
        gui.WealthTrackerWindow._poll_reader(ui, None)
        ui.redraw.assert_not_called()
        later = deepcopy(self.audit)
        later["at"] = later["coverage"]["partial_at"] = "2026-01-01T21:05:00+00:00"
        sync.observe.side_effect = lambda _: setattr(sync, "audit", later)
        gui.WealthTrackerWindow._poll_reader(ui, None)
        ui.redraw.assert_called_once()
        self.assertEqual(ui.source.poll.call_count, 3)
        self.assertEqual(sync.last_read, CLEAR)

    @unittest.skipUnless(sys.platform == "win32", "Windows desktop loop")
    def test_unchanged_partial_receipt_refreshes_at_publication_not_every_tick(self):
        import gui

        sync = SimpleNamespace(last_read=CLEAR, pending=True, matches=3, audit=self.audit,
                               partial_saved=(self.saved, self.saved), observe=lambda _: False,
                               display_status=lambda _: "Check Extra 7")
        ui = SimpleNamespace(sync=sync, audit_window=None, source=MagicMock(status="Reading"),
                             reader_status="", bag_tracker=MagicMock(), report=True,
                             update_wealth_display=MagicMock(), redraw=MagicMock(), currency_feed=None)
        gui.WealthTrackerWindow._poll_reader(ui, None)
        sync.matches = 4
        sync.partial_saved = None
        gui.WealthTrackerWindow._poll_reader(ui, None)
        ui.update_wealth_display.assert_called_once()

    @with_minimums
    def test_audit_widgets_keep_only_saved_edit_defaults(self):
        self.view.mark["missing"] = [A]
        self.sync.coverage["deferred"] = [A]
        # Stub the Tk boundary, including the window constructor. No screen or files.
        window = object.__new__(AuditWindow)
        for name in ("title", "configure", "attributes", "resizable", "geometry",
                     "update_idletasks", "destroy", "bind"):
            setattr(window, name, MagicMock())
        window.winfo_reqheight = lambda: 200
        with (patch("tkinter.Toplevel.__init__", return_value=None),
              patch("balance_audit.tk") as tk, patch("balance_audit.read_json", return_value=self.saved)):
            AuditWindow.__init__(window, None, self.sync, None, (0, 0, 1800, 940), report=self.view)
            inserted = [c.args[1] for c in tk.Entry.return_value.insert.call_args_list]
            labels = [c.kwargs["text"] for c in tk.Label.call_args_list]
            self.assertEqual(inserted, ["6", "11", "0"])
            self.assertIn("≥10", labels)
            self.assertIn("≥18", labels)
            self.assertIn("Eligible", labels)
            self.assertIn("Held", labels)
            self.assertIn("Feed", labels)
            self.assertIn("Missing", labels)
            self.assertIn("Unseen", labels)
            self.assertIn("No price   " + A, labels)

    def test_known_failure_preserves_verified_sibling_and_explicit_zero(self):
        a = self.audit
        a.update(warnings=["Bag R2 C3 (Chaos Orb)"], unidentified=False, blocked=[B],
                 stash={A: 4, C: 0}, bag={A: 2, C: 0}, visible=dict(stash={A: 4}, bag={A: 2}))
        a["coverage"].update(unresolved={B: CLEAR}, confirmed=[A, C])
        check = historical(a, self.saved)
        self.assertEqual(check.summary, "2 confirmed · 1 blocked")
        self.assertEqual(check.cells(C), (0, 0, 0))
        self.assertEqual(check.cells(A), (4, 2, 6))
        self.assertEqual(check.cells(B), (None, None, None))
        self.assertFalse(check.examples)
        a["coverage"]["deferred"] = [A]
        self.assertEqual(historical(a, self.saved).cells(A), (None, None, None))

    def test_no_reuse_across_visits_edits_or_corrupt_rows(self):
        for fields in (dict(at=CLEAR), dict(partial_edit=True), dict(invalid=True), dict(coverage={}),
                       dict(source="ritual"), dict(at=None)):
            self.assertIsNone(historical({**self.audit, **fields}, self.saved))
        self.audit["visible"] = dict(stash={A: 0, B: -2, C: True}, bag={A: "9", B: 13})
        check = historical(self.audit, self.saved)
        self.assertEqual(check.visible, {})
        self.assertFalse(check.examples)
        self.audit["visible"] = dict(stash={}, bag={B: 13})
        self.assertFalse(historical(self.audit, {B: 8}).examples)

    @with_minimums
    def test_same_frame_subtotals_together_exceed_saved_without_both_doing_so(self):
        self.audit["visible"] = dict(stash={A: 4, B: 10}, bag={A: 3, B: 1})
        with patch.object(wallet_scope, "visible_minimums", wraps=wallet_scope.visible_minimums) as shared:
            check = current_check(self.sync, self.view, None)
        shared.assert_called_once_with(self.audit, written=self.visit[0],
                                       after=datetime.fromisoformat(CLEAR).timestamp())
        self.assertEqual(check.examples, ((A, "Seen", 7, 6),))
        self.assertEqual(check.cells(B), (10, 1, "≥11"))
        self.assertEqual(check.cells(A), (4, 3, "≥7"))
        self.audit["coverage"].update(manual=[A], bag_aliases=[B])
        self.assertFalse(current_check(self.sync, self.view, None).visible)

    @with_minimums
    def test_refresh_keeps_same_minimum_and_original_comparison_after_review_rebase(self):
        from dataclasses import replace
        persisted = deepcopy(self.audit)
        persisted["before"][C] = 5
        self.audit["before"] = self.saved
        report = replace(self.view, receipts=((*self.visit[:2], persisted),))
        check = current_check(self.sync, report, None)
        self.assertEqual(check.before[C], 5)
        refreshed = replace(report, reference_stamp=AT, mark={**report.mark, "rates": {}})
        self.assertEqual(current_check(self.sync, refreshed, None), check)
        self.assertEqual(quote_source(refreshed, B), "Missing")
        self.sync.last_read = AT
        self.assertIsNone(current_check(self.sync, refreshed, None))

    @with_minimums
    def test_held_page_checkpoint_uses_only_this_visit_and_its_confirmation_clock(self):
        from dataclasses import replace
        later = "2026-01-01T21:03:00+00:00"
        written = "2026-01-01T21:03:01+00:00"
        panel = {"at": later, "stacks": {A: 3}, "bag": {A: 1}}
        scope = {"panel": "essence", "held": [A], "confirmed": [], "views": {
            "essence": panel, "currency": {"at": AT, "stacks": {A: 6}}}}
        self.sync.pending = False
        self.sync.audit = None
        self.sync.coverage = scope
        self.sync.last_read = written
        # Fixture for Wallet's additive clear-page interface. An old reader
        # returning no minima leaves the default audit intact.
        with patch.object(wallet_scope, "visible_minimums", return_value={}) as shared:
            self.assertIsNone(current_check(self.sync, self.view, None, pages=True))
            shared.assert_called_once_with(dict(at=later, source="essence", coverage=scope),
                                          written=written, after=self.visit[0])
            shared.return_value = {A: wallet_scope.VisibleMinimum(later, 3, 1)}
            check = current_check(self.sync, self.view, None, pages=True)
            self.assertEqual(check.cells(A), (3, 1, "≥4"))
            self.assertEqual(check.cells(B), (None, None, None))
            self.assertEqual(check.summary, "1 observed minimum")
            self.assertIsNone(current_check(self.sync, self.view, None))
            edited = replace(self.view, receipts=(self.visit, (self.visit[0]+185, self.visit[1], None)))
            self.assertIsNone(current_check(self.sync, edited, None, pages=True))
            self.sync.last_read = AT
            self.assertIsNone(current_check(self.sync, self.view, None, pages=True))

    def test_latest_visit_excludes_repeated_and_delayed_evidence_and_other_sessions(self):
        from dataclasses import replace
        t, wallet, audit = self.visit
        def check(*receipts):
            return current_check(self.sync, replace(self.view, receipts=receipts), None)
        self.assertIsNotNone(check((t+1, wallet, {"at": t-1}), (t+2, wallet, audit)))
        self.assertIsNone(check((t-1, wallet, audit)))
        self.assertIsNone(check(self.visit, self.visit))
        self.assertIsNone(check((t+5, wallet, {"at": t+2}), (t+6, wallet, audit)))
        self.assertIsNone(check((t+1, wallet, None), (t+2, wallet, audit)))
        self.assertIsNone(check(self.visit, (t+1, wallet, None)))
        self.assertIsNone(check(self.visit, (t+1, wallet, dict(source="ritual", at=t+1))))
        self.assertIsNone(check((t, {A: 7, B: 11}, audit)))
        self.view.mark["SessionStart"] = t+1
        self.assertIsNone(check(self.visit))
        self.view.mark.clear()
        self.assertIsNone(current_check(self.sync, self.view, t+1))
        self.assertIsNotNone(current_check(self.sync, self.view, t-1))
        self.sync.pending = False
        self.assertIsNone(current_check(self.sync, self.view, t-1))

    def test_prices_match_report_sources_independently_of_ownership(self):
        from dataclasses import replace
        self.assertIsNone(quote_source(None, B))
        self.assertEqual(quote_source(self.view, B), "Feed")
        for v in (0, True, -1, float("nan")):
            self.view.mark["rates"][A] = v
            self.assertEqual(quote_source(self.view, A), "Missing")
        for name in ("Scan", "Replay"):
            market = Market(name, 1, AT, {B: 0.1})
            self.assertEqual(quote_source(replace(self.view, market=market), B), name)
        keys = ["Omen of the Hunt", "Omen of Corruption", "Diluted Liquid Guilt",
                "Greater Essence of the Mind", "Cat Idol", "Greater Mind Rune", "Soul Core of Vizoma"]
        self.view.mark["rates"].update({k: 0.02 for k in keys[::2]})
        with patch("stack_marks.LIMITS", dict.fromkeys(keys, 10)):
            self.assertEqual(quoted_labels(self.view),
                             {"Omens": (1, 2), "Liquids": (1, 1), "Idols": (1, 1),
                              "Cores": (1, 1), "Essences": (0, 1), "Runes": (0, 1)})
        self.assertEqual(self.saved, {A: 6, B: 11, C: 0})

    def test_independent_local_clocks_keep_last_clear_currency(self):
        scope = self.audit["coverage"]
        scope["views"]["ritual"] = {"at": AT}
        bag = datetime(2026, 1, 1, 20, 30, tzinfo=timezone.utc)
        clocks = observation_clocks(scope, AT, bag.timestamp(), CLEAR, None)
        self.assertIn(bag.astimezone().strftime("%H:%M:%S"), clocks[0])
        self.assertIn(datetime.fromisoformat(CLEAR).astimezone().strftime("%H:%M:%S"), clocks[0])
        self.assertIn(datetime.fromisoformat(AT).astimezone().strftime("%H:%M:%S"), clocks[2])
        refreshed = observation_clocks(scope, AT, bag.timestamp(), AT, None)
        self.assertEqual(clocks[0], refreshed[0])
        self.assertNotEqual(clocks[1], refreshed[1])
        self.assertIn("Scan logged  —", clocks[1])
        self.assertEqual(observation_clocks(scope, AT, bag.timestamp(), AT, "bad"), refreshed)
        self.assertIn("Bag  —", observation_clocks({}, None, None, None, None)[0])

    @with_minimums
    @unittest.skipUnless(sys.platform == "win32", "Windows fonts")
    def test_price_gap_and_hold_independent_scroll_reaches_last_row(self):
        history = tuple(HistoryEntry(AT, str(i), 1, 2, 1, 2, False, False) for i in range(9))
        mark = {"TotalDiv": 5, "TotalEx": 500, "missing": []}
        view = WalletReport(self.saved, CLEAR, mark, None, CLEAR, None, None, history)
        check = historical(self.audit, self.saved)
        original = wallet_panel.render(view, check=check)
        mark["missing"] = [A]
        changed = wallet_panel.render(view, check=check)
        price_diff = ImageChops.difference(original, changed).getbbox()
        self.assertGreaterEqual(price_diff[0], 510)
        self.assertLessEqual(price_diff[2], 641)
        clean = wallet_panel.render(view)
        self.assertIsNotNone(ImageChops.difference(changed, clean).crop((28, 84, 772, 117)).getbbox())
        for h in (wallet_panel.HEIGHT, wallet_panel.MIN_HEIGHT):
            available = h - wallet_panel.detail_height(check, h)
            start, end = wallet_panel.history_range(len(history), 99, available)
            self.assertEqual((start, end), (5 if h == wallet_panel.HEIGHT else 8, 9))
            image = wallet_panel.render(view, check=check, first=start, height=h)
            self.assertEqual(image.size, (800, h))
