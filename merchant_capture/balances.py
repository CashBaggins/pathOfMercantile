"""Two independently measured grids. Never fill in a digit from a sale or a delta."""
from functools import lru_cache
from pathlib import Path

import cv2 as cv
import numpy as np

from .vision import gray, similarity, CATALOG

SAMPLES = Path(__file__).resolve().parents[1] / "currency_stack_samples.npz"


def project(rgb, size):
    return cv.resize(
        cv.cvtColor(rgb, cv.COLOR_RGB2GRAY), size, interpolation=cv.INTER_AREA
    )


@lru_cache(maxsize=8)
def alphabet(name):
    """Project the existing native glyph bank onto the expected item background."""
    with np.load(SAMPLES) as pack:
        digits = {str(i): pack[str(i)].astype(np.uint8) * 255 for i in range(10)}
        bg = cv.cvtColor(pack["background:" + name], cv.COLOR_RGB2GRAY)
    chips, values = [], []
    for n in range(1, CATALOG[name] + 1):
        for gap in range(1, 5) if n >= 10 else [0]:
            for left in range(6, 10):
                for bottom in range(20, 23):
                    mask = np.zeros((28, 40), np.uint8)
                    x = left
                    for ch in str(n):
                        glyph = digits[ch]
                        h, w = glyph.shape
                        y = bottom - (13 if ch in "34579" else h) + (ch == "0")
                        mask[y : y + h, x : x + w] = glyph
                        x += w + gap
                    layer = np.full_like(mask, 12)
                    layer[:, 18:] = bg[:28, :22]
                    layer[cv.dilate(mask, np.ones((3, 3), np.uint8)) > 0] = 20
                    layer[mask > 0] = 255
                    roi = cv.resize(layer, (30, 21), interpolation=cv.INTER_AREA)
                    for dx in (4, 5):
                        chips.append(roi[3:18, dx : dx + 19])
                        values.append(n)
    table = np.asarray(chips, np.float32).reshape(len(chips), -1)
    table -= table.mean(axis=1, keepdims=True)
    table /= np.linalg.norm(table, axis=1, keepdims=True)
    return table, np.array(values)


def count(name, chip):
    if chip.shape != (15, 19):
        return {}
    table, keys = alphabet(name)
    v = chip.astype(np.float32).ravel()
    v -= v.mean()
    scores = np.full(CATALOG[name] + 1, -2.0)
    np.maximum.at(scores, keys, (table * v).sum(axis=1) / max(1.0, np.linalg.norm(v)))
    first, second = map(int, np.argsort(-scores)[:2])
    return dict(
        n=first,
        score=round(float(scores[first]), 4),
        alternate=second,
        margin=round(float(scores[first] - scores[second]), 4),
    )


class Reader:
    def __init__(self, refs):
        self.refs = refs
        self.native_reader = None
        with np.load(SAMPLES) as pack:
            self.anchor = project(pack["anchor4"], (624, 8))
            self.icons = {
                key[11:]: project(pack[key[11:]], (40, 26))
                for key in pack
                if key.startswith("background:")
                and key[11:] in CATALOG
                and key[11:] in pack
            }

    def controls(self, g):
        return dict(
            shop=similarity(g[49:88, 260:400], self.refs["merchant"]),
            earnings=similarity(g[85:130, 254:489], self.refs["earnings"]),
            page=similarity(g[140:207, 280:385], self.refs["page"]),
            bag=similarity(g[810:830], self.anchor),
        )

    def native(self, bgr):
        """One synchronized desktop image. Partial inventory can never certify a payout."""
        if bgr.shape != (1462, 880, 3):
            raise ValueError("unsupported native grids")
        view = np.vstack(
            [
                cv.resize(gray(bgr[:1080]), (660, 810), interpolation=cv.INTER_AREA),
                cv.resize(gray(bgr[1086:]), (660, 282), interpolation=cv.INTER_AREA)[
                    :280
                ],
            ]
        )
        result = self.read(view)
        result.update(native_bag=None, positive_only={}, bag_cells=[])
        if not result["visible"]:
            return result
        try:
            if self.native_reader is None:
                from currency_tab import Reader as BagReader

                self.native_reader = BagReader()
            pack = cv.cvtColor(bgr[1080:1454, 10:870], cv.COLOR_BGR2RGB)
            counts = self.native_reader.read_bag(pack)
            # Preserve the original positive cells, even when the complete
            # inventory is held. No inferred zeros or cursor clearance.
            result.update(
                native_bag=counts,
                positive_only=self.native_reader.sightings,
                bag_cells=list(self.native_reader.cells),
            )
        except Exception as exc:
            # The immutable paired pixels and the Earnings read still exist.
            self.native_reader = None
            result["bag_error"] = type(exc).__name__
            result["problems"].append("native inventory failed: " + result["bag_error"])
        if result["native_bag"] is None:
            result["problems"].append("incomplete native inventory")
        return result

    def _tile(self, tile):
        core = tile[4:47, 4:47]
        if core.max() < 95:
            if similarity(tile, self.refs["empty"]) > 0.62:
                return None
            return dict(reason="dark or covered")
        candidates = []
        for name, ref in self.icons.items():
            _, score, _, pos = cv.minMaxLoc(
                cv.matchTemplate(tile[15:], ref, cv.TM_CCOEFF_NORMED)
            )
            candidates.append((score, name, pos))
        candidates.sort(reverse=True)
        best, name, (x, y) = candidates[0]
        art = round(best, 4)
        if best < 0.68:
            return dict(reason="unclassified", art=art)
        issue = best < 0.83 or best - candidates[1][0] < 0.07
        if name == "Exalted Orb":
            _, score, _, (x, y) = cv.minMaxLoc(
                cv.matchTemplate(tile[15:], self.refs["ex"], cv.TM_CCOEFF_NORMED)
            )
            issue |= score <= 0.73
            x, y = x - 3, y - 1
        # Common icon origin + (3, 1) relative to the smaller Ex reference.
        result = count(name, tile[y - 1 : y + 14, x - 1 : x + 18])
        ok = result and result["score"] >= 0.70 and result["margin"] >= 0.04
        return dict(
            name=name,
            art=art,
            **result,
            reason="icon" if issue else (None if ok else "digits"),
        )

    def read(self, frame):
        g = gray(frame)
        if g.shape != (1090, 660):
            raise ValueError("expected canonical panel pair")
        scores = self.controls(g)
        if scores["shop"] < 0.89 or scores["earnings"] < 0.72 or scores["page"] < 0.91:
            return dict(controls=scores, visible=False)
        items, problems = [], []
        if scores["bag"] < 0.70:
            problems.append("inventory landmark missing")
        for side, left, top, height in [("merchant", 17, 170, 12), ("bag", 11, 817, 5)]:
            if side == "bag" and problems and "inventory landmark missing" in problems:
                continue
            for i in range(height):
                for j in range(12):
                    x, y = round(left + j * 52.61), round(top + i * 52.61)
                    hit = self._tile(g[y : y + 52, x : x + 52])
                    if hit is None:
                        continue
                    items.append(dict(side=side, slot=i * 12 + j, **hit))
                    if hit.get("reason") and (
                        side == "merchant" or hit["reason"] == "dark or covered"
                    ):
                        problems.append(f"{side} {i*12+j}: {hit['reason']}")
        return dict(controls=scores, visible=True, items=items, problems=problems)
