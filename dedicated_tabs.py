"""Passive recognition of the personal stash at 2560 x 1440.

Only Essence has native proofs of vacancy. Ritual and the first Augments
page provide positive sightings only. None of the tabs is identified by name,
colour, order or affinity. No input, screenshots on disk or network calls.
"""
from collections import Counter
from hashlib import blake2b
import json
from pathlib import Path

import cv2
import numpy as np

import stack_marks
from stash_coverage import dedicated_page

LAYOUT = json.loads(Path(__file__).with_name("dedicated_layout.json").read_text())
FAMILIES = (
    ("the Body", "the Mind", "Enhancement", "Flames", "Insulation", "Ice",
     "Thawing", "Electricity", "Grounding", "Ruin"),
    ("Command", "Abrasion", "Sorcery", "Haste", "Alacrity", "Seeking",
     "Battle", "the Infinite", "Opulence"),
)
ESSENCE = {
    (left + dx, 193 + row * 81): prefix + "Essence of " + family
    for left, families in zip((61, 541), FAMILIES)
    for row, family in enumerate(families)
    for dx, prefix in zip((0, 72, 144, 221), ("Lesser ", "", "Greater ", "Perfect "))
}
ESSENCE.update({
    (375 + i % 2 * 72, 760 + i // 2 * 81): "Essence of " + family
    for i, family in enumerate(("Hysteria", "Horror", "Delirium", "Insanity",
                                "the Abyss", "the Breach"))
})
OVERFLOW = {(x, y): None for x in (375, 447) for y in (517, 598)}
# Only single-cell exchangeable stacks. Skip the gear well, header, wide
# invitation and other subpages. Coordinates are 68 px tile origins.
RITUAL = {
    (round(x * 4/3) - 34, round(y * 4/3) - 34): None
    for y, centers in (
        (180, (232, 435)), (281, (232, 378, 438)),
        (369, (139, 199, 259, 348, 408, 469)),
        (430, (169, 229, 348, 408, 469, 529)),
        (518, (154, 215, 303, 363, 452, 512)), (606, (154, 215)),
        (706, (139, 199, 260, 348, 408, 469, 529)))
    for x in centers
}
RUNES = {
    (round(x * 4/3) - 34, round(y * 4/3) - 34): None
    for y, centers in (
        *((y, (64, 124, 185, 273, 334, 394, 483, 543, 604))
          for y in (228, 295, 363, 430)),
        (498, (168, 228, 289, 378, 438, 499)),
        (579, (64, 132, 199, 266, 469, 536, 604)),
        (647, range(64, 605, 67)), (714, range(64, 605, 67)))
    for x in centers
}
SLOTS = {"essence": {**ESSENCE, **OVERFLOW}, "ritual": RITUAL, "runes": RUNES}
GROUPS = {
    "essence": frozenset(ESSENCE.values()),
    "ritual": frozenset(k for k in stack_marks.LIMITS if dedicated_page(k) == "ritual"),
    "runes": frozenset(k for k in stack_marks.LIMITS if dedicated_page(k) == "runes"),
}


def _stamp(pixels):
    return blake2b(np.ascontiguousarray(pixels), digest_size=16).hexdigest()


def _matches(image, ref):
    """Test stationary ornaments across the grid, never the user's item art."""
    a = cv2.resize(cv2.cvtColor(image, cv2.COLOR_RGB2GRAY), (12, 8), interpolation=cv2.INTER_AREA)
    b = np.array(ref, np.uint8)
    return (cv2.absdiff(a, b).mean() < 8 and
            cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0, 0] > .89)


def detect(tab):
    from currency_tab import TAB, crop
    if all(_stamp(crop(tab, box, TAB)) == expected
           for box, expected in LAYOUT["essence"]["marks"]):
        return "essence"
    for panel in ("ritual", "runes"):
        if all(_matches(crop(tab, box, TAB), ref) for box, ref in LAYOUT[panel]):
            return panel
    return None


def _color(rgb):
    a = cv2.GaussianBlur(rgb, (5, 5), 1).astype(np.float32)
    return a - a.mean(axis=2, keepdims=True)


def _unit(a):
    return a.ravel() / max(1., np.linalg.norm(a.ravel()))


class Crystals:
    """The smaller four-column crystals have their own scale and position prior."""
    def __init__(self, icons):
        self.names = tuple(ESSENCE.values())
        self.ref = {k: cv2.resize(icons[k], (48, 32), interpolation=cv2.INTER_AREA)
                    for k in self.names}
        self.rgb = np.stack([_unit(t.astype(np.float32) - t.mean((0, 1), dtype=np.float32))
                             for t in self.ref.values()])
        self.colors = np.stack([_unit(_color(t)) for t in self.ref.values()])

    def identify(self, tile, expected):
        region = tile[21:65, 4:65]
        if expected:
            candidates = (expected,)
        else:
            candidates = self.names
        # Align once, then compare all colours and shapes at the same location.
        score, (x, y) = max((cv2.minMaxLoc(cv2.matchTemplate(
            region, self.ref[k], cv2.TM_CCOEFF_NORMED))[1::2] for k in candidates))
        if score < .89:
            return None, score
        roi = region[y:y+32, x:x+48]
        rgb = _unit(roi.astype(np.float32) - roi.mean((0, 1), dtype=np.float32))
        shapes = np.einsum("ij,j->i", self.rgb, rgb)
        colors = np.einsum("ij,j->i", self.colors, _unit(_color(roi)))
        scores = .65 * colors + .35 * shapes
        best, second = np.argsort(scores)[-2:][::-1]
        name = self.names[best]
        if ((expected and name != expected) or shapes[best] < .89 or colors[best] < .89
                or scores[best] - scores[second] < (.006 if expected else .018)):
            return None, float(scores[best])
        return name, float(scores[best])


def _crystal_count(reader, name, tile):
    """Retry only on a verified fixed-slot crystal. No quantity is inferred.

    The small icons can touch the first numeral or resemble a clipped suffix.
    Fingerprints cover bare RGB artwork only, across the full height of the
    ink band. Leave every unverified column available to the normal reader.
    """
    from currency_tab import ink_regions

    ref = LAYOUT["essence"]["count_art"].get(name)
    if not ref:
        return None, "digits"
    right, stamp = ref["right"]
    bare_tail = _stamp(tile[:28, right:65]) == stamp
    clean = tile.copy()
    if "left" in ref:
        left, stamp = ref["left"]
        if _stamp(tile[:28, 4:left]) != stamp:
            return None, "digits"
        clean[:28, 4:left] = 0
    elif not bare_tail:
        return None, "digits"
    if bare_tail:
        clean[:28, right:65] = 0
    else:
        # A wider count can legitimately obscure the reference. Do not
        # rescue a short prefix when a damaged suffix changed those pixels.
        if not any(x + glyph.shape[1] > right for x, _, glyph in ink_regions(clean)):
            return None, "digits"
    return reader.read_count(clean, name, panel="essence", exact=True)


def read_slot(reader, panel, pos, tile):
    fixed = SLOTS[panel][pos]
    core = tile[4:64, 4:64]
    if panel == "essence":
        key = fixed or f"{pos[0]},{pos[1]}"
        if _stamp(core) == LAYOUT["essence"]["vacant"].get(key):
            return None, 0, None, None
        if core.max() < 136:
            return fixed, None, "unverified vacancy", None
        if reader.crystals is None:
            reader.crystals = Crystals(reader.icons)
        name, score = reader.crystals.identify(tile, fixed)
        if not name and not fixed:
            # The auxiliary slots can render a full-sized icon.
            name, score = reader.identify(tile, None)
    else:
        # Ritual category medallions overlap the upper left of empty cells.
        # Only check for artwork inside the socket, below the printed label.
        if tile[20:61, 13:61].max() < 140:
            return None, None, None, None  # no positive evidence, never a zero
        name, score = reader.identify(tile, None)
    if name not in GROUPS[panel]:
        return fixed, None, "icon", score
    n, issue = reader.read_count(tile, name, panel=panel)
    if panel == "essence" and fixed and issue == "digits":
        n, issue = _crystal_count(reader, name, tile)
    if n and n > 5000:
        return name, None, "over limit", score
    return name, n, issue, score


def scan(reader, panel, tab, pack, evidence, at):
    from currency_tab import Reading, TAB, crop
    bag = reader._scan(pack, evidence=evidence, at=at, paired=True)
    if bag is None:
        return None
    totals = Counter()
    warnings, details = list(bag.warnings), list(bag.diagnostics)
    unknown = []
    for pos, fixed in SLOTS[panel].items():
        x, y = pos
        tile = crop(tab, (x, y, x+68, y+68), TAB)
        key = panel, pos
        digest = _stamp(tile)
        cached = reader.dedicated_cache.get(key)
        if not cached or cached[0] != digest:
            cached = reader.dedicated_cache[key] = digest, read_slot(reader, panel, pos, tile)
        name, n, issue, score = cached[1]
        if evidence is not None and (issue or n):
            evidence.record(panel, pos, tile.tobytes, n, at=at, item=name, reason=issue,
                            match=score, paired=True, signature=digest)
        if issue:
            details.append(f"{panel} {pos} {fixed or name or 'stack'} {issue}")
            if fixed and issue in ("unverified vacancy", "digits"):
                unknown.append(fixed)
            else:
                warnings.append(f"Tab ({fixed or name or panel})")
        elif n:
            totals[name] += n
        elif fixed and n == 0:
            totals.setdefault(fixed, 0)
    # An auxiliary stack cannot prove the complete amount if the fixed
    # slot for the same item was unreadable.
    for name in unknown:
        totals.pop(name, None)
    if panel == "essence" and not totals and not warnings:
        return None
    return Reading(dict(totals), bag.bag, tuple(warnings), tuple(details), panel, tuple(unknown))
