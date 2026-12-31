"""Synthetic paired readings, real review, wallet files and eligibility."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

import currency_tab as ct
import stack_review as review
import stash_coverage
from test_stack_guard import paint
import wealth

ITEM, OTHER = "Exalted Orb", "Vaal Orb"
SLOT = ct.BAG[1]


class StackReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reader = ct.Reader()
        cls.art = np.random.default_rng(14).integers(10, 170, (68, 68, 3), np.uint8)

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.file = self.root / "my_currency.json"
        self.file.write_text(json.dumps({ITEM: 7, OTHER: 1}))
        (self.root / "league.json").write_text('{"league":"Test","start_utc":"2025-01-01T00:00:00Z"}')
        self.sync = ct.BalanceSync(self.root)
        self.frame = np.full((1440, 2560, 3), 28, np.uint8)
        for box, ref in zip(ct.ANCHORS, self.reader.anchors):
            ct.crop(self.frame, box)[:] = ref
        self.tiles = {SLOT: paint(self.art, "12")}
        self.items = {ct.FIXED[ITEM]: (ITEM, 6, None, .99),
                      ct.FIXED[OTHER]: (OTHER, 4, None, .99),
                      SLOT: (ITEM, None, "digits", .99)}

    def pair(self):
        for (x, y), rgb in self.tiles.items():
            self.frame[y:y+68, x:x+68] = rgb

        def read_slot(tile, xy, fixed, *, bag):
            if xy in self.tiles:
                # Simulate a withheld result after ordinary segmentation.
                self.reader.read_count(tile, ITEM, panel="bag" if bag else "tab")
            return self.items.get(xy, (None, 0, None, None))

        with patch.object(self.reader, "read_slot", read_slot):
            return self.reader.from_image(self.frame)

    def visit(self):
        for _ in range(3):
            self.sync.observe(self.pair())
        return self.sync.stacks

    def test_repeat_different_stash_then_revoke_and_supersede(self):
        self.sync.observe(self.pair())
        self.assertIsNone(self.sync.stacks.view)
        labels = self.visit()
        old = labels.view
        stack, = old.stack_tiles
        self.assertEqual(stack.suggestion, 12)
        self.assertEqual(stack.rgb, self.tiles[SLOT].tobytes())
        self.assertEqual(old, replace(old, stack_tiles=()))
        saved = json.loads(self.file.read_bytes())
        self.assertEqual(saved, {ITEM: 7, OTHER: 4})
        ledger = wealth.ledger(self.root).read_bytes()
        self.sync.observe(None)  # the audit pauses polling
        self.assertFalse(labels.live)
        labels.confirm(old, stack, 12)
        self.assertEqual(labels.split(ITEM), (6, 12))
        self.assertEqual(wealth.ledger(self.root).read_bytes(), ledger)
        self.assertEqual(json.loads(self.file.read_bytes()), saved)
        self.assertNotIn(ITEM, stash_coverage.funding_counts(saved, stash_coverage.latest(self.root)))
        self.assertNotIn("rgb", labels.path.read_text())
        self.assertNotIn("stash", labels.path.read_text())
        self.assertLess(labels.path.stat().st_size, 512)

        self.sync = ct.BalanceSync(self.root)
        self.assertIsNone(self.sync.stacks.view)
        self.items[ct.FIXED[ITEM]] = (ITEM, 60, None, .99)
        self.items[ct.BAG[3]] = self.items.pop(SLOT)
        self.tiles[ct.BAG[3]] = self.tiles.pop(SLOT)
        labels = self.visit()
        self.assertEqual(labels.split(ITEM), (60, 12))
        self.assertIn("manual 72", self.sync.display_status("Reading"))
        with self.assertRaises(ValueError):
            labels.confirm(old, stack, 12)
        self.assertEqual(json.loads(self.file.read_bytes()), saved)
        labels.forget(stack.key)
        self.assertIsNone(labels.split(ITEM))
        self.sync = ct.BalanceSync(self.root)
        self.assertIsNone(self.visit().split(ITEM))
        self.items[ct.BAG[3]] = (ITEM, 9, None, .99)
        self.assertIsNone(self.visit().view)
        refreshed = json.loads(self.file.read_bytes())
        self.assertEqual(refreshed[ITEM], 69)
        self.assertEqual(stash_coverage.funding_counts(refreshed, self.sync.coverage)[ITEM], 69)
        self.sync.stacks.forget(stack.key)
        self.assertEqual(json.loads(self.file.read_bytes()), refreshed)

    def test_damaged_word_identity_context_and_changed_pixels(self):
        labels = self.visit()
        tile, = labels.view.stack_tiles
        labels.confirm(labels.view, tile, 12)
        for changed in (replace(tile, place="Tab"), replace(tile, layout=2),
                        replace(tile, name="Greater " + ITEM), replace(tile, place="Extra 3")):
            self.assertNotEqual(tile.key, changed.key)
        self.tiles[SLOT][64, 2] ^= 1
        self.assertFalse(self.visit().counts)
        self.tiles[SLOT] = paint(self.art, "14")
        self.assertFalse(self.visit().counts)
        self.tiles[SLOT][:26, 16:] = 30
        partial, = self.visit().view.stack_tiles
        self.assertIsNone(partial.suggestion)
        self.assertFalse(labels.counts)
        labels.confirm(labels.view, partial, 14)
        self.assertNotIn(partial.key, labels.labels)
        self.tiles[SLOT] = paint(self.art, "12")
        self.tiles[SLOT][46:60, 59:62] = 255  # partial Roman numeral
        self.assertIsNone(self.visit().view)
        self.tiles[SLOT] = paint(self.art, "12")
        for result in [(ITEM, None, "digits", .81), (None, None, "icon", .96),
                       (ITEM, 12, "highlighted", .84), (ITEM, None, "obscured", None)]:
            self.items[SLOT] = result
            self.assertIsNone(self.visit().view)

    def test_local_correction_is_not_a_reusable_conflicting_read(self):
        labels = self.visit()
        tile, = labels.view.stack_tiles
        for n in (0, True, 1.1, tile.limit + 1, None):
            with self.assertRaises(ValueError):
                labels.confirm(labels.view, tile, n)
        labels.confirm(labels.view, tile, 12)
        labels.confirm(labels.view, tile, 11)
        self.assertEqual(labels.split(ITEM), (6, 11))
        self.assertFalse(labels.labels)
        self.sync.observe(None)
        self.assertIsNone(self.visit().split(ITEM))

    def test_mixed_partial_and_hidden_stacks(self):
        self.tiles[ct.BAG[2]] = paint(self.art, "14")
        self.items[ct.BAG[2]] = self.items[SLOT]
        labels = self.visit()
        a, b = labels.view.stack_tiles
        labels.confirm(labels.view, a, 12)
        self.assertIsNone(labels.split(ITEM))
        labels.confirm(labels.view, b, 14)
        self.assertEqual(labels.split(ITEM), (6, 26))
        self.items[ct.FLEX[0]] = (None, None, "icon", .41)
        self.assertIsNone(self.visit().split(ITEM))
        self.assertEqual(len(labels.counts), 2)
        self.items[ct.FLEX[0]] = (OTHER, None, "digits", .95)
        self.assertEqual(self.visit().split(ITEM), (6, 26))
        self.assertEqual(json.loads(self.file.read_bytes()), {ITEM: 7, OTHER: 4})

    def test_optional_failure_does_not_interrupt_siblings_or_remember_digits(self):
        with patch.object(review, "_suggest", side_effect=RuntimeError):
            labels = self.visit()
        tile, = labels.view.stack_tiles
        self.assertIsNone(tile.suggestion)
        self.assertEqual(json.loads(self.file.read_bytes())[OTHER], 4)
        labels.confirm(labels.view, tile, 12)
        self.assertFalse(labels.labels)
        self.assertFalse(labels.path.exists())

    def test_ui_actions_confirm_current_tile_only(self):
        from unittest.mock import MagicMock
        from stack_review_ui import StackPanel
        labels = self.visit()
        original = wealth.ledger(self.root).read_bytes()
        panel = MagicMock(spec=StackPanel)
        panel.amount = MagicMock()
        panel.feedback = MagicMock()
        panel.reviews = labels
        panel.view = labels.view
        panel.tile, = labels.view.stack_tiles
        for text in ("", "-1", "0", "15.0", "1e1", "10000000000"):
            panel.amount.get.return_value = text
            StackPanel.confirm(panel)
            self.assertFalse(labels.counts)
        panel.amount.get.return_value = "12"
        StackPanel.confirm(panel)
        self.assertEqual(labels.split(ITEM), (6, 12))
        StackPanel.forget(panel)
        self.assertFalse(labels.counts)
        self.assertEqual(wealth.ledger(self.root).read_bytes(), original)

    def test_bound_and_after_interruption(self):
        with patch.object(review, "LIMIT", 2):
            for text in ("12", "14", "16"):
                self.tiles[SLOT] = paint(self.art, text)
                labels = self.visit()
                tile, = labels.view.stack_tiles
                self.assertEqual(tile.suggestion, int(text))
                labels.confirm(labels.view, tile, int(text))
            reopened = review.Reviews(self.root)
            self.assertEqual([r["count"] for r in reopened.labels.values()], [14, 16])
            self.sync.observe(None)
            self.assertFalse(labels.live)
            self.items[ct.BAG[3]] = (None, None, "obscured", None)
            self.assertIsNone(self.visit().split(ITEM))

    def test_auto_off_and_local_io_failure(self):
        self.sync.automatic = False
        original = self.file.read_bytes()
        labels = self.visit()
        tile, = labels.view.stack_tiles
        with patch.object(review.os, "replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                labels.confirm(labels.view, tile, 12)
        self.assertFalse(labels.labels or labels.counts)
        labels.confirm(labels.view, tile, 12)
        self.sync.observe(None)
        self.assertIsNone(self.visit().split(ITEM))
        self.assertEqual(self.file.read_bytes(), original)
        labels.path.write_text("{")
        self.sync = ct.BalanceSync(self.root)
        self.assertTrue(self.sync.stacks.error)
        self.assertIsNone(self.visit().split(ITEM))
        self.assertEqual(json.loads(self.file.read_bytes())[OTHER], 4)
        self.assertEqual(labels.path.read_text(), "{")


if __name__ == "__main__":
    unittest.main()
