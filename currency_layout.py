"""Currency grid geometry at 2560 × 1440. No artwork or balance inference."""
from dataclasses import dataclass

import numpy as np


# Native bright rim coordinates, relative to the client. Tile origins round
# independently. Do not infer the border from the top left of a count crop.
ROWS = {
    202: (47, 128, 209, 317, 407, 497, 605, 686, 767),
    292: (47, 128, 209, 317, 407, 497, 767),
    382: (47, 128, 209, 362, 452),
    409: (587, 677, 767),
    472: (47, 128, 209),
    499: (677, 767),
    562: (47, 128, 209),
    616: (767,),
    733: (272, 362, 452, 542),
    832: tuple(range(164, 651, 81)),
    913: tuple(range(164, 651, 81)),
}
SLOTS = tuple((x, y, x + 75, y + 75) for y, xs in ROWS.items() for x in xs)
WELL = (388, 485, 501, 706)
RIMS = (*SLOTS, WELL)


def _probes():
    # Each cross-section runs from outside to inside. Sample a continuous
    # central span on every edge, avoiding corners and all quantity ink.
    offsets = np.arange(-24, 24)
    probes = []
    for x, y, r, b in RIMS:
        col = (x + r) // 2 + offsets
        row = (y + b) // 2 + offsets
        probes.append(
            [
                [
                    (x + i + 0 * row, row),
                    (r - i + 0 * row, row),
                    (col, y + i + 0 * col),
                    (col, b - i + 0 * col),
                ]
                for i in (-1, 0, 1, 2)
            ]
        )
    return np.asarray(probes).transpose(3, 1, 0, 2, 4)


_X, _Y = _probes()
RAIL = (164, 831, 727, 835)
_RAIL_X = np.array([x - RAIL[0] for x in ROWS[832]])[:, None] + np.arange(14, 62)


def rail_hint(strip):
    """A four-line probe can request diagnostics if the stash title itself changed."""
    if strip.shape != (4, 563, 3):
        return False
    outer, rim, bevel, seam = strip[:, _RAIL_X, 1].astype(np.int16)
    return bool(((rim - outer >= 20) & (rim - bevel >= 25) & (rim - seam >= 50)).all())


@dataclass(frozen=True)
class Grid:
    edges: int
    native_edges: int

    @property
    def confirmed(self):
        # No voting across sections. Even a single broken edge blocks the
        # structural path. Slot contents still have to pass independently.
        return self.native_edges == 4 * len(RIMS)

    @property
    def candidate(self):
        # For private diagnostics only, never for recognition.
        return self.edges >= 3 * len(RIMS)


def inspect(tab, origin):
    """Check the ridge, inside bevel and black seam at their exact offsets."""
    outer, rim, bevel, seam = tab[_Y - origin[1], _X - origin[0], 1].astype(np.int16)
    outside, inside, depth = rim - outer, rim - bevel, rim - seam
    # A different display transfer curve can preserve the geometry while
    # destroying digit masks and hashes. Keep this as a diagnostic signal.
    shape = (outside >= 20) & (inside >= 25) & (depth >= 50)
    # Both original native controls have minima of 46, 57 and 103 levels
    # across the entire grid. Require native contrast at every sampled pixel.
    native = (outside >= 35) & (inside >= 45) & (depth >= 90)
    return Grid(int(shape.all(axis=2).sum()), int(native.all(axis=2).sum()))


def private_pixels(tab, origin, anchors):
    """Preserve native slot pixels and structural controls, never the full panel."""
    pixels = np.zeros_like(tab)

    def keep(x, y, r, b):
        area = np.s_[y - origin[1] : b - origin[1], x - origin[0] : r - origin[0]]
        pixels[area] = tab[area]

    for x, y, r, b in SLOTS:
        keep(x - 2, y - 2, r + 3, b + 3)
    x, y, r, b = WELL
    for edge in (x, r):
        keep(edge - 2, y, edge + 3, b + 1)
    for edge in (y, b):
        keep(x, edge - 2, r + 1, edge + 3)
    for box in anchors:
        keep(*box)
    return pixels.tobytes()
