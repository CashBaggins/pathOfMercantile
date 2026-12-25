"""Human review uses a real paired scan with synthetic, in-memory slot results."""
import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

import currency_tab as ct
import inventory_value
import stash_coverage
import wallet_review
import wealth


ITEM, READ, HIDDEN = "Orb of Alchemy", "Exalted Orb", "Omen of Amelioration"
HELD = (ITEM, None, "digits", .99)


class Review(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reader = ct.Reader()

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.wallet = self.folder/"my_currency.json"
        self.saved = {ITEM: 7, READ: 4, HIDDEN: 9, "Unseen": 13}
        self.wallet.write_text(json.dumps(self.saved))
        (self.folder/"league.json").write_text('{"league":"Test","start_utc":"2025-01-01T00:00:00Z"}')
        self.sync = ct.BalanceSync(self.folder)
        self.slots = {ct.FIXED[ITEM]: HELD, ct.FIXED[READ]: (READ, 12, None, .99)}

    def read(self):
        def fake(tile, xy, fixed, *, bag):
            return self.slots.get(xy, (None, 0, None, None))
        frame = np.zeros((1440, 2560, 3), np.uint8)
        ct.crop(frame, ct.ANCHORS[4])[:] = self.reader.anchors[4]
        with patch.object(self.reader, "read_slot", side_effect=fake):
            return self.reader._scan(ct.crop(frame, ct.PACK), ct.crop(frame, ct.TAB))

    def repeat(self):
        reading = self.read()
        for _ in range(3):
            self.sync.observe(reading)
        return reading

    def test_one_entry_carries_current_and_retains_hidden_until_clear(self):
        self.sync.last_read = "2026-01-01T00:00:00+00:00"
        old = self.sync.last_read
        reading = self.repeat()
        audit = self.sync.audit
        self.assertTrue(self.sync.pending)
        self.assertNotIn(ITEM, audit["stash"])
        self.assertEqual(wallet_review.fields(self.saved, audit), {ITEM: None, READ: 12})
        self.assertFalse(self.sync.observe(None))  # Paused by the audit window
        self.assertTrue(self.sync.save_partial_review(self.saved, audit, {ITEM: 6, READ: 12}))
        updated = {**self.saved, ITEM: 6, READ: 12}
        self.assertEqual(json.loads(self.wallet.read_bytes()), updated)
        self.assertEqual(self.sync.last_read, old)
        self.assertIsNone(inventory_value.paired(self.sync.audit, updated))
        for _ in range(5):
            self.assertFalse(self.sync.observe(reading))
        self.assertTrue(self.sync.pending)
        self.assertIsNone(self.sync.checked)
        with self.assertRaises(ValueError):
            self.sync.save_partial_review(self.saved, audit, {ITEM: 6, READ: 12})
        with wealth.ledger(self.folder).open(encoding="utf-8-sig") as f:
            self.assertEqual([x["Event"] for x in csv.DictReader(f)], ["Edit"])
        self.sync = ct.BalanceSync(self.folder)
        self.assertEqual(self.sync.last_read, old)
        self.assertEqual(stash_coverage.latest(self.folder), self.sync.coverage)
        self.assertEqual(stash_coverage.funding_counts(updated, self.sync.coverage),
                         {HIDDEN: 9, "Unseen": 13})
        self.slots[ct.FIXED[ITEM]] = (ITEM, 6, None, .99)
        self.repeat()
        self.assertFalse(self.sync.pending)
        self.assertIsNotNone(self.sync.checked)
        self.assertNotEqual(self.sync.last_read, old)
        self.assertNotIn(READ, self.sync.coverage["deferred"])
        self.assertEqual(json.loads(self.wallet.read_bytes()), updated)

    def test_audit_window_requires_only_the_failed_field(self):
        import balance_audit as ui

        self.repeat()
        parent = MagicMock()
        form = MagicMock(spec=ui.AuditWindow)
        button = MagicMock()
        entry = MagicMock()
        entry.return_value.get.return_value = "8"
        form.winfo_reqheight.return_value = 100
        with (patch.object(ui.tk.Toplevel, "__init__", return_value=None),
              patch.multiple(ui.tk, Label=MagicMock(), Button=button, Entry=entry, Canvas=MagicMock(),
                             Frame=MagicMock(), BooleanVar=MagicMock(), Checkbutton=MagicMock(),
                             Scrollbar=MagicMock()), patch.object(ui.messagebox, "showerror") as error):
            ui.AuditWindow.__init__(form, parent, self.sync, MagicMock(), (0, 0, 1920, 1080))
            self.assertEqual(entry.call_count, 1)
            entry.return_value.insert.assert_not_called()
            calls = {c.kwargs["text"]: c.kwargs["command"] for c in button.call_args_list}
            calls["Close"]()
            self.assertEqual(json.loads(self.wallet.read_bytes()), self.saved)
            ui.AuditWindow.__init__(form, parent, self.sync, MagicMock(), (0, 0, 1920, 1080))
            button.call_args_list[-2].kwargs["command"]()
            error.assert_not_called()
        self.assertEqual(json.loads(self.wallet.read_bytes()), {**self.saved, ITEM: 8, READ: 12})

    def test_no_entry_on_cancel_or_review_only(self):
        self.sync.automatic = False
        self.repeat()
        audit = self.sync.audit
        self.assertTrue(wallet_review.current(audit, self.saved))
        self.sync.observe(None)
        self.repeat()
        self.assertEqual(json.loads(self.wallet.read_bytes()), self.saved)
        self.assertFalse(wealth.ledger(self.folder).exists())
        self.assertTrue(self.sync.pending)
        for values in ({ITEM: 0, READ: 12}, {ITEM: 5, READ: 10}, {ITEM: 8},
                       {ITEM: True, READ: 12}, {ITEM: 5, READ: 12, HIDDEN: 1}):
            with self.assertRaises(ValueError):
                self.sync.save_partial_review(self.saved, audit, values)
        self.slots[ct.FIXED[ITEM]] = (ITEM, 5, None, .99)
        self.repeat()
        self.assertTrue(self.sync.pending)
        self.assertFalse(self.sync.audit["warnings"])
        self.assertEqual(json.loads(self.wallet.read_bytes()), self.saved)

    def test_bag_questions_require_explicit_attestation(self):
        self.slots[ct.BAG[11]] = (None, None, None, .45)
        self.repeat()
        audit = self.sync.audit
        self.assertEqual(audit["review"]["verify"], ["R1 C12"])
        with self.assertRaises(ValueError):
            self.sync.save_partial_review(self.saved, audit, {ITEM: 6, READ: 12})
        self.assertTrue(self.sync.save_partial_review(self.saved, audit, {ITEM: 6, READ: 12}, True))

    def test_unresolved_dependencies_do_not_become_totals(self):
        self.sync.coverage = dict(portable=[READ])
        self.repeat()
        self.assertEqual(wallet_review.fields(self.saved, self.sync.audit), {ITEM: None})
        self.sync.coverage = {}
        self.slots[ct.BAG[1]] = (READ, 2, None, .99)
        self.repeat()
        self.assertEqual(wallet_review.fields(self.saved, self.sync.audit), {ITEM: None})
        for decision in ((ITEM, 1, None, .99), (None, None, "obscured", None),
                         (None, None, "unverified vacancy", None), (READ, None, "digits", .99)):
            self.slots[ct.BAG[1]] = decision
            self.repeat()
            self.assertNotIn("review", self.sync.audit)
        self.slots.pop(ct.BAG[1])
        self.slots[ct.FIXED[ITEM]] = (ITEM, None, "icon", .96)
        self.repeat()
        self.assertNotIn("review", self.sync.audit)
        self.assertEqual(json.loads(self.wallet.read_bytes()), self.saved)

    def test_reject_stale_form_and_changed_wallet(self):
        self.repeat()
        audit = self.sync.audit
        self.slots[ct.FIXED[READ]] = (READ, 13, None, .99)
        self.sync.observe(self.read())
        with self.assertRaises(ValueError):
            self.sync.save_partial_review(self.saved, audit, {ITEM: 6, READ: 12})
        self.repeat()
        self.wallet.write_text(json.dumps({**self.saved, READ: 45}))
        with self.assertRaises(ValueError):
            self.sync.save_partial_review(self.saved, self.sync.audit, {ITEM: 6, READ: 13})
        self.assertEqual(json.loads(self.wallet.read_bytes())[READ], 45)
