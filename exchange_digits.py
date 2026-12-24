"""Offline reader for fixed-size PoE 2 exchange captures. Reject unfamiliar layouts."""
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

from ocr_watchdog import SIDES, validate_book


# The three verified compact scales each have a distinct colon. Match the
# complete thresholded ink, including both dots and the decimal, at ONE
# scale. The 43- and 44-pixel sevens differ in several positions. Pixel
# count alone could accept a damaged digit from another scale.
# Keys are the row-major, big-endian packed bits of the upper colon dot.
# Values are width, height, foreground count and packed component mask.
COMPACT_FONTS = {
    "dd00": {
        "0": (12, 14, 83, "1f83fc71e60ee06e07c07e07e07e06e0670c79c3f8"),
        "1": (5, 14, 46, "3ffe739ce739ce739c"),
        "2": (9, 14, 56, "7e77b1c0603038181c0c0c0c0c0ffffc"),
        "3": (8, 16, 60, "7eefc707070e1c1f07070303070e3cf8"),
        "4": (11, 16, 65, "0300e03c0581b0660cc318631863ffffe0300600c018"),
        "5": (8, 16, 58, "7f7f404040f87e0f07070307070e3cf8"),
        "6": (10, 16, 84, "1f8ff70180e0380df3dec1f07c1f87e1f86738fc"),
        "7": (9, 16, 48, "ffff80c0e060303018180c0e060703018180"),
        "8": (10, 16, 87, "1f0ee61986719e63f0783f98f61f87e0f87738fc"),
        "9": (11, 16, 80, "1f06718730ee0dc1f83f0779e7d80300e01c0719c3f0"),
    },
    "fc": {
        "0": (11, 14, 71, "0f07f0c7307e0f81f01e03c07c0f83b867187e00"),
        "1": (6, 14, 33, "09ef861861861861861870"),
        "2": (9, 14, 56, "387f31d8e07038181c0c0c0c0c0ffff8"),
        "3": (8, 16, 55, "38fec687060e181e07070707070e3cf0"),
        "4": (10, 16, 75, "0301c0f03c1f0dc3719c6731cfffff0701c0701c"),
        "5": (8, 15, 49, "7f4040c0e0fc0e07070707070e3cf0"),
        "6": (10, 15, 75, "1fcf3301c07019c7fb87e1f8360dc370ce61f0"),
        "7": (8, 15, 43, "ff7f06060e0c0c18183030706060c0"),
        "8": (10, 15, 79, "3f1ce61986711fc3e07c2798fc1f07e1d8e3f0"),
        "9": (10, 16, 80, "0e0fc63987e1f87e0f8371dff01c070180eef1f8"),
    },
    "bc": {
        "0": (11, 13, 67, "1f07f18730ec0d81f03e07e0dc198738c3f0"),
        "1": (4, 13, 29, "3fb33333333330"),
        "2": (8, 13, 49, "7ceec70706060c0c183060ffff"),
        "4": (10, 15, 59, "060380e078360d866198c63ffff81806018060"),
        "6": (10, 15, 75, "0f07f385c0601807fbcee1f87e0d87719c63f0"),
        "7": (8, 15, 44, "ffff06060c0c1c181830306060e0c0"),
        "8": (9, 15, 75, "1e3f98ec3633d8f83c3f31f0783e1b1dfc"),
        "9": (10, 15, 74, "1e0dc63b86e1f87e1d877fc660180e033bc7c0"),
    },
}
COMPACT_RATIO = {
    d: {font[d][:3] for font in COMPACT_FONTS.values() if d in font}
    for d in "0123456789"
}
# Upper dot width, lower dot mask, decimal mask. The two latter marks
# share a baseline seven pixels below the upper dot.
COMPACT_MARKS = {"dd00": (3, "fc", "fc"), "fc": (2, "f0", "fc"), "bc": (2, "f0", "dc")}


def verify_compact(text, spans, digits, points):
    """Require a coherent font, full marks, unit side and uncut price."""
    if len(points) != 3 or text.count(".") != 1:
        raise ValueError("Incomplete compact punctuation")
    cx, _, cy, _ = next(span for span in spans if span[3] == ":")
    scale = next((mask for x, y, _, _, mask in points if x == cx and y == cy), None)
    if scale not in COMPACT_MARKS:
        raise ValueError("Unknown compact ratio scale")
    width, lower, decimal = COMPACT_MARKS[scale]
    dot = next(span[0] for span in spans if span[3] == ".")
    if set(points) != {(cx, cy, width, 3, scale), (cx, cy+7, width, 2, lower),
                       (dot, cy+7, 3, 2, decimal)}:
        raise ValueError("Inconsistent compact ratio marks")
    for d, y, w, h, area, mask in digits:
        expected = COMPACT_FONTS[scale].get(d)
        bottom = 11 if d in "34579" else 9
        if expected != (w, h, area, mask) or y+h != cy+bottom:
            raise ValueError("Mixed or damaged compact ratio glyph")
    # A missing outer digit leaves no component or internal spacing error.
    left, right = text.split(":")
    if left == "1":
        price = right
        aligned = 53 <= cx <= 58 and 37 <= spans[0][0] <= 41 and 120 <= spans[-1][1] <= 129
    elif right == "1":
        price = left
        aligned = 84 <= cx <= 87 and 13 <= spans[0][0] <= 21 and 102 <= spans[-1][1] <= 104
    else:
        raise ValueError("Missing compact unit")
    whole, fraction = price.split(".")
    if not aligned or not 2 <= len(whole) <= 4 or len(fraction) != 2 or whole.startswith("0"):
        raise ValueError("Clipped or displaced compact ratio")


# Empty exchange background at 270 x 520, keyed by row centre. Each
# 20 x 20 tile stores mean luminance and horizontal RMS contrast (tenths).
# The last stripe on each side is the deeper-stock summary, never a quote.
EMPTY_PROFILES = {
    125: ((145, 150, 144, 134, 130, 131, 131, 112, 116, 112, 108, 94),
          (81, 87, 136, 76, 81, 65, 124, 77, 87, 81, 82, 47)),
    155: ((143, 141, 130, 118, 116, 122, 117, 108, 107, 108, 98, 92),
          (81, 99, 93, 66, 80, 104, 86, 82, 55, 66, 51, 75)),
    186: ((135, 131, 122, 111, 108, 112, 112, 99, 101, 105, 101, 94),
          (97, 106, 70, 84, 94, 53, 101, 74, 61, 38, 54, 51)),
    217: ((114, 110, 95, 93, 92, 93, 88, 86, 88, 83, 82, 82),
          (105, 82, 74, 48, 60, 64, 88, 65, 60, 56, 53, 40)),
    248: ((125, 105, 90, 79, 78, 78, 74, 73, 73, 67, 70, 65),
          (60, 65, 60, 68, 51, 53, 67, 40, 61, 39, 55, 43)),
    386: ((134, 134, 135, 121, 115, 114, 117, 102, 103, 103, 97, 89),
          (78, 62, 96, 72, 55, 92, 121, 68, 102, 86, 82, 68)),
    416: ((135, 122, 115, 111, 106, 108, 103, 94, 98, 95, 90, 85),
          (91, 107, 91, 68, 57, 85, 84, 86, 92, 64, 60, 55)),
    447: ((125, 109, 106, 93, 93, 101, 103, 92, 94, 96, 94, 91),
          (94, 77, 72, 57, 62, 65, 105, 68, 69, 49, 88, 56)),
    478: ((111, 100, 89, 83, 83, 82, 81, 78, 77, 75, 74, 78),
          (88, 70, 64, 62, 45, 52, 92, 47, 41, 43, 44, 52)),
    509: ((104, 94, 84, 73, 72, 71, 69, 68, 67, 63, 62, 64),
          (71, 46, 41, 36, 22, 23, 37, 32, 27, 28, 25, 32)),
}


def empty_level(stripe, y):
    """Require positive evidence across both fields before shortening a book."""
    cells = stripe[:, 4:246]
    if y not in EMPTY_PROFILES or cells.max() > 200 or cells.min() < 38:
        return False  # printed digits, outlines, blackouts or an unknown layout
    levels, contrast = EMPTY_PROFILES[y]
    pixels = cells.astype(np.float32)
    # Two observed tooltip alignments. Match all tiles to the same one.
    # A dim quote can preserve mean brightness but adds edges to the paper.
    for dx, dy in ((0, 0), (-1, 1)):
        band = pixels[3+dy:23+dy, 1+dx:242+dx]
        means = band[:, :240].reshape(20, 12, 20).mean(axis=(0, 2))
        if np.max(np.abs(means - levels)) > 2:
            continue
        gradients = np.diff(band, axis=1).reshape(20, 12, 20)
        rms = np.sqrt((gradients**2).mean(axis=(0, 2)))
        if np.max(np.abs(rms * 10 - contrast)) > 7:
            continue
        # Reject local flat fills and high-contrast remnants as well.
        variance = cv2.blur(pixels * pixels, (9, 9)) - cv2.blur(pixels, (9, 9)) ** 2
        return bool(variance[4:-4, 4:-4].min() >= 1 and variance.max() <= 32**2)
    return False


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
        digits, points = [], []
        shapes = COMPACT_RATIO if compact else self.shapes[column]
        for label in sorted(range(1, len(stats)), key=lambda i: stats[i, 0]):
            x, y, w, h, area = stats[label]
            if area < 3 or y + h < 4 or y > 23:
                continue
            if w <= 4 and h <= 7:
                marks.append((x, w, h, area))
                if compact:
                    mask = labels[y:y+h, x:x+w] == label
                    points.append((x, y, w, h, np.packbits(mask).tobytes().hex()))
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
                mask = labels[y:y+h, x:x+w] == label
                shape = glyph_shape(mask)
                scores = self.ratio_shapes @ shape
                second, best = np.argsort(scores)[-2:]
                if scores[best] < .85 or scores[best] - scores[second] < .095:
                    raise ValueError(f"Uncertain compact ratio digit at {x}")
                if (w, h, area) not in shapes[str(best)]:
                    raise ValueError(f"Unexplained compact ratio ink at {x}")
                digits.append((str(best), y, w, h, area, np.packbits(mask).tobytes().hex()))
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
            if compact:
                verify_compact(text, spans, digits, points)
        return text

    def read(self, path):
        image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if image is None or image.shape != (520, 270):
            raise ValueError("Expected 270x520 exchange capture")
        data = {}
        for side, start in zip(SIDES, (94, 355)):
            rows = data[side] = []
            for i in range(6):
                if len(rows) == 5:
                    break  # The optional sixth line is never executable depth.
                y = start + round(30.7*i)
                stripe = image[y-14:y+14]
                if i and empty_level(stripe, y):
                    continue
                if i != len(rows):
                    # Require a continuous blank tail including the summary.
                    # An obscured middle quote must never shift later levels up.
                    raise ValueError(f"{side} row {i+1}: Unconfirmed depth after blank row")
                try:
                    rows.append(dict(ratio=self.cell(stripe[:, 4:134], "ratio"),
                                     stock=self.cell(stripe[:, 136:246], "stock")))
                except ValueError as error:
                    raise ValueError(f"{side} row {i+1}: {error}") from error
        return validate_book(data, require_separator=True)
