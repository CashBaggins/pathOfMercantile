"""Offline result-to-book transitions. Use generated cells, never a live desktop."""
from datetime import datetime, timezone
import json
from unittest.mock import patch

from PIL import Image

import game_data_get as scanner
import game_gui_navigator as nav
import scan_pause
import test_book_capture as depth
import test_scan28_navigation as sim


HAVE = "Omen of Dextral Annulment"
WANT = "Omen of Sinistral Annulment"
RATIO = "pre_screenshot_hover_target"


def visible(name, side):
    picker = sim.screens.picker(side=side)
    with Image.open(depth.REFS[name]) as cell:
        picker.paste(cell, (1306, 427))
    return picker


def exchange(have, want=None):
    frame = sim.exchange(have, want)
    with Image.open(nav.config["navigation"][RATIO]["template"]) as anchor:
        frame.paste(anchor, (1181, 218))
    return frame


def shade(frame):
    # The warning above Place Order crosses the bottom of both multiline cells.
    shaded = frame.copy()
    band = (800, 338, 1750, 346)
    shaded.paste(frame.crop(band).point(lambda level: level // 3), band)
    return shaded


class ResultContinuity(sim.OfflineScan):
    def setUp(self):
        self.device, self.buttons, self.root = self.desktop()
        self.sleep = self.enterContext(patch.object(nav.time, "sleep"))
        self.groups = [dict(base_currency=HAVE, target_currencies=[WANT])]

    def test_warning_stays_until_pointer_leaves_for_next_target(self):
        base = exchange(HAVE)
        pair = exchange(HAVE, WANT)
        shaded = {sim.WANT: shade(base), RATIO: shade(pair)}
        for side, name, frame in [(sim.HAVE, HAVE, base), (sim.WANT, WANT, pair)]:
            self.assertTrue(nav.books.selected(frame, side, name, depth.REFS[name]))
            self.assertFalse(nav.books.selected(shade(frame), side, name, depth.REFS[name]))

        # The next locator sees a real target even while the slot is shaded.
        locate = self.device.locateOnScreen.side_effect
        anchors = []

        def over_button():
            x, y = self.device.position()
            return 1160 <= x <= 1390 and 403 <= y <= 467

        def observe(path, **kwargs):
            for key, frame in shaded.items():
                if path == nav.config["navigation"][key]["template"]:
                    self.assertTrue(over_button())
                    anchors.append(key)
                    return nav._match(path, frame, **kwargs)
            return locate(path, **kwargs)

        def frames():
            yield sim.screens.exchange(1070)
            yield sim.exchange()
            yield sim.exchange()
            for name, side, target in ((HAVE, sim.HAVE, sim.WANT), (WANT, sim.WANT, RATIO)):
                picker = visible(name, side)
                yield picker
                yield sim.obscure(picker)
                while over_button():
                    yield shaded[target]
                if side == sim.HAVE:
                    yield base
            pair.paste(depth.fixture(), nav.books.BOOK)
            yield pair

        self.device.locateOnScreen.side_effect = observe
        self.device.screenshot.side_effect = frames()
        saved = []
        scanner.capture_cycle(33, self.groups, saved)
        self.assertEqual(anchors, [sim.WANT, RATIO])
        self.assertEqual(saved, [(HAVE, WANT)])
        self.assertEqual(self.buttons.held.call_count, 5)  # dialogue, two slots and two results
        self.device.typewrite.assert_not_called()
        self.sleep.assert_not_called()
        with Image.open(self.root / "pending/scan_000033_000.png") as image:
            self.assertEqual(image.tobytes(), pair.crop(nav.books.BOOK).tobytes())

    def test_wrong_reversed_or_still_shaded_book_cannot_advance(self):
        for actual in (exchange(HAVE, "Exalted Orb"), exchange("Divine Orb", WANT),
                       exchange(WANT, HAVE), shade(exchange(HAVE, WANT))):
            actual.paste(depth.fixture(), nav.books.BOOK)
            stream = list(sim.observations(self.groups))
            self.device.screenshot.side_effect = stream[:-1] + [actual] * 3
            saved = []
            self.buttons.held.reset_mock()
            with self.assertRaises(nav.BookUnverified):
                scanner.capture_cycle(33, self.groups, saved)
            self.assertEqual(saved, [])
            self.assertEqual(self.buttons.held.call_count, 5)
            self.device.keyUp.assert_called_with("alt")
            self.assertFalse(list(self.root.iterdir()))

    def test_uncertain_result_release_never_repeats(self):
        self.device.screenshot.side_effect = [visible(WANT, sim.WANT)] * 2
        self.buttons.held.return_value.__exit__.side_effect = OSError("uncertain release")
        with patch.object(nav, "_find_and_click"), self.assertRaisesRegex(nav.FocusLost, "uncertain"):
            nav.select_currency(WANT, sim.WANT)
        self.buttons.held.assert_called_once()
        self.device.typewrite.assert_not_called()

    def test_only_last_rejection_is_kept_after_alt_release_and_outside_queue(self):
        nav.get_settings().profile = self.root
        wrong = exchange(WANT, HAVE)
        rejected = shade(exchange(HAVE, WANT))
        rejected.paste(depth.fixture(), nav.books.BOOK)
        self.device.screenshot.side_effect = [wrong, wrong, rejected]

        def owned(point):
            self.device.keyUp.assert_called_with("alt")
            return True

        with (patch.object(nav, "game_is_focused", return_value=True),
              patch.object(nav, "_owns_target", side_effect=owned),
              self.assertRaises(nav.BookUnverified)):
            nav.capture_market_data(33, 0, WANT, HAVE)
        self.assertEqual(self.device.screenshot.call_count, 3)
        files = list(self.root.rglob("*.png"))
        self.assertEqual(files, [self.root / "live/navigation/book-0.png"])
        with Image.open(files[0]) as image:
            self.assertEqual(image.tobytes(), rejected.crop((848, 218, 1734, 356)).tobytes())
        self.assertFalse((self.root / "pending").exists())

    def test_book_evidence_is_bounded_and_skips_foreign_or_unwritable_targets(self):
        nav.get_settings().profile = self.root
        args = ("lot", exchange(HAVE, WANT), datetime.now(timezone.utc), "missing panel")
        with (patch.object(nav, "game_is_focused", return_value=True) as focused,
              patch.object(nav, "_owns_target", return_value=True) as owned):
            for _ in range(7):
                nav._diagnose_book(*args)
            self.assertEqual(len(list(self.root.rglob("*.png"))), 6)
            with patch.object(nav, "_save_strip", side_effect=OSError("unwritable")) as write:
                focused.return_value = False
                nav._diagnose_book(*args)
                focused.return_value = True
                owned.return_value = False
                nav._diagnose_book(*args)
                write.assert_not_called()
                owned.return_value = True
                nav._diagnose_book(*args)
                write.assert_called_once()

    def test_interrupted_read_retains_exact_prefix_and_resumes_only_suffix(self):
        groups = [dict(base_currency=HAVE, target_currencies=["Chaos Orb", WANT])]
        frames = list(sim.observations(groups))
        self.device.screenshot.side_effect = frames[:-1] + [nav.FocusLost("interrupted")]
        saved = []
        with self.assertRaisesRegex(nav.FocusLost, "interrupted"):
            scanner.capture_cycle(33, groups, saved)
        self.device.keyUp.assert_called_with("alt")
        self.assertEqual(saved, [(HAVE, "Chaos Orb")])
        pending = self.root / "pending"
        prefix = {p: p.read_bytes() for p in pending.iterdir()}
        self.assertEqual(len(prefix), 2)

        # Simulate an explicit resume. The aborted target needs a fresh book.
        remaining = scan_pause.remaining(groups, len(saved))
        self.assertEqual(remaining, self.groups)
        resumed = list(sim.observations(remaining))
        resumed[-1].paste(depth.fixture(1, 2), nav.books.BOOK)
        self.device.screenshot.side_effect = resumed
        scanner.capture_cycle(33, remaining, saved)
        self.assertEqual(saved, [(HAVE, "Chaos Orb"), (HAVE, WANT)])
        self.assertEqual(len(list(pending.iterdir())), 4)
        self.assertEqual(prefix, {p: p.read_bytes() for p in prefix})
        meta = json.loads((pending / "scan_000033_001.json").read_text())
        self.assertEqual(meta["visible_levels"], [1, 2])
        self.assertEqual([meta["currency_have"], meta["currency_want"]], [HAVE, WANT])
