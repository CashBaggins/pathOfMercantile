"""Offline reader for fixed-size PoE 2 exchange captures. Reject unfamiliar layouts."""
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

from ocr_watchdog import SIDES, validate_book


# The exchange shrinks long ratios. Each tuple is (width, height, ink pixels)
# after the same threshold as DigitReader. These are exchange glyphs from the
# saved books, independent of inventory gold and currency-stack numerals.
COMPACT_RATIO = {
    "0": {(12,14,83), (11,14,71), (11,13,67)},
    "1": {(5,14,46), (6,14,33), (4,13,29)},
    "2": {(9,14,56), (8,13,49)},
    "3": {(8,16,60), (8,16,55)},
    "4": {(10,16,75), (11,16,65)},
    "5": {(8,16,58), (8,15,49)},
    "6": {(10,15,75), (10,16,84)},
    "7": {(8,15,43), (9,16,48)},
    "8": {(10,15,79), (10,16,87), (9,15,75)},
    "9": {(10,16,80), (11,16,80), (10,15,74)},
}


def glyph_shape(mask):
    """Compare the ink alone, independent of the background and font size."""
    shape = cv2.resize(mask.astype(np.float32), (16, 24)).ravel()
    return shape / np.linalg.norm(shape)


def template_ink(glyph):
    _, labels, stats, _ = cv2.connectedComponentsWithStats((glyph > 205).astype(np.uint8))
    if len(stats) < 2:
        raise ValueError("Empty digit template")
    label = 1 + np.argmax(stats[1:, cv2.CC_STAT_AREA])
    x, y, w, h, _ = stats[label]
    return labels[y:y+h, x:x+w] == label


class DigitReader:
    def __init__(self, templates=Path(__file__).parent / "templates" / "numbers"):
        self.templates = {}
        for column in ("ratio", "stock"):
            self.templates[column] = []
            for digit in range(10):
                file = templates / f"template_{column}_{digit}.png"
                glyph = cv2.imread(str(file), 0)
                if glyph is None:
                    raise FileNotFoundError(file)
                self.templates[column].append(glyph)
        self.ratio_shapes = np.stack([glyph_shape(template_ink(t)) for t in self.templates["ratio"]])
        self.shapes = {}
        for column, templates_by_digit in self.templates.items():
            self.shapes[column] = {}
            for i, template in enumerate(templates_by_digit):
                ink = template_ink(template)
                self.shapes[column][str(i)] = {(ink.shape[1], ink.shape[0], int(ink.sum()))}
        self.shapes["ratio"]["5"].add((9, 17, 62))
        self.shapes["ratio"]["8"].add((10, 17, 93))

    def cell(self, cell, column):
        # Locate bright glyphs first. This prevents several nearby template
        # peaks from inserting or dropping characters in repeated digits.
        _, labels, stats, _ = cv2.connectedComponentsWithStats((cell > 205).astype(np.uint8))
        # The exchange shrinks long prices such as 274.50 : 1. Use a whole-cell
        # size check so ordinary uncertain matches still go to the fallback.
        heights = [h for _, _, _, h, _ in stats[1:] if h >= 13]
        compact = (column == "ratio" and len(heights) >= 5
                   and min(heights) in (13, 14) and max(heights) <= 16)
        chars, marks = [], []
        spans = []
        shapes = COMPACT_RATIO if compact else self.shapes[column]
        for label in sorted(range(1, len(stats)), key=lambda i: stats[i, 0]):
            x, y, w, h, area = stats[label]
            if area < 3 or y + h < 4 or y > 23:
                continue
            if w <= 4 and h <= 7:
                marks.append((x, w, h, area))
                if column == "stock" and y >= 16 and h >= 4:
                    chars.append(",")
                elif column == "ratio" and 9 <= y <= 12:
                    chars.append(":")
                elif column == "ratio" and 17 <= y <= 20:
                    if chars and chars[-1] == ":":
                        if x != spans[-1][0] or y != spans[-1][2] + 7:
                            raise ValueError("Displaced colon dot")
                        continue
                    if (w,h,area) in ((3,2,5), (3,2,6)):
                        chars.append(".")
                    else:
                        raise ValueError("Uncertain decimal point")
                else:
                    raise ValueError("Unexpected punctuation")
                spans.append((x, x+w, y, chars[-1]))
                continue
            if not (4 <= w <= 14 and 13 <= h <= 20 and 2 <= y <= 8):
                raise ValueError(f"Ambiguous {column} component {x,y,w,h}")
            spans.append((x, x+w, y, "digit"))
            if compact:
                shape = glyph_shape(labels[y:y+h, x:x+w] == label)
                scores = self.ratio_shapes @ shape
                second, best = np.argsort(scores)[-2:]
                if scores[best] < .85 or scores[best] - scores[second] < .095:
                    raise ValueError(f"Uncertain compact ratio digit at {x}")
                if (w, h, area) not in shapes[str(best)]:
                    raise ValueError(f"Unexplained compact ratio ink at {x}")
                chars.append(str(best))
                continue
            region = cell[:, max(0,x-4):x+w+4]
            scores = sorted((cv2.minMaxLoc(cv2.matchTemplate(region, glyph, cv2.TM_CCOEFF_NORMED))[1], digit)
                            for digit, glyph in enumerate(self.templates[column]) if glyph.shape[1] <= region.shape[1])
            if len(scores) < 2 or scores[-1][0] < .84 or scores[-1][0] - scores[-2][0] < .05:
                raise ValueError(f"Uncertain {column} digit at {x}: {scores[-2:]}")
            digit = str(scores[-1][1])
            # A template can score highly inside a merged shape like 11 or .6.
            # Require the complete component to agree with the column's font.
            if (w, h, area) not in shapes[digit]:
                raise ValueError(f"Unexplained {column} ink at {x}")
            chars.append(digit)
        text = "".join(chars)
        # A completely erased mark leaves a believable number and no
        # component to classify. Check the space it would have occupied.
        for left, right in zip(spans, spans[1:]):
            gap = right[0] - left[1]
            if ":" in (left[3], right[3]):
                valid = 9 <= gap <= 12
            elif "digit" == left[3] == right[3]:
                valid = (0 if compact else 1) <= gap <= 4
            else:
                valid = 1 <= gap <= 3
            if not valid:
                raise ValueError(f"Unexplained {column} spacing at {left[1]}")
        if column == "ratio" and text.count(":") != 1:
            raise ValueError("Missing ratio separator")
        if column == "stock":
            if not spans or not 94 <= spans[0][0] + spans[-1][1] <= 101:
                raise ValueError("Off-centre or clipped stock")
            if any(mark[1:] != (3, 5, 10) for mark in marks):
                raise ValueError("Uncertain stock separator")
        else:
            # Each colon contributes two vertically aligned dots.
            columns = Counter(mark[0] for mark in marks)
            if sorted(columns.values()) != [1] * text.count(".") + [2]:
                raise ValueError("Uncertain ratio separator")
        return text

    def read(self, path):
        image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if image is None or image.shape != (520, 270):
            raise ValueError("Expected 270x520 exchange capture")
        data = {}
        for side, start in zip(SIDES, (94, 355)):
            rows = data[side] = []
            for i in range(5):
                y = start + round(30.7*i)
                stripe = image[y-14:y+14]
                try:
                    rows.append(dict(ratio=self.cell(stripe[:, 4:134], "ratio"),
                                     stock=self.cell(stripe[:, 136:246], "stock")))
                except ValueError as error:
                    raise ValueError(f"{side} row {i+1}: {error}") from error
        return validate_book(data, require_separator=True)
