"""Synthetic exchange UI controls only. Private footage stays outside Git."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

import cv2 as cv
import numpy as np

from order_cards import Reader
from order_cards.calibrate import build
from order_cards.spans import sightings


def noise(seed, h, w):
    mono = np.random.default_rng(seed).integers(0, 255, (h, w), dtype=np.uint8)
    return cv.cvtColor(mono, cv.COLOR_GRAY2BGR)


ART = {"A": noise(101, 35, 53), "B": noise(102, 35, 53)}
EMPTY = noise(103, 19, 27)
SINGLE = noise(104, 19, 27)
DOUBLE = noise(105, 14, 15)


def with_ratio(card):
    card[60:74, 181:196] = DOUBLE
    for x, value in ((206, 2), (216, 4), (235, 1)):
        card[62:73, x : x + 6] = 255
        card[62 + value : 64 + value, x + 1 : x + 5] = 0
    card[71:73, 213:215] = 255
    card[66:68, 228:230] = 255
    card[71:73, 228:230] = 255
    return card


def render(label="listed", badges=("0", "12"), terms=("24", "12")):
    a = np.full((102, 330, 3), 50, np.uint8)
    a[2:17, 9:55] = noise(1, 15, 46)
    a[2:17, 275:322] = noise(2, 15, 47)
    a[27:46, 155:175] = noise(3, 19, 20)
    a[84:99, 95:236] = noise(
        {"listed": 4, "completed": 5, "cancelled": 6}[label], 15, 141
    )
    for i, (x, cx, name) in enumerate(((11, 116, "A"), (268, 210, "B"))):
        a[42:69, x + 5 : x + 46] = cv.resize(
            ART[name], (41, 27), interpolation=cv.INTER_AREA
        )
        for j, d in enumerate(badges[i]):
            a[25:42, x + 8 * j : x + 8 * (j + 1)] = noise(10 + int(d), 17, 8)
        for j, d in enumerate(terms[i]):
            left = cx - len(terms[i]) * 5 + 10 * j + 2
            # Distinct connected test glyphs, independent of system fonts.
            glyph = np.full((12, 6), 255, np.uint8)
            glyph[1 + int(d) : 3 + int(d), 1:5] = 0
            a[31:43, left : left + 6] = glyph[:, :, None]
    return a


def sample(*items, sec=0, counter=None, gap=None, centered=False):
    p = np.full((764, 758, 3), 32, np.uint8)
    for x, y, card in items:
        p[y : y + 102, x : x + 330] = card
    if counter is None:
        counter = EMPTY if not items else (SINGLE if len(items) == 1 else 0)
    p[166:185, 714:741] = counter
    return dict(
        at=f"2026-01-01T00:00:{sec:02d}+00:00",
        layout="centered" if centered else "inventory",
        xywh=[578 if centered else 244, 156, 758, 764],
        digest=sha256(p).hexdigest(),
        pixels=p,
        gap=gap,
    )


class TestCards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def controls():
            for label, badges in [
                ("listed", ("0", "12")),
                ("completed", ("24", "0")),
                ("cancelled", ("0", "1")),
            ]:
                yield (
                    render(label, badges),
                    label,
                    ("24", "12"),
                    [(k, b, [8] * len(b)) for k, b in zip(ART, badges)],
                )

        with TemporaryDirectory() as d:
            dest = Path(d) / "controls.npz"
            build(
                controls(),
                EMPTY,
                dest,
                single_counter=SINGLE,
                ratios=[(with_ratio(render("completed")), "2.4:1")],
                double=DOUBLE,
            )
            cls.r = Reader(dest, ART)

    def read(self, *args, **kwargs):
        packet = self.r.read(sample(*args, **kwargs), session="one")
        json.dumps(packet, allow_nan=False)
        return packet

    def test_terms_are_not_counters_or_market(self):
        for label, badges, expected in [
            ("listed", ("0", "12"), "listed"),
            ("listed", ("4", "10"), "partial"),
            ("completed", ("24", "0"), "completed"),
            ("cancelled", ("0", "12"), "cancelled"),
        ]:
            with self.subTest(label=label, badges=badges):
                packet = self.read((19, 221, render(label, badges)))
                (c,) = packet["cards"]
                self.assertFalse(packet["gaps"])
                self.assertEqual(
                    (c["take"], c["give"], c["requested"], c["offered"]),
                    ("A", "B", 24, 12),
                )
                self.assertEqual(c["status"], expected)
                self.assertEqual(c["label"], label)
                self.assertEqual(c["collectible"], int(badges[0]))
                self.assertEqual(c["sell_badge"], int(badges[1]))
                self.assertEqual(c["requested_per_offered"], 2)
                self.assertIsNone(c["completed_ratio_text"])
                self.assertNotIn("collected", c)
                self.assertNotIn("order_id", c)
                self.assertEqual(c["xywh"], [263, 377, 330, 102])

    def test_missing_buy_counter_preserves_terms_and_remainder_only(self):
        for rest in ("1", "10", "11", "12"):
            with self.subTest(rest=rest):
                card = render(badges=("", rest))
                packet = self.read((19, 221, card))
                (c,) = packet["cards"]
                self.assertEqual((c["label"], c["status"]), ("listed", "listed"))
                self.assertEqual((c["take"], c["give"], c["requested"], c["offered"]),
                                 ("A", "B", 24, 12))
                self.assertEqual((c["sell_badge"], c["remaining"]), (int(rest), int(rest)))
                self.assertIsNone(c["buy_badge"])
                self.assertIsNone(c["collectible"])
                self.assertEqual(c["reasons"], ["buy_badge"])
                self.assertEqual(packet["gaps"][0]["fields"], c["reasons"])
                self.assertEqual(c["field_visibility"]["buy_badge"], "unreadable")
                self.assertEqual(c["field_confidence"]["buy_badge"], 0)
                self.assertGreater(c["field_confidence"]["sell_badge"], 0)
                self.assertTrue(c["ambiguous"])
                self.assertFalse(c["occluded"])
                self.assertEqual((c["visibility"], c["confidence"]), ("partial", 0))

    def test_listing_zero_and_conflicting_counters_still_need_review(self):
        for buy, sell in [("0", "1"), ("0", "11"), ("1", "12"),
                          ("", "0"), ("1", "0"), ("", "21"), ("1", "21")]:
            with self.subTest(buy=buy, sell=sell):
                (c,) = self.read((19, 221, render(badges=(buy, sell))))["cards"]
                self.assertIn("inconsistent_listing", c["reasons"])
                self.assertEqual(c["status"], "listed")
                self.assertTrue(c["ambiguous"])
                self.assertEqual(c["collectible"], int(buy) if buy else None)
                self.assertEqual(c["remaining"], int(sell))
                self.assertEqual(c["field_visibility"]["buy_badge"],
                                 "visible" if buy else "unreadable")

    def test_counter_occlusion_cannot_inherit_a_fill(self):
        a = render(badges=("4", "10"))
        (clear,) = self.read((19, 221, a))["cards"]
        self.assertEqual(clear["status"], "partial")
        for x, hidden, remaining, collectible in [
            (11, "buy_badge", 10, None), (268, "sell_badge", None, 4),
            (194, "offered", None, 4),
        ]:
            with self.subTest(hidden=hidden):
                blocked = a.copy()
                blocked[29:34, x:x+5] = (190, 0, 170)
                (c,) = self.read((19, 221, blocked), sec=1)["cards"]
                self.assertEqual(c["reasons"], [hidden, "incomplete_view"])
                self.assertEqual(c["field_visibility"][hidden], "covered")
                self.assertIsNone(c[hidden])
                self.assertEqual(c["field_confidence"][hidden], 0)
                self.assertTrue(c["occluded"])
                self.assertTrue(c["ambiguous"])
                self.assertEqual(c["status"], "listed")
                self.assertEqual((c["remaining"], c["collectible"]), (remaining, collectible))
                self.assertEqual(c["sell_badge"], None if hidden == "sell_badge" else 10)
                (again,) = self.read((19, 221, a), sec=2)["cards"]
                self.assertEqual(again["status"], "partial")
                self.assertFalse(again["ambiguous"])

    def test_partial_information_does_not_erase_a_currency_conflict(self):
        card = render(badges=("", "11"))
        card[42:69, 273:314] = card[42:69, 16:57]
        (c,) = self.read((19, 221, card))["cards"]
        self.assertIn("same_currency", c["reasons"])
        self.assertIn("buy_badge", c["reasons"])
        self.assertNotIn("inconsistent_listing", c["reasons"])
        self.assertIsNone(c["take"])
        self.assertIsNone(c["give"])
        self.assertEqual(c["remaining"], 11)

    def test_terminal_with_residual_requires_review(self):
        (c,) = self.read((19, 221, render("completed", ("20", "2"))))["cards"]
        self.assertTrue(c["ambiguous"])
        self.assertEqual(c["reasons"], ["terminal_counters"])
        self.assertEqual(c["status"], "completed")
        self.assertIsNone(c["remaining"])
        self.assertEqual((c["buy_badge"], c["sell_badge"]), (20, 2))

    def test_occlusion_never_supplies_the_last_reading(self):
        a = render()
        clear = self.read((19, 221, a))
        a[:, 274:] = 0
        covered = self.read((19, 221, a), sec=1)
        (c,) = covered["cards"]
        self.assertTrue(c["occluded"])
        self.assertTrue(c["ambiguous"])
        self.assertIsNone(c["give"])
        self.assertIsNone(c["sell_badge"])
        self.assertEqual(c["requested"], 24)
        self.assertEqual(c["field_visibility"]["take"], "visible")
        self.assertEqual(c["field_confidence"]["give"], 0.0)
        self.assertEqual(len(list(sightings([clear, covered]))), 2)
        self.assertTrue(covered["gaps"])

    def test_cursor_and_unknown_suffix_are_not_zeros_or_shorter_stacks(self):
        a = render()
        a[25:42, 276:284] = noise(88, 17, 8)
        a[30:39, 11:17] = (190, 0, 170)
        c = self.r.decode(a)
        self.assertIsNone(c["buy_badge"])
        self.assertIsNone(c["sell_badge"])
        self.assertIsNone(c["remaining"])
        self.assertTrue(c["ambiguous"])

    def test_unavailable_and_verified_empty_are_distinct(self):
        packet = self.read(counter=SINGLE)
        self.assertFalse(packet["empty_counter"])
        self.assertEqual(packet["gaps"][0]["reason"], "unresolved_grid")
        self.assertFalse(packet["cards"])
        self.assertTrue(self.read()["empty_counter"])
        conflict = self.read((19, 221, render()), counter=EMPTY)
        self.assertTrue(conflict["cards"][0]["ambiguous"])
        self.assertIn("counter_conflict", conflict["cards"][0]["reasons"])

    def test_multiple_slots_are_not_identity(self):
        a = render()
        ident = self.read((19, 221, a), (388, 221, a), (19, 334, a), centered=True)
        self.assertEqual(len(ident["cards"]), 3)
        self.assertEqual(len({c["slot"] for c in ident["cards"]}), 3)
        self.assertEqual(len({c["card_digest"] for c in ident["cards"]}), 1)
        self.assertEqual(ident["cards"][0]["xywh"][0], 597)
        self.assertEqual(ident["gaps"][0]["reason"], "unresolved_grid")
        moved = self.read((388, 221, a), sec=1)
        self.assertEqual(len(list(sightings([ident, moved]))), 4)
        self.assertFalse(moved["gaps"])

    def test_repeats_gaps_and_return(self):
        item = (19, 221, render())
        packets = [
            self.read(item),
            self.read(item, sec=1),
            self.read(sec=2),
            self.read(item, sec=3),
            self.read(item, sec=4, gap={"reason": "queue_full"}),
            self.read(item, sec=51),
            self.read((388, 221, item[2]), sec=52),
        ]
        spans = list(sightings(packets))
        self.assertEqual([s["samples"] for s in spans], [2, 1, 1, 1, 1])
        self.assertEqual(spans[0]["last_seen_utc"], packets[1]["at"])
        self.assertNotIn("completed", json.dumps(spans))
        self.assertEqual(packets[4]["gaps"][0]["reason"], "queue_full")

    def test_clocks_layout_and_hash_checked(self):
        for edit in [
            dict(at="2026-01-01T00:00:00"),
            dict(digest="fake"),
            dict(xywh=[0, 0, 758, 764]),
            dict(layout="other"),
        ]:
            with self.assertRaises(ValueError):
                self.r.read(sample() | edit, session="a")

    def test_card_in_editor_is_ignored(self):
        self.assertEqual(self.read((19, 40, render()))["cards"], [])

    def test_ratio_requires_punctuation_arrow_and_completion(self):
        a = with_ratio(render("completed", ("24", "0")))
        self.assertEqual(self.r.decode(a)["completed_ratio_text"], "2.4:1")
        for y, x in [(71, 213), (66, 228), (71, 228), (60, 181)]:
            damaged = a.copy()
            damaged[y : y + 10, x : x + (15 if x == 181 else 2)] = 50
            self.assertIsNone(self.r.decode(damaged)["completed_ratio_text"])
        self.assertIsNone(self.r.decode(with_ratio(render()))["completed_ratio_text"])

    def test_cached_pixels_do_not_share_evidence(self):
        a = render()
        p = self.read((19, 221, a), (388, 221, a))
        p["cards"][0]["field_visibility"]["take"] = "covered"
        self.assertEqual(p["cards"][1]["field_visibility"]["take"], "visible")
        q = self.read((19, 221, a), sec=30)
        self.assertEqual(q["cards"][0]["field_visibility"]["take"], "visible")
        self.assertEqual(q["cards"][0]["first_seen_utc"], q["at"])

    def test_native_geometry_through_reader(self):
        for centered in (False, True):
            s = sample((19, 221, render()), centered=centered)
            base = s["xywh"][0]
            width = round((base + 758) * 4 / 3) - round(base * 4 / 3)
            a = cv.resize(s["pixels"], (width, 1019))
            s.update(
                xywh=[round(base * 4 / 3), 208, width, 1019],
                pixels=a,
                digest=sha256(a).hexdigest(),
            )
            (c,) = self.r.read(s, session="test")["cards"]
            self.assertEqual(c["layout"], s["layout"])
            x, y, w, h = c["xywh"]
            tile = a[y - 208 : y - 208 + h, x - s["xywh"][0] : x - s["xywh"][0] + w]
            self.assertEqual(c["card_digest"], sha256(tile.copy()).hexdigest())


if __name__ == "__main__":
    unittest.main()
