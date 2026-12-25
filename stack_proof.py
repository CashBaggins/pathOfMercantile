"""Count-free, native artwork witnesses. No calibration from live observations."""
from functools import lru_cache
from hashlib import blake2b, sha256
import json
from pathlib import Path

import cv2
import numpy as np

import stack_guard
import stack_marks
from stack_stencils import STENCILS


PATH = Path(__file__).with_name("stack_proofs.json")
PIN = "a1d34812a4e0bba95d2b444091e6c0a7e5cf85f8a897704db3c18bc2bc70cd7e"
# Keep a full additional glyph plus its outline visible after the print.
LAST = 50


@lru_cache(maxsize=1)
def profiles():
    try:
        data = PATH.read_text(encoding="ascii").encode("ascii")
        if sha256(data).hexdigest() == PIN:
            return json.loads(data)
    except (OSError, UnicodeError):
        pass
    return {}


def body(tile):
    # Includes the tier badge and vertical registration, never the label.
    # The right rail distinguishes skins with identical lower sprites.
    return blake2b(tile[28:66, 4:67].tobytes() + tile[:28, LAST:65].tobytes(),
                   digest_size=16).hexdigest()


def rails(tile):
    # Horizontal registration above and below the entire possible print.
    return blake2b(tile[[0, 1, 27], 5:LAST].tobytes(), digest_size=16).hexdigest()


def seal(tile, start):
    return blake2b(tile[:28, start:65].tobytes(), digest_size=16).hexdigest()


def glints(tile, marks, stop):
    """Locations of neutral, bright pixels outside *painted* stencil pixels.

    Do not mask rectangles. A stray mark in a glyph hole or in the joining
    column must have been visible as artwork in a reviewed reference.
    """
    top = tile[:28, :65]
    ink = cv2.inRange(top, (240,)*3, (255,)*3)
    ink[cv2.subtract(top.max(axis=2), top.min(axis=2)) > 4] = 0
    for x, y, digit in marks:
        stencil = STENCILS[digit]
        h, w = stencil.shape
        ink[y-1:y-1+h, x-1:x-1+w][stencil >= 0] = 0
    ink[:, stop:] = 0
    return int.from_bytes(np.packbits(ink).tobytes(), "little")


def blocked(tile, end):
    """Detect whole-label-height occlusion even if the outline is gone.

    A narrow 1 spans five columns. Within the next glyph footprint, look
    for a solid repair across the frame AND the print, or a duplicated
    textured strip spanning the frame and artwork. Flat native margins
    and repeated blank columns alone prove neither.
    """
    if end < 5 or end > 59:
        return False
    band = tile[:26, :68]
    columns = band.transpose(1, 0, 2).tobytes()
    stride = band.shape[0]*3
    for x in range(end-1, min(end+6, 61)):
        part = columns[x*stride:(x+5)*stride]
        if part == part[:3]*(5*band.shape[0]):
            # A continuous flat socket extending across the top is normal.
            if (columns[(x-1)*stride:x*stride] != part[:stride]
                    and np.any(tile[:2, :x] != tile[0, x])
                    and np.any(tile[26:32, x:x+5] != tile[0, x])):
                return True
        elif (columns.find(part, (x+5)*stride) % stride == 0
              or columns.find(part, 0, x*stride) % stride == 0):
            # Textured duplicate, not the regular border or flat socket.
            piece = band[4:25, x:x+5]
            if np.ptp(piece) > 35 and np.any(piece[:, 1:] != piece[:, :-1]):
                return True
    return False


def conflicting_suffix(tile, panel, name, end):
    """A known background remains a veto even for a perfectly formed prefix."""
    if blocked(tile, end):
        return True
    choices = profiles().get(panel, {}).get(name)
    if choices:
        proof = choices.get(body(tile))
        if proof:
            if rails(tile) != proof["rails"]:
                return True
            start = max(end+2, proof["start"])
            if start <= LAST and seal(tile, start) != proof["suffix"][start-proof["start"]]:
                return True
    return False


def recover(tile, panel, name, groups, covered, outlined):
    """Retry a segmentation hold only. Never override an existing guard veto."""
    choices = profiles().get(panel, {}).get(name)
    if not choices or tile.shape != (68, 68, 3) or tile.dtype != np.uint8:
        return None
    proof = choices.get(body(tile))
    if not proof or rails(tile) != proof["rails"]:
        return None
    marks = stack_guard._print(tile)
    parsed = stack_guard.text(tile, marks)
    if not parsed:
        return None
    digits, first, line, end = parsed
    start = end+2
    if (len(digits) < 2 or line != proof["line"] or first not in proof["origins"]
            or not proof["start"] <= start <= LAST or int(digits) > 5000
            or covered(tile, end) or outlined(tile, end) or blocked(tile, end)):
        return None
    for x, _, glyph, prior in groups:
        if prior and "".join(d for u, _, d in marks if x <= u < x+glyph.shape[1]) != prior:
            return None
        if x >= end and stack_marks.k_shape(glyph):
            return None
    # One complete reviewed suffix, independently corroborated on overlap.
    # Never splice strips from two different pictures.
    if seal(tile, start) != proof["suffix"][start-proof["start"]]:
        return None
    if glints(tile, marks, start) & ~int(proof["glints"], 16):
        return None
    return int(digits)
