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
import stack_stencils
import vacancy_proof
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
# In the expanded grid the six original special crystals moved up one
# row. The two new bottom cells have verified vacancies but no identity
# calibration. Never route them through the general-purpose matcher.
UNMAPPED = {(375, 922): None, (447, 922): None}
EXPANDED = {
    **{(x, y-81 if x in (375, 447) else y): item for (x, y), item in ESSENCE.items()},
    **OVERFLOW, **UNMAPPED,
}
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
# Only the ordinary tier triplets on the first four rows are mapped.
# The coordinate can veto a wrong identity, never supply one.
RUNE_TRIPLETS = dict(zip(RUNES, (
    prefix + family + " Rune"
    for family in ("Desert", "Glacial", "Storm", "Iron", "Body", "Mind",
                   "Rebirth", "Inspiration", "Stone", "Robust", "Adept", "Resolve")
    for prefix in ("Lesser ", "", "Greater ")
)))
GROUPS = {
    "essence": frozenset(ESSENCE.values()),
    "ritual": frozenset(k for k in stack_marks.LIMITS if dedicated_page(k) == "ritual"),
    "runes": frozenset(k for k in stack_marks.LIMITS if dedicated_page(k) == "runes"),
}


def _stamp(pixels):
    return blake2b(np.ascontiguousarray(pixels), digest_size=16).hexdigest()


def _matches(image, ref, *, shape_only=False):
    """Test stationary ornaments across the grid, never the user's item art."""
    a = cv2.resize(cv2.cvtColor(image, cv2.COLOR_RGB2GRAY), (12, 8), interpolation=cv2.INTER_AREA)
    b = np.array(ref, np.uint8)
    if shape_only:
        return bool(cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0, 0] >= .94)
    # Both comparisons yield NumPy scalars, even on the short-circuit path.
    # Sum Python booleans so failed layout hints remain JSON numbers.
    return bool(cv2.absdiff(a, b).mean() < 8 and
                cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0, 0] > .89)


def _probes():
    # The rim rounds one pixel left of some tile origins. Sample all four
    # sides of each socket independently of the icon, ink and ornaments.
    offsets = np.arange(12, 56)
    probes = []
    for x, y in (*SLOTS["essence"], (375, 679), (447, 679)):
        left = x - int(x in (61, 133, 205, 282, 762))
        row, col = y + offsets, left + offsets
        probes.append([[(left+i+0*row, row), (left+68-i+0*row, row),
                        (col, y+i+0*col), (col, y+68-i+0*col)] for i in (-1, 0, 1, 2)])
    return np.asarray(probes).transpose(3, 1, 0, 2, 4)


_X, _Y = _probes()


def _socket_count(tab, origin, panel):
    # A rough gate for the scaled references. Never authorizes a page alone.
    xy = np.array(list(SLOTS[panel])) - np.array(origin[:2])
    x, y = (xy + 34).T[..., None, None]
    v, distance = np.arange(-18, 19, 3), np.arange(34, 42)[:, None]
    edges = np.array([tab[y+v, x-distance, 1], tab[y+v, x+distance, 1],
                      tab[y-distance, x+v, 1], tab[y+distance, x+v, 1]], dtype=np.int16)
    strength = (edges[:, :, 2:] - edges[:, :, :-2]).mean(axis=3).max(axis=2)
    return int((strength >= 20).all(axis=0).sum())


def _native_sockets(tab, origin, slots):
    """Require four continuous edges at paired offsets, independent of contents.

    Scaled centres round differently by row. Opposite peaks on the native
    Augments grid are 75 px apart. Test each possible centre together with
    its opposite, never picking unrelated edges independently.
    """
    xy = np.array(list(slots)) - origin[:2]
    x, y = (xy + 34).T[..., None, None]
    span, d = np.arange(-18, 19), np.arange(34, 42)[:, None]
    g = tab[:, :, 1]

    def paired(negative, positive):
        # A peak must stay raised along the entire central span, compared
        # with its outside seam. The inside can contain a bright icon.
        return np.any(negative & positive[:, ::-1], axis=1)

    left = (g[y+span, x-d].astype(np.int16) - g[y+span, x-d-2] >= 20).all(axis=2)
    right = (g[y+span, x+d].astype(np.int16) - g[y+span, x+d+2] >= 20).all(axis=2)
    top = (g[y-d, x+span].astype(np.int16) - g[y-d-2, x+span] >= 60).all(axis=2)
    bottom = (g[y+d, x+span].astype(np.int16) - g[y+d+2, x+span] >= 60).all(axis=2)
    return int((paired(left, right) & paired(top, bottom)).sum())


def inspect(tab):
    """Return accepted panel, layout version and optional diagnostic hint."""
    from currency_tab import TAB, crop
    outer, rim, bevel, seam = tab[_Y-TAB[1], _X-TAB[0], 1].astype(np.int16)
    native = ((rim-outer >= 35) & (rim-bevel >= 45) & (rim-seam >= 90)).all(axis=2)
    common, extra = int(native[:-2].sum()), int(native[-2:].sum())
    if common == 344 and extra == 8:
        return "essence", 2, None
    marks = [_stamp(crop(tab, box, TAB)) == expected
             for box, expected in LAYOUT["essence"]["marks"]]
    # The old spacer proves the extra row is genuinely absent. A covered
    # new row must never shift the mapping of every special essence.
    if common == 344 and not extra and marks[1]:
        return "essence", 1, None
    probable = ((rim-seam).mean(axis=2) > 35).all(axis=1).sum()
    if probable >= 55 or sum(marks) >= 2:
        return None, 0, dict(panel="essence", edges=common, extra=extra, marks=sum(marks))
    for panel in ("ritual", "runes"):
        sockets = _socket_count(tab, TAB, panel)
        count = sum(_matches(crop(tab, box, TAB), ref) for box, ref in LAYOUT[panel])
        if panel == "runes" and sockets >= .6 * len(RUNES):
            native = _native_sockets(tab, TAB, RUNES)
            shapes = sum(_matches(crop(tab, box, TAB), ref, shape_only=True)
                         for box, ref in LAYOUT[panel])
            if native == len(RUNES) and shapes == len(LAYOUT[panel]):
                return panel, 1, None
            # A damaged native grid vetoes even the legacy ornament path.
            if native or count < len(LAYOUT[panel]):
                return None, 0, dict(panel=panel, sockets=sockets, marks=count,
                                     native=native, shapes=shapes)
        if count == len(LAYOUT[panel]) and sockets >= .8 * len(SLOTS[panel]):
            return panel, 1, None
        if count >= 2 or sockets >= .6 * len(SLOTS[panel]):
            return None, 0, dict(panel=panel, sockets=sockets, marks=count)
    return None, 0, None


def detect(tab):
    return inspect(tab)[0]


def private_pixels(tab, panel):
    """Only slot grids, rims and calibration controls, excluding headers and gear."""
    from currency_tab import TAB, crop
    result = np.zeros_like(tab)
    slots = EXPANDED if panel == "essence" else SLOTS[panel]
    margin = 3 if panel == "essence" else 8
    for x, y in slots:
        box = (x-margin, y-margin, x+69+margin, y+69+margin)
        crop(result, box, TAB)[:] = crop(tab, box, TAB)
    for box, _ in (LAYOUT["essence"]["marks"] if panel == "essence" else LAYOUT[panel]):
        crop(result, box, TAB)[:] = crop(tab, box, TAB)
    return result.tobytes()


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
        return _crystal_print(tile)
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
    return reader.read_count(clean, name, panel="essence", exact=True, raw=tile)


def _crystal_print(tile):
    """One outlined numeral touching a bright crystal, after fixed art proof.

    Connected components merge white reflections with ink. Instead require
    a complete native stencil, including its shaded and black pixels, then
    check the exposed next-character space independently. Never remove ink
    to create a match or use this to override an existing art mismatch.
    """
    hold = None, "digits"
    # A compact label begins near the upper left. A second numeral cannot
    # qualify as the first. Match all ten, including zero as a veto.
    hits = []
    for digit, stencil in stack_stencils.STENCILS.items():
        dy = 2 if digit in "68" else 0
        for y in (9 - dy, 10 - dy):
            for x in (9, 10):
                if stack_stencils.proven(tile, digit, x, y):
                    hits.append((digit, x + stencil.shape[1] - 2))
    if len(hits) != 1 or hits[0][0] == "0":
        return hold
    digit, end = hits[0]
    return _exposed_crystal(tile, digit, end)


def _exposed_crystal(tile, digit, end):
    """Common exposed artwork check after the panel-specific print proof."""
    from currency_tab import covered_suffix, trailing_outline

    hold = None, "digits"
    if covered_suffix(tile, end) or trailing_outline(tile, end):
        return hold
    # Cover a full possible suffix including the gap. Saturated crystal
    # pixels may be white but never explain neutral antialiasing or black
    # type outlines. A flat fill or a darkened tail is not positive proof.
    tail = tile[4:27, end+1:end+17]
    levels = tail[np.ptp(tail, axis=2) == 0, 0]
    if (not np.any(levels == 255) or np.isin(levels, (0, 183, 216, 243)).any()
            or np.any(np.ptp(tail, axis=0).max(axis=1) < 6)):
        return hold
    return int(digit), None


def _ritual_palette(reader, tile, ranks):
    """Account for a glowing socket without choosing a different RGB winner."""
    from currency_tab import _shared_palette

    name, best, other = ranks
    siblings = reader.index.palettes.get(name)
    # Omen artwork can itself cross the Roman-numeral region. Omens
    # have no tiered badge, and this path never accepts a tiered family.
    if (name not in GROUPS["ritual"] or not siblings or best < .95 or best-other < .018
            or stack_marks.badge(tile) in (2, 3)):
        return None
    region = tile[20:67, 2:67]
    ref = reader.icons[name]
    x, y = cv2.minMaxLoc(cv2.matchTemplate(region, ref, cv2.TM_CCOEFF_NORMED))[3]
    patch = region[y:y+35, x:x+53]
    if reader.index.contradicts(name, patch):
        return None

    def subtract_floor(image):
        # Estimate the blue socket floor once per channel over the entire
        # patch. No independent translation or hue fitting of subregions.
        flat = image.reshape(-1, 3)
        i = len(flat) // 20
        return image.astype(np.float32) - np.partition(flat, i, axis=0)[i]

    view, leader = subtract_floor(patch), subtract_floor(ref)
    if not 0 < leader.mean() < view.mean():
        return None
    view *= leader.mean() / view.mean()
    rivals = [subtract_floor(reader.icons[k]) for k in siblings]
    if _shared_palette(view, leader, rivals, retry=False):
        return name
    return None


def _clear_arc(tile, end, y, ink):
    """Look for remnants of a second glyph or a patch over the reflection."""
    band = tile[:28, end:end+16]
    # Only the last ink column can explain black in the first shadow
    # column. Even a single black or shaded pixel farther out is suspect.
    border = np.zeros(28, bool)
    border[y:y+len(ink)] = ink[:, -1]
    border = np.convolve(border, [1, 1, 1], mode="same") > 0
    if ((band[~border, 0].max(axis=1) == 0).any()
            or (band[4:25, 1:, 2] < 24).any() or (band == 243).all(axis=2).any()):
        return False
    # A solid block or bar across the textured ring is not bare artwork.
    for shape in ((4, 4), (2, 10)):
        kernel = np.ones(shape, np.uint8)
        hi = cv2.dilate(band, kernel, anchor=(0, 0))
        lo = cv2.erode(band, kernel, anchor=(0, 0))
        if (hi == lo)[4:27-shape[0], :17-shape[1]].all(axis=2).any():
            return False
    return True


def _rune_count(reader, name, tile):
    """Prove a diagonal reflection beside one independently read numeral.

    The upper left of the circular border follows the same arc across
    motifs. Register on the body below the label. A numeral must already
    match both the production component and its full, outlined stencil.
    Never search for a preferred digit, erase a column or change a count.
    """
    from currency_tab import ink_regions, outline

    hold = None, "digits"
    parts = sorted(ink_regions(tile), key=lambda part: part[0])
    if len(parts) != 2 or name.startswith("Lesser "):
        return hold
    (x, y, ink), (u, v, arc) = parts
    digit = reader.read_group(ink, exact=True)
    end = x + ink.shape[1]
    if (not digit or not stack_stencils.proven(tile, digit, x, y)
            or reader.read_group(arc) or not end <= u <= end + 2
            or outline(tile, u, v, arc) >= .4):
        return hold

    # The glint forms a rising, nearly white connected stroke. A second
    # glyph, isolated fragment or neutral grey antialias cannot be removed.
    rows, cols = np.nonzero(arc)
    if (min(arc.shape) < 11 or max(arc.shape) > 16
            or np.corrcoef(rows, cols)[0, 1] > -.75
            or tile[v+rows, u+cols].min() < 250):
        return hold
    _, score, _, (dx, dy) = cv2.minMaxLoc(cv2.matchTemplate(
        tile[20:67, 2:67], reader.icons[name], cv2.TM_CCOEFF_NORMED))
    # Native 53x35 icon reference starts at (9,26) in a centred tile.
    dx, dy = dx-7, dy-6
    if (score < .92 or abs(dx) > 2 or abs(dy) > 2
            or not (6 <= x-dx <= 9 and 5 <= y-dy <= 8)):
        return hold
    # Along the rim x+y is approximately constant. Demand a continuous
    # saturated blue crest AND the contrasting socket above it across
    # the next digit's footprint. A clipped prefix alone proves nothing.
    crest = 35 if name.startswith("Greater ") else 33
    diagonal = u + cols - dx + v + rows - dy
    col = np.arange(end+2, end+12)
    if (np.abs(diagonal - crest).max() > 5
            or (tile[crest-(col-dx)+dy, col, 2] < 240).any()
            or (tile[np.maximum(5, 26-(col-dx))+dy, col, 2] > 96).any()
            or not _clear_arc(tile, end, y, ink)):
        return hold
    clean = tile.copy()
    clean[v+rows, u+cols] = 0
    return reader.read_count(clean, name, panel="runes", exact=True, raw=tile)


def _miscellaneous(reader, tile):
    """Compete the entire catalog at both scales, only on a changed auxiliary cell."""
    full, full_score = reader.identify(tile, None)
    if getattr(reader, "compact_icons", None) is None:
        reader.compact_icons = {
            k: cv2.resize(icon, (48, 32), interpolation=cv2.INTER_AREA)
            for k, icon in reader.icons.items()
        }
    region = tile[21:65, 4:65]
    scores = []
    for name, template in reader.compact_icons.items():
        _, shape, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(
            region, template, cv2.TM_CCOEFF_NORMED))
        if shape < .85:
            continue
        color = float(_unit(_color(region[y:y+32, x:x+48])) @ _unit(_color(template)))
        scores.append((shape, name, color))
    if not scores:
        return full, full_score
    scores.sort(reverse=True)
    shape, name, color = scores[0]
    if full:
        # A badge is already verified at native full size by Reader.identify.
        if shape >= .89 and name != stack_marks.TIERS.get(full, (full, 1))[0]:
            return None, shape
        return full, full_score
    if shape < .89 or name in stack_marks.FAMILIES:
        # Compact II/III marks lack a native calibration. Never infer base tier.
        return None, shape
    if len(scores) > 1 and shape - scores[1][0] < .018:
        # Closely related liquids share the bottle. Require the same shape
        # leader and a distinct chroma winner at each icon's own alignment.
        if color < .89 or color - max(v[2] for v in scores[1:]) < .018:
            return None, shape
        shape = min(shape, color)
    return name, shape


def read_slot(reader, panel, pos, tile, *, layout=1):
    expanded = panel == "essence" and layout == 2
    if layout not in (1, 2) or (layout == 2 and not expanded):
        raise ValueError("Unknown dedicated layout")
    fixed = (EXPANDED if expanded else SLOTS[panel])[pos]
    misc = panel == "essence" and pos in OVERFLOW
    core = tile[4:64, 4:64]
    if panel == "essence":
        key = fixed or f"{pos[0]},{pos[1]}"
        stamp = _stamp(core)
        variant = LAYOUT["essence"]["expanded_vacant"].get(f"{pos[0]},{pos[1]}")
        allowed = (LAYOUT["essence"]["vacant"].get(key), variant if expanded else None)
        if stamp in allowed:
            return None, 0, None, None
        if expanded and pos in UNMAPPED:
            return None, None, "unmapped special slot", None
        # Compact crystal silhouettes have a smaller stable centre than
        # Currency. Never transfer an empty proof to a different item.
        from currency_tab import matches_silhouette
        if core.max() < 160 and (
                vacancy_proof.edge_match(core, allowed)
                or matches_silhouette(core, LAYOUT["essence"]["silhouettes"].get(key), inset=20)):
            return None, 0, None, None
        if core.max() < 136:
            return fixed, None, "unverified vacancy", None
        if misc:
            name, score = _miscellaneous(reader, tile)
        else:
            if reader.crystals is None:
                reader.crystals = Crystals(reader.icons)
            name, score = reader.crystals.identify(tile, fixed)
    else:
        # Ritual category medallions overlap the upper left of empty cells.
        # Only check for artwork inside the socket, below the printed label.
        if tile[20:61, 13:61].max() < 140:
            return None, None, None, None  # no positive evidence, never a zero
        ranks = []
        name, score = reader.identify(tile, None, competition=ranks)
        if panel == "ritual" and not name and ranks:
            name = _ritual_palette(reader, tile, ranks)
    if not name or (not misc and name not in GROUPS[panel]):
        return fixed, None, "icon", score
    if panel == "runes" and pos in RUNE_TRIPLETS and name != RUNE_TRIPLETS[pos]:
        return None, None, "unexpected rune", score
    n, issue = reader.read_count(tile, name, panel=panel)
    if panel == "runes" and issue == "digits" and RUNE_TRIPLETS.get(pos) == name:
        n, issue = _rune_count(reader, name, tile)
    if panel == "essence" and fixed and issue == "digits":
        n, issue = _crystal_count(reader, name, tile)
    if n and n > 5000:
        return name, None, "over limit", score
    return name, n, issue, score


def scan(reader, panel, tab, pack, evidence, at, *, layout=1):
    from currency_tab import Reading, TAB, crop
    bag = reader._scan(pack, evidence=evidence, at=at, paired=True)
    if bag is None:
        return None
    totals = Counter()
    warnings, details = list(bag.warnings), list(bag.diagnostics)
    unknown = []
    slots = EXPANDED if panel == "essence" and layout == 2 else SLOTS[panel]
    for pos, fixed in slots.items():
        x, y = pos
        tile = crop(tab, (x, y, x+68, y+68), TAB)
        key = panel, layout, pos
        digest = _stamp(tile)
        cached = reader.dedicated_cache.get(key)
        if not cached or cached[0] != digest:
            cached = reader.dedicated_cache[key] = digest, read_slot(reader, panel, pos, tile, layout=layout)
        name, n, issue, score = cached[1]
        if evidence is not None and (issue or n or (n == 0 and getattr(evidence, "shadow", None))):
            evidence.record(panel, pos, tile.tobytes, n, at=at, item=name, reason=issue,
                            match=score, paired=True, signature=digest, layout=layout)
        if issue:
            details.append(f"{panel} {pos} {fixed or name or 'stack'} {issue}")
            if fixed and issue in ("unverified vacancy", "digits"):
                unknown.append(fixed)
            else:
                label = fixed or name or (f"Extra {pos}" if pos in OVERFLOW else f"{panel} {pos}")
                warnings.append(f"Tab ({label})")
        elif n:
            totals[name] += n
        elif fixed and n == 0:
            totals.setdefault(fixed, 0)
    # An auxiliary stack cannot prove the complete amount if the fixed
    # slot for the same item was unreadable.
    for name in (*unknown, *bag.bag_aliases):
        totals.pop(name, None)
    if panel == "essence" and not totals and not warnings:
        return None
    return Reading(dict(totals), bag.bag, tuple(warnings), tuple(details), panel, tuple(unknown), layout,
                   bag_aliases=bag.bag_aliases)
