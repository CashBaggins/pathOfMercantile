"""Positive proof of native stack type, independent of the icon underneath.

A dot is deliberately unspecified. Require the exact white (#) and shaded
(+) ink and the invariant cardinal black outline (o) from old native views.
Only a complete matching stencil can support a touching-pixel recovery.
"""
import cv2 as cv
import numpy as np


_ROWS = {
    "0": (
        "....ooooo....",
        "...o#####o...",
        "..o#######o..",
        ".o##.ooo###o.",
        "o+##o..o###o.",
        "o##.....o##+o",
        "o##o....o###o",
        "o##o....o###o",
        "o##.....o###o",
        "o###o...o##..",
        "o###o...o##o.",
        "o+##...o###o.",
        ".o###oo.##o..",
        "..o######o...",
        "...o.++oo....",
        ".....oo......",
    ),
    "1": (
        "...ooo.",
        ".oo+##o",
        ".+####o",
        ".+#+##o",
        ".ooo##o",
        "...o##o",
        "...o##o",
        "...o##o",
        "...o##o",
        "...o##o",
        "...o##o",
        "...o##o",
        "...o##o",
        "...o##.",
        "....oo.",
    ),
    "2": (
        "..ooooo...",
        "..#####o..",
        "o###+###o.",
        "o##ooo###o",
        ".oo..o###o",
        ".....o##..",
        "......##o.",
        "....o##+o.",
        ".....##o..",
        "...o##o...",
        "..o##o....",
        ".o##ooooo.",
        "o########o",
        "o########o",
        ".oooooooo.",
    ),
    "3": (
        "..ooooo...",
        "..#####o..",
        ".###+###o.",
        ".##oo.##o.",
        ".oo..o##o.",
        "....o###o.",
        "...o###o..",
        "...####...",
        "...oo###..",
        ".....o###o",
        ".....o###o",
        ".....o###o",
        "......##..",
        "..ooo###o.",
        ".o+####o..",
        ".####oo...",
        ".oooo.....",
    ),
    "4": (
        "......ooo...",
        ".....o##+o..",
        "....o###+o..",
        ".....###+o..",
        "...o####+o..",
        "..o##o##+o..",
        "..o##o##+o..",
        ".o##oo##+o..",
        ".o##oo##+o..",
        "o##ooo##+oo.",
        "o##########o",
        ".#########..",
        ".ooooo##+o..",
        ".....o##+o..",
        ".....o##+o..",
        ".....o##+o..",
        "......ooo...",
    ),
    "5": (
        "..ooooooo.",
        "..#######.",
        "o+######o.",
        "o+#ooooo..",
        "o##o......",
        "o##oooo...",
        "o######o..",
        ".oo.####o.",
        "....o###..",
        ".....o###o",
        ".....o###o",
        ".....o###o",
        "....o+##o.",
        "...oo###o.",
        ".o.####o..",
        ".####.o...",
        ".oooo.....",
    ),
    "6": (
        ".....ooooo..",
        "....o####+o.",
        "...o#######o",
        "..o###oooo#o",
        ".o###o....o.",
        ".o##........",
        "..##oooooo..",
        "o+########o.",
        "o####oo###..",
        "o###o..o###o",
        "o###o..o###o",
        "o###o..o+##o",
        "..##o..o###o",
        ".o###o.o##..",
        ".o###.o.##o.",
        "..o######o..",
        "...oo++oo...",
        ".....oo.....",
    ),
    "7": (
        ".ooooooooo.",
        ".+########o",
        ".o########.",
        "..o.+++##..",
        "....ooo##o.",
        ".....o##...",
        ".....o##o..",
        "....o###o..",
        "....o##o...",
        ".....##o...",
        "...o##o....",
        "...o##o....",
        "..o##......",
        "..o##o.....",
        ".o###o.....",
        ".o##o......",
        "..oo.......",
    ),
    "8": (
        "....oooo....",
        "..o.####o...",
        ".o#######o..",
        ".o##ooo###o.",
        "..##o.o+##o.",
        "..##+oo##...",
        ".o####o##o..",
        "..o#####o...",
        "....####o...",
        "...######...",
        ".o##oo+###o.",
        "o##...o+##..",
        "o##o...o##+o",
        "o###o..o##o.",
        "..##.oo###o.",
        ".o#######o..",
        "..oo++.oo...",
        "....oo......",
    ),
    "9": (
        "....oooo....",
        "....####....",
        "...##+###...",
        ".o##ooo###o.",
        "o###o...##..",
        "o###o..o###o",
        "o###o..o###o",
        "o###o..o###o",
        "o+##.ooo###o",
        ".o#########o",
        "..o.##.o##+o",
        "....oo..##o.",
        "......o###o.",
        ".ooooo.##...",
        ".###+####o..",
        ".o#####.o...",
        "..ooooo.....",
    ),
}
_LEVEL = {".": -1, "o": 0, "+": 243, "#": 255}
STENCILS = {
    digit: np.array([[_LEVEL[c] for c in row] for row in rows], dtype=np.int16)
    for digit, rows in _ROWS.items()
}


def proven(tile, digit, x, y):
    """Check one whole printed digit at its ink origin, never a cropped match."""
    stencil = STENCILS.get(digit)
    if stencil is None or x < 1 or y < 1:
        return False
    h, w = stencil.shape
    area = tile[y-1:y-1+h, x-1:x-1+w]
    return area.shape == (h, w, 3) and bool(np.all(
        (stencil[:, :, None] == -1) | (area == stencil[:, :, None])
    ))


def dimmed_hint(tile):
    """Evidence only. Disabled inventory uses a blue veil and shaded print.

    Match whole strokes against the existing font, including the outline
    contrast. Never brighten a partial stroke into a regular wallet read.
    """
    if tile.max() >= 183:
        return None
    left = tile[4:22, :5]
    if np.median(left[:, :, 2].astype(np.int16) - left[:, :, 0]) < 30:
        return None
    ink = tile[:25, :45].min(axis=2)
    bright = (ink >= 65).astype(np.uint8)
    marks = []
    for digit, stencil in STENCILS.items():
        h, w = stencil.shape
        mask = (stencil > 0).astype(np.uint8)
        fits = cv.matchTemplate(bright, mask, cv.TM_CCORR)
        for y, x in np.argwhere(fits >= mask.sum() - .1):
            line = y + 1 + (2 if digit in "68" else 0)
            if line not in (5, 6):
                continue
            band = ink[y:y+h, x:x+w]
            core = band[stencil == 255]
            if (core.min() >= 75 and np.median(core) >= 110
                    and core.mean() - band[stencil == 0].mean() >= 65):
                marks.append((int(x+1), int(x+w-1), line, digit))
    if not marks:
        return None
    marks.sort()
    x, end, line, word = marks[0]
    if not 6 <= x <= 10 or word == "0":
        return None
    for start, stop, level, digit in marks[1:]:
        if level != line or not 0 <= start-end <= 4:
            return None
        end = stop
        word += digit
    # A damaged following digit may not have a complete outline. In
    # particular never return the first digit of a covered pair.
    tail = ink[line:line+14, end+1:end+16]
    if tail.shape[1] < 14 or np.any(np.ptp(tail, axis=0) == 0):
        return None
    if len(word) == 1 and np.any(tail[:5] >= 100):
        return None
    return int(word)
