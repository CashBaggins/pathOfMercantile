"""Check reflective native stacks against complete print and exposed artwork.

The frozen records describe exposed artwork. They contain no stack values.
First prove the printed text, then verify the strip beyond it. No live
learning, icon substitution, rescaling or search for an expected amount.
"""
from functools import lru_cache
from hashlib import blake2b
import json
from pathlib import Path

import cv2
import numpy as np

import stack_marks
from stack_stencils import STENCILS, proven


ART = Path(__file__).with_name("stack_guards.json")


@lru_cache(maxsize=1)
def references():
    try:
        return json.loads(ART.read_bytes())
    except (OSError, ValueError):
        return {}


def _probes():
    for digit, stencil in STENCILS.items():
        yy, xx = np.where(stencil == 243)
        yield digit, int(xx[0]), int(yy[0]), int(xx[-1]), int(yy[-1])


_PROBES = tuple(_probes())


def _print(tile):
    """Find every full native stencil from its shaded pixels, even across joins."""
    grey = cv2.inRange(tile[:28, :65], (243,)*3, (243,)*3)
    yy, xx = np.where(grey)
    if not 1 <= len(xx) <= 64:
        return []
    found = []
    for digit, i, j, right, bottom in _PROBES:
        x, y = xx-i, yy-j
        h, w = STENCILS[digit].shape
        valid = (x >= 0) & (x+w <= 65) & (y >= 0) & (y+h <= 28)
        x, y = x[valid], y[valid]
        for k in np.flatnonzero(grey[y+bottom, x+right]):
            col, line = int(x[k])+1, int(y[k])+1
            if proven(tile, digit, col, line):
                found.append((col, line, digit))
    return sorted(found)


def _baseline(y, digit):
    # Native zero is a pixel taller. The tops of 6 and 8 rise two pixels.
    return y + (2 if digit in "68" else 0)


def text(tile, marks=None):
    """Return the only continuous string, its origin and exclusive end."""
    if marks is None:
        marks = _print(tile)
    if not marks or len(marks) > 4:
        return None
    first, y, digit = marks[0]
    line = _baseline(y, digit)
    if not 4 <= first <= 11 or digit == "0" or not 4 <= line <= 10:
        return None
    # A partially hidden extra digit can retain only a single shaded
    # pixel or outline. Never discard those as a bright icon.
    band = tile[:28, :65]
    residue = cv2.inRange(band, (0,)*3, (0,)*3) | cv2.inRange(band, (243,)*3, (243,)*3)
    end = None
    for x, y, d in marks:
        if (_baseline(y, d) != line or
                (end is not None and (not 0 <= x-end <= 4 or stack_marks._baseline_dot(tile, end, x)))):
            return None
        stencil = STENCILS[d]
        h, w = stencil.shape
        residue[y-1:y-1+h, x-1:x-1+w] = 0
        end = x+w-2
    if end > 48 or residue[3:26, 4:65].any():
        return None
    return "".join(d for _, _, d in marks), first, line, end


def _features(tile, line, ring=False):
    # Register relative to type, independent of the frame, panel and
    # vertical rounding. Dark socket shading varies between bag and tab.
    # Keep the silhouette, light, near-white, pure white and outline.
    strip = tile[line-3:line+18, :65]
    if ring:
        # A common blue rim surrounds different rune motifs. Require
        # the arc itself separately. Do not compare interior white flecks.
        return np.searchsorted((24, 64, 112, 160), strip[:, :, 2], side="left").astype(np.uint8)
    high, low = strip.max(axis=2), strip.min(axis=2)
    return ((high > 112).astype(np.uint8) | ((low >= 240) << 1)
            | ((low == 255) << 2) | ((high == 0) << 3)).astype(np.uint8)


def _seal(region):
    return blake2b(region.tobytes(), digest_size=16).hexdigest()


def _body(tile, line):
    # Only pixels below the label. An intact lower silhouette still
    # selects the same guard if an overlay erases the whole last glyph.
    return _seal(np.packbits(tile[line+24:line+49, 4:63, 2] > 112))


def reference(tile, *, ring=False):
    """Offline only. Compile exposed suffixes of a visually audited stack.

    Never store painted glyphs. A longer future count can cover more of
    the reference. A shorter one cannot expose an unreviewed column.
    """
    parsed = text(tile)
    if parsed is None:
        raise ValueError("Unproven display")
    _, first, line, end = parsed
    features = _features(tile, line, ring)
    return dict(body=_body(tile, line), left=first-1, prefix=_seal(features[:, 4:first-1]), start=end+1,
                suffix=[_seal(features[:, i:]) for i in range(end+1, 50)])


def _ring(tile, groups, first, line, end, marks):
    from dedicated_tabs import _clear_arc

    if end+1 > first+7:
        # The last glyph covers part of the arc. Its exposed blue profile
        # must still match, and the edge cannot conceal another digit.
        _, top, digit = marks[-1]
        return _clear_arc(tile, end, top, STENCILS[digit][1:-1, 1:-1] >= 243)
    if len(groups) != 2:
        return False
    (x, y, ink, digit), (u, v, arc, other) = groups
    return (digit and not other and x == first and x+ink.shape[1] == end
            and u == first+7 and v == line+1 and arc.shape == (13, 16)
            and _seal(arc) == references()["arc"] and _clear_arc(tile, end, y, ink))


def verify(tile, panel, name, groups, prior_value, covered, outlined):
    """Apply a guard in both directions. Never override a conflicting number."""
    if not panel or not name:
        return prior_value
    bank = references()
    key = bank.get("bindings", {}).get(panel, {}).get(name)
    if not key:
        return prior_value
    ref = bank["profiles"][key]
    lines = [y for y in range(4, 11) if _body(tile, y) == ref["body"]]
    ring = key == "ring"
    # Different rune motifs can change the lower silhouette. Register
    # instead on both outer edges of the rim, beyond the entire possible
    # print. This must also guard a prior prefix if an overlay ate the arc.
    rim_only = ring and not lines
    if rim_only:
        right = ref["start"] + len(ref["suffix"]) - 1
        for y in range(4, 11):
            rim = _features(tile, y, ring=True)
            if (_seal(rim[:, 4:ref["left"]]) == ref["prefix"]
                    and _seal(rim[:, right:]) == ref["suffix"][-1]):
                lines.append(y)
    if not lines:
        return prior_value
    marks = _print(tile)
    parsed = text(tile, marks)
    if parsed is None or lines != [parsed[2]]:
        return None
    digits, first, line, end = parsed
    if prior_value is not None and int(digits) != prior_value:
        return None
    start = end+1
    left = ref["left"]
    if not left+1 <= first <= left+2 or start < ref["start"]:
        return None
    # A component already interpreted as a numeral must agree, including
    # its position. A separate abbreviation cannot become part of the icon.
    for x, _, glyph, prior in groups:
        if prior and "".join(d for u, _, d in marks if x <= u < x+glyph.shape[1]) != prior:
            return None
        if x >= end and stack_marks.k_shape(glyph):
            return None
    if covered(tile, end) or outlined(tile, end):
        return None
    if rim_only and prior_value is None and end+1 > first+7:
        return None  # A new recovery still needs the complete isolated arc.
    if ring and not _ring(tile, groups, first, line, end, marks):
        return None
    features = _features(tile, line, ring)
    if (_seal(features[:, 4:left]) != ref["prefix"]
            or _seal(features[:, start:]) != ref["suffix"][start-ref["start"]]):
        return None
    return int(digits)
