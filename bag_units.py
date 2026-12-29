"""Confirm unprinted, single-square units only on the native inventory grid.

The name comes from the regular full catalog competition. A second, aligned
shape test checks the *whole* object and the space where a number would be.
Quest aliases have a physically unique object but no proven tradable quantity.
"""
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import cv2
import numpy as np

import stack_marks


FILE = Path(__file__).with_name("bag_units.npz")
PIN = "e0a0d3b96d69a85388b68b503e8b3e00b7bcf2b91232e6808880f4f10d9af08f"
SHARED = "shared quest artwork"


def signature(rgb):
    size = rgb.shape[0] // 2
    return cv2.resize(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), (size, size),
                      interpolation=cv2.INTER_AREA)


def compile_references(sprites, quest, icons, target):
    """Offline only. Input is catalog art rendered by currency_tab._sprite."""
    units = {n for n, cap in stack_marks.LIMITS.items() if cap == 1}
    if set(sprites) != units or not set(quest) <= units:
        raise ValueError("Check the single-unit catalog and quest aliases")
    data = {}
    for name, sprite in sprites.items():
        if sprite.shape != (70, 70, 3) or not np.array_equal(sprite[26:61, 9:62], icons[name]):
            raise ValueError(f"Reference disagrees with catalog for {name}")
        data[name] = signature(sprite)[1:34, 1:34]
    np.savez_compressed(target, aliases=sorted(quest), **data)


@lru_cache(maxsize=1)
def references():
    try:
        raw = FILE.read_bytes()
        if sha256(raw).hexdigest() == PIN:
            with np.load(BytesIO(raw), allow_pickle=False) as art:
                return ({n: art[n] for n in art if n != "aliases"}, frozenset(art["aliases"]))
    except (OSError, ValueError, KeyError):
        pass
    return {}, frozenset()


def _matches(actual, expected):
    # Work in registered 2x2 blocks to allow native brightness and antialiasing.
    # The count band must independently agree, even on mostly dark sprites.
    for box, limit in ((np.s_[:, :], .96), (np.s_[:12, :], .94), (np.s_[1:12, 1:13], .91)):
        a, b = actual[box], expected[box]
        if b.std() < 9:
            if cv2.absdiff(a, b).max() > 24:
                return False
        elif cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED).item() < limit:
            return False
    # Veto localized strokes, clipped sprites and covers inside a high-scoring
    # full image. Bound the exposure change and require independent dark space.
    a, b = actual.astype(np.float32), expected.astype(np.float32)
    scale = a.std() / max(1., b.std())
    offset = a.mean() - scale*b.mean()
    if not .83 <= scale <= 1.6 or abs(offset) > 22:
        return False
    error = np.abs(a - np.clip(scale*b + offset, 0, 255))
    # A flat cover over a dark area can score well globally and locally.
    # Reject a 10 px plateau that differs from the original field, even
    # where only the background is expected. Uniform matching art is fine.
    corner = actual[:12, :13]
    k = np.ones((5, 5), np.uint8)
    flat = cv2.dilate(corner, k) - cv2.erode(corner, k) <= 2
    if np.any((flat & (cv2.blur(error[:12, :13], (5, 5)) > 24))[2:-2, 2:-2]):
        return False
    return error.max() < 80 and cv2.blur(error, (3, 3)).max() < 43


def expanded_fit(reader, region, ranking):
    """Register a 71px axis against the 70px catalog. Lower icon only.

    A fractional grid pitch can stretch either axis. Translation alone
    cannot align both ends. Cache only the geometry and score, never a
    count or an authorization to ignore the upper part of the object.
    """
    name, best, second = ranking
    if (stack_marks.LIMITS.get(name) != 1 or best < .80 or best - second < .075
            or best + .018 > 1 or name not in references()[0]):
        return None
    shared = best < .95 and name in references()[1]
    fits = []
    for dx, dy in ((0, 1), (1, 0), (1, 1)):
        # Sample in sprite coordinates, not relative to the smaller crop.
        # The region starts at (2,20). Account for pixel centers.
        transform = np.float32([[1 + dx/70, 0, 2.5*dx/70],
                                [0, 1 + dy/70, 20.5*dy/70]])
        body = cv2.warpAffine(region, transform, (65-dx, 47-dy),
                              flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP,
                              borderMode=cv2.BORDER_REPLICATE)
        _, score, _, (x, y) = cv2.minMaxLoc(
            cv2.matchTemplate(body, reader.icons[name], cv2.TM_CCOEFF_NORMED))
        left, top = x - 5, y - 4
        # Require a meaningful improvement even when the original lower
        # icon already passed but the complete object was out of register.
        if (score >= best + .018 and (score >= .95 or shared)
                and 0 <= left <= 2-dx and 0 <= top <= 2-dy):
            fits.append((score, left, top, dx, dy, body))
    if not fits:
        return None
    score, left, top, dx, dy, body = max(fits, key=lambda fit: fit[0])
    winner, aligned, runner = reader._rank_icons(body, None, 1, True)
    if winner != name:
        return None
    if score < .95:
        # Shared quest art can be bright enough to clip its highlights.
        # Keep the raw winner and placement. Project one exposure onto the
        # catalog, never repair the observed pixels or license a unit count.
        if min(score, aligned) < .89 or aligned - runner < .075:
            return None
        ref = reader.icons[name]
        x, y = left + 5, top + 4
        h, w = ref.shape[:2]
        patch = body[y:y+h, x:x+w]
        gain = patch.std() / max(1., ref.std())
        if not 1 < gain <= 1.6 or patch.max() != 255:
            return None
        lit = cv2.convertScaleAbs(ref, alpha=gain)
        score = cv2.matchTemplate(patch, lit, cv2.TM_CCOEFF_NORMED).item()
        aligned = score
    if aligned >= .95 and aligned - max(runner, .87) >= .075:
        return name, score, left, top, dx, dy
    return None


def verify_expanded(tile, fit):
    """Check the original badge and complete native footprint on every read."""
    name, score, left, top, dx, dy = fit
    art, aliases = references()
    if (tile.shape != (68, 68, 3) or name not in art
            or stack_marks.LIMITS.get(name) != 1 or stack_marks.badge(tile) != 1):
        return None
    native = tile[top:top+66+dy, left:left+66+dx]
    actual = cv2.resize(cv2.cvtColor(native, cv2.COLOR_RGB2GRAY), (33, 33),
                        interpolation=cv2.INTER_AREA)
    if not _matches(actual, art[name]):
        return None
    if name in aliases:
        return name, None, SHARED, score
    return name, 1, None, score


def verify(reader, tile, name, score, ranking=None):
    """Return (count, issue) or None. Never derive a quantity from a missing glyph."""
    if stack_marks.LIMITS.get(name) != 1 or tile.shape != (68, 68, 3):
        return None
    art, aliases = references()
    if name not in art:
        return None, "unit calibration"
    if score < .95 or stack_marks.badge(tile) != 1:
        return None
    region = tile[20:67, 2:67]
    winner, best, second = ranking or reader._rank_icons(region, None, 1, True)
    if winner != name or best - max(second, .87) < .075:
        return None
    _, aligned, _, (x, y) = cv2.minMaxLoc(
        cv2.matchTemplate(region, reader.icons[name], cv2.TM_CCOEFF_NORMED))
    # Center alignment comes solely from the icon, never from the count.
    left, top = x - 5, y - 4
    if aligned < .95 or not (0 <= left <= 2 and 0 <= top <= 2):
        return None
    actual = signature(tile[top:top+66, left:left+66])
    if not _matches(actual, art[name]):
        return None
    if name in aliases:
        return None, SHARED
    return 1, None
