"""Offline card-field regressions. Synthetic icons, glyphs and panels only."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import cv2 as cv
import numpy as np

from order_cards import native
from order_cards.archive import Store, read_events
from order_cards.reader import Icons
from test_capture_intermediate import badge, face
import test_order_cards as cards


class TierEvidence(unittest.TestCase):
    # A synthetic face large enough to prove exposed base art beneath
    # the missing third stem, independently of the two present ones.
    family = native.FAMILIES[0]
    sprite = cards.ART["A"] // 2 + 32
    bank = Icons({family: sprite})

    def identity(self, tile, left):
        base, score = self.bank.native_family(tile, left)
        self.assertEqual(base, self.family)
        return native.currency(base, score, tile, left, self.bank.sprites[base])[0]

    def test_shared_baseline_needs_complete_cap_and_shaft(self):
        for left in (16, 358):
            for stems, prefix in [(2, "Greater "), (3, "Perfect ")]:
                a = np.full((136, 440, 3), 40, np.uint8)
                a[57:92, left+7:left+60] = self.sprite
                self.assertEqual(self.identity(a, left), self.family)
                for i in range(stems):
                    x = left + 60 - 6*i
                    a[79:92, x:x+2] = 255
                    a[78, x] = 231
                    a[78, x+1] = 247 if i == 0 else 253
                self.assertEqual(self.identity(a, left), prefix + self.family)
                x = left + 60
                for region in (
                    (78, x), (91, slice(x, x+2)), (86, x),
                    (slice(77, 93), slice(x-1, x+3)),
                ):
                    with self.subTest(left=left, stems=stems, region=region):
                        bad = a.copy()
                        bad[region] = 40
                        self.assertIsNone(self.identity(bad, left))
                # One whole extra row is not a staggered antialiased cap.
                a[78, x-6:x-4] = 255
                self.assertIsNone(self.identity(a, left))


def printed(digit):
    # Shape alphabet only, drawn on arbitrary colour rather than an item.
    forms = {
        "5": ["..bbbbbbbb.", ".b#######db", ".b########b", ".b##ddddcb.",
              ".a#dbbbbb..", "bd#db......", "bd##bbbb...", "bd#####db..",
              ".bbc#####b.", "...bbb###ab", ".....b####b", "......b###b",
              "......b###b", ".....ba###b", ".....b###b.", "...bbc###b.",
              ".bbc####b..", ".#####ab...", ".bbbbbb...."],
        "6": [".....bbbbb..", "...bb#####b.", "..bc#######b", ".bc###bbba#b",
              ".b###b...bb.", "b###b.......", "b###b.bb....", "b###baddab..",
              "b#########b.", "d###cbb####b", "d##db..b###b", "d##db..b###c",
              "d###b..bd##d", "b###b..bd##b", "b###b..bd##b", "b###cb.b###b",
              ".b###abd##b.", "..b######b..", "...bcddbb..."],
    }
    return forms[digit]


class BadgeEvidence(unittest.TestCase):
    def test_chromatic_space_and_last_glyph_outline(self):
        for left in (16, 358):
            for digit in ("5", "6"):
                a = face()
                a[:, :, 0] = 200
                a[32, left+2:left+60] = 255
                y, x = (37, left) if digit == "5" else (35, left+1)
                for j, row in enumerate(printed(digit)):
                    for i, mark in enumerate(row):
                        if mark != ".":
                            a[y+j, x+i] = {"b": 0, "#": 255, "c": 216, "d": 243, "a": 183}[mark]
                end = x + len(row)
                if digit == "6":
                    a[46:48, end] = 0  # black immediately outside the verified shade
                self.assertEqual(native.outlined_badge(a, left, None, ()), (int(digit), 1.))
                for region, paint in (
                    ((45, end), 0), ((47, end+1), 0), ((44, end+2), 216),
                    ((42, left+2), 50), ((32, left+8), 80),
                    ((slice(35, 57), slice(end+3, end+9)), (80, 90, 130)),
                ):
                    with self.subTest(left=left, digit=digit, region=region):
                        bad = a.copy()
                        bad[region] = paint
                        self.assertIsNone(native.outlined_badge(bad, left, None, ()))

    def test_printed_zero_grey_collision_needs_independent_tail(self):
        a = face()
        end = badge(a, 16, "0")
        a[42, end+2] = 183
        ref = cards.noise(45, 17, 50)
        self.assertIsNone(native.outlined_badge(a, 16, ref, ()))
        self.assertIsNone(native.outlined_badge(a, 16, ref, [ref[::-1]]))
        self.assertEqual(native.outlined_badge(a, 16, ref, [ref])[0], 0)
        a[43, end+2] = 216
        self.assertIsNone(native.outlined_badge(a, 16, ref, [ref]))
        a[43, end+2] = 0
        self.assertIsNone(native.outlined_badge(a, 16, ref, [ref]))

    def test_saved_packet_keeps_print_without_identity_or_label(self):
        cards.TestCards.setUpClass()
        reader = cards.TestCards.r
        with TemporaryDirectory() as folder:
            path = Path(folder) / "test.sqlite3"
            store = Store(path)
            try:
                for tick, (label, amount) in enumerate([
                    ("completed", "0"), ("completed", "1"), (None, "11"),
                    ("completed", None), ("completed", "covered"),
                ]):
                    card = cards.render(label or "listed")
                    if not label:
                        card[84:99, 95:236] = 32
                    sample = cards.sample((19, 221, card), sec=tick)
                    a = cv.resize(sample["pixels"], (1011, 1019), interpolation=cv.INTER_NEAREST_EXACT)
                    tile = a[295:431, 25:465]
                    for left in (16, 358):
                        roi = np.s_[33:101, left-2:left+66]
                        tile[roi] = face()[roi]//2 + 100
                    badge(tile, 16, "11")
                    if amount is None:
                        tile[58:91, 365:419] = 80  # grey art without print
                    elif amount == "covered":
                        badge(tile, 358, "0")
                        tile[40:55, 388:399] = (200, 10, 200)
                    else:
                        badge(tile, 358, amount)
                    sample.update(xywh=[325, 208, 1011, 1019], digest=sha256(a).hexdigest(), pixels=a)
                    seq = store.save("test", sample, reader.calibration)
                    store.decode(seq, reader)
                    event, = read_events(path, seq-1)
                    packet = event["packet"]
                    c, = packet["cards"]
                    self.assertEqual((c["give"], c["take"], c["label"]), (None, None, label))
                    self.assertEqual((c["buy_badge"], c["collectible"]), (11, 11))
                    held = int(amount) if amount not in (None, "covered") else None
                    self.assertEqual(c["sell_badge"], held)
                    self.assertEqual(c["remaining"], 0 if held == 0 else None)
                    self.assertEqual("terminal_counters" in c["reasons"], amount == "1")
                    self.assertEqual(c["field_visibility"]["sell_badge"],
                                     "covered" if amount == "covered" else
                                     "unreadable" if amount is None else "visible")
                    self.assertEqual(c["field_confidence"]["sell_badge"], float(held is not None))
                    self.assertTrue(c["ambiguous"])
                    self.assertEqual(c["confidence"], 0)
                    self.assertEqual(c["reasons"], packet["gaps"][0]["fields"])
                    self.assertEqual(c["card_digest"], sha256(tile.tobytes()).hexdigest())
                    self.assertEqual(c["first_seen_utc"], packet["at"])
            finally:
                store.close()
