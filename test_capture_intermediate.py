"""Generated print, independent fields, cursor guards and evidence-only points."""
from hashlib import blake2b
import unittest
from unittest.mock import patch

import numpy as np

import currency_tab as ct
import inventory_evidence as inv
from order_cards import native
import test_order_cards as cards
from test_capture_print import paint, texture


# Ink only. '.' is the underlying arbitrary texture.
FONT = {
    "1": ["....bbb.", "..bbc#db", ".b#####b", ".######b", ".bab###b"]
         + ["...b###b"] * 11 + ["....bbb."],
    "0": [".....bbbbb....", "...bb#####b...", "..bc#######b..", ".ba##dbb####b.",
          ".b###b..b###db", "ba##b....b###b", "b###b....b###b", "b###b....b###b",
          "b###b....bd##b", "b###b....bd##b", "b###b....bd##b", "b###b....b###b",
          "b####b...b##cb", ".b###bbbb###b.", ".b####ab###b..", "..b#######b...",
          "...bbdddbb...."],
}


def badge(t, left, word, line=5):
    t[27+line, left+2:left+60] = 255
    if word == "0":
        t[58:91, left+7:left+61] = 80
    x = left-1
    for digit in word:
        for j, row in enumerate(FONT[digit]):
            for i, mark in enumerate(row):
                if mark != ".":
                    t[32+line+j, x+i] = {"b": 0, "#": 255, "c": 216, "d": 243, "a": 183}[mark]
        x += len(row)+1
    t[40:43, x+2] = 255
    return x


def face():
    return np.random.default_rng(3).integers(12, 180, (136, 440, 3), np.uint8)


class Counters(unittest.TestCase):
    def test_outline_suffix_zero_and_rim(self):
        for left in (16, 358):
            for line in (5, 6):
                for word in ("0", "1", "11", "10", "101"):
                    with self.subTest(left=left, line=line, word=word):
                        t = face()
                        end = badge(t, left, word, line)
                        self.assertEqual(native.outlined_badge(t, left, None, ()), (int(word), 1.))
                        for region in (
                            (27+line, left+20), (34+line, left+1), (40, end+3),
                            (slice(33+line, 48+line), slice(end, end+7)),
                        ):
                            bad = t.copy()
                            bad[region] = 183
                            self.assertIsNone(native.outlined_badge(bad, left, None, ()))
                        t[58:91, left+7:left+61] = (100, 70, 0) if word == "0" else 60
                        self.assertIsNone(native.outlined_badge(t, left, None, ()))
        for word in ("01", "00", "11"):
            t = face()
            badge(t, 16, word)
            if word == "11":
                t[39:44, 25:31] = 110  # broken second character
            self.assertIsNone(native.outlined_badge(t, 16, None, ()))

    def test_half_pixel_edge_needs_same_reduced_value_clean_ink_and_right_side(self):
        t = face()
        for center, x, w, value in ((155, 29, 6, 1), (280, 31, 9, 2)):
            marks = [(x, 5, w, 15, str(value))]
            residue = np.zeros((27, 66), np.uint8)
            with patch.object(native, "_print", return_value=(marks, residue)):
                prior = (value, .99)
                self.assertEqual(native.resolve_term(t, center, prior), prior)
                self.assertIsNone(native.resolve_term(t, center)[0])
                self.assertIsNone(native.resolve_term(t, center, (3, .99))[0])
                self.assertIsNone(native.resolve_term(t, 435-center, prior)[0])
                # Even with no inter-digit gap, the other end of this
                # column's allowed span cannot admit a truncated prefix.
                shift = 3 if center == 155 else -3
                marks[0] = (x+shift, 5, w, 15, str(value))
                self.assertIsNone(native.resolve_term(t, center, prior)[0])
                marks[0] = (x, 5, w, 15, str(value))
                residue[10, 42] = 255
                self.assertIsNone(native.resolve_term(t, center, prior)[0])

    def test_missing_positive_and_zero_are_distinct_in_full_decode(self):
        cards.TestCards.setUpClass()
        reader = cards.TestCards.r
        with patch.object(reader, "tails", {}), patch.object(reader, "badge", return_value=(None, 0.)):
            for word, expected in (("1", "partial"), ("0", "listed"), (None, "listed")):
                t = face()
                if word:
                    badge(t, 16, word)
                badge(t, 358, "11", line=6)
                frame = cards.render("listed", ("0", "12"))
                q = reader.decode(frame, tile=t)
                self.assertEqual((q["sell_badge"], q["remaining"], q["status"]), (11, 11, expected))
                self.assertEqual(q["buy_badge"], int(word) if word else None)
                self.assertEqual("inconsistent_listing" in q["reasons"], word == "0")
                self.assertEqual(q["field_visibility"]["buy_badge"], "visible" if word else "unreadable")
                frame[26:40, 12:21] = (200, 10, 200)
                q = reader.decode(frame, tile=t)
                self.assertEqual(q["field_visibility"]["buy_badge"], "covered")
                self.assertEqual((q["buy_badge"], q["remaining"]), (None, 11))
            result = reader.decode(cards.render("completed", ("24", "0")), tile=t)
            self.assertIn("terminal_counters", result["reasons"])
            self.assertIsNone(result["remaining"])


class GroupedTerms(unittest.TestCase):
    def test_shade_masks_must_reproduce_the_existing_print_alphabet(self):
        self.assertEqual(len(native._SHADED), 10)
        from hashlib import sha256

        for (width, height, _), (digit, packed) in native._SHADED.items():
            bits = np.unpackbits(np.frombuffer(bytes.fromhex(packed), np.uint8))
            core = bits[:width*height].reshape(height, width).astype(bool)
            key = (width, height, sha256(core).hexdigest()[:14])
            self.assertEqual(native._CLEAN[key], digit)

    @staticmethod
    def term():
        band = np.full((27, 66, 3), (128, 169, 183), np.uint8)
        glyph = ["......###..", ".....+###..", ".....###+..", "....####+..",
                 "...##.##+..", "...##.##+..", "..##..##+..", "..##..##+..",
                 ".##...##+..", ".##...##+..", "###+++###+#", "###########",
                 "##########.", "......##+..", "......##+..", "......###..",
                 "......###.."]
        for y, row in enumerate(glyph):
            for x, mark in enumerate(row):
                if mark != ".":
                    band[5+y, 12+x] = 255 if mark == "#" else (252, 255, 255)
        band[7, 20] = 255  # saturated edge joined to the opaque stroke
        comma = np.array([[1, 1, 1], [1, 1, 1], [0, 1, 1], [1, 1, 0], [1, 0, 0]], bool)
        band[18:23, 25:28][comma] = 255
        for x in (30, 39, 48):
            ink = np.array([list(line) for line in FONT["1"]])[1:-1, 1:-1] == "#"
            band[5:20, x:x+6][ink] = 255
        t = face()
        t[36:63, 122:188] = band
        return t

    def test_exact_inner_and_outer_ink_with_grouping(self):
        t = self.term()
        self.assertEqual(native.term(t, 155), 4111)
        self.assertIsNone(native.resolve_term(t, 155, (411, .98))[0])
        # Missing core, extra shine, damaged antialias, broken punctuation
        # and a clipped trailing digit must all veto.
        for x, y, level in ((18, 5, 254), (21, 7, 255), (20, 8, 248),
                            (25, 18, 0), (53, 6, 0), (36, 4, 255)):
            bad = t.copy()
            bad[36+y, 122+x] = level
            with self.subTest(x=x, y=y):
                self.assertIsNone(native.term(bad, 155))
        self.assertFalse(any(m[-1] == "4" for m in native._print(t[36:63, 122:188])[0]))


class BagPoints(unittest.TestCase):
    def test_proof_is_local_to_the_same_artwork_and_single_exposed_digit(self):
        name = "Perfect Essence of Battle"
        held = name, None, "digits", .98
        pos = ct.BAG[28]
        t = texture()
        end = paint(t, "1", 7, 5)
        t[12:15, end+2:end+4] = 255
        digest = blake2b(t[20:67, 2:67].tobytes(), digest_size=16).digest()
        reader = object.__new__(inv.Reader)
        reader.backgrounds, reader.base_art, reader.panel_art, reader._matches = {}, {}, {}, {}

        def matched(other, runner):
            reader._matches[pos] = (digest, held, (other, .98, runner))

        matched(name, .89)
        expected = name, 1, None, .98
        self.assertEqual(inv.observed_stack(reader, t, pos, held), expected)
        self.assertEqual(inv.observed_stack(reader, t, ct.BAG[29], held), held)
        for change in ((30, 37), (6, 11), (10, end+3)):
            bad = t.copy()
            bad[change] = 243
            self.assertEqual(inv.observed_stack(reader, bad, pos, held), held)
        for other, score in ((name, .975), ("Greater Essence of Battle", .85)):
            matched(other, score)
            self.assertEqual(inv.observed_stack(reader, t, pos, held), held)
        matched(name, .89)
        for issue in ("icon", "highlighted", "obscured", None):
            raw = name, None, issue, .98
            self.assertEqual(inv.observed_stack(reader, t, pos, raw), raw)
        reader.panel_art["bag", name] = object()
        self.assertEqual(inv.observed_stack(reader, t, pos, held), held)
        reader.panel_art.clear()
        with patch.object(ct.Reader, "read_slot", return_value=held):
            reader._collect = []
            self.assertEqual(inv.Reader.read_slot(reader, t, pos, None, bag=True), held)
            self.assertEqual(reader._collect, [(pos, expected)])
            rows = [(p, expected if p == pos else held) for p in ct.BAG]
            self.assertEqual(inv._coverage(reader, rows, None)["mask"].count("+"), 1)
            self.assertEqual(inv._coverage(reader, rows, set())["mask"][28], "c")
