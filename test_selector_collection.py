"""Offline selector regressions. No desktop, input or live configuration writes."""
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np
from PIL import Image

import exchange_labels as labels
import selector_capture as cap
import selector_review as review
from merchant_capture.runtime import Desktop
from test_exchange_labels import TARGETS, cell, closed, opened

NAME = "Perfect Essence of Battle"
OTHER = "Lesser Essence of Battle"
CURRENT = "Liquid Despair"
ANCIENT = "Ancient Liquid Despair"


def screen(layout="centered", want=True, tab="essences", popular=False):
    x = cap.ORIGIN[layout]
    ref = np.zeros((1080, 1920, 4), dtype=np.uint8)
    grid = ref[72:1008, x : x + 960]
    grid[27:51, 435:519, :3] = 36
    grid[31:41, 446:477, :3] = (62, 230 if want else 151, 238)
    menu = [
        ("all", 92),
        ("essences", 214 + 41 * popular),
        ("delirium", 255 + 41 * popular),
    ]
    for name, y in menu:
        art = cap._template(name)
        h, w = art.shape
        grid[y - h // 2 : y - h // 2 + h, 51 : 51 + w, :3] = art[:, :, None]
        grid[y - 10 : y + 10, 161:208, :3] = 160 if name == tab else 100
    for col, item in enumerate([NAME, CURRENT, ANCIENT]):
        left = labels.COLUMNS[col] - 480
        g = TARGETS[item].astype("f")
        grid[149:152, left : left + 171, :3] = 195
        grid[152:189, left : left + 171, :3] = np.where(g > 0, 135 + g / 2.4, 52)[
            :, :, None
        ]
    return cv2.resize(ref, (2560, 1440), interpolation=cv2.INTER_CUBIC)


def capture(image):
    def grab(x, y, w, h):
        return SimpleNamespace(bgra=image[y : y + h, x : x + w].tobytes())

    return grab


class PickerTests(unittest.TestCase):
    def test_guarded_worker_denies_stale_or_covered_capture(self):
        import time

        with tempfile.TemporaryDirectory() as folder:
            owner = Mock(exchange=None, selector=cap.Collector(Path(folder)))
            desktop = object.__new__(Desktop)
            desktop.pid = 9
            desktop.win = Mock()
            desktop.process = Mock()
            desktop.grabber = Mock()

            def grab(rect):
                x, y, right, bottom = rect
                return capture(screen())(x, y, right - x, bottom - y)

            desktop.grabber.grab.side_effect = grab
            desktop.process.GetWindowThreadProcessId.return_value = (123, 9)
            desktop.win.GetForegroundWindow.return_value = 88
            desktop.win.GetWindowText.return_value = "Path of Exile 2"
            desktop.win.GetClientRect.return_value = (0, 0, 2560, 1440)
            desktop.win.ClientToScreen.side_effect = lambda hwnd, pt: pt
            desktop.win.WindowFromPoint.return_value = 11
            msg = dict(
                t=time.monotonic(),
                eligible=True,
                pid=9,
                hwnd=88,
                panel=None,
                selector_hint="centered",
            )
            desktop.tick(owner, dict(msg, t=msg["t"] - 2))
            desktop.tick(owner, msg)
            desktop.grabber.grab.assert_not_called()
            desktop.win.WindowFromPoint.return_value = 88
            owner.selector.next = 0
            desktop.tick(owner, msg)
            desktop.grabber.grab.assert_called_once()
            self.assertEqual(owner.selector.checked, 1)
            desktop.tick(owner, dict(msg, eligible=False))
            self.assertIsNone(owner.selector.previous)
            self.assertFalse(list(Path(folder).glob("*")))

    def test_unregistered_tier_with_a_shared_second_line_never_matches(self):
        # Recombine visible lines solely to challenge the matcher with a
        # plausible missing tier. No generated plate is a selector.
        impostor = TARGETS["Greater Essence of Seeking"].copy()
        impostor[19:] = TARGETS["Perfect Essence of Battle"][19:]
        for name in (NAME, OTHER, "Greater Essence of Seeking"):
            self.assertFalse(list(labels.matches(np.pad(impostor, 2), TARGETS[name])))

    def test_resampled_ancient_neighbors_keep_their_own_columns(self):
        for side in labels.SLOTS:
            panel = opened("Ancient Liquid Disgust", side, 1)
            self.assertIsNone(labels.locate(panel, TARGETS[ANCIENT], side))
            cell(panel, ANCIENT, labels.COLUMNS[2], 399, True)
            for index, name in enumerate(("Ancient Liquid Disgust", ANCIENT), 1):
                x, y = labels.locate(panel, TARGETS[name], side)
                self.assertEqual(x, (labels.COLUMNS[index] + labels.WIDTH // 2) * 4 // 3)
                self.assertEqual(
                    labels.locate(panel, TARGETS[name], side, previous=(x, y)), (x, y)
                )

    def test_ancient_is_distinct_and_tiers_never_share_a_target(self):
        for a, b in [
            (CURRENT, ANCIENT),
            ("Ancient Liquid Disgust", ANCIENT),
            (NAME, OTHER),
            ("Liquid Disgust", "Ancient Liquid Disgust"),
            ("Diluted Liquid Guilt", "Ancient Diluted Liquid Guilt"),
            ("Essence of Ruin", "Greater Essence of Ruin"),
            ("Essence of Enhancement", "Perfect Essence of Enhancement"),
        ]:
            for first, second in ((a, b), (b, a)):
                for side in labels.SLOTS:
                    self.assertIsNone(
                        labels.locate(opened(first, side), TARGETS[second], side)
                    )
                    self.assertFalse(
                        labels.selected(closed(first, first), TARGETS[second], side)
                    )

    def test_legacy_current_emotions_survive_native_sampling_phase(self):
        for name in ("Liquid Disgust", "Diluted Liquid Guilt"):
            slug = name.lower().replace(" ", "_")
            native = cv2.imread(
                str(review.ROOT / "templates" / f"currency_{slug}.png"), 0
            )
            for y in range(4):
                for x in range(4):
                    pad = cv2.copyMakeBorder(
                        native, y, 4 - y, x, 4 - x, cv2.BORDER_REPLICATE
                    )
                    patch = cv2.resize(
                        pad, None, fx=0.75, fy=0.75, interpolation=cv2.INTER_AREA
                    )
                    self.assertTrue(
                        list(labels.matches(labels.lettering(patch), TARGETS[name]))
                    )

    def test_both_sides_both_layouts_and_moving_category_rows(self):
        for layout in cap.ORIGIN:
            for want in (True, False):
                for tab in ("essences", "delirium", "all", "other"):
                    image = screen(layout, want, tab, not want)
                    center = layout == "centered"
                    probe = image[64:384, 320 : 1472 if center else 1032]
                    self.assertEqual(labels.picker_hint(probe, center), layout)
                    page = cap.read_page(capture(image), layout)
                    self.assertTrue(
                        page[0].startswith(("want-" if want else "have-") + tab + "-")
                    )
                    self.assertEqual(page[1].shape, (988, 708))
                    cells = list(review.cells(page[1]))
                    self.assertEqual([r[0] for r in cells], [1, 2, 3])
                    for (_, _, crop), k in zip(cells, [NAME, CURRENT, ANCIENT]):
                        band = np.pad(labels.lettering(crop), 2)
                        self.assertTrue(list(labels.matches(band, TARGETS[k])))

    def test_heading_alone_does_not_authorize_collection(self):
        image = screen()
        image[188:240, 694:794, :] = 0
        self.assertIsNone(cap.read_page(capture(image), "centered"))
        self.assertIsNone(cap.read_page(lambda *args: None, "inventory"))
        self.assertIsNone(cap.read_page(capture(screen()), "inventory"))
        self.assertIsNone(labels.picker_hint(np.zeros((320, 1152, 4), np.uint8), True))

    def test_duplicate_noise_and_changed_or_covered_rows(self):
        original = cap.read_page(capture(screen()), "centered")
        pixels = original[1].copy()
        pixels[0, 0] = 255
        self.assertTrue(cap.same_page(original, ("want-essences-noise", pixels)))
        self.assertFalse(cap.same_page(original, ("have-essences-noise", pixels)))
        pixels[70:98, :130] = 240
        self.assertFalse(cap.same_page(original, ("want-essences-scroll", pixels)))

    def test_repeats_focus_loss_storage_limit_and_recovery(self):
        grab = capture(screen())
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            owner = cap.Collector(path)
            owner.poll(2, None, None)
            owner.poll(3, "centered", grab)
            owner.poll(3.1, None, None)
            owner.poll(3.4, "centered", grab)
            self.assertFalse(owner.worker)
            owner.poll(4.4, "centered", lambda *args: None)
            owner.poll(5, "centered", grab)
            self.assertFalse(owner.worker)
            for i in range(5):
                owner.poll(5.4 + i * 0.4, "centered", grab)
            owner.close()
            self.assertEqual(owner.health()["saved"], 1)
            self.assertEqual(owner.dropped, 0)
            files = list(path.glob("*.png"))
            self.assertEqual(len(files), 1)
            with Image.open(files[0]) as img:
                self.assertEqual(img.mode, "L")
                self.assertEqual(img.size, (708, 988))
                self.assertEqual(img.info["layout"], "centered")
                self.assertTrue(img.info["at_utc"])
            resumed = cap.Collector(path)
            resumed.poll(6, "centered", grab)
            resumed.poll(6.45, "centered", grab)
            resumed.close()
            self.assertEqual(resumed.saved, 0)
            self.assertEqual(resumed.counts["essences"], 1)
            with patch.object(cap, "MAX_BYTES", 100):
                resumed._store(
                    cap.read_page(capture(screen(want=False)), "centered"),
                    None,
                    "centered",
                )
            self.assertEqual(resumed.state, "limit")
            self.assertEqual(len(list(path.glob("*.png"))), 1)

    def test_capture_failure_is_optional_and_never_confirmed(self):
        with tempfile.TemporaryDirectory() as path, self.assertLogs("selector_capture"):
            worker = cap.Collector(Path(path))
            worker.poll(7, "inventory", lambda *args: SimpleNamespace(bgra=b"bad"))
            self.assertEqual(worker.health()["errors"], 1)
            self.assertIsNone(worker.previous)
            self.assertIsNone(worker.worker)

    def test_exact_offline_suggestions_require_different_sides_and_same_pixels(self):
        a = ("want", "f", 1, 2, TARGETS[CURRENT])
        self.assertFalse(review.corroborated([a, a]))
        self.assertFalse(
            review.corroborated([a, ("have", "g", 1, 4, TARGETS[ANCIENT])])
        )
        self.assertTrue(review.corroborated([a, ("have", "g", 3, 8, TARGETS[CURRENT])]))
        with tempfile.TemporaryDirectory() as tmp:
            from selector_evidence import save

            save(Path(tmp), cap.read_page(capture(screen()), "centered"))
            with patch.object(
                review,
                "read_text",
                return_value=["Essence of Battl", CURRENT, "Ancient Liquid Despai"],
            ):
                result = review.review(Path(tmp), {NAME, CURRENT, ANCIENT}, "unused")
            self.assertEqual(set(result), {CURRENT})

    @unittest.skipUnless(
        os.getenv("SELECTOR_VALIDATION"), "Private selector crops optional"
    )
    def test_reviewed_cells_and_hover_rejection(self):
        folder = Path(os.environ["SELECTOR_VALIDATION"])
        with np.load(folder / "all-views.npz") as cells:
            for key, band in cells.items():
                index, name = key.split("-", 1)
                target = TARGETS[name]
                masked = labels.lettering(band)
                self.assertEqual(
                    bool(list(labels.matches(masked, target))),
                    (index, name) != ("12", "Lesser Essence of Ruin"),
                    key,
                )
        with np.load(folder / "independent.npz") as held:
            for name, band in held.items():
                matched = [
                    k
                    for k, t in TARGETS.items()
                    if list(labels.matches(labels.lettering(band), t))
                ]
                self.assertEqual(matched, [name])
