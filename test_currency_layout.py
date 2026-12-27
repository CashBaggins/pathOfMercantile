"""Synthetic native slot frames and offline controls. No game or wallet access."""
from hashlib import blake2b
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image

from capture_evidence import Evidence, LAYOUT_LIMIT
import currency_layout as layout
import currency_tab as ct
import stash_coverage


def borders(frame, shade=195):
    for left, t, r, b in layout.RIMS:
        for offset, ink in enumerate((60, shade, 70, 5), -1):
            cv2.rectangle(
                frame,
                (left + offset, t + offset),
                (r - offset, b - offset),
                (ink,) * 3,
                1,
            )


class LayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reader = ct.Reader()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "live" / "capture-evidence" / "currency-layout"
        self.enterContext(patch.dict(os.environ, POM_CAPTURE_EVIDENCE="1"))
        self.frame = np.full((1440, 2560, 3), 28, dtype=np.uint8)
        for i in (0, 3, 4):
            ct.crop(self.frame, ct.ANCHORS[i])[:] = self.reader.anchors[i]
        borders(self.frame)
        # Only an explicitly reviewed empty core may count as zero.
        clear = blake2b(bytes([28]) * (60 * 60 * 3), digest_size=16).hexdigest()
        self.enterContext(
            patch.dict(
                ct.VACANCIES,
                bag=[clear],
                flex=[clear],
                fixed=dict.fromkeys({**ct.FIXED, **ct.TIER_SLOTS}, clear),
            )
        )
        self.tab = ct.crop(self.frame, ct.TAB)
        self.pack = ct.crop(self.frame, ct.PACK)
        self.stack(ct.FIXED["Divine Orb"], "Divine Orb", "13")

    def stack(self, pos, item, text):
        x, y = pos
        self.frame[y + 26 : y + 61, x + 8 : x + 61] = self.reader.icons[item]
        x += 7
        for digit in text:
            ink = self.reader.digits[digit]
            h, w = ink.shape
            self.frame[y + 7 : y + 7 + h, x : x + w][ink] = 255
            x += w + 2

    def test_all_rims_and_well_are_required_for_structural_read(self):
        self.assertEqual(
            len(layout.SLOTS), len(ct.FIXED) + len(ct.TIER_SLOTS) + len(ct.FLEX)
        )
        positions = [*ct.FIXED.values(), *ct.TIER_SLOTS.values(), *ct.FLEX]
        for x, y in positions:
            self.assertEqual(
                sum(
                    left <= x and t <= y and r >= x + 67 and b >= y + 67
                    for left, t, r, b in layout.SLOTS
                ),
                1,
            )
        self.assertFalse(
            any(
                self.reader.matches(ct.crop(self.frame, ct.ANCHORS[i]), i)
                for i in (1, 2)
            )
        )
        self.assertTrue(layout.inspect(self.tab, ct.TAB).confirmed)
        for x, y, r, b in layout.RIMS:
            for px, py in (
                (x, (y + b) // 2),
                (r, (y + b) // 2),
                ((x + r) // 2, y),
                ((x + r) // 2, b),
            ):
                value = self.frame[py, px].copy()
                self.frame[py, px] = 0
                self.assertFalse(layout.inspect(self.tab, ct.TAB).confirmed)
                self.frame[py, px] = value

    def test_clear_pair_unchanged_by_decoration_and_bag_added_once(self):
        self.stack(ct.BAG[23], "Divine Orb", "2")
        self.stack(ct.FLEX[2], "Gnawed Jawbone", "4")
        first = self.reader.from_image(self.frame)
        self.assertFalse(first.warnings)
        self.assertEqual(first.combined({})["Divine Orb"], 15)
        self.assertEqual(first.stash["Gnawed Jawbone"], 4)
        # Replace only the decorative strips along the original anchors.
        self.frame[478:484, 380:513] = 215
        self.frame[825:830, 164:727] = 170
        self.assertEqual(self.reader.from_image(self.frame), first)
        for i in range(5):
            panel = self.frame.copy()
            ct.crop(panel, ct.ANCHORS[i])[:] = 0
            self.assertIsNone(self.reader.from_image(panel))
        self.assertIsNone(self.reader.read(self.tab[:-1], self.pack))
        self.assertIsNone(self.reader.read(self.tab, self.pack[:, :-1]))

    def test_unknown_vacancy_incorrect_tier_or_damaged_digits_never_commit(self):
        before = '{"Divine Orb":15,"Exalted Orb":5}'
        original = self.frame.copy()
        for issue in ("vacancy", "tier", "digits", "icon"):
            root = self.root / issue
            root.mkdir()
            (root / "league.json").write_text(
                '{"league":"Test","start_utc":"2025-01-01T00:00:00Z"}'
            )
            wallet = root / "my_currency.json"
            wallet.write_text(before)
            self.frame[:] = original
            if issue == "vacancy":
                x, y = ct.FLEX[6]
                self.frame[y + 14, x + 14] = 35
            elif issue == "tier":
                self.stack(ct.TIER_SLOTS["Perfect Exalted Orb"], "Exalted Orb", "2")
            elif issue == "digits":
                x, y = ct.FIXED["Divine Orb"]
                self.frame[y + 7 : y + 19, x + 15 : x + 19] = 140
            else:
                x, y = ct.FLEX[1]
                self.frame[y + 35 : y + 45, x + 21 : x + 37] = 210
            reading = self.reader.from_image(self.frame)
            self.assertTrue(reading.warnings, issue)
            sync = ct.BalanceSync(root)
            saved = [sync.observe(reading) for _ in range(4)]
            self.assertTrue(sync.pending)
            self.assertIsNone(sync.last_read)
            self.assertIsNone(sync.checked)
            coverage = stash_coverage.latest(root)
            counts = json.loads(wallet.read_bytes())
            funds = stash_coverage.funding_counts(counts, coverage)
            if issue in ("vacancy", "icon"):
                # An unidentified flexible slot could hold either currency.
                self.assertFalse(any(saved))
                self.assertEqual(wallet.read_text(), before)
                self.assertFalse(funds)
            else:
                # The held fixed currency must stay out of funding. A
                # partial save may still publish unrelated proven cells.
                held = "Divine Orb" if issue == "digits" else "Perfect Exalted Orb"
                self.assertEqual(saved, [False, False, True, False])
                self.assertEqual(set(coverage["unresolved"]), {held})
                self.assertNotIn(held, funds)
                self.assertEqual(counts, {"Divine Orb": 15 if issue == "digits" else 13,
                                          "Exalted Orb": 0})

    def test_opaque_cover_cannot_erase_an_entire_trailing_digit(self):
        name = "Orb of Augmentation"
        x, y = ct.FIXED[name]
        self.stack((x, y), name, "90")
        tile = self.frame[y : y + 68, x : x + 68]
        self.assertEqual(self.reader.from_image(self.frame).stash[name], 90)
        start = 7 + self.reader.digits["9"].shape[1] + 2
        for color in (0, 35, 115):
            tile[3:26, start : start + 12] = color
            read = self.reader.from_image(self.frame)
            self.assertTrue(read.warnings)
            self.assertNotEqual(read.stash[name], 9)

    def test_low_contrast_is_diagnostic_only_and_excludes_unrelated_pixels(self):
        borders(self.frame, 110)
        grid = layout.inspect(self.tab, ct.TAB)
        self.assertTrue(grid.candidate)
        self.assertFalse(grid.confirmed)
        with Evidence(self.root, "currency") as writer:
            with patch("capture_evidence.time.monotonic", side_effect=[5, 5.1, 6, 7]):
                for i in range(4):
                    self.assertIsNone(
                        self.reader.read(
                            self.tab, self.pack, evidence=writer, at=str(i)
                        )
                    )
        paths = sorted(self.folder.glob("*.png"))
        self.assertEqual(len(paths), 2)
        self.assertEqual(writer.failed, 0)
        self.assertFalse(list(writer.folder.glob("*.png")))
        for path, stamp in zip(paths, ("0", "2")):
            self.assertLess(path.stat().st_size, LAYOUT_LIMIT[1])
            with Image.open(path) as im:
                recorded = np.array(im)
                meta = json.loads(im.info["observation"])
            self.assertEqual((meta["utc"], meta["reason"]), (stamp, "unconfirmed"))
            self.assertFalse(
                recorded[:95].any()
            )  # stash title and personalized tab names
            self.assertFalse(ct.crop(recorded, (401, 512, 480, 664), ct.TAB).any())
            for x, y in (*ct.FIXED.values(), *ct.TIER_SLOTS.values(), *ct.FLEX):
                box = (x, y, x + 68, y + 68)
                np.testing.assert_array_equal(
                    ct.crop(recorded, box, ct.TAB), ct.crop(self.frame, box)
                )
            self.assertEqual(layout.inspect(recorded, ct.TAB), grid)

    def test_no_diagnostics_for_unrelated_tab_or_missing_bag_and_respect_opt_out(self):
        with Evidence(self.root, "currency") as writer:
            other = np.full_like(self.tab, 22)
            ct.crop(other, ct.ANCHORS[0], ct.TAB)[:] = self.reader.anchors[0]
            self.assertIsNone(self.reader.read(other, self.pack, evidence=writer))
            self.assertIsNone(
                self.reader.read(
                    np.roll(self.tab, 1, axis=1), self.pack, evidence=writer
                )
            )
            self.assertIsNone(
                self.reader.read(self.tab, np.zeros_like(self.pack), evidence=writer)
            )
            self.assertIsNone(writer.thread)
        with patch.dict(os.environ, POM_CAPTURE_EVIDENCE="0"), Evidence(
            self.root, "currency"
        ) as writer:
            self.assertFalse(
                self.reader.read(self.tab, self.pack, evidence=writer).warnings
            )
            self.assertIsNone(writer.thread)
        self.assertFalse(self.folder.exists())

    def test_bounded_ring_and_diagnostics_do_not_compete_with_cell_indices(self):
        for i in range(LAYOUT_LIMIT[0] + 1):
            with Evidence(self.root, "currency") as writer:
                self.assertFalse(
                    self.reader.read(
                        self.tab, self.pack, evidence=writer, at=str(i)
                    ).warnings
                )
            self.assertEqual(writer.failed, 0)
        self.assertEqual(len(list(self.folder.glob("*.png"))), LAYOUT_LIMIT[0])
        self.assertEqual(len(list(writer.folder.glob("*.png"))), LAYOUT_LIMIT[0] + 1)
        with Image.open(self.folder / "0000.png") as im:
            self.assertEqual(json.loads(im.info["observation"])["reason"], "structural")

    @unittest.skipUnless(sys.platform == "win32", "Windows foreground guard")
    def test_missing_title_requests_only_guarded_diagnostics(self):
        with (
            patch("mss.mss") as screen,
            patch("win32gui.GetForegroundWindow", return_value=12),
            patch("win32gui.GetWindowText", return_value="Path of Exile 2"),
            patch("win32gui.GetClientRect", return_value=(0, 0, 2560, 1440)),
            patch("win32gui.ClientToScreen", return_value=(0, 0)),
            patch("win32gui.WindowFromPoint", return_value=12) as owner,
            patch("win32api.GetCursorPos", return_value=(1300, 670)) as pointer,
        ):
            screen.return_value.grab.side_effect = lambda box: cv2.cvtColor(
                ct.crop(self.frame, box), cv2.COLOR_RGB2BGRA
            )
            src = ct.ScreenSource(Evidence(self.root, "currency"))
            try:
                ct.crop(self.frame, ct.ANCHORS[0])[:] = 0
                pointer.return_value = ct.FLEX[0]
                self.assertIsNone(src.poll())
                self.assertEqual(src.status, "Move cursor")
                pointer.return_value = (1300, 670)
                owner.return_value = 45
                self.assertIsNone(src.poll())
                self.assertEqual(src.status, "Covered")
                self.assertIsNone(src.evidence.thread)
                owner.return_value = 12
                self.assertIsNone(src.poll())
                self.assertEqual(src.status, "Check panels")
                self.assertIsNone(src.bag)
                self.assertFalse(src.sightings)
                self.assertIsNone(src.cells)
            finally:
                src.close()
        with Image.open(self.folder / "0000.png") as im:
            self.assertEqual(
                json.loads(im.info["observation"])["reason"], "stash-heading"
            )
