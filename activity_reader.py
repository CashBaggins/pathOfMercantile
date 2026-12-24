"""Small English 1440p UI probes. Only the native map counter permits diagnostics."""
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
import re

import cv2
import numpy as np

from exchange_labels import picker_hint
from gold_activities import activity, map_scene

# Coordinates in the 1080p reference space of the recording. Crop on the desktop
# at native resolution, then reduce just the relevant patch to this grid.
MAP = (828, 900, 102, 30)
HEADINGS = (240, 48, 534, 240)
CENTERED = (240, 48, 864, 240)
TITLES = {
    "vendor": (564, 197, 128, 22),
    "obscurities": (564, 197, 128, 22),
    "market": (257, 59, 149, 23),
    "stash": (257, 59, 149, 23),
    "merchant": (257, 59, 149, 23),
    "purchase": (556, 144, 144, 24),
    "exchange": (503, 118, 246, 26),
}
# Rounding the centered UI can move it by one reference pixel. These
# adjacent alignments describe one physical title, unlike a second panel.
EXCHANGE_CENTER = (333, 334)
# Independent from inventory and exchange calibration. Widths include the comma.
WIDTHS = (
    (8, 10),
    (3, 5),
    (5, 7),
    (5, 8),
    (7, 9),
    (5, 7),
    (7, 9),
    (5, 8),
    (6, 9),
    (6, 9),
    (2, 4),
)


def normalize(a):
    a = a.astype(np.float32)
    a -= a.mean(axis=(-2, -1), keepdims=True)
    return a / np.maximum(np.linalg.norm(a, axis=(-2, -1), keepdims=True), 1e-6)


@lru_cache(maxsize=1)
def signatures():
    with np.load(
        Path(__file__).with_name("activity_signatures.npz"), allow_pickle=False
    ) as f:
        refs = dict(f)
    refs["digits"] = normalize(refs["digits"])
    return refs


def match(observed, template):
    return cv2.matchTemplate(observed, template, cv2.TM_CCOEFF_NORMED)[0, 0]


def heading(gray):
    """Require a single strong title. Reject ambiguous or covered panels."""
    if gray.shape not in ((186, 534), (186, 864), (240, 534), (240, 864)):
        return None
    refs = signatures()
    scores = []
    for name, (x, y, w, h) in TITLES.items():
        x -= HEADINGS[0]
        y -= HEADINGS[1]
        centered = name == "exchange" and gray.shape[1] == 864
        aligned = []
        for offset in (0, *EXCHANGE_CENTER) if centered else (0,):
            patch = gray[y : y + h, x + offset : x + offset + w]
            small = cv2.resize(
                patch, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA
            )
            score = match(small, refs[name])
            if offset:
                aligned.append(score)
            else:
                scores.append((score, name))
        if aligned:
            scores.append((max(aligned), name))
    (score, name), (runner, _) = sorted(scores, reverse=True)[:2]
    if score >= 0.83 and score - runner >= 0.14:
        if name == "vendor" and gray.shape[0] == 240:
            # The label is also visible while inactive. Require its lit underline.
            tab = cv2.resize(gray[199:227, 431:527], (48, 14), interpolation=cv2.INTER_AREA)
            if match(tab, refs["buyback"]) >= 0.83 and gray[222:225, 441:511].mean() > 100:
                return "buyback"
        return "vendor" if name == "obscurities" else name
    return None


def _digits(crop, threshold):
    """Partition adjacent characters. A second plausible number makes the read unsafe."""
    mask = (crop > threshold).any(axis=0)
    if mask[0] or not mask[58:60].any() or mask[61:].any():
        return None
    refs = signatures()["digits"]

    @lru_cache(None)
    def parse(start):
        if not mask[start:].any():
            return {""}
        x = start + int(mask[start:].argmax())
        results = set()
        for width in range(2, min(10, len(mask) - x) + 1):
            if not mask[x : x + width].all():
                break
            glyph = cv2.resize(
                crop[:, x : x + width], (8, 15), interpolation=cv2.INTER_LINEAR
            )
            scores = (normalize(glyph) * refs).sum(axis=(1, 2))
            for i in np.flatnonzero(scores >= 0.84):
                lo, hi = WIDTHS[i]
                if lo <= width <= hi:
                    for tail in parse(x + width):
                        results.add("0123456789,"[i] + tail)
                        if len(results) > 1:
                            return results
        return results

    paths = parse(0)
    parse.cache_clear()
    if len(paths) == 1:
        text = paths.pop()
        if re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})*|0", text):
            return int(text.replace(",", ""))
    return None


def map_counter(gray):
    if gray.shape != (30, 102) or match(gray[8:25, 11:37], signatures()["coin"]) < 0.85:
        return None
    # Downsampling can soften thin strokes. Retry once with mild sharpening,
    # but never resolve contradictory amounts by picking a winner.
    seen = set()
    for sharpen in (False, True):
        if sharpen:
            gray = cv2.addWeighted(gray, 1.4, cv2.GaussianBlur(gray, (3, 3), 0), -0.4, 0)
        crop = gray[9:24, 36:100]
        low, high = _digits(crop, 160), _digits(crop, 174)
        seen.update(n for n in (low, high) if n is not None)
        if len(seen) > 1:
            return None
        if low is not None and low == high:
            return low
    return None


class Probe:
    """Drive from the gold loop, with no threads and no input callbacks."""

    def __init__(self, evidence=None):
        self.evidence = evidence
        self.reset()

    def reset(self):
        self.key = self.value = self.candidate = None
        self.selector_hint = None
        self.next = 0
        self.count = 0
        self.pending = False

    def poll(self, now, context, visible, capture):
        on_map = map_scene(context.scene)
        if not on_map and activity(context.code) not in ("hideout", "town"):
            self.reset()
            return None, None
        box = MAP if on_map else (HEADINGS if visible else CENTERED)
        key = context.revision, box
        if self.key != key or now - self.next > 1:
            self.reset()
            self.key = key
        if now >= self.next:
            self.next = now + (0.14 if on_map else 0.55)
            _, _, w, h = box
            shot = capture(*(v * 4 // 3 for v in box))
            result = None
            self.selector_hint = None
            if shot is not None:
                pixels = np.frombuffer(shot.bgra, np.uint8).reshape(
                    h * 4 // 3, w * 4 // 3, 4
                )
                gray = cv2.resize(
                    cv2.cvtColor(pixels, cv2.COLOR_BGRA2GRAY),
                    (w, h),
                    interpolation=cv2.INTER_AREA,
                )
                result = map_counter(gray) if on_map else heading(gray)
                if not on_map and result is None:
                    # Reuse these pixels. Never let a candidate change activity.
                    try:
                        self.selector_hint = picker_hint(pixels, box == CENTERED)
                    except Exception:
                        self.selector_hint = None
                if on_map and self.evidence is not None:
                    if result is not None or match(gray[8:25, 11:37], signatures()["coin"]) >= .85:
                        self.evidence.record(
                            "map", tuple(v * 4 // 3 for v in box[:2]),
                            lambda: cv2.cvtColor(pixels, cv2.COLOR_BGRA2RGB).tobytes(),
                            result, at=datetime.now(timezone.utc).isoformat(),
                            reason="digits" if result is None else None,
                        )
            self.count = self.count + 1 if result == self.candidate else 1
            self.candidate = result
            if self.count >= (3 if on_map else 2):
                self.value = result
            elif not on_map or result is None or (self.count == 1 and self.pending):
                self.value = None
            # Keep the previous confirmed counter during two valid transition samples.
            # A missed read or an unstable third value always breaks the comparison.
            self.pending = on_map and result is not None and result != self.value
        return ("map", self.value) if on_map else (self.value, None)
