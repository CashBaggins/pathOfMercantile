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
from wallet_feedback import partial_check
import wallet_panel
from wealth import HistoryEntry, WalletReport


AT = "2026-01-01T21:00:00+00:00"
CLEAR = "2026-01-01T20:00:00+00:00"
A, B, C = "Orb of Alchemy", "Chaos Orb", "Regal Orb"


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

    def test_minima_are_separate_never_input_or_income(self):
        before = deepcopy((self.audit, self.saved))
        for _ in range(4):
            check = partial_check(self.audit, self.saved)
            self.assertEqual(check.summary, "0 confirmed · 3 blocked")
            self.assertEqual(check.reason, "Extra 7 · unknown item")
            self.assertEqual(check.examples, ((A, "Stash", 10, 6), (B, "Stash", 13, 11)))
            self.assertEqual(check.cells(B), ("≥13", "≥5", None))
            self.assertEqual(check.cells(C), (None, None, None))
            self.assertEqual(check.cells("Unseen"), (None, "≥1", None))
            self.assertEqual(list(audit_rows(self.saved, self.audit)),
                             [(n, None, None, None, None, q) for n, q in self.saved.items()])
        self.assertEqual(before, (self.audit, self.saved))
        recovered = dict(source="currency", at=AT, warnings=[], before=self.saved,
                         stash={A: 10, B: 18, C: 0}, bag={A: 0, B: 0, C: 0})
        self.assertIsNone(partial_check(recovered, recovered["stash"]))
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

    def test_audit_widgets_keep_only_saved_edit_defaults(self):
        sync = SimpleNamespace(folder=Path("."), automatic=True, audit=self.audit,
                               coverage=self.audit["coverage"], pending=True, last_read=CLEAR)
        # Stub the Tk boundary, including the window constructor. No screen or files.
        window = object.__new__(AuditWindow)
        for name in ("title", "configure", "attributes", "resizable", "geometry",
                     "update_idletasks", "destroy", "bind"):
            setattr(window, name, MagicMock())
        window.winfo_reqheight = lambda: 200
        with (patch("tkinter.Toplevel.__init__", return_value=None),
              patch("balance_audit.tk") as tk, patch("balance_audit.read_json", return_value=self.saved)):
            AuditWindow.__init__(window, None, sync, None, (0, 0, 1800, 940), missing=["Unpriced"])
            inserted = [c.args[1] for c in tk.Entry.return_value.insert.call_args_list]
            labels = [c.kwargs["text"] for c in tk.Label.call_args_list]
            self.assertEqual(inserted, ["6", "11", "0"])
            self.assertIn("≥10", labels)
            self.assertIn("≥5", labels)
            self.assertIn("Unseen", labels)
            self.assertIn("No price   Unpriced", labels)

    def test_known_failure_preserves_verified_sibling_and_explicit_zero(self):
        a = self.audit
        a.update(warnings=["Bag R2 C3 (Chaos Orb)"], unidentified=False, blocked=[B],
                 stash={A: 4, C: 0}, bag={A: 2, C: 0}, visible=dict(stash={A: 4}, bag={A: 2}))
        a["coverage"].update(unresolved={B: CLEAR}, confirmed=[A, C])
        check = partial_check(a, self.saved)
        self.assertEqual(check.summary, "2 confirmed · 1 blocked")
        self.assertEqual(check.cells(C), (0, 0, 0))
        self.assertEqual(check.cells(A), (4, 2, 6))
        self.assertEqual(check.cells(B), (None, None, None))
        self.assertFalse(check.examples)
        a["coverage"]["deferred"] = [A]
        self.assertEqual(partial_check(a, self.saved).cells(A), ("≥4", "≥2", None))

    def test_no_reuse_across_visits_edits_or_corrupt_rows(self):
        for fields in (dict(at=CLEAR), dict(partial_edit=True), dict(invalid=True), dict(coverage={}),
                       dict(source="ritual"), dict(at=None)):
            self.assertIsNone(partial_check({**self.audit, **fields}, self.saved))
        self.audit["visible"] = dict(stash={A: 0, B: -2, C: True}, bag={A: "9", B: 13})
        check = partial_check(self.audit, self.saved)
        self.assertEqual(check.visible, {B: (None, 13)})
        self.assertEqual(check.examples, ((B, "Bag", 13, 11),))
        self.assertFalse(partial_check(self.audit, {B: 8}).examples)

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
        self.assertIn("Scan  —", clocks[1])
        self.assertEqual(observation_clocks(scope, AT, bag.timestamp(), AT, "bad"), refreshed)
        self.assertIn("Bag  —", observation_clocks({}, None, None, None, None)[0])

    @unittest.skipUnless(sys.platform == "win32", "Windows fonts")
    def test_price_gap_and_hold_independent_scroll_reaches_last_row(self):
        history = tuple(HistoryEntry(AT, str(i), 1, 2, 1, 2, False, False) for i in range(9))
        mark = {"TotalDiv": 5, "TotalEx": 500, "missing": []}
        view = WalletReport(self.saved, CLEAR, mark, None, CLEAR, None, None, history)
        check = partial_check(self.audit, self.saved)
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
