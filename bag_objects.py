"""Positive, reviewed bag object evidence for the partial wallet shadow only.

No currency search, quantity model, screen access or inferred vacancies. A
footprint is a consistency constraint. Multi-square items can be exchangeable.
"""
from __future__ import annotations

from collections import Counter, OrderedDict
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path

import cv2 as cv
import numpy as np


# The private pack contains only reviewed object tiles, no screen coordinates.
# No download, network dependency or automatic learning from ignored objects.
PACK_SHA256 = "76bf920ce1493c43478ea56be29e7256e2623050fa890e6327eb5a1ef8c1b4bb"
# Reviewed through the Expedition Logbook correction. Before changing this pin,
# challenge the private pack with new artwork and real controls (test_bag_exclusions).
CATALOG_SHA256 = "2d7333853a01584381a4a7c0de7df0a0596e859886005c32974e25a79ace3b11"


class CatalogReviewRequired(ValueError):
    """The reviewed exclusions predate this wallet catalog."""


def _current_catalog():
    import stack_marks
    exceptions = Path(__file__).with_name("currency_catalog_exceptions.json")
    content = [sorted(stack_marks.LIMITS), json.loads(exceptions.read_text(encoding="utf8"))]
    return sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class Proof:
    label: str
    origin: int
    width: int
    height: int
    score: float
    reference: str


def _prepare(rgb):
    if rgb.dtype != np.uint8 or rgb.shape not in ((68, 68, 3), (51, 51, 3)):
        raise ValueError("unsupported object evidence")
    small = cv.resize(rgb, (51, 51), interpolation=cv.INTER_AREA)
    # Compare in a common space, retaining colour and the upper left count area.
    smooth = cv.GaussianBlur(small, (5, 5), 1.1)
    return small, smooth, cv.resize(smooth, (6, 6), interpolation=cv.INTER_AREA)


def _compare(observed, reference):
    raw, smooth, descriptor = observed
    sample, expected, coarse = reference
    if cv.norm(descriptor, coarse, cv.NORM_L1) > 18 * descriptor.size:
        return None
    center = expected[3:48, 3:48]
    _, score, _, (x, y) = cv.minMaxLoc(cv.matchTemplate(
        smooth[1:50, 1:50], center, cv.TM_CCOEFF_NORMED))
    if not .98 <= score <= 1.000001:
        return None
    x, y = x + 1, y + 1
    delta = cv.absdiff(smooth[y:y+45, x:x+45], center)
    blocks = cv.resize(delta, (9, 9), interpolation=cv.INTER_AREA)
    if delta.mean() > 8 or blocks.max() > 36 or blocks[:3, :5].max() > 20:
        return None
    # Even one small white glyph on a dark field can survive a strong body
    # correlation. Check for novel ink against the reviewed crown directly.
    ink = raw[:18, :30].min(axis=2)
    crown = cv.dilate(sample.min(axis=2), np.ones((5, 5), np.uint8))
    if np.any((ink >= 180) & (crown[:18, :30] < 130)):
        return None
    return score


class Objects:
    """Match all pieces in one guarded bag. Cache comparisons, never footprints."""

    @classmethod
    def load(cls, path):
        if _current_catalog() != CATALOG_SHA256:
            raise CatalogReviewRequired("review exclusions against changed currency catalog")
        with Path(path).open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        if sha256(raw).hexdigest() != PACK_SHA256:
            raise ValueError("unreviewed bag reference pack")
        with np.load(BytesIO(raw), allow_pickle=False) as pack:
            return cls(dict(pack), PACK_SHA256)

    def __init__(self, samples, reference):
        self.reference = reference
        self.shapes = {}
        self.parts = {}
        for label, tiles in samples.items():
            height, width = tiles.shape[:2]
            if not (1 <= height <= 4 and 1 <= width <= 2):
                raise ValueError("invalid footprint")
            self.shapes[label] = width, height
            for dy, row in enumerate(tiles):
                for dx, tile in enumerate(row):
                    self.parts[label, dy * 12 + dx] = _prepare(tile)
        self.cache = OrderedDict()

    def _matches(self, tile):
        key = sha256(np.ascontiguousarray(tile)).digest()
        if key not in self.cache:
            observed = _prepare(tile)
            self.cache[key] = {part: score for part, ref in self.parts.items()
                               if (score := _compare(observed, ref)) is not None}
            if len(self.cache) > 96:
                self.cache.popitem(last=False)
        self.cache.move_to_end(key)
        return self.cache[key]

    def classify(self, eligible):
        """Input only otherwise unclassified, unobscured cells, indexed 0..59."""
        if not eligible:
            return {}
        if (any(not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < 60 for i in eligible)
                or len({tile.shape for tile in eligible.values()}) != 1):
            raise ValueError("invalid or mixed grid")
        hits = {i: self._matches(tile) for i, tile in eligible.items()}
        proposals, uses = [], Counter()
        for origin, first in hits.items():
            for label, offset in first:
                if offset:
                    continue
                w, h = self.shapes[label]
                if origin % 12 + w > 12 or origin // 12 + h > 5:
                    continue
                cells = [origin + dy * 12 + dx for dy in range(h) for dx in range(w)]
                scores = [hits.get(i, {}).get((label, i - origin)) for i in cells]
                if None in scores:
                    continue
                uses.update(cells)
                proposals.append((cells, Proof(label, origin, w, h, min(scores), self.reference)))
        # Reject both objects in a collision, including their non-overlapping pieces.
        return {i: proof for cells, proof in proposals if all(uses[j] == 1 for j in cells)
                for i in cells}
