"""Offline exchange replays. No exchange inputs, network or model needed."""
import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import arbitrage_opportunity as arb
import ocr_watchdog as ocr


def html_table(side, rows, header="th"):
    body = "".join(f"<tr><td>{ratio} : 1</td><td>{stock:,}</td></tr>" for ratio, stock in rows)
    return (f'<table><thead><tr><th colspan="2"><strong>{side} TRADES</strong></th></tr></thead>'
            f'<tbody><tr><{header}><strong>Ratio</strong></{header}>'
            f'<{header}><strong>Stock</strong></{header}></tr>{body}</tbody></table>')


AVAILABLE = [(268, 804), (267, 1602), (266, 5852), (265, 25705), (264, 1584)]
COMPETING = [(270, 5), (272, 1), (273, 1), (274, 21), (275, 29)]
HTML = (html_table("AVAILABLE", AVAILABLE + [("&lt; 264", 312760)]) +
        html_table("COMPETING", COMPETING + [("&gt; 275", 787)]))
DECIMALS = (html_table("AVAILABLE", [("19.60", 2411), ("19.60", 12740), ("19.57", 137),
                                    ("19.56", 176), ("19.52", 566), ("&lt; 19.52", 415281)], "td") +
            html_table("COMPETING", [("19.70", 20), ("19.75", 100), ("19.80", 98),
                                    ("19.80", 705), ("19.83", 180), ("&gt; 19.83", 16058)], "td"))
MARKDOWN = """**AVAILABLE TRADES**

| Ratio | Stock |
|---|---|
| 270 : 1 | 810 |
| 269 : 1 | 548 |
| 265 : 1 | 795 |
| 262 : 1 | 8,122 |
| 261 : 1 | 5,742 |
| < 261 : 1 | 305,040 |

**COMPETING TRADES**

| Ratio | Stock |
|---|---|
| 274 : 1 | 13 |
| 274.50 : 1 | 2 |
| 275 : 1 | 149 |
| 275.50 : 1 | 4 |
| 276 : 1 | 1 |
| > 276 : 1 | 723 |"""


class SparseBookTests(unittest.TestCase):
    """Exercise all depths without checking anyone's market screenshots into Git."""

    def setUp(self):
        from exchange_digits import DigitReader, EMPTY_PROFILES

        self.reader = DigitReader()
        self.profiles = EMPTY_PROFILES
        self.assertEqual(set(EMPTY_PROFILES), {
            start + round(30.7 * i) for start in (94, 355) for i in range(1, 6)
        })
        # Independently known luminance and contrast for the synthetic paper.
        self.enterContext(patch.dict(EMPTY_PROFILES, {
            y: ([100 + i * 10] * 12, [100] * 12)
            for i, y in enumerate(sorted(EMPTY_PROFILES))
        }))

    @staticmethod
    def stripe(image, start, index):
        y = start + round(30.7 * index)
        return image[y-14:y+14, 4:246]

    def frame(self, available, competing):
        import numpy as np
        image = np.full((520, 270), 100, dtype=np.uint8)
        for start, depth in ((94, available), (355, competing)):
            for i in range(6):
                row = self.stripe(image, start, i)
                if i:
                    level = self.profiles[start + round(30.7 * i)][0][0]
                    row[:, ::2] = level - 5
                    row[:, 1::2] = level + 5
                if i < depth:
                    for x, column in ((40, "ratio"), (70, "ratio"), (177, "stock")):
                        glyph = self.reader.templates[column][1]
                        row[5:5+glyph.shape[0], x:x+glyph.shape[1]] = glyph
                    for y in (11, 18):
                        row[y:y+3, 58:61] = 255
        return image

    def test_all_depth_pairs_and_no_unnecessary_model_load(self):
        from contextlib import redirect_stdout
        import io
        with redirect_stdout(io.StringIO()), patch.object(
                ocr.BookReader, "load_model", side_effect=AssertionError("unnecessary fallback")):
            engine = ocr.BookReader(digits_first=True)
            for left in range(1, 6):
                for right in range(1, 6):
                    with self.subTest(left=left, right=right), patch(
                            "cv2.imread", return_value=self.frame(left, right)):
                        self.assertEqual(engine.read("book.png"), {
                            ocr.SIDES[0]: [(1.0, 1)] * left,
                            ocr.SIDES[1]: [(1.0, 1)] * right,
                        })

    def test_desktop_verifies_sparse_depth_against_png_on_each_side(self):
        import cv2
        with tempfile.TemporaryDirectory() as temp:
            shared = Path(temp)
            folder = shared / "completed"
            folder.mkdir()
            lot = "scan_000001_000"
            meta = dict(scan_id=1, lot_id=lot, currency_have="Vaal Orb",
                        currency_want="Orb of Alchemy", league="Test",
                        session="test", timestamp_utc="2026-01-01 00:00:00")
            (folder / f"{lot}.json").write_text(json.dumps(meta))
            for depths in ((4, 5), (5, 4), (2, 3)):
                self.assertTrue(cv2.imwrite(str(folder / f"{lot}.png"), self.frame(*depths)))
                rows = arb.pd.DataFrame([
                    dict(meta, trade_type=side, row_num=i+1, ratio=1.0, stock=1)
                    for side, count in zip(ocr.SIDES, depths) for i in range(count)
                ])
                arb.check_captures(rows, 1, shared, "Test", session="test")
                for side, count in zip(ocr.SIDES, depths):
                    last = rows[(rows.trade_type == side) & (rows.row_num == count)]
                    altered = [rows.drop(last.index)]
                    if count < 5:
                        altered.append(arb.pd.concat([rows, last.assign(row_num=count+1)]))
                    for bad in altered:
                        with self.subTest(depths=depths, side=side, length=len(bad)):
                            with self.assertRaisesRegex(ValueError, f"Incomplete {side}"):
                                arb.check_captures(bad, 1, shared, "Test", session="test")

    def test_no_skipping_empty_side_interior_holes_or_deeper_stock(self):
        for start in (94, 355):
            for depth in (0, 1, 2, 3, 4):
                image = self.frame(depth, depth)
                if depth:
                    # An apparent blank followed by ink, including the sixth
                    # aggregate line, cannot establish a short book.
                    self.stripe(image, start, depth+1)[9, 181] = 255
                with self.subTest(start=start, depth=depth), patch("cv2.imread", return_value=image):
                    with self.assertRaises(ValueError):
                        self.reader.read("book.png")

    def test_incomplete_or_damaged_last_row_is_never_blank(self):
        import cv2
        for start in (94, 355):
            for i in range(1, 5):
                for damage in ("ratio", "stock", "black", "flat", "dim", "dot", "outline"):
                    image = self.frame(i, i)
                    row = self.stripe(image, start, i)
                    full = self.stripe(self.frame(5, 5), start, i)
                    if damage == "ratio":
                        row[:, 132:] = full[:, 132:]
                    elif damage == "stock":
                        row[:, :130] = full[:, :130]
                    elif damage == "black":
                        row[:] = 0
                    elif damage == "flat":
                        row[:, 151:198] = int(row.mean())
                    elif damage == "dim":
                        row[:] = cv2.addWeighted(row, .8, full, .2, 0)
                    elif damage == "dot":
                        row[10:13, 58:61] = 255
                    else:
                        row[6:22, 43] = 12
                    with self.subTest(start=start, row=i, damage=damage), patch(
                            "cv2.imread", return_value=image):
                        with self.assertRaises(ValueError):
                            self.reader.read("book.png")


class OcrTests(unittest.TestCase):
    def test_visually_checked_decimal_ratios(self):
        """Expected strings transcribed from images, independent of the old CSV."""
        import cv2
        from exchange_digits import DigitReader
        root = Path(__file__).parent
        with (root/"test_data"/"exchange_decimal_cases.csv").open(newline="") as stream:
            cases = list(csv.DictReader(stream))
        self.assertEqual(len(cases), 88)
        reader = DigitReader()
        checked = 0
        for case in cases:
            path = root/"screenshots"/"processed"/(case["capture"]+".png")
            if not path.exists():
                continue
            y = {"available_trades":94, "competing_trades":355}[case["side"]]
            y += round(30.7 * (int(case["row"])-1))
            cell = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)[y-14:y+14, 4:134]
            with self.subTest(**case):
                self.assertEqual(reader.cell(cell, "ratio"), case["displayed"])
            checked += 1
        if checked < len(cases):
            self.skipTest(f"Checked {checked} of {len(cases)} local historical cases")

    def test_erased_punctuation_and_missing_digits_cannot_change_a_quote(self):
        import cv2
        from ascan_settings import PROFILE
        from exchange_digits import DigitReader
        path = PROFILE / "replays/scan_000002/scan_000002_001.png"
        if not path.exists():
            self.skipTest("Local replay image unavailable")
        image = cv2.imread(str(path), 0)
        reader = DigitReader()
        for column, start, stop, x, y, w, h in (
                ("ratio", 4, 134, 41, 19, 3, 2),  # 19.60 -> 1960
                ("ratio", 4, 134, 47, 4, 10, 17),
                ("stock", 136, 246, 38, 19, 3, 5),
                ("stock", 136, 246, 56, 6, 5, 15),
                ("stock", 136, 246, 64, 6, 5, 15)):
            crop = image[80:108, start:stop].copy()
            crop[y:y+h,x:x+w] = 0
            with self.subTest(column=column, x=x), self.assertRaises(ValueError):
                reader.cell(crop, column)

    def test_live_gate_checks_source_image_and_metadata_before_accepting_csv(self):
        with tempfile.TemporaryDirectory() as temp, patch("exchange_digits.DigitReader") as reader:
            shared = Path(temp)
            (shared / "completed").mkdir()
            lot = "scan_000005_001"
            meta = dict(scan_id=5, lot_id=lot, currency_have="Exalted Orb", currency_want="Chaos Orb",
                        league="Test", timestamp_utc="2026-12-19 05:12:37")
            (shared / "completed" / (lot+".json")).write_text(json.dumps(meta))
            book = {"available_trades":[(0.051,14)], "competing_trades":[(0.052,25)]}
            reader.return_value.read.return_value = book
            frame = arb.pd.DataFrame([dict(meta, trade_type=side, row_num=1, ratio=r, stock=n)
                                      for side in book for r,n in book[side]])
            arb.check_captures(frame,5,shared,"Test")
            for broken in (frame.assign(stock=1),frame.assign(currency_have="other"),
                           frame.assign(ratio=.05),frame.iloc[:1]):
                with self.assertRaises(ValueError):
                    arb.check_captures(broken,5,shared,"Test")
            reader.return_value.read.side_effect = ValueError("Uncertain decimal")
            with self.assertRaisesRegex(ValueError,"Unconfirmed"):
                arb.check_captures(frame,5,shared,"Test")

    def test_merged_exchange_decimal_and_repeated_digit_never_become_a_new_price(self):
        from ascan_settings import PROFILE
        from exchange_digits import DigitReader
        import cv2
        path = PROFILE / "replays" / "scan_000002" / "scan_000002_001.png"
        if not path.exists():
            self.skipTest("Local replay image unavailable")
        image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        reader = DigitReader()
        for cell, column, text, cut, gap in (
                (image[80:108, 4:134], "ratio", "19.60:1", 44, 3),
                (image[80:108, 136:246], "stock", "2,411", 61, 3)):
            self.assertEqual(reader.cell(cell, column), text)
            merged = cell.copy()
            merged[:,cut:-gap] = cell[:,cut+gap:]
            with self.assertRaises(ValueError):
                reader.cell(merged, column)

    def test_adjacent_compact_exchange_digits_and_thousands(self):
        from exchange_digits import DigitReader
        image = Path(__file__).parent / "screenshots/processed/scan_000059_003.png"
        if not image.exists():
            self.skipTest("Local archive unavailable")
        rows = DigitReader().read(image)["competing_trades"]
        self.assertEqual(rows[2:4], [(1/1213, 43668), (1/1212.5, 31530)])

    def test_scan_three_markdown(self):
        expected = {
            "available_trades": [(270,810), (269,548), (265,795), (262,8122), (261,5742)],
            "competing_trades": [(274,13), (274.5,2), (275,149), (275.5,4), (276,1)],
        }
        self.assertEqual(ocr.parse_book(MARKDOWN), expected)
        self.assertEqual(ocr.parse_book("```md\n" + MARKDOWN + "\n```"), expected)
        for bad in (MARKDOWN.replace("548", "54B"), MARKDOWN.replace("274.50", "27.450"),
                    MARKDOWN.replace("COMPETING", "AVAILABLE"), MARKDOWN.replace("| 810", "| 8 | 10"),
                    MARKDOWN.partition("**COMPETING")[0], MARKDOWN.replace("|---|---|", "|--|")):
            with self.subTest(text=bad), self.assertRaises(ValueError):
                ocr.parse_book(bad)

    def test_saved_digit_captures(self):
        from ascan_settings import PROFILE
        from exchange_digits import DigitReader
        path = PROFILE / "replays" / "scan_000003" / "scan_000003_000.png"
        if not path.exists():
            self.skipTest("Local replay images unavailable")
        reader = DigitReader()
        self.assertEqual(reader.read(path), ocr.parse_book(MARKDOWN))
        for name, text in (("000", HTML), ("001", DECIMALS)):
            earlier = path.parents[1] / "scan_000002" / f"scan_000002_{name}.png"
            if earlier.exists():
                self.assertEqual(reader.read(earlier), ocr.parse_book(text))

    def test_html_and_legacy_json(self):
        expected = dict(zip(ocr.SIDES, [AVAILABLE, COMPETING]))
        self.assertEqual(ocr.parse_book(HTML), expected)
        legacy = {k: [dict(ratio=f"{r}:1", stock=s) for r, s in rows] for k, rows in expected.items()}
        self.assertEqual(ocr.parse_book(json.dumps(legacy)), expected)
        self.assertEqual(ocr.parse_ratio("1 : 2.60"), 1/2.6)
        self.assertEqual(ocr.parse_book(DECIMALS)["available_trades"][:2], [(19.6, 2411), (19.6, 12740)])

    def test_reject_bad_book(self):
        for text in [HTML[:-8], HTML.replace("804", "8O4"), HTML.replace("268 : 1", "268 : 0"),
                     HTML.replace("267 :", "277 :"), HTML.replace("COMPETING", "AVAILABLE"),
                     HTML.replace("1,602", "1,62"), HTML.replace("&lt;", "&gt;")]:
            with self.subTest(text=text[:20]), self.assertRaises(ValueError):
                ocr.parse_book(text)

    def test_fallback_writes_only_validated_depth(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(ocr, "setup_local_extractor") as load:
            root = Path(tmp)
            load.return_value.extract.return_value.extract_text.return_value = HTML
            reader = ocr.BookReader()
            reader.digits = Mock()
            reader.digits.read.side_effect = ValueError("uncertain")
            meta = dict(scan_id=2, lot_id="example", timestamp_utc="2026-12-19 03:59:51",
                        currency_want="Exalted Orb", currency_have="Divine Orb")
            (root / "pending").mkdir()
            (root / "pending/example.json").write_text(json.dumps(meta))
            image = root / "pending/example.png"
            image.touch()
            (root / "completed").mkdir()
            with patch.object(ocr, "wait_for_file_stable", return_value=True):
                self.assertEqual(ocr.process_screenshot_job(image, reader), meta)
            with (root / "market_data.csv").open() as file:
                rows = list(csv.DictReader(file))
            self.assertEqual(len(rows), 10)
            self.assertEqual(rows[3]["stock"], "25705")
            self.assertEqual(rows[5]["ratio"], "270.0")

    def test_scan_two_model(self):
        self.assertEqual(arb.simulate_sell_step(269, COMPETING), (0, 0))
        self.assertEqual(arb.simulate_sell_step(287, COMPETING), (1, 270))
        self.assertEqual(arb.simulate_sell_step(1622, COMPETING), (6, 1622))
        self.assertEqual(arb.simulate_buy_step(13, [(1/2.6, 100)]), (5, 13))
        path = [dict(have="D", want="C", type="buy"), dict(have="C", want="E", type="buy"),
                dict(have="E", want="D", type="sell")]
        books = {"D": {"C": {"available_trades": [(19.6,2411)]}, "E": {"competing_trades": COMPETING}},
                 "C": {"E": {"available_trades": [(15.15,303)]}}}
        portfolio, fees, _ = arb.simulate_path(path, books, 1, {"D":800, "C":160, "E":120})
        self.assertEqual((portfolio, fees), ({"D":1, "E":17, "C":0}, 38280))
        books["D"]["E"]["competing_trades"] = [(300, 5)]
        self.assertIsNone(arb.simulate_path(path, books, 1, {})[0])

    def test_scan_56_opposite_views_agree_on_depth(self):
        # Historical lots 000 and 005 show these same levels from opposite sides.
        # Offer more than the level can fill to distinguish the two stock units.
        for spend, available, competing, expected in [
            (1846, (0.0010834236186348, 1), (923, 1), (1, 923)),
            (17, (910, 14560), (0.001098901098901, 14560), (14560, 16)),
        ]:
            with self.subTest(level=competing):
                self.assertEqual(arb.simulate_buy_step(spend, [available]), expected)
                self.assertEqual(arb.simulate_sell_step(spend, [competing]), expected)

    def test_scan_two_ranks_only_funded_closed_starts(self):
        d, c, e = "Divine Orb", "Chaos Orb", "Exalted Orb"
        # First levels from scan 2. The original finder returned only the Chaos start.
        frame = arb.pd.DataFrame([
            dict(currency_have=have, currency_want=want, trade_type=side,
                 row_num=1, ratio=ratio, stock=stock)
            for have, want, ask, bid in [
                (d, e, AVAILABLE[0], COMPETING[0]),
                (d, c, (19.6, 2411), (19.7, 20)),
                (c, e, (15.15, 303), (15.2, 15)),
            ]
            for side, (ratio, stock) in zip(ocr.SIDES, (ask, bid))
        ])
        alert = Mock()
        with tempfile.TemporaryDirectory() as tmp:
            wallet = Path(tmp) / "wallet.json"
            with patch.multiple(arb, SETTINGS=Mock(profile=None), MY_CURRENCY_FILE=wallet,
                                load_and_filter_data=Mock(return_value=frame),
                                load_gold_costs=Mock(return_value={d:800, c:160, e:120}),
                                append_to_csv=Mock(), publish_alert=alert):
                for balances, start in [({d:1, c:4, e:5}, d), ({c:19}, c), ({e:270}, e),
                                        ({c:4, e:5}, None)]:
                    with self.subTest(wallet=balances):
                        wallet.write_text(json.dumps(balances))
                        alert.reset_mock()
                        arb.run_analysis(2)
                        alert.assert_called_once()
                        best = alert.call_args.args[0]["best_loop"]
                        if start is None:
                            self.assertIsNone(best)
                        else:
                            self.assertEqual(best["start_currency"], start)
                            self.assertEqual(best["gold_cost"], 38280)
