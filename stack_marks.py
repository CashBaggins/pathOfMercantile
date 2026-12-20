"""Native 1440p currency labels. Badge and abbreviation checks never create quantities."""
from pathlib import Path
import json

import cv2
import numpy as np


# Ordinary inventory stacks, per square. Special tabs have different capacities.
LIMITS = json.loads(Path(__file__).with_name("currency_stack_limits.json").read_text(encoding="utf-8"))
FAMILIES = ("Orb of Transmutation", "Orb of Augmentation", "Regal Orb", "Exalted Orb", "Chaos Orb")
TIERS = {f"{prefix} {base}": (base, tier) for base in FAMILIES
         for tier, prefix in ((2, "Greater"), (3, "Perfect"))}


def badge(tile):
    """Return 1 (plain), 2, 3, or None for partial/inconsistent Roman strokes."""
    # The two trailing stems share the same position on II and III. A
    # partially covered third stem must not downgrade III to II.
    ink = cv2.inRange(tile[40:67, 39:67], (218,)*3, (255,)*3)
    stats = cv2.connectedComponentsWithStats(ink)[2][1:]
    bars = []
    for x, y, w, h, area in stats:
        if h < 7 or x < 5:
            continue
        if not (2 <= w <= 4 and 12 <= h <= 16 and 2 <= y <= 10 and area >= .80*w*h):
            return None
        bars.append((int(x), int(y), int(h)))
    if not bars:
        return 1
    bars.sort()
    if len(bars) not in (2, 3) or not 18 <= bars[-1][0] <= 24:
        return None
    if any((x-bars[0][0], y, h) != (6*i, bars[0][1], bars[0][2])
           for i, (x,y,h) in enumerate(bars)):
        return None
    if len(bars) == 2:
        x, y, h = bars[0]
        if np.count_nonzero(ink[y:y+h, x-6:x-3], axis=0).max() >= 4:
            return None
    return len(bars)


def k_shape(glyph):
    """Detect a stem and two right arms separated at mid-height."""
    h, w = glyph.shape
    if not (11 <= h <= 19 and 7 <= w <= 17):
        return False
    third = h // 3
    right = glyph[:, -max(2, w//4):]
    return (glyph[:, :w//3].sum(axis=0).max() >= h-2
            and right[:third].any() and right[-third:].any()
            and not right[h//2-1:h//2+1].any()
            and glyph[third:-third, w//3:2*w//3].any())


def _baseline_dot(tile, start, stop):
    # Require a separate outlined mark. Cropping the bright edge of either
    # neighbouring digit or a reflection to the width of the gap creates dots.
    if stop - start < 4:
        return False
    strip = tile[13:27, start:stop]
    white = cv2.inRange(strip, (240,)*3, (255,)*3)
    for x, y, w, h, area in cv2.connectedComponentsWithStats(white)[2][1:]:
        if not (2 <= w <= 4 and 2 <= h <= 4 and area >= 3 and
                0 < x and x+w < strip.shape[1] and 0 < y and y+h < strip.shape[0]):
            continue
        spot = strip[y-1:y+h+1, x-1:x+w+1]
        if spot[[0,-1], :].max() < 100 and spot[:, [0,-1]].max() < 100:
            return True
    return False


def abbreviation(tile, groups):
    """Keep a displayed K or decimal label for diagnostics, never as exact units."""
    text = ""
    end = 0
    for x, y, glyph, digits in groups:
        if digits is None:
            if text and x >= end and y <= 11 and k_shape(glyph):
                return text + "K"
            continue
        if not text and x > 11:
            return None
        if text and _baseline_dot(tile, end, x):
            text += "."
        text += digits
        end = x + glyph.shape[1]
    return text if "." in text else None
