"""Optional frame-local equipment evidence. No coupling to wallet decisions.

A private, reviewed profile supplies supported tab aliases, widths, empty wells
and appearance families. Tokens label visual classes, never individual items.
No pixels, pointer coordinates, labels, model scores for unknowns or OCR text
leave the sampler. The parent inventory_v1 point owns the clock and ID.
"""
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re

import cv2 as cv
import numpy as np


LIMIT = 12
TOKEN = re.compile("[0-9a-f]{12}")
BAG = (1696, 789, 842, 351)
GRID = (21, 168, 842, 842)


@lru_cache(maxsize=3)
def _projection(size):
    return np.random.default_rng(50 + size).standard_normal(
        (size, 128), dtype=np.float32
    )


def features(rows):
    """Compare compact projected contrast, insensitive to a uniform tint."""
    x = rows.astype(np.float32).reshape(len(rows), -1)
    x -= x.mean(axis=1, keepdims=True)
    y = np.einsum("ij,jk->ik", x, _projection(x.shape[1]))
    return y / np.maximum(1, np.linalg.norm(y, axis=1, keepdims=True))


def descriptor(rgb, size):
    mono = cv.cvtColor(rgb, cv.COLOR_RGB2GRAY)
    return features(cv.resize(mono, size, interpolation=cv.INTER_AREA)[None])[0]


def label_mark(image):
    # White ink is bright across channels regardless of the tab colour.
    white = np.maximum(image.min(2).astype(np.float32) - 70, 0)
    return features(cv.resize(white, (48, 12), interpolation=cv.INTER_AREA)[None])[0]


def selection(tab):
    # The selected button extends through the bottom of the rail.
    rail = tab[92:94].mean(axis=0).max(axis=1)
    edges = np.flatnonzero(np.diff(np.r_[False, rail > 151, False]))
    spans = [(int(a), int(b)) for a, b in edges.reshape(-1, 2) if b - a >= 46]
    return spans[0] if len(spans) == 1 else None


def grid_cells(rgb, width, height, *, peaks=False):
    # Normalize only the grid, without enlarging small controls or crossing
    # fractional tile boundaries inside the descriptor.
    thumb = cv.resize(rgb, (width * 16, height * 16), interpolation=cv.INTER_AREA)
    gray = cv.cvtColor(thumb, cv.COLOR_RGB2GRAY)
    cells = (
        gray.reshape(height, 16, width, 16)
        .transpose(0, 2, 1, 3)
        .reshape(-1, 16, 16)[:, 1:-1, 1:-1]
    )
    if not peaks:
        return cells
    # A red or blue equipment interior can preserve the well's luminance.
    maximum = thumb.reshape(height, 16, width, 16, 3)[:, 1:-1, :, 1:-1].max(
        axis=(1, 3, 4)
    )
    return cells, maximum.ravel()


def safe_load(evidence):
    if not getattr(evidence, "enabled", False):
        return None
    path = Path(evidence.folder).parents[1] / "gear-controls-v1.npz"
    if not path.is_file():
        return None
    with np.load(path, allow_pickle=False) as z:
        reader = Sampler(dict(z))
    # A personal-only enrollment can use the guild title as a negative
    # control without requesting a wide grab or collecting standalone bags.
    reader.personal_only = {t[0] for t in reader.tabs} == {"personal"}
    return reader


class Sampler:
    personal_only = False

    def __init__(self, refs):
        # Only bounded, reviewed presets. Unsupported or duplicate aliases
        # must stay out of the pack. No enrollment during play.
        self.refs = refs
        self.last = {}
        self.tabs, self.shapes = [], []
        if len(refs) > 96:
            raise ValueError("too many controls")
        for name, values in refs.items():
            if not np.isfinite(values).all():
                raise ValueError("invalid reference")
            if name.startswith("tab_"):
                _, scope, token, n, w = name.split("_")
                if (
                    scope not in ("personal", "guild")
                    or int(n) not in (0, 12, 24)
                    or not TOKEN.fullmatch(token)
                ):
                    raise ValueError("invalid tab")
                self.tabs.append((scope, token, int(n), int(w), values))
            elif name.startswith("art_"):
                _, token, w, h = name.split("_")
                w, h = int(w), int(h)
                if not TOKEN.fullmatch(token) or not (
                    1 <= w <= 2
                    and 1 <= h <= 4
                    and values.ndim == 3
                    and 1 <= len(values) <= 4
                    and values.shape[1:] == (w * h, 128)
                ):
                    raise ValueError("invalid appearance")
                self.shapes.append((token, w, h, values))

    def title(self, crop):
        v = descriptor(crop, (30, 8))
        a, b = (float(v @ self.refs[key]) for key in ("personal", "guild"))
        if max(a, b) >= 0.82 and abs(a - b) >= 0.15:
            if a > b:
                return "personal"
            if not self.personal_only:
                return "guild"

    def selected(self, tab):
        scope = self.title(tab[6:40, 356:493])
        span = selection(tab)
        if not scope or not span:
            return None
        a, b = span
        # A selected underline cannot disambiguate duplicate visible names.
        # This comparison is transient. Never encode the rail or label text.
        ink = cv.subtract(tab[61:89].min(axis=2), 70)
        text = ink[2:-2, a + 5 : b - 5]
        if text.std() < 12 or any(
            part.shape[1] >= text.shape[1]
            and cv.matchTemplate(part, text, cv.TM_CCOEFF_NORMED).max() >= 0.89
            for part in (ink[:, :a], ink[:, b:])
        ):
            return None
        label = label_mark(tab[61:89, a + 5 : b - 5])
        candidates = sorted(
            (float(label @ v), token, n)
            for s, token, n, w, v in self.tabs
            if s == scope and abs(w - (b - a)) <= 5
        )
        if (
            not candidates
            or candidates[-1][0] < 0.8
            or len(candidates) > 1
            and candidates[-1][0] - candidates[-2][0] < 0.08
        ):
            return None
        _, token, n = candidates[-1]
        return (scope, token, n) if n else None

    def surface(self, panel, n, pointers, *, bag=False):
        height = 5 if bag else n
        left, top, width, size = BAG if bag else GRID
        # Cache only the last mask and marks for each surface. Recheck
        # selection, layout and current cursor coverage on every poll.
        band = panel[19:370] if bag else panel[98:940]
        key = n, sha256(np.ascontiguousarray(band)).digest()
        if self.last.get(bag, (None,))[0] != key:
            pixels = band[:, 6:848] if bag else band[:, 1:843]
            self.last[bag] = key, self._decode(pixels, n, height, bag)
        data = self.last[bag][1]
        if data is None:
            return None
        mask, marks = data
        if not pointers:
            return [mask, marks]
        # Hold the swept area, including the possible cursor sprite.
        x, y = zip(*pointers)
        cols = left + np.arange(n + 1) * width / n
        rows = top + np.arange(height + 1) * size / height
        blocked = ((rows[1:] > min(y) - 12) & (rows[:-1] < max(y) + 60))[:, None] & (
            (cols[1:] > min(x) - 12) & (cols[:-1] < max(x) + 60)
        )
        if not blocked.any():
            return [mask, marks]
        cells = list(mask)
        kept = []
        for mark in marks:
            indices = slots(mark, n)
            if any(blocked.flat[i] for i in indices):
                for i in indices:
                    cells[i] = "?"
            else:
                kept.append(mark)
        for i in np.flatnonzero(blocked):
            cells[i] = "o"
        return ["".join(cells), kept]

    def _decode(self, pixels, n, height, bag):
        cells, peaks = grid_cells(pixels, n, height, peaks=True)
        model = "bag" if bag else str(n)
        desc = features(cells)
        score = np.einsum("ij,kj->ik", desc, self.refs["empty_" + model]).max(axis=1)
        empty = (score >= 0.74) & (peaks < 48) & (peaks >= 14)
        # A flat loading page or wrong grid pitch cannot establish geometry.
        if not bag:
            grid = empty.reshape(n, n)
            if grid.any(0).sum() < n // 2 or grid.any(1).sum() < n // 2:
                return None
        mask = np.where(empty, ".", "?")
        starts = np.flatnonzero((mask == "?") & (peaks >= 60))
        found = []
        occupied = np.zeros(len(mask), np.int16)
        for token, w, h, ref in self.shapes:
            start = starts[(starts % n <= n - w) & (starts // n <= height - h)]
            if not start.size:
                continue
            offsets = (np.arange(h)[:, None] * n + np.arange(w)).ravel()
            box = start[:, None] + offsets
            scores = np.einsum("ijk,ljk->ilj", desc[box], ref)
            sims = scores[np.arange(len(box)), scores.mean(2).argmax(1)]
            strength = sims.mean(1)
            cutoff = 0.90 if w * h == 1 else 0.80
            possible = (
                (strength >= cutoff - 0.04)
                & (sims.min(1) >= 0.46)
                & (mask[box] == "?").all(1)
            )
            for i in np.flatnonzero(possible):
                occupied[box[i]] += 1
                if strength[i] >= cutoff:
                    found.append(
                        (
                            box[i],
                            [
                                int(start[i]),
                                w,
                                h,
                                token,
                                min(1.0, round(float(strength[i]), 3)),
                            ],
                        )
                    )
        marks = []
        for slots, entry in found:
            if (occupied[slots] == 1).all() and len(marks) < LIMIT:
                mask[slots] = "g"
                marks.append(entry)
        return ["".join(mask), marks]

    def inspect(self, tab, pack, pointers):
        out = {}
        if self.personal_only and (
            tab is None or self.title(tab[6:40, 356:493]) != "personal"
        ):
            return out
        if pack is not None:
            try:
                out["bag"] = self.surface(pack, 12, pointers, bag=True)
            except Exception:
                pass
        if tab is not None:
            try:
                selected = self.selected(tab)
                if selected is None:
                    out["hold"] = "selection"
                else:
                    scope, token, n = selected
                    data = self.surface(tab, n, pointers)
                    if data is None:
                        out["hold"] = "geometry"
                    else:
                        out["tab"] = [scope, token, n, *data]
            except Exception:
                out["hold"] = "unavailable"
        return out


def as_view(session, row, View, Tab):
    """Adapter for equipment_pairs, with the containing recorder session.

    Legacy frames lack a paired grid. A 'g' in the original currency mask
    can mean a single dark interior cell, not a complete gear footprint.
    """
    point = row.get("gear_v1")
    mask = row["mask"].replace("g", "?") if row.get("mask") else None
    if point is None:
        return View(session, row["id"], row["utc"], mask, None)
    check(point)
    if "bag" in point:
        mask = point["bag"][0]
    tab = Tab(*point["tab"][:4]) if "tab" in point else None
    return View(session, row["id"], row["utc"], mask, tab)


def appearance(row, side, indices):
    """Only whole reviewed sprites have a comparison token."""
    point = row.get("gear_v1")
    if not point or side not in ("bag", "tab") or side not in point:
        return None
    check(point)
    data = point[side]
    width = 12 if side == "bag" else data[2]
    for entry in data[-1]:
        if slots(entry, width) == tuple(indices):
            return entry[3]


def slots(entry, width):
    start, w, h, token, score = entry
    if (
        any(not isinstance(i, int) or isinstance(i, bool) for i in (start, w, h))
        or start < 0
        or not (1 <= w <= 2 and 1 <= h <= 4 and start % width + w <= width)
        or not TOKEN.fullmatch(token)
        or type(score) not in (float, int)
        or not (0.90 if w * h == 1 else 0.80) <= score <= 1
    ):
        raise ValueError("invalid mark")
    return tuple(start + i + j * width for j in range(h) for i in range(w))


def check(point):
    """Validate the optional extension independently of the original row."""
    if (
        not point
        or point.keys() - {"bag", "tab", "hold"}
        or point.get("hold") not in (None, "selection", "geometry", "unavailable")
        or ("tab" in point and "hold" in point)
    ):
        raise ValueError("invalid evidence")
    for side, data in point.items():
        if side == "hold":
            continue
        if side == "tab":
            scope, token, width, mask, marks = data
            if (
                scope not in ("personal", "guild")
                or not TOKEN.fullmatch(token)
                or width not in (12, 24)
            ):
                raise ValueError("invalid grid")
            length = width**2
        else:
            mask, marks = data
            width, length = 12, 60
        if (
            not isinstance(mask, str)
            or len(mask) != length
            or set(mask) - set(".?go")
            or len(marks) > LIMIT
        ):
            raise ValueError("invalid coverage")
        expected = {i for i, c in enumerate(mask) if c == "g"}
        for mark in marks:
            for i in slots(mark, width):
                expected.remove(i)
        if expected:
            raise ValueError("incomplete footprint")
    if len(json.dumps(point, separators=(",", ":"), allow_nan=False)) > 2048:
        raise ValueError("oversize extension")


class Filter:
    """Suppress unrelated tab artwork. Memory restricts disclosure only.

    An alias may pass this filter when seen on the bag during the same
    selected visit. There is no copying of prior cells or transfer inference.
    """

    def __init__(self):
        self.key = None
        self.allowed = set()

    def retain(self, point, row):
        check(point)
        tab = point.get("tab")
        # A covered label cannot disclose a tab. Retain only the permission
        # filter until a new selection, standalone bag or producer break.
        key = tuple(tab[:3]) if tab else self.key if point.get("hold") else None
        if key is None or key != self.key:
            self.allowed.clear()
        self.key = key
        out = dict(point)
        if "bag" in point:
            mask, marks = point["bag"]
            cells = list(mask)
            for i, c in enumerate(row.get("mask", "")):
                if (
                    c in "+qhsco"
                    or c == "."
                    and mask[i] == "g"
                    or c in "giu"
                    and mask[i] == "."
                ):
                    cells[i] = "?"
            kept = []
            for mark in marks:
                indices = slots(mark, 12)
                if all(cells[i] == "g" for i in indices):
                    kept.append(mark)
                    if key:
                        self.allowed.add(mark[3])
                else:
                    for i in indices:
                        cells[i] = "?"
            out["bag"] = ["".join(cells), kept]
        if tab:
            cells = list(tab[3])
            kept = []
            for mark in tab[4]:
                if mark[3] in self.allowed:
                    kept.append(mark)
                else:
                    for i in slots(mark, tab[2]):
                        cells[i] = "?"
            out["tab"] = [*key, "".join(cells), kept]
        return out
