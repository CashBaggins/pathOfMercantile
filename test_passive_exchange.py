"""No session, desktop or trade log required. Private pixels opt in explicitly."""
import json
import os
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import cv2 as cv
import numpy as np
from PIL import Image

from campaign_gold import wallet_failure_signature
from capture_evidence import Evidence
from currency_tab import SAMPLES
from exchange_digits import COMPACT_FONTS
from merchant_capture.live import Timings
from order_cards import editor, native
from order_cards.capture import Observer
from order_cards.reader import Icons, Reader
from test_order_capture import region
import wallet_compact
import wallet_reader


class NativeCards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with np.load(SAMPLES, allow_pickle=False) as sprites:
            cls.art = {name: sprites[name] for name in native.FAMILIES}
        cls.bank = Icons(cls.art)

    def render(self, family, tier, left):
        card = np.full((136, 440, 3), 42, np.uint8)
        icon = card[33:101, left : left + 68]
        icon[24:59, 7:60] = self.art[family][:, :, ::-1]
        if tier > 1:
            for j in range(tier):
                x = 60 - 6 * j
                icon[44:60, x - 1 : x + 4] = 0
                icon[45:59, x : x + 3] = 255
        return card

    def identity(self, card, left):
        name, fit = self.bank.native_family(card, left)
        return native.currency(name, fit, card, left, self.bank.sprites.get(name))[0]

    def test_family_art_does_not_decide_tier(self):
        for family in native.FAMILIES:
            for tier, prefix in enumerate(("", "Greater ", "Perfect "), 1):
                for left in (16, 358):
                    with self.subTest(family=family, tier=tier, left=left):
                        a = self.render(family, tier, left)
                        self.assertEqual(self.identity(a, left), prefix + family)
                        mono = cv.cvtColor(
                            cv.cvtColor(a, cv.COLOR_BGR2GRAY), cv.COLOR_GRAY2BGR
                        )
                        self.assertEqual(self.identity(mono, left), prefix + family)
                        if tier == 1:
                            continue
                        # Lost stem or an opaque block over the entire mark.
                        for start, stop in ((59, 65), (47, 65), (47, 52)):
                            m = a.copy()
                            m[77:93, left + start : left + stop] = 18
                            self.assertIsNone(self.identity(m, left))
                        # A detached numeral is insufficient without an icon.
                        a[53:96, left : left + 46] = 0
                        self.assertIsNone(self.identity(a, left))

    def test_damaged_and_displaced_stems(self):
        card = self.render(native.FAMILIES[0], 2, 16)
        card[83:87, 76:79] = 0
        self.assertIsNone(self.identity(card, 16))
        a = np.zeros((102, 330, 3), np.uint8)
        a[58:68, 52:54] = 235
        self.assertTrue(native.reduced_tier_suspect(a, 11))
        self.assertFalse(native.reduced_tier_suspect(a, 268))

    def test_burst_on_fresh_editor_only_and_pressure(self):
        with TemporaryDirectory() as d:
            o = Observer(Path(d), "offline", Timings())
            o.editor = Mock()
            reader = Mock(calibration="offline")

            def prepare_next():
                sample = o.sampler.out.get_nowait()
                o.editor.previous = dict(at=sample["at"], observed={"give": "A", "take": "B"})
                reader.read.return_value = dict(
                    cards=[], gaps=[], empty_counter=True, at=sample["at"]
                )
                job = o.pending.begin(sample, reader.calibration)
                o._prepare(job, reader, sample)
                self.assertTrue(job.ready.is_set())
                self.assertTrue(json.loads(job.body)["empty_counter"])

            # Leave both samples pending to exercise burst backoff during a write stall.
            capture = Mock(return_value=region())
            o._poll(10, True, True, capture)
            prepare_next()
            self.assertTrue(o.edit_trigger.is_set())
            o._poll(10.25, True, True, capture)
            self.assertEqual(o.bursts, 1)
            self.assertEqual(capture.call_count, 2)
            prepare_next()
            self.assertFalse(o.edit_trigger.is_set())
            o._poll(10.5, True, True, capture)
            o._poll(10.75, True, True, capture)
            self.assertEqual(o.sampler.next_at, 11.25)
            o._poll(11, True, True, capture)
            self.assertEqual(o.drops, 0)
            o.edit_trigger.set()
            o._poll(11.1, False, False, None)
            self.assertFalse(o.edit_trigger.is_set())
            self.assertEqual(o.until, 0)

    @unittest.skipUnless(
        os.environ.get("PRIVATE_CARD_REPLAY"), "Private card replay optional"
    )
    def test_native_pack(self):
        directory = Path(os.environ["PRIVATE_CARD_REPLAY"])
        reader = Reader(Path(os.environ["ORDER_CARD_CONTROLS"]))
        examples = json.loads((directory / "manifest.json").read_text())
        self.assertTrue(examples)
        for item in examples:
            tile = cv.imread(str(directory / item["file"]))
            self.assertEqual(sha256(tile).hexdigest(), item["sha256"])
            # Preserve the original panel resampling phase for badge edges.
            reduced = cv.imread(str(directory / item["reference"]))
            self.assertEqual(sha256(reduced).hexdigest(), item["reference_sha256"])
            card = reader.decode(reduced, tile=tile)
            for key, want in item["expected"].items():
                self.assertEqual(card[key], want, (item["file"], key))

    @unittest.skipUnless(
        os.environ.get("PRIVATE_CARD_REPLAY"), "Private header replay optional"
    )
    def test_native_headers_and_interference(self):
        root = Path(os.environ["PRIVATE_CARD_REPLAY"])
        reader = editor.Reader(
            Path(os.environ["ORDER_CARD_CONTROLS"]).with_name("editor.npz")
        )
        headers = json.loads((root / "headers.json").read_text())
        self.assertTrue(headers)
        for entry in headers:
            crop = cv.imread(str(root / entry["file"]))
            self.assertEqual(sha256(crop).hexdigest(), entry["sha256"])
            # The editor reads only the top 252 rows.
            pixels = np.zeros((1019, crop.shape[1], 3), np.uint8)
            pixels[:252] = crop
            view = editor.reference(pixels)
            data = reader.decode(view, pixels=pixels)
            for key, value in entry["expected"].items():
                self.assertEqual(data["observed"][key], value, (entry["file"], key))
            for key, dx in editor.SIDES.items():
                if data["observed"][key] not in native.TIERS:
                    continue
                for start, stop in ((28, 62), (67, 132), (140, 216)):
                    blocked = view.copy()
                    blocked[64:103, dx + start : dx + stop] = 35
                    self.assertIsNone(reader.decode(blocked)["observed"][key])


class CompactWallet(unittest.TestCase):
    def render(self, text, scale, colour=(255, 235, 115), shift=0):
        a = np.zeros((60, 150, 3), np.uint8)
        end = 131 + shift
        for char in reversed(text):
            w, h, code = wallet_compact.FACES[scale][char]
            bits = np.unpackbits(np.frombuffer(bytes.fromhex(code), np.uint8))[: w * h]
            bottom = 43 if char == "," else 42 if char in "34579" else 40
            a[bottom - h : bottom, end - w : end][bits.reshape(h, w) > 0] = colour
            end -= w + 1
        return Image.fromarray(a)

    def test_wallet_letters_are_independently_calibrated(self):
        for i, font in enumerate(("bc", "f0")):
            for char, (w, h, _, mask) in COMPACT_FONTS[font].items():
                self.assertEqual(wallet_compact.FACES[i][char], (w, h, mask))

    @unittest.skipUnless(
        os.environ.get("PRIVATE_CARD_REPLAY"), "Private gold replay optional"
    )
    def test_native_wallet(self):
        root = Path(os.environ["PRIVATE_CARD_REPLAY"])
        for entry in json.loads((root / "wallet.json").read_text()):
            with Image.open(root / entry["file"]) as im:
                self.assertEqual(sha256(im.tobytes()).hexdigest(), entry["sha256"])
                self.assertEqual(wallet_reader.read_balance(im), entry["expected"])

    def test_exact_scale_and_protected_unknowns(self):
        for scale in (0, 1):
            for text in ("8,926,983", "2,746,980"):
                im = self.render(text, scale)
                self.assertEqual(
                    wallet_compact.read_compact(im), int(text.replace(",", ""))
                )
                self.assertIsNone(wallet_reader.read_balance(im))  # no coin
                for x, y in [
                    (x, y)
                    for x in range(40, 138)
                    for y in range(20, 46)
                    if im.getpixel((x, y))[0]
                ][::10]:
                    damaged = im.copy()
                    damaged.putpixel((x, y), (0, 0, 0))
                    self.assertIsNone(wallet_compact.read_compact(damaged))
            for bad in (
                self.render("1,284,053", scale, (255, 255, 255)),
                self.render("1,284,053", scale, shift=-5),
                self.render("1284053", scale),
                self.render("0,284,053", scale),
            ):
                self.assertIsNone(wallet_compact.read_compact(bad))

    def test_different_failures_are_preserved_and_repeats_deduplicated(self):
        with TemporaryDirectory() as d, patch.dict(
            os.environ, POM_CAPTURE_EVIDENCE="1"
        ):
            with Evidence(Path(d), "gold", "offline") as writer:
                for n in ("1,284,053", "1,284,053", "1,284,063"):
                    raw = self.render(n, 0, (255, 255, 255)).tobytes()
                    writer.record(
                        "wallet",
                        wallet_reader.BOX[:2],
                        lambda: raw,
                        None,
                        at="t",
                        reason="digits",
                        signature=wallet_failure_signature(raw),
                    )
            # Do not remove a slow temporary directory under the writer.
            writer.thread.join(timeout=8)
            self.assertFalse(writer.thread.is_alive())
            self.assertEqual((writer.written, writer.failed), (2, 0))
            for path in writer.folder.glob("*.png"):
                with Image.open(path) as im:
                    meta = json.loads(im.info["observation"])
                    self.assertEqual(meta["reason"], "digits")
                    self.assertIsNone(meta["value"])
