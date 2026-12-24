"""Positive empty-background proof for native stash and bag slots.

Keep the exact approved raster as the authority. The optional calibration
stores only edge-to-neighbour differences, never a tile or an observed item.
The caller supplies the approved references for this surface and position.
"""
from functools import lru_cache
from hashlib import blake2b
from pathlib import Path
from typing import NamedTuple
from zipfile import BadZipFile

import numpy as np


# Only the outermost pixel ring of a 60 x 60 verification crop. In particular,
# don't mask a rectangle in the count band or crop out a corner of the item.
_Y, _X = np.nonzero(np.pad(np.zeros((58, 58), bool), 1, constant_values=True))
_INNER = _Y.clip(1, 58), _X.clip(1, 58)


def digest(core):
    return blake2b(np.ascontiguousarray(core), digest_size=16).hexdigest()


def gradients(core):
    """Calibration feature. Always subtract in signed space."""
    return core[_Y, _X].astype(np.int16) - core[_INNER]


# In bag coordinates only. Never repair a flare entering the quantity band.
_EDGES = (0, 1, 3)  # bottom, left, right after a counter-clockwise rotation


def _strip(core):
    return core[-4:].astype(np.int16) - core[-5]


def spill_gradients(core):
    return np.stack([_strip(np.rot90(core, k)) for k in _EDGES])


class Profile(NamedTuple):
    rim: np.ndarray
    strips: np.ndarray | None
    body_sum: int


def profile(core, *, bag=False):
    return Profile(gradients(core), spill_gradients(core) if bag else None,
                   int(core[4:-4, 4:-4].sum()))


@lru_cache(maxsize=1)
def _profiles():
    path = Path(__file__).with_name("vacancy_edges.npz")
    try:
        with np.load(path, allow_pickle=False) as data:
            keys, edges = data["keys"], data["edges"]
            bag, strips = data["bag"], data["strips"]
            sums = data["body_sums"]
        if (keys.ndim != 1 or keys.dtype != "S32" or edges.dtype != np.int16
                or edges.shape != (len(keys), len(_Y), 3) or np.any(edges < -255)
                or np.any(edges > 255) or bag.ndim != 1 or bag.dtype != "S32"
                or strips.dtype != np.int16 or strips.shape != (len(bag), len(_EDGES), 4, 60, 3)
                or np.any(strips < -255) or np.any(strips > 255)
                or sums.shape != keys.shape or sums.dtype != np.int32):
            return {}
        extra = dict(zip(bag, strips))
        return {str(k, "ascii"): Profile(edge, extra.get(k), int(total))
                for k, edge, total in zip(keys, edges, sums)}
    except (OSError, ValueError, KeyError, EOFError, BadZipFile):
        return {}


def edge_match(core, allowed):
    """Recover a tiny, local rim perturbation only with a full positive proof.

    The interior might be wrong too. Reconstruct the expected edge from
    THIS sample's interior, then require the complete original digest.
    No averaging, nearest-template classification or agreement over time.
    """
    if core.shape != (60, 60, 3) or core.dtype != np.uint8:
        return False
    profiles = _profiles()
    actual = gradients(core)
    for key in allowed:
        reference = profiles.get(key)
        if reference is None:
            continue
        delta = actual - reference.rim
        error = np.abs(delta)
        if error.max() > 4 or error.sum() > 48:
            continue
        changed = np.flatnonzero(error.any(axis=1))
        if not 1 <= changed.size <= 8:
            continue
        y, x = _Y[changed], _X[changed]
        if np.ptp(y) >= 8 or np.ptp(x) >= 8:
            continue
        repaired = core[y, x].astype(np.int16) - delta[changed]
        if repaired.min() < 0 or repaired.max() > 255:
            continue
        candidate = core.copy()
        candidate[y, x] = repaired
        if digest(candidate) == key:
            return True
    return False


def _outward_light(delta, outside):
    """A saturated fringe continuing out of the cell, not text or a hard cut."""
    # Ordered from the interior out. Limit both brightening and shadow.
    if (np.any(delta.max(axis=(1, 2)) > (2, 8, 32, 96))
            or np.any(delta.min(axis=(1, 2)) < (-1, -2, -6, -12))):
        return False
    energy = np.maximum(delta, 0).sum(axis=1)
    channel = int(energy[-1].argmax())
    light = energy[:, channel]
    # Require a spatial taper, not a solid line, a single rim or neutral ink.
    if (not light[-2] or np.any(2 * light[:-1] > light[1:])
            or light[-1] * 3 < energy[-1].sum() * 2):
        return False
    peaks = delta[-1, :, channel]
    strong = peaks >= 8
    if np.count_nonzero(strong) < 3:
        return False
    # Every significant lobe has to continue at the same column, with the
    # same dominant colour, in the raw four pixels *outside* the proof.
    fringe = outside[:, strong].astype(np.int16)
    contrast = fringe[:, :, channel] - np.delete(fringe, channel, axis=2).max(axis=2)
    # A bright patch elsewhere on the rim must not let the ordinary warm
    # inventory border stand in for the external source of light.
    support = contrast.max(axis=0)
    return bool(fringe[:, :, channel].max() >= 64
                and support.sum() >= peaks[strong].sum()
                and np.all(2 * support >= peaks[strong]))


def bag_match(tile, allowed):
    """Reject non-matching bodies cheaply. The sum cannot certify an empty."""
    if tile.shape != (68, 68, 3) or tile.dtype != np.uint8:
        return False
    core = tile[4:64, 4:64]
    total = int(core[4:-4, 4:-4].sum())
    profiles = _profiles()
    candidates = [k for k in allowed if k in profiles and profiles[k].body_sum == total]
    if not candidates:
        return False
    if edge_match(core, candidates):
        return True
    # Wider light spill must leave the entire count band untouched.
    for edge, k in enumerate(_EDGES):
        facing = np.rot90(tile, k)
        core = facing[4:64, 4:64]
        outside = facing[64:, 4:64]
        if outside.max() < 64:
            continue
        strip = _strip(core)
        for key in candidates:
            strips = profiles[key].strips
            if strips is None:
                continue
            delta = strip - strips[edge]
            if (k == 1 and delta[:, :24].any()) or (k == 3 and delta[:, -24:].any()):
                continue
            if not _outward_light(delta, outside):
                continue
            original = core[-4:].astype(np.int16) - delta
            if original.min() < 0 or original.max() > 255:
                continue
            restored = tile[4:64, 4:64].copy()
            np.rot90(restored, k)[-4:] = original
            if digest(restored) == key:
                return True
    return False
