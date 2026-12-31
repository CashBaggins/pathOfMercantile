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
PIN = "ff39ee3758dd083deea0ed6faf03664e2b1f18fe7c9eb9da5d52d0a01eafa959"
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


def needs_badge(name):
    base, tier = stack_marks.TIERS.get(name, (name, 1))
    return base in stack_marks.FAMILIES and tier < 3


def badge_seal(tile, name):
    if stack_marks.badge(tile) != stack_marks.TIERS.get(name, (name, 1))[1]:
        return None
    return blake2b(tile[40:67, 39:67].tobytes(), digest_size=16).hexdigest()


@lru_cache(maxsize=10)
def _glyph_interior(digit):
    """Exclude only paint and spaces completely surrounded by a verified glyph.

    Flood through diagonal gaps too. A glint in the bowl cannot extend the
    word. Ink accessible from outside still requires an artwork witness.
    """
    free = np.pad((STENCILS[digit] < 0).astype(np.uint8), 1, constant_values=1)
    cv2.floodFill(free, None, (0, 0), 0, flags=8)
    return (STENCILS[digit] >= 0) | (free[1:-1, 1:-1] != 0)


def glints(tile, marks, stop):
    """Neutral highlights still exposed outside complete, exact stencils."""
    top = tile[:28, :65]
    ink = cv2.inRange(top, (240,)*3, (255,)*3)
    ink[cv2.subtract(top.max(axis=2), top.min(axis=2)) > 4] = 0
    for x, y, digit in marks:
        covered = _glyph_interior(digit)
        h, w = covered.shape
        ink[y-1:y-1+h, x-1:x-1+w][covered] = 0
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


def _incoherent_patch(tile, end):
    """Veto gross RGB noise inside a potential digit, even with intact rails.

    A clean outline can disappear entirely inside an opaque rectangle.
    Require substantial variation in *all* three channels with no coherent
    channel pair across an entire minimum-width glyph core. Check only
    unverified columns, never use a low noise score to recover a count.
    """
    if end > 54:
        return False
    # Five columns, nine rows shared by all native glyphs, 0..4 px gaps.
    strip = tile[9:18, end:end+9].astype(np.float32)
    if np.min(np.ptp(strip, axis=(0, 1))) < 36:
        return False
    moments = np.concatenate((strip, strip*strip, strip*strip[:, :, [1, 2, 0]]), axis=2)
    sums = np.cumsum(moments.sum(axis=0), axis=0)
    windows = sums[4:].copy()
    windows[1:] -= sums[:4]
    windows /= 45
    mean, square, products = windows[:, :3], windows[:, 3:6], windows[:, 6:]
    var = square - mean*mean
    cov = products - mean*mean[:, [1, 2, 0]]
    if not np.any(np.all((var > 18**2) & (9*cov*cov < var*var[:, [1, 2, 0]]), axis=1)):
        return False
    # Only an isolated disruption on otherwise coherent icon artwork.
    pixels = tile[30:62:2, 5:63:2].reshape(-1, 3).astype(np.float32)
    pixels -= pixels.mean(axis=0)
    gram = pixels.T @ pixels
    idx = [1, 2, 0]
    return bool(np.any(gram[range(3), idx]**2 > .5*gram.diagonal()*gram.diagonal()[idx]))


def _registered(tile, panel, choices):
    """Use the same registration for recovery and prefix protection."""
    art = tile
    proof = choices.get(body(art))
    if proof is None and panel == "bag" and tile.shape == (68, 68, 3):
        # A rounded bag crop may include one extra column on the left.
        # All witnesses end at column 66, so this still exposes them in
        # full. Never realign a recognized but contradictory profile.
        art = tile[:, 1:]
        proof = choices.get(body(art))
    return art, proof, tile.shape[1] - art.shape[1]


def conflicting_suffix(tile, panel, name, end):
    """A known background remains a veto even for a perfectly formed prefix."""
    if blocked(tile, end):
        return True
    choices = profiles().get(panel, {}).get(name)
    if choices:
        art, proof, offset = _registered(tile, panel, choices)
        if proof:
            if rails(art) != proof["rails"]:
                return True
            exposed = end+2-offset
            start = max(exposed, proof["veto"])
            if start <= LAST and seal(art, start) != proof["suffix"][start-proof["veto"]]:
                return True
            if exposed >= proof["veto"] and start <= LAST:
                return False
    return _incoherent_patch(tile, end)


def registered_strip(tile, end, tail):
    """Register exposed opaque art below bag print before looking for glints.

    A partly covered count can lose the entire glint along with the last
    digit. A registered contradiction must therefore veto normal reads too.
    Return None for no anchor, False for conflict, or the unique alignment.
    """
    lo, hi = end+2, end+18
    if tail is None or hi > 64 or lo+1 < 65-tail.shape[1]:
        return None
    anchor = tile[23:27, lo:hi]
    # An overlay spanning the entire count band can erase the lower
    # anchor too. Intact texture beyond the widest possible next glyph
    # can expose an erased reflection. A difference in translucent socket
    # shading alone neither vetoes an ordinary read nor permits recovery.
    right = tile[23:27, hi:hi+12]
    guard = (hi+12 <= 64 and np.any(np.diff(right, axis=0))
             and np.any(np.diff(right, axis=1)))
    textured = np.any(np.diff(anchor, axis=0)) and np.any(np.diff(anchor, axis=1))
    match = None
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            shift = dx+tail.shape[1]-65
            if shift+lo < 0:
                continue
            strip = tail[23+dy:27+dy]
            if not np.array_equal(anchor, strip[:, lo+shift:hi+shift]):
                if guard and np.array_equal(right, strip[:, hi+shift:hi+shift+12]):
                    reference = strip[:, lo+shift:hi+shift]
                    if not np.array_equal((reference >= 240).all(axis=2),
                                          (anchor >= 240).all(axis=2)):
                        return False
                continue
            if not textured:
                continue
            if match is not None:
                return False
            match = dy, shift
    if match is None:
        return None
    # The shared lower strokes of every possible next digit must expose
    # exactly the same artwork. Above that strip, transparency can change
    # with the socket but no added, missing or altered bright ink is safe.
    dy, shift = match
    observed = tile[3:26, lo:hi]
    expected = tail[3+dy:26+dy, lo+shift:hi+shift]
    bright = (observed.min(axis=2) >= 240) | (expected.min(axis=2) >= 240)
    if (not np.array_equal(observed[10:20], expected[10:20])
            or not np.array_equal(observed[bright], expected[bright])):
        return False
    return match


def detached_glint(tile, name, text, end, groups, reflection, art, tail, aligned):
    """Verify one separate bag reflection after a complete native print.

    The caller already checked the exposed artwork, outline, suffix and
    format. Require independent agreement on every printed glyph, including
    its position. Neither brightness nor the inventory cap proves a count.
    """
    if not name or end > LAST or tile.shape != (68, 68, 3):
        return False
    marks = stack_guard._print(tile)
    parsed = stack_guard.text(tile, marks)
    if (not parsed or parsed[0] != text or parsed[3] != end
            or [(x, y, d) for x, y, _, d in groups if d] != marks):
        return False
    x, y, ink = reflection
    if stack_marks.k_shape(ink):
        return False
    rows, cols = np.nonzero(ink)
    rows, cols = rows+y, cols+x
    if art is not None:
        # A short panel reference cannot rule out another legal digit.
        # Only handle a full-length stack with a registered body and a
        # highlight crossing the last digit into the exact bare strip.
        if (art.fringe is None or int(text)*10 <= stack_marks.LIMITS.get(name, 0)
                or x >= end or y >= 4 or not art.aligned(tile, end)):
            return False
        ref = profiles().get("bag", {}).get(name, {}).get(body(tile))
        start = 65-art.tail.shape[1]
        if (not ref or rails(tile) != ref["rails"] or ref["veto"] != start
                or not end+2 < start <= end+5 or not art.clear_after(tile, end)
                or not np.any(ink[:, end-x:start-x+1].all(axis=1))):
            return False
        # The reviewed outer edge of the fringe must still be present
        # in full, including every known white pixel of its inner edge.
        fringe = tile[:28, start-art.fringe.shape[1]:start]
        white = (fringe == 255).all(axis=2)
        return (np.array_equal(white[:, -1], art.fringe[:, -1])
                and bool(white[art.fringe].all()) and bool(art.fringe[:, -1].any()))

    if not aligned or y+ink.shape[0] <= 25:
        return False
    dy, shift = aligned
    return (x+shift >= 0 and cols.max()+shift < tail.shape[1]
            and y+dy >= 0 and y+dy+ink.shape[0] <= 28
            and np.array_equal(tile[rows, cols], tail[rows+dy, cols+shift]))


def recover(tile, panel, name, groups, covered, outlined):
    """Retry a segmentation hold only. Never override an existing guard veto."""
    choices = profiles().get(panel, {}).get(name)
    if not choices or tile.shape != (68, 68, 3) or tile.dtype != np.uint8:
        return None
    art, proof, offset = _registered(tile, panel, choices)
    if not proof or rails(art) != proof["rails"]:
        return None
    if panel == "bag" and needs_badge(name):
        if not proof.get("badge") or badge_seal(art, name) != proof["badge"]:
            return None
        if offset and stack_marks.badge(tile) != stack_marks.TIERS.get(name, (name, 1))[1]:
            return None
    marks = stack_guard._print(tile)
    parsed = stack_guard.text(tile, marks)
    if not parsed:
        return None
    digits, first, line, end = parsed
    if offset:
        # Both segmentations must locate the same complete digits. Keep
        # obstruction and component checks in original coordinates.
        if [(x, y, d) for x, y, _, d in groups if d] != marks:
            return None
    first -= offset
    start = end+2-offset
    # Mixed baselines from inventory grid rounding are valid only at
    # reviewed origins. Old mixed profiles remain veto-only.
    if proof["line"] is None:
        if panel != "bag" or [first, line] not in proof.get("placements", ()):
            return None
    elif line != proof["line"]:
        return None
    if (len(digits) < 2 or first not in proof["origins"]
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
    if seal(art, start) != proof["suffix"][start-proof["veto"]]:
        return None
    if offset:
        marks = [(x-offset, y, d) for x, y, d in marks]
    if glints(art, marks, start) & ~int(proof["glints"], 16):
        return None
    return int(digits)
