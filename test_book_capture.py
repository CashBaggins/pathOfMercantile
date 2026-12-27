"""No live input. Optional native exchange controls are private and read-only."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image, ImageDraw

import book_capture as books
import scan_pause


ROOT = Path(__file__).parent
CONFIG = json.loads((ROOT / "game_config.json").read_text())
REFS = CONFIG["currency_name_templates"]
HAVE, WANT = "Divine Orb", "Chaos Orb"


def fixture(available=5, competing=5):
    # Exercise the real text templates and paper checks, independent of the OCR model.
    rng = np.random.default_rng(123)
    paper = rng.integers(85, 135, size=(520, 270), dtype=np.uint8)
    image = Image.fromarray(paper).convert("RGB")
    draw = ImageDraw.Draw(image)
    for title, offset, start, depth in (("available", 0, 94, available),
                                        ("competing", 270, 355, competing)):
        with Image.open(ROOT / f"templates/{title}_trades.png") as header:
            image.paste(header, (0, offset))
        for i in range(depth):
            y = start + round(30.7*i)
            for x in (65, 179):
                draw.rectangle((x, y-7, x+7, y+7), fill="white", outline="black")
    return image


def screen(book, have=HAVE, want=WANT):
    frame = Image.new("RGB", (2560, 1440))
    frame.paste(book, books.BOOK)
    for x, name in ((858, want), (1524, have)):
        target = Image.fromarray(books._native(name, REFS[name]))
        frame.paste(target, (x+2, 320-target.height//2))
    with Image.open(ROOT / "templates/have_banner.png") as banner:
        frame.paste(banner, (1514, 245))
    return frame


class Evidence(TestCase):
    def test_native_picker_names_include_all_tiers_and_multiline_cells(self):
        for name, path in REFS.items():
            if not books.labels.is_label(path):
                with self.subTest(name=name), Image.open(ROOT / path) as image:
                    box = (0, 0, *image.size)
                    self.assertTrue(books.native_row(image, box, name, path))
                    self.assertFalse(books.native_row(Image.new("RGB", image.size), box, name, path))

    @skipUnless(os.environ.get("POM_NAV_FIXTURES"), "Private displaced book controls")
    def test_recorded_panels_across_market_ratio_transition(self):
        for seq in (530, 531, 534):
            frame = Image.new("RGB", (2560, 1440))
            with Image.open(Path(os.environ["POM_NAV_FIXTURES"]) / f"panel{seq}.png") as panel:
                frame.paste(panel, (769, 208))
            crop, depth = books.verified(frame, HAVE, "Perfect Orb of Augmentation", REFS)
            self.assertEqual(depth, (5, 5))
            x, y = (1163, 208) if seq == 530 else (1145, 272)
            self.assertEqual(crop.tobytes(), frame.crop((x, y, x+270, y+520)).tobytes())
            with self.assertRaises(books.Unverified):
                books.verified(frame, HAVE, "Perfect Orb of Transmutation", REFS)

    def test_market_ratio_moves_book_but_not_selected_fields(self):
        book = fixture(2, 4)
        frame = screen(Image.new("RGB", book.size))
        frame.paste(book, (1145, 272))
        image, depth = books.verified(frame, HAVE, WANT, REFS)
        self.assertEqual((image.tobytes(), depth), (book.tobytes(), (2, 4)))
        with self.assertRaises(books.Unverified):
            books.verified(frame, WANT, HAVE, REFS)
        frame.paste(book.crop((0, 0, 270, 78)), (1163, 194))
        with self.assertRaisesRegex(books.Unverified, "Ambiguous"):
            books.verified(frame, HAVE, WANT, REFS)

    def test_depth_does_not_require_five_quotes(self):
        for pair in ((5, 5), (1, 5), (3, 2), (0, 1), (0, 0)):
            self.assertEqual(books.inspect(fixture(*pair)), pair)

    def test_each_heading_columns_and_body_required(self):
        for area in ((0, 0, 270, 520), (0, 51, 270, 78), (0, 270, 270, 310),
                     (0, 315, 270, 341), (0, 350, 270, 520), (135, 84, 255, 106)):
            image = fixture()
            image.paste("black", area)
            with self.subTest(area=area), self.assertRaises(books.Unverified):
                books.inspect(image)
        broken = fixture()
        broken.paste(fixture(0, 0).crop((0, 115, 270, 135)), (0, 115))
        with self.assertRaisesRegex(books.Unverified, "Gap"):
            books.inspect(broken)

    def test_selected_names_side_tier_and_suffix(self):
        for name in ("Perfect Chaos Orb", "Perfect Exalted Orb", "Omen of Sinistral Annulment",
                     "Omen of Dextral Annulment", "Vaal Orb", "Omen of Homogenising Exaltation"):
            frame = screen(fixture(), want=name)
            with self.subTest(name=name):
                books.verified(frame, HAVE, name, REFS)
                for other in (WANT, "Exalted Orb", "Omen of Sinistral Erasure"):
                    with self.assertRaises(books.Unverified):
                        books.verified(frame, HAVE, other, REFS)
                with self.assertRaises(books.Unverified):
                    books.verified(frame, name, HAVE, REFS)


@skipUnless(sys.platform == "win32", "Windows desktop navigator")
class Publisher(TestCase):
    def setUp(self):
        import game_gui_navigator as nav

        self.nav = nav
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.device = Mock()
        # Allow template matching on fixture pixels, never desktop screenshots.
        self.device.locate = nav.pyautogui.locate
        self.device.ImageNotFoundException = nav.pyautogui.ImageNotFoundException
        settings = SimpleNamespace(profile=None, active_share=self.folder)
        self.enterContext(patch.multiple(nav, pyautogui=self.device, get_settings=lambda: settings,
                                         human_like_delay=Mock(), retry_action=Mock()))
        self.delay = self.enterContext(patch.object(nav.time, "sleep"))
        self.good = screen(fixture())
        self.bad = Image.new("RGB", self.good.size)

    def send(self, *frames):
        self.device.screenshot.side_effect = frames
        self.nav.capture_market_data(24, 2, WANT, HAVE)

    def test_first_verified_frame_is_published_without_second_read(self):
        self.send(self.good, self.bad)
        self.device.screenshot.assert_called_once_with()
        self.delay.assert_not_called()
        with Image.open(self.folder / "pending/scan_000024_002.png") as saved:
            self.assertEqual(saved.tobytes(), self.good.crop(books.BOOK).tobytes())

    def test_only_retry_current_lot(self):
        pending = self.folder / "pending"
        pending.mkdir()
        previous = pending / "scan_000024_001.png"
        previous.write_bytes(b"preserve")
        self.send(self.bad, self.good)
        self.assertEqual(previous.read_bytes(), b"preserve")
        self.assertEqual(self.device.screenshot.call_count, 2)
        self.assertEqual(self.device.keyDown.call_count, 2)
        meta = json.loads((pending / "scan_000024_002.json").read_text())
        self.assertEqual((meta["currency_have"], meta["currency_want"]), (HAVE, WANT))
        self.assertEqual(meta["lot_id"], "scan_000024_002")
        self.assertEqual(len(list(pending.iterdir())), 3)

    def test_only_confirmed_pair_allows_alt_rearm(self):
        clipped = self.good.copy()
        clipped.paste("black", (1163, 478, 1433, 728))
        self.send(clipped, clipped, self.good)
        self.assertEqual(self.device.keyDown.call_count, 3)
        self.device.keyUp.assert_called_with("alt")
        self.assertTrue((self.folder / "pending/scan_000024_002.png").exists())

    def test_retry_a_transient_screen_error_but_never_focus_loss(self):
        self.send(OSError("transient read failure"), self.good)
        self.assertEqual(self.device.screenshot.call_count, 2)
        with self.assertRaises(scan_pause.FocusLost):
            self.send(self.bad, scan_pause.FocusLost("left game"), self.good)
        self.assertEqual(self.device.screenshot.call_count, 4)
        self.device.keyUp.assert_called_with("alt")

    def test_mismatch_or_missing_ui_pauses_without_publishing(self):
        wrong = screen(fixture(), want="Perfect Chaos Orb")
        with self.assertRaises(scan_pause.BookUnverified):
            self.send(self.bad, wrong, wrong)
        self.assertEqual(self.device.keyDown.call_count, 2)
        self.device.keyUp.assert_called_with("alt")
        self.device.moveTo.assert_not_called()
        self.assertFalse(list(self.folder.iterdir()))

    def leading_competition(self):
        # Compact one-sided UI moves the competing card into the upper lane.
        frame = screen(Image.new("RGB", (270, 520)))
        frame.paste(fixture().crop((0, 270, 270, 520)), (1163, 217))
        return frame

    def test_leading_competition_repeated_preserves_lot_outside_queue(self):
        frame = self.leading_competition()
        self.send(frame, frame)
        self.assertEqual(self.device.screenshot.call_count, 2)
        self.assertFalse((self.folder / "pending").exists())
        path = next((self.folder / "failed").glob("*.json"))
        meta = json.loads(path.read_text())
        self.assertEqual((meta["status"], meta["panel"], meta["visible_levels"]),
                         ("no_depth", "competing_only", []))
        with Image.open(path.with_suffix(".png")) as image:
            self.assertEqual(image.size, (270, 104))

        # The standalone publisher fixture has no league. Supply the paired
        # desktop identity before exercising the real coverage classifier.
        import discovery_coverage as coverage
        state = dict(last_scan_id=meta["scan_id"], session="test", league="Fixture")
        path.write_text(json.dumps(dict(meta, session=state["session"], league=state["league"])))
        item = dict(lot_id=meta["lot_id"], pair=[HAVE, WANT], status="excluded")
        coverage._lot(None, item, state, self.folder, None, None)
        self.assertEqual((item["status"], item["reason"], item["utc"]),
                         ("excluded", "Competing orders only", meta["timestamp_utc"]))
        other = dict(lot_id=meta["lot_id"], pair=[WANT, HAVE])
        coverage._lot(None, other, state, self.folder, None, None)
        self.assertEqual(other["reason"], "Capture missing")

    def test_first_competing_card_never_overrules_two_sided_book(self):
        self.send(self.leading_competition(), self.good)
        self.assertTrue((self.folder / "pending").is_dir())
        self.assertFalse((self.folder / "failed").exists())

    def test_obscured_competing_or_ordinary_lower_card_is_inconclusive(self):
        for box in [(1163, 217, 1433, 250), (1163, 258, 1433, 286),
                    (1163, 290, 1298, 319), (1299, 290, 1433, 319)]:
            frame = self.leading_competition()
            frame.paste("black", box)
            with self.subTest(box=box), self.assertRaises(books.Unverified):
                books.verified(frame, HAVE, WANT, REFS)
        with self.assertRaises(books.Unverified):
            books.verified(self.leading_competition(), WANT, HAVE, REFS)
        # A cropped ordinary Available heading must not promote lower competition.
        frame = self.good.copy()
        frame.paste("black", (1163, 208, 1433, 282))
        with self.assertRaises(scan_pause.BookUnverified):
            self.send(self.leading_competition(), frame, self.leading_competition())
        self.assertFalse(list(self.folder.iterdir()))

    def test_no_depth_is_archival_only_and_requires_confirmation(self):
        from ocr_watchdog import Queue
        import scan_protocol as protocol

        empty = screen(fixture(0, 2))
        self.send(empty, empty)
        self.assertEqual(self.device.screenshot.call_count, 2)
        self.assertFalse((self.folder / "pending").exists())
        meta = json.loads((self.folder / "failed/scan_000024_002.json").read_text())
        self.assertEqual(meta["status"], "no_depth")
        self.assertEqual(meta["visible_levels"], [0, 2])
        protocol.write(self.folder / "league.json", {"league": "Fixture"})
        state = dict(last_scan_id=24, phase="finished", service="test", session="scan",
                     league="Fixture", pairs=[[HAVE, WANT]] * 3)
        protocol.write(self.folder / "run_state.json", state)
        # Two previous lots already archived. The last market must stay missing.
        completed = self.folder / "completed"
        completed.mkdir()
        for index in (0, 1):
            for suffix in (".png", ".json"):
                (completed / f"scan_000024_{index:03d}{suffix}").touch()
        reader = Mock()
        Queue(self.folder, reader, "test").poll()
        reader.read.assert_not_called()
        done = protocol.read(self.folder / "ocr_complete.json")
        self.assertEqual((done["status"], done["processed"]), ("incomplete", 2))
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            protocol.verify_result(self.folder, state, {}, "Fixture")

    def test_incomplete_render_then_full(self):
        self.send(screen(fixture(0, 0)), self.good)
        self.assertTrue((self.folder / "pending/scan_000024_002.png").exists())


@skipUnless(os.environ.get("POM_BOOK_FIXTURES"), "Private Scan 24 exchange controls")
class RecordedControl(TestCase):
    def test_published_frames_vs_independent_exchange_panels(self):
        root = Path(os.environ["POM_BOOK_FIXTURES"])
        for lot in range(21):
            with self.subTest(lot=lot):
                stem = f"scan_000024_{lot:03d}"
                have, want = json.loads((root / (stem + ".json")).read_text())
                frame = Image.new("RGB", (2560, 1440))
                with Image.open(root / (stem + "-panel.png")) as panel:
                    frame.paste(panel, (769, 208))
                self.assertEqual(books.verified(frame, have, want, REFS)[1], (5, 5))
                with self.assertRaises(books.Unverified):
                    books.verified(frame, want, have, REFS)
                with Image.open(root / (stem + ".png")) as captured:
                    frame.paste(captured, books.BOOK)
                if lot in (2, 3, 14):
                    with self.assertRaises(books.Unverified):
                        books.verified(frame, have, want, REFS)
                else:
                    self.assertEqual(books.verified(frame, have, want, REFS)[1], (5, 5))
