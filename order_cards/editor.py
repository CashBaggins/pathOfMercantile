"""Read the editor within a guarded exchange sample. No opportunity or journal inputs."""
from fractions import Fraction
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import re

import cv2 as cv
import numpy as np

from .reader import best, gray, normalize, similarity
from . import native

# 1080p reference space relative to the same 758 x 764 exchange crop as the cards.
ROWS = {
    "requested": (257, 74, 327, 98),
    "offered": (439, 74, 509, 98),
    "fee": (315, 124, 451, 145),
    "market": (298, 31, 468, 51),
}
HEAD = ((91, 33, 173, 52), (598, 32, 680, 52), (315, 9, 454, 28))
SIDES = {"take": 0, "give": 500}
FIELDS = ("give", "take", "offered", "requested", "fee")
SCHEMA = "exchange-editor/1"


def region(im, box):
    x, y, right, bottom = box
    return im[y:bottom, x:right]


def reference(pixels):
    if pixels.shape[:2] == (764, 758):
        return pixels[:188]
    if pixels.shape[:2] not in ((1019, 1011), (1019, 1010)):
        raise ValueError("Unsupported editor geometry")
    # Align the reference crop with the card reader, without resizing the grid.
    return cv.resize(pixels[:252], (758, 189), interpolation=cv.INTER_AREA)[:188]


def spans(mask):
    edges = np.flatnonzero(np.diff(np.r_[False, mask.any(axis=0), False]))
    return [(int(x), int(stop)) for x, stop in edges.reshape(-1, 2)]


def parts(strip, key, coin=None):
    """Reject editing marks and require the whole line, including separators."""
    g = gray(strip)
    offset = 0
    if key == "fee":
        scores = cv.matchTemplate(g, coin, cv.TM_CCOEFF_NORMED)
        _, fit, _, (x, _) = cv.minMaxLoc(scores)
        if fit < 0.78 or not 19 <= x <= 55:
            return [], "no_coin"
        offset = x + coin.shape[1] + 2
        cutoff = 166
    elif key == "market":
        cutoff = 186
    else:
        b, green, red = cv.split(strip)
        if ((red > 145) & (green < 85)).sum() > 5:
            return [], "red_text"
        if max(g[:3].max(), g[-3:].max()) > 100 or ((b > 122) & (green < 99)).any():
            return [], "editing_or_covered"
        cutoff = 191 if g.max() > 232 else 146
    mask = g[:, offset:] > cutoff
    boxes = spans(mask)
    if not boxes:
        return [], "blank" if g.max() < 78 else "unreadable"
    if key in ("requested", "offered"):
        if not 1 <= boxes[0][0] <= 5 or boxes[-1][1] >= mask.shape[1] - 1:
            return [], "alignment"
        # The field is left-aligned. Losing a dim or covered trailing digit
        # must not silently turn a longer number into a shorter one.
        tail = g[3:-3, boxes[-1][1] + 2 :]
        if tail.shape[1] < 2 or tail.max() > 88 or tail.max(axis=0).min() < 6:
            return [], "unverified_end"
    elif key == "market":
        if abs(sum((boxes[0][0], boxes[-1][1])) / 2 - 85) > 2:
            return [], "alignment"
    elif not 1 <= boxes[0][0] <= 6 or abs((x + offset + boxes[-1][1]) / 2 - 68) > 2:
        return [], "alignment"
    result = []
    for start, stop in boxes:
        if result and start - result[-1][1] > (10 if key == "market" else 4):
            return [], "spacing"
        if stop - start > 10:
            # Touching glyphs. Only split a pair at a distinct low-ink valley.
            z = mask[:, start:stop].sum(axis=0)
            if len(z) > 20:
                return [], "joined"
            left = max(3, len(z) - 10)
            right = min(len(z) - 3, 10)
            j = left + int(np.argmin(z[left : right + 1]))
            if z[j] > 4:
                return [], "joined"
            if j < right and z[j - 1] > z[j + 1]:
                j += 1
            result.append((start, start + j))
            start += j
        result.append((start, stop))
    return [
        (start, stop, g[:, offset + start : offset + stop]) for start, stop in result
    ], None


def glyph(a):
    return cv.resize(a, (10, 20), interpolation=cv.INTER_LINEAR)


def valid_number(key, text):
    if key == "market":
        m = re.fullmatch(
            r"([1-9]\d{0,5}(?:\.\d{1,2})?):([1-9]\d{0,5}(?:\.\d{1,2})?)", text
        )
        return bool(m and "1" in m.groups())
    if key == "fee":
        return bool(re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3}){0,2}", text))
    return bool(re.fullmatch(r"[1-9]\d{0,6}", text))


@lru_cache(maxsize=8)
def _tier_labels(base):
    """Reuse only registered full names. Never infer tier from shared art."""
    import exchange_labels

    result = {}
    for name, (family, _) in native.TIERS.items():
        if base != family:
            continue
        slug = name.lower().replace(" ", "_")
        path = Path(__file__).resolve().parents[1] / "templates" / f"label_{slug}.png"
        if path.is_file():
            try:
                result[name] = exchange_labels.reference(name, path)
            except (ValueError, OSError, cv.error):
                continue
    return result


def _tier(g, dx, names, icons):
    import exchange_labels

    scores = {}
    for name, score in zip(names, icons):
        scores[name] = max(scores.get(name, -1), float(score))
    base, score = best(scores, 0.84, 0.15)
    if base not in native.FAMILIES:
        return None, 0.0
    band = exchange_labels.lettering(g[63:105, dx + 63 : dx + 240])
    candidates = [
        name
        for name, target in _tier_labels(base).items()
        if next(exchange_labels.matches(band, target), None) is not None
    ]
    return (candidates[0], score) if len(candidates) == 1 else (None, 0.0)


class Reader:
    def __init__(self, pack):
        self.calibration = sha256(Path(pack).read_bytes()).hexdigest()
        self.digits = {}
        with np.load(pack, allow_pickle=False) as data:
            if str(data["version"]) != SCHEMA:
                raise ValueError("Wrong editor calibration")
            self.names = data["names"].tolist()
            self.button = data["button"]
            self.coin = data["coin"]
            self.head = [data["head" + str(i)] for i in range(len(HEAD))]
            self.icons = normalize(data["icons"])
            self.words = normalize(data["words"])
            for key in ("qty", "fee", "market"):
                if not set("0123456789").issubset(data[key + "_chars"].tolist()):
                    raise ValueError("Incomplete editor alphabet")
                self.digits[key] = (
                    data[key + "_chars"].tolist(),
                    data[key + "_widths"],
                    normalize(data[key]),
                )

    def currency(self, g, dx):
        a, b = identity(g, dx)
        matches = []
        for view, bank in ((a, self.icons), (b, self.words)):
            matches.append(np.einsum("ij,j->i", bank, normalize(view[None])[0]))
        scores = {}
        for name, score in zip(self.names, np.minimum(*matches)):
            scores[name] = max(scores.get(name, -1), float(score))
        name, score = best(scores, 0.86, 0.09)
        if name == "empty":
            return None, score, "unselected"
        if not name:
            name, score = _tier(g, dx, self.names, matches[0])
        return name, score, None if name else "unknown_or_covered"

    def number(self, im, key, pixels=None):
        items, err = parts(region(im, ROWS[key]), key, self.coin)
        if err:
            return None, 0.0, err
        kind = key if key in self.digits else "qty"
        labels, widths, bank = self.digits[kind]
        text = ""
        conf = 1.0
        vectors = normalize(np.stack([glyph(c) for start, stop, c in items]))
        scores = np.einsum("ij,kj->ik", vectors, bank)
        exact = None
        for (start, stop, c), values in zip(items, scores):
            ranked = {}
            for d, v in zip(labels, values - 0.035 * np.abs(widths - (stop - start))):
                ranked[d] = max(ranked.get(d, -1), float(v))
            label, score = best(ranked, 0.88 if key == "fee" else 0.82, 0.05)
            conf = min(conf, score)
            if label is None:
                # Only after passing the original line, colour, editing and
                # spacing guards. Require a whole second print, no guessing.
                exact = exact or native.editor_text(pixels, key)
                if not exact or len(exact) != len(items):
                    return None, conf, "ambiguous_glyph"
                label = exact[len(text)]
            text += label
        if exact is not None:
            if text != exact:
                return None, 0.0, "ambiguous_glyph"
            conf = 1.0
        if not valid_number(key, text):
            return None, conf, "format"
        if key == "market":
            for i in range(1, len(items)):
                gap = items[i][0] - items[i - 1][1]
                # A narrow one can leave four columns before the next
                # digit. Only allow that if a decimal is positively read.
                spaced = ":" in text[i - 1 : i + 1]
                limit = 4 if "." in text and text[i - 1] == "1" else 3
                if not ((5 <= gap <= 10) if spaced else (0 <= gap <= limit)):
                    return None, conf, "punctuation"
        return text if key == "market" else int(text.replace(",", "")), conf, None

    def decode(self, im, *, pixels=None):
        g = gray(im)
        heading = min(similarity(region(g, b), ref) for b, ref in zip(HEAD, self.head))
        ok = heading >= 0.80
        readings = {}
        for key in (*FIELDS, "market"):
            if not ok:
                value, score, reason = None, 0.0, "editor_covered"
            elif key in SIDES:
                value, score, reason = self.currency(g, SIDES[key])
            else:
                value, score, reason = self.number(im, key, pixels)
            readings[key] = dict(
                value=value,
                confidence=round(max(0.0, min(score, 1.0)), 4),
                reason=reason,
            )
        terms = {k: readings[k]["value"] for k in FIELDS}
        unselected = sum(readings[k]["reason"] == "unselected" for k in SIDES)
        complete = all(terms.values()) and terms["give"] != terms["take"]
        state = (
            "obstructed"
            if not ok
            else "empty"
            if unselected == 2
            else "incomplete"
            if unselected
            else "populated"
            if complete
            else "uncertain"
        )
        # Grey when amounts are not locked, or while an order is unavailable.
        # This is only a visual guard. It says nothing about posting or fills.
        button = im[151:181, 301:465]
        b, green, red = map(float, cv.mean(button)[:3])
        button_visible = similarity(gray(button), self.button) >= 0.64
        highlighted = button_visible and min(red, green) - b > 9
        if state == "populated" and not highlighted:
            state = "inactive" if button_visible else "obstructed"
        elif state == "uncertain":
            reasons = {v["reason"] for v in readings.values()}
            if "red_text" in reasons:
                state = "red_text"
            elif "editing_or_covered" in reasons:
                state = "editing_or_covered"
        quote = readings["market"]["value"]
        rate = None
        if quote and complete:
            want, have = map(Fraction, quote.split(":"))
            rate = str(want / have)
        return dict(
            visible=ok,
            highlighted=highlighted,
            state=state,
            fields=readings,
            observed=terms,
            displayed_rate=rate,
            direction="take/give",
            calibration=self.calibration,
            heading=round(heading, 4),
        )


def identity(g, dx):
    return g[68:102, dx + 28 : dx + 62], g[73:98, dx + 67 : dx + 206]
