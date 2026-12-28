"""Positive, reviewed bag object evidence for the partial wallet shadow only.

No per-frame currency search, quantity model, screen access or inferred vacancies. A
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


# Independent pins for the public reader templates, not private object pixels.
# The whole catalog hash is only a fast path. Runtime compares
# template content so neither a rename nor unrelated metadata loses proofs.
REVIEW_SHA256 = "dc05a803676678c6c25813127dedf3509ef88dc51d0200621c02c62a48def9fe"


ART_SHA256 = "f5c720b262c31b201f32286267aa0acf22a8510ad9d2224d36de944da303cac0"


def _art_digest(reader):
    digest = sha256()
    for table in (reader.icons, reader.bag_icons):
        for name, tile in sorted(table.items()):
            if not isinstance(tile, np.ndarray) or tile.dtype != np.uint8 or tile.shape != (35, 53, 3):
                raise CatalogReviewRequired("incomplete template")
            digest.update(name.encode() + b"\0" + tile.tobytes())
    return digest.hexdigest()


def _dependencies(reader):
    import stack_marks
    root = Path(__file__).parent
    try:
        review = (root / "bag_object_review.json").read_text(encoding="utf8").strip()
        if sha256(review.encode()).hexdigest() != REVIEW_SHA256:
            raise CatalogReviewRequired("unverified review index")
        prior = json.loads(review)
        exceptions = json.loads((root / "currency_catalog_exceptions.json").read_bytes())
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CatalogReviewRequired("unavailable review inputs") from exc

    # Variants declared to share a base image can rely on that image.
    # Missing pixels, including new out-of-grid objects of unknown appearance,
    # cannot rule out an overlap with any reviewed piece.
    names = set(reader.icons)
    if (names | set(stack_marks.TIERS) != set(stack_marks.LIMITS)
            or any(base not in names for base, _ in stack_marks.TIERS.values())
            or not exceptions["shared_art"].keys() <= names
            or not exceptions["outside_grid"].items() <= prior["outside_grid"].items()
            or not reader.bag_icons.keys() <= names
            or not (prior["bag_icons"].keys() & names) <= reader.bag_icons.keys()):
        raise CatalogReviewRequired("incomplete visual coverage")

    changed = {}
    for key in ("icons", "bag_icons"):
        for name, icon in getattr(reader, key).items():
            stamp = sha256(icon.tobytes()).hexdigest()
            if stamp != prior[key].get(name):
                if not np.ptp(icon, axis=(0, 1)).any():
                    raise CatalogReviewRequired("blank template")
                changed[stamp] = icon
    return changed


def _overlap(tile, icon):
    # Use the reader's entire bag search region, allowing the same placement
    # uncertainty. The .70 competing-icon floor is a veto, never acceptance.
    native = cv.resize(tile, (68, 68), interpolation=cv.INTER_LINEAR)
    region = native[20:67, 2:67]
    for view in (region, cv.resize(region, (64, 47), interpolation=cv.INTER_AREA)):
        if cv.minMaxLoc(cv.matchTemplate(view, icon, cv.TM_CCOEFF_NORMED))[1] >= .70:
            return True
    # Also check common low-pass structure. A resampled or textured icon
    # can match the object after smoothing despite poor native correlation.
    smooth = cv.GaussianBlur(native, (5, 5), 1.1)
    core = cv.GaussianBlur(icon, (5, 5), 1.1)[2:-2, 2:-2]
    if cv.minMaxLoc(cv.matchTemplate(smooth[20:67, 2:67], core, cv.TM_CCOEFF_NORMED))[1] >= .70:
        return True
    # A dim piece can pass the object matcher even with uncorrelated
    # texture. Try the actual icon at its closest fit and normal bag poses,
    # leaving the rest of the object intact (including the upper count band).
    x, y = cv.minMaxLoc(cv.matchTemplate(region, icon, cv.TM_SQDIFF))[2]
    ref = _prepare(tile)
    for x, y in {(x + 2, y + 20), (8, 26), (9, 26)}:
        trial = native.copy()
        trial[y:y+35, x:x+53] = icon
        if _compare(_prepare(trial), ref) is not None:
            return True
    return False


class Objects:
    """Match all pieces in one guarded bag. Cache comparisons, never footprints."""

    @classmethod
    def load(cls, path, reader=None):
        with Path(path).open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        if sha256(raw).hexdigest() != PACK_SHA256:
            raise ValueError("unreviewed bag reference pack")
        with np.load(BytesIO(raw), allow_pickle=False) as pack:
            samples = dict(pack)
        if reader is None:  # Offline tools. The desktop supplies its existing reader.
            from currency_tab import Reader
            reader = Reader()
        obj = cls(samples, PACK_SHA256)
        # Exact reviewed deployments need no extra runtime file. On drift
        # validate the review index and screen only new visual dependencies.
        if _art_digest(reader) == ART_SHA256 and _current_catalog() == CATALOG_SHA256:
            return obj
        changed = _dependencies(reader)
        obj.changed = len(changed)
        for label, tiles in samples.items():
            if any(_overlap(tile, icon) for row in tiles for tile in row for icon in changed.values()):
                obj.held.add(label)
        return obj

    def __init__(self, samples, reference):
        self.reference = reference
        self.held = set()
        self.changed = 0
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
        # A held candidate still competes. Removing it earlier could turn
        # an unresolved collision into an exclusion for its neighbour.
        return {i: proof for cells, proof in proposals
                if proof.label not in self.held and all(uses[j] == 1 for j in cells)
                for i in cells}
