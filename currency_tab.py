"""Passive, desktop-only currency counts from the English 2560 × 1440 layout.

The reader never sends input. Only a pair of visible panels can produce a balance.
"""
from collections import Counter
from contextlib import closing
import json
import sqlite3
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from hashlib import blake2b, sha256
from io import BytesIO
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

import wealth
import inventory_value
import currency_layout
import vacancy_proof
import stack_marks
import stack_stencils
import stack_guard
import stack_proof
import bag_units
import dedicated_tabs
import stash_coverage
import wallet_review
import stack_review
import wallet_scope
from ascan_settings import PROFILE, read_json


SAMPLES = Path(__file__).with_name("currency_stack_samples.npz")
EXTRAS = SAMPLES.with_name("currency_extra_samples.npz")
PANEL_ART = SAMPLES.with_name("currency_panel_art.npz")
SLOT_SAMPLES = SAMPLES.with_name("currency_slot_samples.npz")
VACANCIES = json.loads(SAMPLES.with_name("currency_vacancies.json").read_text(encoding="utf-8"))
# Upper left of a 68 px square, in game client coordinates. Never identify a
# flexible slot or a bag item by its position.
FIXED = {
    "Orb of Transmutation": (50, 204), "Orb of Augmentation": (50, 294),
    "Regal Orb": (50, 384), "Exalted Orb": (50, 473), "Chaos Orb": (50, 564),
    "Orb of Alchemy": (320, 204), "Vaal Orb": (408, 204), "Divine Orb": (498, 294),
    "Lesser Jeweller's Orb": (608, 204), "Greater Jeweller's Orb": (689, 204),
    "Artificer's Orb": (770, 294), "Arcanist's Etcher": (589, 410),
    "Armourer's Scrap": (679, 410), "Blacksmith's Whetstone": (769, 410),
    "Glassblower's Bauble": (679, 500), "Gemcutter's Prism": (769, 500),
    "Scroll of Wisdom": (769, 620), "Transmutation Shard": (274, 735),
    "Regal Shard": (364, 735), "Chance Shard": (455, 735), "Artificer's Shard": (545, 735),
}
TIER_SLOTS = {name: (FIXED[base][0] + 81*(tier-1), FIXED[base][1])
              for name, (base, tier) in stack_marks.TIERS.items()}
FLEX = [(168 + 81*i, 835 + 81*j) for j in range(2) for i in range(7)]
BAG = [(1696 + round(70.15*i), 789 + round(70.15*j)) for j in range(5) for i in range(12)]
# At 1440p, columns 5 and 10 can draw the 70 px sprite one pixel wider.
WIDE_BAG_SLOTS = frozenset(BAG[4::12] + BAG[9::12])
SAMPLE_ICONS = {**FIXED, "Scroll of Wisdom": BAG[-1], "Gnawed Jawbone": FLEX[0],
                "Gnawed Collarbone": FLEX[1], "Gnawed Rib": FLEX[2]}
# The six vacant slots in the original calibration use catalog art. Never
# train a positive template on an empty stash silhouette.
FIXED.update({"Orb of Annulment": (500, 204), "Perfect Jeweller's Orb": (770, 204),
              "Orb of Chance": (320, 294), "Fracturing Orb": (410, 294),
              "Mirror of Kalandra": (365, 384), "Hinekora's Lock": (455, 384)})
# Stash heading, workbench border, flexible-slot rail, inventory heading and grid rail.
ANCHORS = ((376, 76, 513, 110), (380, 478, 513, 491), (164, 825, 727, 834),
           (2010, 77, 2210, 109), (1698, 777, 2530, 788))
TAB = (20, 70, 867, 1010)
PACK = (1690, 770, 2550, 1144)
WALLET_FRAME = (TAB[0], TAB[1], PACK[2], PACK[3])


def crop(array, box, origin=(0, 0)):
    left, t, r, b = box
    x, y = origin[:2]
    return array[t-y:b-y, left-x:r-x]


def covered_suffix(tile, end):
    """An opaque rectangle can erase a whole final digit without any ink fragments."""
    # Look in the possible next digit's footprint, including a clipped
    # leading edge. Require a solid patch at least as wide as a narrow 1
    # through the common numeral baseline, interrupting distinct artwork
    # above or below those same columns. A uniform background extending
    # across both margins of the printed text is normal.
    band = tile[9:21, end:min(65, end+12)]
    if band.shape[1] < 5:
        return False
    flat = (band == band[:1]).all(axis=(0, 2))
    if flat.sum() < 5:
        return False
    for start in range(len(flat)-4):
        color = band[0, start]
        if not flat[start:start+5].all() or not (band[0, start:start+5] == color).all():
            continue
        if (tile[9:21, 3:6] == color).all():
            continue
        same_columns = tile[:28, end+start:end+start+5]
        if (same_columns != color).any(axis=2).all(axis=1).any():
            return True
    return False


def trailing_outline(tile, end):
    """Veto remains of a numeral whose white ink disappeared under a tint or texture."""
    # Native count outlines are pure black. Skip the proven digit's own
    # two-pixel shadow. Search through the far edge of the widest possible
    # next digit (4 px gap + 11 px). A reflection may touch that digit, so
    # retry with the recovered full count before making a final decision.
    strip = tile[4:25, end+2:min(65, end+16)]
    if not strip.size:
        return False
    black = cv2.inRange(strip, (0, 0, 0), (0, 0, 0))
    return bool(np.any(black[2:] & black[1:-1] & black[:-2]))


def ink_regions(tile):
    # Counts are pure white with a dark outline, unlike almost all icon highlights.
    top = tile[:28, :65]
    mask = cv2.inRange(top, (240, 240, 240), (255, 255, 255))
    mask[cv2.subtract(top.max(axis=2), top.min(axis=2)) > 4] = 0
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    for i, (x, y, w, h, area) in enumerate(stats[1:], 1):
        # Slot origins round independently from the font. A tall 6 or 8
        # can begin at y=3 while the adjacent digit starts at y=5.
        # Pass edge components through too. Dropping one silently saves a prefix.
        if y <= 11 and 12 <= h <= 19 and w >= 4 and area >= 26:
            yield int(x), int(y), (labels[y:y+h, x:x+w] == i)
        elif y <= 19 and y+h <= 26 and h >= 2 and area >= 6 and w >= 2:
            # A partly covered digit is evidence of an incomplete count. Keep
            # outlined fragments for count() to reject or prove as artwork.
            piece = labels[y:y+h, x:x+w] == i
            if outline(tile, x, y, piece) > .60:
                yield int(x), int(y), piece


def components(tile):
    for x, _, glyph in ink_regions(tile):
        yield x, glyph


def outline(tile, x, y, glyph):
    """Fraction of the white stroke boundary surrounded by the dark font outline."""
    h, w = glyph.shape
    mask = np.zeros((28, 65), np.uint8)
    mask[y:y+h, x:x+w] = glyph
    ring = cv2.dilate(mask, np.ones((3, 3), np.uint8)) != mask
    return float(np.mean(tile[:28, :65][ring].max(axis=1) < 100)) if ring.any() else 1.0


def game_image(path):
    with Image.open(path) as image:
        if image.size == (7424, 1440):
            image = image.crop((1920, 0, 4480, 1440))
        if image.size != (2560, 1440):
            raise ValueError("Expected the 2560 × 1440 game client")
        return np.asarray(image.convert("RGB"))


def calibrate(path, second, dest=SAMPLES, *, resin_slot=None):
    """Extract glyphs, icon centers and layout samples from the two Dec 18 examples."""
    image = game_image(path)
    later = game_image(second)
    samples = {f"anchor{i}": crop(image, box) for i, box in enumerate(ANCHORS)}
    for name, (x, y) in SAMPLE_ICONS.items():
        frame = later if name == "Regal Shard" else image
        samples[name] = frame[y+26:y+61, x+8:x+61]
    # The bare artwork begins at a different column for each reference stack.
    # Leave space for the black stroke around the measured digits.
    for name, (x, y) in SAMPLE_ICONS.items():
        frame = later if name == "Regal Shard" else image
        tile = frame[y:y+68, x:x+68]
        ends = [left+mask.shape[1] for left,top,mask in ink_regions(tile)
                if outline(tile, left, top, mask) > .55]
        if ends and max(ends) < 60:
            samples["background:"+name] = tile[:28, max(ends)+2:65]
    # Use only the bare artwork to the right of a verified one-unit stack.
    if resin_slot is not None:
        samples["resin_tail"] = resin_slot[:28, 11:65]
    elif SAMPLES.exists():
        with np.load(SAMPLES, allow_pickle=False) as saved:
            if "resin_tail" in saved:
                samples["resin_tail"] = saved["resin_tail"]
    # Expected x of each glyph, not the stack count. All ten occur in the sample.
    for digit, (x, y, dx) in enumerate([
            (50,294,20), (320,204,7), (274,735,9), (608,204,8), (50,204,8),
            (320,204,15), (2468,928,8), (50,204,18), (679,500,9), (50,294,8)]):
        samples[str(digit)] = dict(components(image[y:y+68, x:x+68]))[dx]
    np.savez_compressed(dest, **samples)


def _sprite(icon):
    if icon.shape == (80, 80, 4):
        icon = cv2.resize(icon, (108, 108))
    if icon.shape != (108, 108, 4):
        raise ValueError(f"Unexpected icon size {icon.shape}")
    # The 1440p client draws 70 px sprites on a blue slot.
    alpha = icon[:, :, 3:4] / 255
    rgb = 255 * (icon[:, :, :3] / 255) ** .75
    tile = (rgb * alpha + (1-alpha) * [5, 5, 37]).astype(np.uint8)
    return cv2.resize(tile, (70, 70), interpolation=cv2.INTER_AREA)


def calibrate_extras(art, dest=EXTRAS):
    """Build local templates from 80 or 108 px RGBA icons, away from the live read loop."""
    templates = {}
    for group in read_json(SAMPLES.with_name("currency_extras.json")).values():
        for name in group:
            templates[name] = _sprite(art[name])[26:61, 9:62]
    np.savez_compressed(dest, **templates)


@dataclass(frozen=True)
class Reading:
    stash: dict
    bag: dict
    warnings: tuple
    diagnostics: tuple = ()
    panel: str = "currency"
    unknown: tuple = ()
    layout: int = 1
    paired: bool = True
    review: wallet_review.Evidence | None = None
    # A physically recognized object may have a quest alias. No tradable zero
    # or positive amount for this name can be inferred from the bag.
    bag_aliases: tuple = ()
    scope: wallet_scope.Evidence | None = None
    # Optional review pixels never change confirmation or the saved receipt.
    stack_tiles: tuple = field(default=(), compare=False, repr=False)

    def scope_issue(self):
        """A zero requires two inspected locations. Bag-only scans use zero-filled
        counters internally too, so the values themselves cannot prove coverage.
        """
        if not self.paired:
            return "Missing paired stash"
        if self.panel != "currency" and self.panel not in dedicated_tabs.SLOTS:
            return "Unknown stash panel"
        if not self.bag or not self.stash.keys() <= self.bag.keys():
            return "Missing inventory coverage"
        if self.panel == "currency" and self.stash.keys() != self.bag.keys():
            return "Missing currency coverage"
        if self.bag.keys() & self.bag_aliases or self.stash.keys() & self.bag_aliases:
            return "Unresolved inventory ownership"
        if self.stash.keys() & self.unknown:
            return "Unresolved stash quantity"
        if any(type(n) is not int or n < 0 for part in (self.stash, self.bag) for n in part.values()):
            return "Invalid stack quantity"

    def combined(self, saved):
        """One-frame preview without assuming anything about hidden tabs."""
        if self.warnings or self.scope_issue():
            return saved.copy()
        return stash_coverage.reconcile(self, saved, {}, None)[0]


@dataclass
class StackArt:
    """Bare strips and optional isolated highlights for one native icon alignment."""
    tail: np.ndarray
    leading: dict
    crown: np.ndarray | None = None
    fringe: np.ndarray | None = None
    between: np.ndarray | None = None

    def between_match(self, tile, x, y, glyph, strokes):
        # Only an entire reviewed reflection between two proven numerals.
        # A trailing fragment can never be explained by this reference.
        if (self.between is None or not strokes[0][0] < x
                or x + glyph.shape[1] > strokes[-1][0]):
            return False
        rows, cols = np.nonzero(glyph)
        rows, cols = rows + y, cols + x
        return np.array_equal(np.column_stack((rows, cols, tile[rows, cols])), self.between)

    def exposed(self, tile, x, y, glyph):
        """Prove every pixel left over after removing one complete numeral."""
        rows, cols = np.nonzero(glyph)
        rows, cols = rows + y, cols + x
        start = 65 - self.tail.shape[1]
        before = cols < start
        if before.any():
            # A few icons reflect light above the number before the bare tail.
            if self.crown is None:
                return False
            h, w = self.crown.shape[:2]
            if (min(cols) < start-w or max(rows[before]) >= h
                    or not np.array_equal(tile[:h, start-w:start], self.crown)):
                return False
        r, c = rows[~before], cols[~before]
        return np.array_equal(tile[r, c], self.tail[r, c-start])

    def aligned(self, tile, end):
        # Match the exposed right edge independently of suspect ink. A long
        # count may cover the first few columns of this anchor with its shadow.
        width = min(24, self.tail.shape[1], 65 - end - 2)
        return width >= 12 and np.array_equal(tile[:28, 65-width:65], self.tail[:, -width:])

    def match(self, tile, end, *, fixed_tab):
        """Keep all ink, glints and possible trailing numerals pixel-exact."""
        if self.aligned(tile, end):
            return self
        if not fixed_tab:
            return None
        # The translucent upper frame can pick up minor dark shading from
        # the stash skin. Keep the gap and shadow exact (4 + 2 px).
        # Farther away only dark midtones may change, never the ink,
        # outline or any part of the common numeral baseline.
        left = max(65 - min(24, self.tail.shape[1]), end + 6)
        if left >= 65:
            return None
        observed = tile[:8, left:65]
        expected = self.tail[:8, left-65:]
        delta = cv2.absdiff(observed, expected)
        if delta.max() > 2:
            return None
        changed = delta.any(axis=2)
        if not 0 < np.count_nonzero(changed) <= 32:
            return None
        for patch in (observed, expected):
            levels = patch[changed].max(axis=1)
            if levels.min() < 5 or levels.max() > 64:
                return None
        # Per-read only. Use the same alignment for the clear suffix and
        # reflection checks, without teaching later frames a new template.
        tail = self.tail.copy()
        tail[:8, left-65:] = observed
        variant = replace(self, tail=tail)
        return variant if variant.aligned(tile, end) else None

    def clear_after(self, tile, end):
        # Covering the beginning of a trailing digit can remove its component
        # entirely. Verify exposed art beyond the last proven digit's shadow.
        start = 65 - self.tail.shape[1]
        clear = max(start, end + 2)
        return np.array_equal(tile[:28, clear:65], self.tail[:, clear-start:])

    def leading_match(self, tile, x, y, glyph, first):
        # A reflection can protrude from under the first digit. Require its
        # full bounding box and three adjacent columns of untouched artwork.
        ref = self.leading.get((x, y))
        h, w = glyph.shape
        return (ref is not None and x < first < x + w
                and np.array_equal(tile[y:y+h, x-3:x+w], ref))


def bag_controls(path=PROFILE / "live" / "bag-controls.npz"):
    """Optional local, count-free artwork. Unknown revisions stay untrusted."""
    try:
        with path.open("rb") as source:
            raw = source.read(8192)
    except OSError:
        return b""
    if sha256(raw).hexdigest() == "97581c0a6cf1cf7231ae312b3a4114fe6bb66c423b7bcfe4d62144a9c2214aa4":
        return raw
    return b""


def panel_art(path=PANEL_ART):
    """Read reviewed, count-free patches. A panel can have several pixel alignments."""
    variants = {}
    with np.load(path, allow_pickle=False) as refs:
        for key in refs:
            panel, name, variant, region = key.split(":")
            parts = variants.setdefault((panel, name, variant), {})
            parts[region] = refs[key]
    result = {}
    for (panel, name, _), parts in variants.items():
        tail = parts.pop("tail")
        crown = parts.pop("crown", None)
        fringe = parts.pop("fringe", None)
        between = parts.pop("between", None)
        leading = {tuple(map(int, xy.split(","))): patch for xy, patch in parts.items()}
        result.setdefault((panel, name), []).append(StackArt(tail, leading, crown, fringe, between))
    return result


class IconIndex:
    """Reject impossible matches before running hundreds of full comparisons.

    TM_CCOEFF_NORMED is a dot product of channel-centred unit vectors.
    Project both onto 5x5 block averages. The product of the two residual
    norms bounds the discarded dot product, including the three edge columns.
    Keep the maximum bound across *all* native translations, even for runners-up.
    """

    @staticmethod
    def features(blocks, mean, energy):
        projected = (blocks - mean[:, None, :]) * 5
        projected = projected.reshape(len(blocks), -1) / np.sqrt(np.maximum(energy[:, None], 1))
        residual = np.sqrt(np.maximum(0, 1 - np.square(projected).sum(axis=1)))
        return np.column_stack((projected, residual)).astype(np.float32)

    def __init__(self, icons):
        self.keys = tuple(icons)
        pixels = np.stack(list(icons.values())).astype(np.float32)
        blocks = pixels[:, :, :50].reshape(-1, 7, 5, 10, 5, 3).mean(axis=(2, 4))
        self.refs = self.features(blocks.reshape(len(pixels), 70, 3), pixels.mean(axis=(1, 2)),
                                  pixels.var(axis=(1, 2)).sum(axis=1) * (35 * 53))
        # Shortlist common unbadged silhouettes once. A low RGB runner
        # alone cannot rule out a sibling on a desaturated or tinted tile.
        self.palettes = {}
        ids = [i for i, k in enumerate(self.keys) if stack_marks.LIMITS.get(k, 0) > 1
               and k not in stack_marks.FAMILIES and "Essence of " not in k]
        bottles = [self.keys[i] for i in ids if stash_coverage.dedicated_page(self.keys[i]) == "delirium"]
        self.bottles = {key: j for j, key in enumerate(bottles)}
        if ids:
            gray = blocks[ids].mean(axis=3).reshape(len(ids), -1)
            gray -= gray.mean(axis=1, keepdims=True)
            gray /= np.maximum(1, np.linalg.norm(gray, axis=1, keepdims=True))
            for i, j in zip(*np.nonzero(np.triu(gray @ gray.T, 1) >= .96)):
                a, b = ids[i], ids[j]
                left, right = pixels[a].mean(axis=2), pixels[b].mean(axis=2)
                if cv2.matchTemplate(left, right, cv2.TM_CCOEFF_NORMED)[0, 0] >= .98:
                    self.palettes.setdefault(self.keys[a], []).append(self.keys[b])
                    self.palettes.setdefault(self.keys[b], []).append(self.keys[a])
            # Even distinct bottle shapes can score highly after a colour
            # swap. Check their own palette for contradictions too. Empty
            # sibling lists can only veto, never rescue a rejected leader.
            for key in self.bottles:
                self.palettes.setdefault(key, [])
        if self.bottles:
            self.halves = self._halves(np.stack([icons[key] for key in self.bottles]))

    @staticmethod
    def _halves(images):
        """Per-channel centred RGB, as for the ordinary whole-icon comparison."""
        normalized = []
        images = images.astype(np.float32, copy=False)
        for axis in (1, 2):
            for part in np.array_split(images, 2, axis=axis):
                part = part - part.mean(axis=(1, 2), keepdims=True)
                flat = part.reshape(len(images), -1)
                normalized.append(flat / np.maximum(1, np.linalg.norm(flat, axis=1, keepdims=True)))
        return normalized

    def contradicts(self, name, observed):
        # A partially replaced label can still have an excellent full RGB
        # score. A different strong winner on a whole half can only veto.
        if name in self.bottles:
            for refs, current in zip(self.halves, self._halves(observed[None])):
                scores = refs @ current[0]
                if scores.max() >= .94 and scores.max() - scores[self.bottles[name]] >= .018:
                    return True
        return False

    def possible(self, region):
        h, w = region.shape[0] - 34, region.shape[1] - 52
        pixels = region.astype(np.float32)
        mean = cv2.boxFilter(pixels, -1, (53, 35), anchor=(0, 0))[:h, :w]
        power = cv2.sqrBoxFilter(pixels, cv2.CV_32F, (53, 35), anchor=(0, 0))[:h, :w]
        energy = (power - mean**2).sum(axis=2).reshape(-1) * (35 * 53)
        grid = cv2.boxFilter(pixels, -1, (5, 5), anchor=(0, 0))
        patches = np.lib.stride_tricks.sliding_window_view(grid, (35, 50), axis=(0, 1))
        blocks = patches[:, :w, :, ::5, ::5].transpose(0, 1, 3, 4, 2).reshape(-1, 70, 3)
        query = self.features(blocks, mean.reshape(-1, 3), energy)
        bounds = (self.refs @ query.T).max(axis=1)
        # Search likely matches first. Once an icon passes .89, anything
        # below .87 cannot affect its .018 lead. Keep slack for roundoff.
        for i in np.argsort(-bounds):
            # A .72 leader can also trigger a wide-slot retry. Retain every
            # rival within .018 of that threshold as well.
            if bounds[i] < .70:
                break
            yield self.keys[i], bounds[i]


def chroma(pixels):
    rgb = pixels.astype(np.float32)
    return rgb - rgb.mean(axis=2, keepdims=True)


def _shared_palette(observed, leader, rivals, *, retry):
    """Verify a common silhouette with independent colour across the icon.

    Keep the mean *colour* of the liquid/ink. Ordinary template correlation
    centres each channel separately, losing much of that information.
    Never realign just the colour or let an arbitrary nearest hue win.
    """
    def agrees(sample, ref, others, minimum, margin):
        power = cv2.norm(ref)
        if not power or not .7 * power <= cv2.norm(sample) <= 2 * power:
            return False

        def similarity(v):
            return cv2.matchTemplate(sample, v, cv2.TM_CCORR_NORMED)[0, 0]

        score = similarity(ref)
        return score >= minimum and all(score - similarity(v) >= (margin if retry else 0)
                                        for v in others)

    # First require the fine colour structure, then tolerate different
    # native resampling phases only in the regional checks. A reflection
    # or a different-coloured patch in one region cannot certify the others.
    if not agrees(chroma(observed), chroma(leader), map(chroma, rivals), .89 if retry else .8, .06):
        return False
    stack = np.stack((observed, leader, *rivals))
    for axis in (1, 2):
        for block in np.array_split(stack, 3, axis=axis):
            view, ref, *others = [cv2.blur(p.astype(np.float32), (5, 5)) for p in block]
            if not .75 * ref.mean() <= view.mean() <= 1.8 * ref.mean():
                return False
            if cv2.matchTemplate(view.mean(axis=2), ref.mean(axis=2),
                                 cv2.TM_CCOEFF_NORMED)[0, 0] < (.96 if retry else .9):
                return False
            color = chroma(ref)
            # A nearly neutral band has no reliable hue. It cannot veto a
            # distinct shape on tiny channel noise, nor certify a close tie.
            if np.mean(color * color) < 6**2:
                if retry:
                    return False
                continue
            if not agrees(chroma(view), color, map(chroma, others), .92 if retry else .89, .03):
                return False
    return True


def bag_vacancy_kind(tile):
    """Share the same positive proof with passive and paired observers."""
    core = tile[4:64, 4:64]
    stamp = vacancy_proof.digest(core)
    if stamp in VACANCIES["bag"]:
        return "."
    if stamp in VACANCIES["gear"]:
        return "g"  # exact equipment interior, never an empty background
    if vacancy_proof.bag_match(tile, VACANCIES["bag"]):
        return "."
    return "?"


def empty_features(core, *, inset=16):
    """Describe a reviewed empty 60 px interior without storing a screenshot."""
    blocks = core.reshape(6, 10, 6, 10, 3)
    # Preserve the exact embossed centre and the brightest level in *every*
    # 10 px block, including the count band, corners and tier marker.
    signature = blake2b(core[inset:-inset, inset:-inset].tobytes(), digest_size=16)
    signature.update(blocks.max(axis=(1, 3, 4)).tobytes())
    # Block totals alone can hide a dim numeral. Keep the body and the
    # full width of the digit strokes invariant, even under a dark overlay.
    signature.update(core[4:-4, 4:-4].tobytes())
    signature.update(core[4:24, 1:-1].tobytes())
    return signature.hexdigest(), blocks.sum(axis=(1, 3), dtype=np.int32)


def empty_silhouette(core, fixed):
    """Extra proof for minor shading changes around a known fixed vacancy."""
    return matches_silhouette(core, VACANCIES.get("silhouettes", {}).get(fixed))


def matches_silhouette(core, reference, *, inset=16):
    if reference is None or core.shape != (60, 60, 3):
        return False
    signature, colors = empty_features(core, inset=inset)
    # A reviewed variant may change the embossed pixels themselves. Match
    # one complete body, numeral strip and peak signature from the same
    # render. Never mix portions of different references or learn from play.
    if signature != reference["signature"] and signature not in reference.get("variants", ()):
        return False
    # At most half a level of mean drift in any block/channel, with a
    # separate global limit so local changes cannot cancel each other.
    delta = np.abs(colors.reshape(6, 18) - np.asarray(reference["sums"], dtype=np.int32))
    return bool(delta.max() <= 50 and delta.sum() <= 648)


class Reader:
    def __init__(self, path=SAMPLES, extras=EXTRAS):
        with np.load(path, allow_pickle=False) as inputs:
            self.icons = {name: inputs[name] for name in SAMPLE_ICONS}
            self.digits = {str(i): inputs[str(i)] for i in range(10)}
            self.anchors = [inputs[f"anchor{i}"] for i in range(len(ANCHORS))]
            self.backgrounds = {key.split(":", 1)[1]: inputs[key] for key in inputs
                                if key.startswith("background:")}
            for name, key in (("Exalted Orb", "exalted_tail"), ("Sanguar Resin", "resin_tail")):
                if key in inputs:
                    self.backgrounds.setdefault(name, inputs[key])
        with np.load(extras, allow_pickle=False) as inputs:
            self.icons.update(inputs)
        self.index = IconIndex(self.icons)
        with np.load(SLOT_SAMPLES, allow_pickle=False) as inputs:
            self.empty_tiers = json.loads(str(inputs["empty"]))
            self.bag_icons = {key: inputs[key] for key in inputs if key != "empty"}
        self.tracked = (*self.icons, *TIER_SLOTS)
        if set(self.tracked) != set(stack_marks.LIMITS):
            raise ValueError("Currency catalog and inventory limits disagree")
        self._matches = {}
        self._segments = {}
        self._vacant = {}
        self.crystals = None
        self.dedicated_cache = {}
        self.panel_art = panel_art()
        self.highlighted_scroll = None
        if raw := bag_controls():
            with np.load(BytesIO(raw), allow_pickle=False) as controls:
                self.highlighted_scroll = controls["scroll"]
                self.panel_art.setdefault(("bag", "Greater Inspiration Rune"), []).append(
                    StackArt(controls["rune"], {}))
        self.base_art = {name: StackArt(tail, {}) for name, tail in self.backgrounds.items()}
        self.widths = sorted({mask.shape[1] for mask in self.digits.values()})

    def matches(self, image, index):
        template = self.anchors[index]
        # The stash flag crosses the JSON feed. A NumPy comparison returns np.bool_.
        return image.shape == template.shape and bool(cv2.absdiff(image, template).mean() < 9)

    def read_group(self, glyph, *, exact=False):
        """Use only stack numerals. Joined digits must have one exact full-width split."""
        width = glyph.shape[1]
        if width <= self.widths[-1]:
            matches = [digit for digit, ref in self.digits.items()
                       if ref.shape == glyph.shape and np.count_nonzero(glyph != ref) <= (0 if exact else 5)]
            if matches:
                return matches[0] if len(matches) == 1 else None
        if width < 2 * self.widths[0]:
            return None
        paths = {0: ""}
        for start in range(width):
            if start not in paths:
                continue
            for size in self.widths:
                end = start + size
                if end > width:
                    break
                # Trim vertically only. A split must account for every column.
                part = glyph[:, start:end]
                ink = np.flatnonzero(part.any(axis=1))
                if not ink.size:
                    continue
                part = part[ink[0]:ink[-1]+1]
                for digit, ref in self.digits.items():
                    if ref.shape == part.shape and np.array_equal(part, ref):
                        prefix = paths[start]
                        paths[end] = None if end in paths or prefix is None else prefix + digit
        return paths.get(width)

    def artwork(self, tile, name, x, y, glyph, strokes, art):
        """A clipped highlight can begin *inside* the last digit's bounding box."""
        if not name or not strokes:
            return False
        if art and (art.leading_match(tile, x, y, glyph, strokes[0][0])
                    or art.between_match(tile, x, y, glyph, strokes)):
            return True
        tail = art.tail if art else self.backgrounds.get(name)
        if tail is None:
            # Only exclude obvious non-font glints outside the number baseline.
            return (y < 6 or y + glyph.shape[0] > 25) and outline(tile, x, y, glyph) < .22
        start = 65 - tail.shape[1]
        if x < start:
            # A glint can extend into the two shadow columns before the bare
            # strip. Only accept proven white pixels connected to the strip,
            # never a separate component or a gap beyond the last numeral.
            fringe = art.fringe if art else None
            cut = start - x
            end = strokes[-1][0] + strokes[-1][2].shape[1]
            if (fringe is None or cut > fringe.shape[1] or cut >= glyph.shape[1]
                    or start > end + 2):
                return False
            rows, cols = np.nonzero(glyph[:, :cut])
            if (not fringe[y+rows, cols-cut].all()
                    or not (tile[y+rows, x+cols] == 255).all()):
                return False
            x, glyph = start, glyph[:, cut:]
        h, w = glyph.shape
        art = tail[y:y+h, x-start:x-start+w]
        if not np.array_equal(tile[y:y+h, x:x+w][glyph], art[glyph]):
            return False
        # White reflections can also appear *between* numbers. Mask only
        # proven strokes and their two-pixel shadow, never a whole column.
        ink = np.zeros((28, 65), np.uint8)
        for col, line, digit in strokes:
            height, width = digit.shape
            ink[line:line+height, col:col+width] |= digit.astype(np.uint8)
        delta = cv2.absdiff(tile[:28, x:65], tail[:, x-start:]).max(axis=2)
        core = cv2.dilate(ink, np.ones((3,3), np.uint8))[:, x:65]
        edge = cv2.dilate(ink, np.ones((5,5), np.uint8))[:, x:65]
        shadow = (edge != 0) & (tile[:28, x:65].max(axis=2) < 224)
        return bool(np.all((delta == 0) | (core != 0) | shadow))

    def count(self, tile, name=None, *, panel=None):
        return self.read_count(tile, name, panel=panel)[0]

    def reflected_suffix(self, tile, name, panel, groups):
        """Retry a joined highlight only with independent proof of the extra pixels."""
        strokes = [(x, y, g) for x, y, g, d in groups if d]
        if not strokes or not panel:
            return None
        end = strokes[-1][0] + strokes[-1][2].shape[1]
        arts = self.panel_art.get((panel, name), ()) or [self.base_art.get(name)]
        matches = []
        for i, (x, y, glyph, text) in enumerate(groups):
            h, w = glyph.shape
            if text or x > end+4 or x+w <= end or h < 13 or y == 0 or x+w >= 65:
                continue
            for digit, ref in self.digits.items():
                dh, dw = ref.shape
                if h < dh or w < dw or glyph.sum() <= ref.sum():
                    continue
                # The outline can touch the icon diagonally. Do not erode the digit
                # or relax the mismatch tolerance to make a wider blob fit.
                for dx in range(max(0, end-x), min(w-dw, end+4-x)+1):
                    for dy in range(h-dh+1):
                        if not glyph[dy:dy+dh, dx:dx+dw][ref].all():
                            continue
                        rest = glyph.copy()
                        rest[dy:dy+dh, dx:dx+dw] ^= ref
                        for ref_art in arts:
                            art = ref_art and ref_art.match(
                                tile, x+dx+dw, fixed_tab=panel == "tab" and name in FIXED)
                            if not art:
                                continue
                            if not art.exposed(tile, x, y, rest):
                                # Before the bare strip we sometimes see one
                                # diagonal glint in the *gap*. Never discard
                                # a mark after a numeral or inside its box.
                                if (panel not in ("bag", "tab") or x < end
                                        or x >= 65 - art.tail.shape[1]
                                        or dx != 1 or dy or w != dw+1 or h != dh
                                        or rest.sum() != 1 or not rest[:, 0].any()
                                        or not stack_stencils.proven(tile, digit, x+dx, y)
                                        or not all(stack_stencils.proven(tile, d, col, row)
                                                   for col, row, _, d in groups if d)):
                                    continue
                            candidate = groups.copy()
                            candidate[i] = (x+dx, y+dy, ref, digit)
                            value = self._integer(tile, name, panel, candidate)
                            if value is not None:
                                matches.append(value)
        return matches[0] if len(matches) == 1 else None

    def read_count(self, tile, name=None, *, panel=None, exact=False, raw=None):
        # Reuse segmentation only on byte-identical native bands. Recheck
        # the identity, artwork, ambiguity and obstruction gates on every
        # sample. Never memoize a quantity or a decision to accept a slot.
        key = (exact, tile[:28, :65].tobytes())
        groups = self._segments.get(key)
        if groups is None:
            groups = [(x, y, glyph, self.read_group(glyph, exact=exact)
                       if y > 0 and x+glyph.shape[1] < 65 else None)
                      for x, y, glyph in sorted(ink_regions(tile), key=lambda group: group[0])]
            if len(self._segments) >= 128:
                self._segments.pop(next(iter(self._segments)))
            self._segments[key] = groups
        if len(groups) > 1:
            label = stack_marks.abbreviation(tile, groups)
            if label:
                reason = "abbreviated" if label.endswith("K") else "decimal"
                return None, f"{reason} {label}"
        # After subtracting reviewed artwork, every remaining component must
        # be a complete numeral. Never combine a repair with a fuzzy read.
        if exact and any(not digits or x < 4 for x, _, _, digits in groups):
            return None, "digits"
        base = stack_marks.TIERS.get(name, (name, 1))[0]
        value = self._integer(tile, base, panel, groups, raw=raw, item=name)
        if value is None and not exact:
            value = self.reflected_suffix(tile, base, panel, groups)
        if not exact and raw is None:
            # A registered body requires intact artwork beyond the last
            # digit even if segmentation alone accepted a shorter prefix.
            if value is None and panel in ("tab", "bag") and name:
                value = stack_proof.recover(tile, panel, name, groups, covered_suffix, trailing_outline)
            value = stack_guard.verify(tile, panel, name, groups, value, covered_suffix, trailing_outline)
        if value is None:
            return None, "digits"
        if panel == "bag" and name in stack_marks.LIMITS and value > stack_marks.LIMITS[name]:
            return None, f"over limit {value}/{stack_marks.LIMITS[name]}"
        return value, None

    def _integer(self, tile, name, panel, groups, *, raw=None, item=None):
        """Reject gaps, unknown glyphs and leading zeroes instead of guessing digits."""
        text = ""
        end = 0
        strokes, uncertain = [], []
        for x, y, glyph, digits in groups:
            if x < 4:
                if x + glyph.shape[1] >= 5 and outline(tile, x, y, glyph) > .60:
                    return None
                continue
            if digits is None:
                # A clipped suffix may lose its leftmost columns as well.
                if x <= 11 or (text and x <= end+6):
                    uncertain.append((x,y,glyph))
                continue
            if (not text and x > 11) or (text and not 0 <= x-end <= 4):
                return None
            text += digits
            end = x + glyph.shape[1]
            strokes.append((x,y,glyph))
        if not text or text[0] == "0":
            return None
        # Check original pixels even when a verified crystal reflection
        # was blanked out for glyph segmentation.
        original = tile if raw is None else raw
        if (panel in ("tab", "bag", "essence", "ritual", "runes")
                and (covered_suffix(original, end) or trailing_outline(original, end))):
            return None
        if panel in ("bag", "tab") and stack_proof.conflicting_suffix(original, panel, item or name, end):
            return None
        # Match one alignment for the entire count. Never combine a glint
        # from one view with a background from another. Offline callers can
        # omit the panel when the pixels themselves identify a unique view.
        panels = (panel,) if panel else ("tab", "bag")
        art = None
        fixed_tab = panel == "tab" and name in FIXED
        for source in panels:
            for ref in self.panel_art.get((source, name), ()):
                matched = ref.match(tile, end, fixed_tab=fixed_tab)
                if matched is not None:
                    if art is not None:
                        return None
                    art = matched
        if art is None and name in self.base_art:
            art = self.base_art[name].match(tile, end, fixed_tab=fixed_tab)
        if art and not art.clear_after(tile, end):
            return None
        # A partial reference starts after a multi-digit count. It cannot
        # disprove a hidden second digit after a possible inventory prefix.
        if (art and art.fringe is not None and end + 2 < 65 - art.tail.shape[1]
                and int(text) * 10 <= stack_marks.LIMITS[name]):
            return None
        aligned = None
        tail = self.backgrounds.get(name)
        if panel == "bag" and not art and tail is not None and name not in stack_marks.FAMILIES:
            aligned = stack_proof.registered_strip(original, end, tail)
            if aligned is False:
                return None
        for x, y, glyph in uncertain:
            if self.artwork(tile, name, x, y, glyph, strokes, art):
                continue
            # A detached highlight can reach back underneath the printed
            # stack. Never use this to find a number, repair one, or dismiss
            # a second unknown component. All suffix vetoes above still apply.
            if (panel != "bag" or raw is not None or len(uncertain) != 1
                    or not x <= end < x + glyph.shape[1]
                    or outline(tile, x, y, glyph) >= .22
                    or not stack_proof.detached_glint(
                        tile, item or name, text, end, groups, (x, y, glyph),
                        art, tail, aligned)):
                return None
        return int(text)

    def _candidates(self, region, expected, tier, bag):
        if expected:
            yield expected, 1
            return
        if tuple(self.icons) != self.index.keys:
            self.index = IconIndex(self.icons)
        # These variants have a different comparison region from the index.
        special = set(stack_marks.FAMILIES) if tier in (2, 3) else set()
        if bag:
            special.update(self.bag_icons)
        for name in special:
            yield name, 1
        for key, bound in self.index.possible(region):
            if key not in special:
                yield key, bound

    def _rank_icons(self, region, expected, tier, bag):
        def score_for(template):
            return cv2.minMaxLoc(cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED))[1]

        best, second, name = 0, 0, None
        contenders = {}
        for key, bound in self._candidates(region, expected, tier, bag):
            # Near the threshold a stretched unit needs a .075 lead, not
            # the ordinary .018. Search to that margin on both sides of
            # .89, including competitors below .87. Allow rounding slack.
            if bag and .80 <= best < .95 and stack_marks.LIMITS.get(name) == 1:
                if bound < best - .08:
                    break
            elif best >= .89 and bound < .87:
                break
            template = self.icons[key]
            # Only a complete badge permits excluding the badge area from
            # the family comparison. Other icons still compete at full size.
            if tier in (2, 3) and key in stack_marks.FAMILIES:
                template = template[:, :36]
            score = score_for(template)
            if bag and key in self.bag_icons:
                score = max(score, score_for(self.bag_icons[key]))
            if score >= .87:
                contenders[key] = score
            if score > best:
                second, best, name = best, score, key
            elif score > second:
                second = score
        # Essence tiers share a bright crystal outline. Require an independent
        # colour match to agree with the RGB winner before breaking a close tie.
        if best >= .89 and best-second < .018 and all("Essence of " in k for k in contenders):
            colors = chroma(region)
            scores = {k: cv2.minMaxLoc(cv2.matchTemplate(colors, chroma(self.icons[k]),
                                                        cv2.TM_CCOEFF_NORMED))[1] for k in contenders}
            other = max(v for k, v in scores.items() if k != name)
            if scores[name] >= .89 and scores[name] - other >= .018:
                return name, scores[name], other
        return name, best, second

    def _shared_art(self, region, name, bag, retry):
        leader = self.icons[name]
        siblings = self.index.palettes[name]
        x, y = cv2.minMaxLoc(cv2.matchTemplate(region, leader, cv2.TM_CCOEFF_NORMED))[3]
        # On a retry every plausible RGB competitor must also have the
        # common shape at this registration. Never rewrite the raw margin.
        if retry:
            for key, bound in self._candidates(region, None, 1, bag):
                if bound < .87:
                    break
                if key == name:
                    continue
                if bag and key in self.bag_icons:
                    alternate = cv2.matchTemplate(region, self.bag_icons[key], cv2.TM_CCOEFF_NORMED)
                    if alternate.max() >= .87:
                        return False
                scores = cv2.matchTemplate(region, self.icons[key], cv2.TM_CCOEFF_NORMED)
                _, score, _, pose = cv2.minMaxLoc(scores)
                if score >= .87 and (key not in siblings or pose != (x, y)):
                    return False
        h, w = leader.shape[:2]
        patch = region[y:y+h, x:x+w]
        return (not self.index.contradicts(name, patch)
                and _shared_palette(patch, leader, [self.icons[k] for k in siblings], retry=retry))

    def _highlighted_body(self, region, ranks):
        """Prove a tinted socket against native artwork, never an ordinary positive.

        The yellow selection effect brightens R and G together, darkens B,
        and leaves opaque details intact. Reject changes elsewhere, including
        a second piece of artwork that merely resembles a bright leader.
        """
        name, best, second = ranks
        if (not .80 <= best < .89 or best - second < .075 or name not in SAMPLE_ICONS
                or name in stack_marks.FAMILIES or name in self.index.palettes
                or name in self.bag_icons or stack_marks.LIMITS[name] <= 1):
            return False
        tint = cv2.inRange(region, (96, 96, 0), (120, 120, 24))
        if cv2.countNonZero(tint) < 180:
            return False
        ref = self.icons[name]
        _, _, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(region, ref, cv2.TM_CCOEFF_NORMED))
        patch = region[y:y+ref.shape[0], x:x+ref.shape[1]]
        delta = patch.astype(np.int16) - ref
        red, green, blue = cv2.split(delta)
        if (red.min() < 0 or green.min() < 0 or blue.max() > 0
                or np.abs(red - green).max() > 10):
            return False
        bright = np.abs(delta[ref.max(axis=2) >= 155])
        if (len(bright) < 150 or bright.mean() > 2
                or np.count_nonzero(bright.max(axis=1) <= 4) < .95 * len(bright)):
            return False
        # Compare all rivals again on a scratch body. The original tile,
        # raw ranking, badge, digits and their obstruction guards stay intact.
        body = region.copy()
        body[tint != 0] = (14, 14, 55)
        leader, fit, other = self._rank_icons(body, None, 1, True)
        return (leader == name and fit >= .95 and fit - other >= .075
                and cv2.minMaxLoc(cv2.matchTemplate(body, ref, cv2.TM_CCOEFF_NORMED))[3] == (x, y))

    def identify(self, tile, fixed, *, bag=False, position=None, competition=None):
        expected, expected_tier = stack_marks.TIERS.get(fixed, (fixed, 1))
        region = tile[20:67, 2:67]
        tier = stack_marks.badge(tile) if not fixed or expected in stack_marks.FAMILIES else 1
        name, best, second = self._rank_icons(region, expected, tier, bag)
        native = best
        if competition is not None:
            # Reuse this full-catalog competition, including runner-up. Never
            # infer an unprinted unit from the narrower rescaled retry.
            competition.extend((name, best, second))
        # Hover tint changes the background. Require both a distinct normal
        # leader and every pixel of the reviewed icon below the count.
        if (bag and name == "Scroll of Wisdom" and .80 <= best < .89
                and best-second >= .018 and self.highlighted_scroll is not None
                and np.array_equal(tile[30:65, 9:62], self.highlighted_scroll)):
            # Retain the weak full-icon score. The highlighted stack is
            # evidence only until the ordinary artwork is visible again.
            return name, best
        # Correct horizontal rounding only for a plausible, distinct leader.
        # Both full comparisons must agree. Badge and count stay native.
        if (bag and position in WIDE_BAG_SLOTS and .72 < best < .89
                and best-second >= .018):
            compact = cv2.resize(region, (region.shape[1]-1, region.shape[0]),
                                 interpolation=cv2.INTER_AREA)
            leader, score, runner = self._rank_icons(compact, expected, tier, bag)
            if leader == name and score > best:
                best, second = score, runner
                region = compact
        # A strong but non-distinct full-size leader can be corroborated
        # by the same artwork in a distinct palette. No tie by iteration.
        if best < .89:
            return None, best
        retry = best-second < .018
        if not fixed and name in self.index.palettes:
            if retry and (tier != 1 or native < .94 or best <= second or not self.index.palettes[name]):
                return None, best
            if not self._shared_art(region, name, bag, retry):
                return None, best
        elif retry:
            return None, best
        if name in stack_marks.FAMILIES:
            if tier is None or (fixed and tier != expected_tier):
                return None, best
            if tier > 1:
                name = ("Greater " if tier == 2 else "Perfect ") + name
        return name, best

    def _currency_landmarks(self, tab):
        """Last resort for diagnostics when even the slot borders have changed."""
        def present(name):
            x, y = FIXED[name]
            region = crop(tab, (x+2, y+20, x+67, y+67), TAB)
            score = cv2.matchTemplate(region, self.icons[name], cv2.TM_CCOEFF_NORMED)
            return cv2.minMaxLoc(score)[1] >= .89

        return all(any(present(name) for name in group) for group in (
            ("Orb of Transmutation", "Regal Orb"),
            ("Vaal Orb", "Divine Orb"),
            ("Armourer's Scrap", "Glassblower's Bauble"),
            ("Chance Shard", "Regal Shard"),
        ))

    def _layout_evidence(self, tab, grid, evidence, reason, at):
        record = getattr(evidence, "record_layout", None)
        if not record or not evidence.enabled:
            return
        if not grid.candidate and not self._currency_landmarks(tab):
            return
        errors = [round(float(cv2.absdiff(crop(tab, ANCHORS[i], TAB),
                                         self.anchors[i]).mean()), 3) for i in (1, 2)]
        record(tab, TAB, ANCHORS[1:3], grid, reason, errors, at=at)

    def read(self, tab, pack, *, evidence=None, at=None):
        if (tab.shape != (TAB[3]-TAB[1], TAB[2]-TAB[0], 3)
                or pack.shape != (PACK[3]-PACK[1], PACK[2]-PACK[0], 3)
                or not self.matches(crop(tab, ANCHORS[0], TAB), 0)
                or not self.matches(crop(pack, ANCHORS[4], PACK), 4)):
            return None
        original = all(self.matches(crop(tab, ANCHORS[i], TAB), i) for i in (1, 2))
        if not original:
            panel, layout, hint = dedicated_tabs.inspect(tab)
            record = getattr(evidence, "record_dedicated", None)
            if panel:
                result = dedicated_tabs.scan(self, panel, tab, pack, evidence, at, layout=layout)
                if record and (not result or result.warnings or result.unknown):
                    record(tab, dict(panel=panel, layout=layout), "slot-hold", at=at)
                return result
            if record and hint:
                record(tab, hint, "unconfirmed", at=at)

        grid = currency_layout.inspect(tab, TAB)
        # Preserve the original two-anchor layout. If the current grid is
        # visible, a damaged edge is a veto even with both ornaments intact.
        if not grid.confirmed and (not original or grid.candidate):
            self._layout_evidence(tab, grid, evidence, "unconfirmed", at)
            return None
        if not original:
            self._layout_evidence(tab, grid, evidence, "structural", at)
        result = self._scan(pack, tab, evidence=evidence, at=at, tab_layout=1 if original else 2,
                            screened=True)
        if original and result and any(s.startswith(("Tab", "Extra")) for s in result.warnings):
            self._layout_evidence(tab, grid, evidence, "slot-hold", at)
        return result

    def read_bag(self, pack, *, evidence=None, at=None):
        """A clear bag may be empty. An uncertain bag is never a zero balance."""
        self.cells = []
        hints = Counter()
        result = self._scan(pack, evidence=evidence, at=at, hints=hints)
        # Unambiguous positive cells survive an unrelated failure as lower
        # bounds. Never return those bounds as a complete bag or a balance.
        self.sightings = ({name: n for name, n in result.bag.items() if n}
                          if result is not None and (result.warnings or result.bag_aliases) else {})
        for name, n in hints.items():
            self.sightings[name] = self.sightings.get(name, 0) + n
        if result is not None and not result.warnings and not result.bag_aliases:
            return {name: n for name, n in result.bag.items() if n}

    def _vacancy(self, tile, position, fixed, bag):
        """A faint number can survive a dark overlay. Require positive empty evidence."""
        core = tile[4:64, 4:64]
        sample = tile if bag else core
        key = position, fixed, bag
        cached = self._vacant.get(key)
        if cached is not None and np.array_equal(cached[0], sample):
            return cached[1]
        proof = None
        if fixed:
            location = FIXED.get(fixed, TIER_SLOTS.get(fixed))
            allowed = (self.empty_tiers.get(fixed), VACANCIES["fixed"].get(fixed),
                       *VACANCIES.get("fixed_variants", {}).get(fixed, ()))
            vacant = not bag and location is not None and position == location and (
                vacancy_proof.digest(core) in allowed
                or vacancy_proof.edge_match(core, allowed)
                or empty_silhouette(core, fixed)
            )
        elif bag:
            # An unprinted interior cell of a multi-square weapon is also clear.
            proof = bag_vacancy_kind(tile)
            vacant = proof in (".", "g")
        else:
            allowed = VACANCIES["flex"]
            vacant = position in FLEX and (
                vacancy_proof.digest(core) in allowed or vacancy_proof.edge_match(core, allowed)
            )
        # Include the entire count area. An icon cache hit cannot prove vacancy.
        self._vacant[key] = sample.copy(), vacant, proof
        return vacant

    def read_slot(self, tile, position, fixed, *, bag):
        """Shared live and offline decision. Return item, quantity, problem and score."""
        core = tile[4:64, 4:64]
        peak = core.max()
        if peak < 16:
            return fixed, None, "obscured", None
        if peak < 136 or (fixed in TIER_SLOTS and peak <= 160):
            if self._vacancy(tile, position, fixed, bag):
                return None, 0, None, None
            return fixed, None, "unverified vacancy", None

        # The icon digest alone never proves that the quantity is unchanged.
        digest = blake2b(tile[20:67, 2:67].tobytes(), digest_size=16).digest()
        cached = self._matches.get(position)
        if not cached or digest != cached[0]:
            ranks = []
            match = self.identify(tile, fixed, bag=bag, position=position, competition=ranks)
            fit = None
            if (bag and not fixed and position in BAG and ranks
                    and match[0] in (None, ranks[0])):
                fit = bag_units.expanded_fit(self, tile[20:67, 2:67], ranks)
                if (not match[0] and match[1] == ranks[1] and .80 <= ranks[1] < .89
                        and stack_marks.badge(tile) == 1
                        and self._highlighted_body(tile[20:67, 2:67], ranks)):
                    match = ranks[0], ranks[1]
            cached = self._matches[position] = (digest, match, tuple(ranks), fit)
        name, score = cached[1]
        if bag and not fixed and cached[3] is not None:
            registered = bag_units.verify_expanded(tile, cached[3])
            if registered is not None:
                return registered
        if bag and not fixed and position in BAG and stack_marks.LIMITS.get(name) == 1:
            # The count band and complete shape are checked on every view.
            unit = bag_units.verify(self, tile, name, score, cached[2])
            if unit is not None:
                return name, *unit, score
            if name in bag_units.references()[1]:
                return name, None, "unverified unit", score
        count, reason = self.read_count(tile, name, panel="bag" if bag else "tab")
        if name and count:
            if bag and score < .89:
                return name, count, "highlighted", score
            return name, count, None, score
        if fixed or name or count or score > .72 or not bag:
            return name or fixed, count, reason if name else "icon", score
        return None, None, None, score  # Unnumbered equipment in the inventory.

    @staticmethod
    def _dimmed_sighting(tile, name, score):
        # Merchant Earnings can dim the entire inventory. A dim Roman
        # stem cannot establish an ordinary-tier stack. Never use these
        # hints as slot quantities or feed them to paired reconciliation.
        limit = stack_marks.LIMITS.get(name, 0)
        if not (name in SAMPLE_ICONS and score is not None and score >= .89
                and 1 < limit < 100 and tile.max() < 183):
            return None
        if (name in stack_marks.FAMILIES
                and (tile[41:63, 45:65].min(2) > 65).sum(0).max() >= 10):
            return None
        import stack_stencils
        hint = stack_stencils.dimmed_hint(tile)
        return hint if hint and hint <= limit else None

    def _scan(self, pack, tab=None, *, evidence=None, at=None, paired=False, hints=None, tab_layout=1,
              screened=False):
        if not self.matches(crop(pack, ANCHORS[4], PACK), 4):
            return None
        stash, bag, warnings, diagnostics = Counter(), Counter(), [], []

        review_rows = []
        stack_tiles = []
        aliases = []

        def visit(surface, origin, location, position, totals, fixed=None, slot=None):
            x, y = position
            tile = crop(surface, (x, y, x+68, y+68), origin)
            name, count, issue, score = self.read_slot(tile, position, fixed, bag=totals is bag)
            # Changed artwork can produce the same failure code and count.
            signature = blake2b(np.ascontiguousarray(tile), digest_size=12).digest() if issue else None
            if tab is not None:
                if (screened and issue == "digits" and count is None and name
                        and (not fixed or fixed == name)):
                    held = stack_review.capture(self, tile, name, score, location, tab_layout, at)
                    if held:
                        stack_tiles.append(held)
                stamp = signature
                if warnings and totals is bag and not issue and (
                        count is None or count == 0 and self._vacant.get((position, None, True), (None, None, None))[2] == "g"):
                    # A gear interior cannot certify the entire object.
                    stamp = blake2b(np.ascontiguousarray(tile), digest_size=12).digest()
                review_rows.append((location, fixed, name, count, issue, score, stamp))
            if evidence is not None and (issue or count is not None):
                evidence.record("bag" if totals is bag else "tab", position, tile.tobytes,
                                count, at=at, item=name, reason=issue, match=score, paired=paired or tab is not None,
                                signature=signature, layout=tab_layout if totals is stash else None)
            if totals is bag and name and issue == bag_units.SHARED:
                aliases.append(name)
                diagnostics.append(f"{location} {name} · {issue}")
            elif issue == "obscured":
                warnings.append(f"{location} obscured")
            elif issue:
                if issue == "highlighted" and totals is bag and hints is not None:
                    hints[name] += count
                elif issue == "digits" and hints is not None and totals is bag:
                    hint = self._dimmed_sighting(tile, name, score)
                    if hint:
                        hints[name] += hint
                digest = blake2b(tile[20:67, 2:67].tobytes(), digest_size=16).hexdigest()
                detail = f" · {issue}" if issue not in ("digits", "icon") else ""
                if fixed and issue in ("digits", "icon"):
                    detail = " · count" if issue == "digits" else " · icon"
                warnings.append(f"{location} ({fixed or name or 'unknown stack'}{detail})")
                match = f"{score:.3f}" if score is not None else "unavailable"
                diagnostics.append(f"{location} icon={digest[:12]} match={match} count={count}{detail}")
            elif name and count:
                totals[name] += count
                if (slot is not None and hints is not None and name in self.tracked
                        and score is not None and np.isfinite(score)):
                    self.cells.append(dict(row=slot//12+1, column=slot%12+1, item=name,
                                           quantity=int(count), icon_score=round(float(score), 7)))

        if tab is not None:
            for name, pos in FIXED.items():
                visit(tab, TAB, "Tab", pos, stash, name)
            for name, pos in TIER_SLOTS.items():
                visit(tab, TAB, "Tab", pos, stash, name)
            for i, pos in enumerate(FLEX):
                visit(tab, TAB, f"Extra {i+1}", pos, stash)
        for i, pos in enumerate(BAG):
            visit(pack, PACK, f"Bag R{i//12+1} C{i%12+1}", pos, bag, slot=i)
        scope = [k for k in self.tracked if k not in aliases] if aliases else self.tracked
        return Reading({k: stash[k] for k in scope}, {k: bag[k] for k in scope},
                       tuple(warnings), tuple(diagnostics), paired=tab is not None,
                       bag_aliases=tuple(sorted(aliases)), stack_tiles=tuple(stack_tiles),
                       scope=wallet_scope.evidence(review_rows, warnings, aliases, tab_layout, self._matches)
                       if screened and warnings else None,
                       review=wallet_review.evidence(review_rows, warnings, tab_layout)
                       if tab is not None and warnings else None)

    def from_image(self, image):
        if not self.matches(crop(image, ANCHORS[3]), 3):
            return None
        return self.read(crop(image, TAB), crop(image, PACK))


def cell_evidence(cells, pointers, started, at):
    """One frame of positive, individually readable stacks. No aggregate or zeros."""
    if pointers:
        # Exclude the swept rectangle with room for a dragged item and its label.
        xs, ys = zip(*pointers)

        def distant(cell):
            x, y = BAG[(cell["row"]-1)*12 + cell["column"]-1]
            return (x+68 < min(xs)-180 or x > max(xs)+180
                    or y+68 < min(ys)-180 or y > max(ys)+180)
        cells = [cell for cell in cells if distant(cell)]
    if cells:
        return dict(t=started, utc=at, cursor_filtered=bool(pointers), items=cells)


class ScreenSource:
    """Check small title crops first. Never send input or retain full frames."""

    def __init__(self, evidence=None):
        import mss
        self.evidence = evidence
        self.reader = Reader()
        self.screen = mss.mss()
        self.status = "Watching"
        self.bag = None

    def close(self):
        if self.evidence is not None:
            self.evidence.close()
        self.screen.close()

    def poll(self):
        import win32api
        import win32gui as win
        self.bag = None
        self.sightings = {}
        self.cells = None
        self.gear_frame = None
        hwnd = win.GetForegroundWindow()
        if not hwnd or win.GetWindowText(hwnd) != "Path of Exile 2":
            self.status = "Away"
            return None
        if win.GetClientRect(hwnd) != (0, 0, 2560, 1440):
            self.status = "Check size"
            return None
        left, top = win.ClientToScreen(hwnd, (0, 0))

        def grab(box):
            x, t, r, b = box
            frame = self.screen.grab((x+left, t+top, r+left, b+top))
            return cv2.cvtColor(np.asarray(frame), cv2.COLOR_BGRA2RGB)

        def clear(boxes, pointers=None):
            if win.GetForegroundWindow() != hwnd or win.ClientToScreen(hwnd, (0, 0)) != (left, top):
                self.status = "Away"
                return False
            x, y = win32api.GetCursorPos()
            if pointers is not None:
                pointers.append((x-left, y-top))
            for start, t, r, b in boxes:
                # The pointer may rest on the tab selector while browsing.
                # Still require the entire item grid and the bag to be clear.
                over_names = (start, t, r, b) == TAB and 126 <= y-top < 157
                if start <= x-left <= r and t <= y-top <= b and not over_names:
                    self.status = "Move cursor"
                    if pointers is None:
                        return False
                for px in (start, (start+r)//2, r-1):
                    for py in (t, (t+b)//2, b-1):
                        if win.WindowFromPoint((left+px, top+py)) != hwnd:
                            self.status = "Covered"
                            return False
            return True

        self.status = "Watching"
        # Do not capture the grid while the inventory is closed. An inventory
        # alone may supply session evidence, never a Reading to BalanceSync.
        if not self.reader.matches(grab(ANCHORS[3]), 3):
            if self.reader.matches(grab(ANCHORS[0]), 0):
                self.status = "Open inventory"
            return None
        title = grab(ANCHORS[0])
        stash = self.reader.matches(title, 0)
        # The optional inventory tap can widen a bag grab for a recognized title.
        # This preliminary hint must never change which wallet reader runs.
        gear = None
        wide_hint = False
        try:
            if not hasattr(self, "_gear"):
                self._gear = None
                if getattr(self.evidence, "enabled", False):
                    from gear_capture import safe_load
                    self._gear = safe_load(self.evidence)
            gear = self._gear
            wide_hint = not stash and gear is not None and gear.title(title) is not None
        except Exception:
            gear = None

        def observe(tab, pack, pointers, started, at):
            if gear is None:
                return
            try:
                if not self.reader.matches(crop(pack, ANCHORS[4], PACK), 4):
                    pack = None
                point = gear.inspect(tab, pack, pointers)
                if point:
                    self.gear_frame = at, started, point
            except Exception:
                pass  # This optional observation cannot veto the original poll.
        # A missing title must never authorize a stash read. A narrow rim
        # probe can route the frame to masked diagnostics instead of treating
        # it as a standalone inventory when both panels are actually open.
        suspect = (not stash and getattr(self.evidence, "enabled", False)
                   and currency_layout.rail_hint(grab(currency_layout.RAIL)))
        boxes = (TAB, PACK) if stash or suspect else (PACK,)
        pointers = None if (stash or suspect) and gear is None else []
        if not clear(boxes, pointers):
            return None
        def panel(pixels, box):
            return cv2.cvtColor(crop(pixels, box, WALLET_FRAME), cv2.COLOR_BGRA2RGB)

        def both():
            x, t, r, b = WALLET_FRAME
            frame = np.asarray(self.screen.grab((x+left, t+top, r+left, b+top)))
            return frame, datetime.now(timezone.utc).isoformat()

        def tab_clear():
            # An optional left-hand check cannot change standalone bag status.
            status = self.status
            try:
                return clear((TAB,), gear_pointers)
            except Exception:
                return False
            finally:
                self.status = status

        if not stash and not suspect:
            started = time.monotonic()
            tab = None
            gear_pointers = []
            pack = None
            if wide_hint and tab_clear():
                try:
                    pixels, at = both()
                    pack = panel(pixels, PACK)
                    if tab_clear() and self.reader.matches(panel(pixels, ANCHORS[3]), 3):
                        tab = panel(pixels, TAB)
                except Exception:
                    tab = None
                finally:
                    pixels = None
            if pack is None:
                pack = grab(PACK)
                at = datetime.now(timezone.utc).isoformat()
            if (clear(boxes, pointers) and self.reader.matches(grab(ANCHORS[3]), 3)
                    and self.reader.matches(grab(ANCHORS[0]), 0) == stash):
                observe(tab, pack, pointers + gear_pointers, started, at)
                hovered = any(PACK[0] <= x <= PACK[2] and PACK[1] <= y <= PACK[3]
                              for x, y in pointers)
                counts = self.reader.read_bag(pack, evidence=None if hovered else self.evidence, at=at)
                self.cells = cell_evidence(self.reader.cells, pointers if hovered else (), started, at)
                if hovered:
                    return None
                self.status = "Bag unclear"
                self.sightings = self.reader.sightings
                if counts is not None:
                    self.bag = dict(counts=counts, stash=False)
                    self.status = "Bag"
            return None
        # A deposit between two separate grabs could omit or duplicate a stack.
        # One desktop copy, only while both panels are open. Convert just the two
        # grids to RGB and discard the intervening pixels before recognition.
        started = time.monotonic()
        frame, at = both()
        if not clear(boxes, pointers):
            return None

        if not self.reader.matches(panel(frame, ANCHORS[3]), 3):
            self.status = "Check panels"
            return None
        tab, pack = panel(frame, TAB), panel(frame, PACK)
        del frame
        observe(tab, pack, pointers, started, at)
        if self.status == "Move cursor":
            # Independent masked evidence only. The entire wallet pair is vetoed.
            return None
        if suspect or not self.reader.matches(crop(tab, ANCHORS[0], TAB), 0):
            if suspect and self.reader.matches(crop(pack, ANCHORS[4], PACK), 4):
                grid = currency_layout.inspect(tab, TAB)
                if grid.candidate:
                    self.reader._layout_evidence(tab, grid, self.evidence, "stash-heading", at)
            self.status = "Check panels"
            return None
        reading = self.reader.read(tab, pack, evidence=self.evidence, at=at)
        if reading is None:
            self.status = "Check tab"
            counts = self.reader.read_bag(pack, evidence=self.evidence, at=at)
            if counts is not None:
                self.bag = dict(counts=counts, stash=True)
            return None
        self.status = "Reading"
        if reading is not None and not reading.warnings and not reading.bag_aliases:
            self.bag = dict(counts={k: n for k, n in reading.bag.items() if n}, stash=True)
        return reading


class BagTracker:
    """Confirm carried quantities independently from the stash and wallet clock."""

    def __init__(self):
        self.candidate = self.previous = None
        self.last = self.matches = 0
        self.status = "Bag checked"

    def observe(self, view):
        now = time.monotonic()
        if view is None or view != self.candidate or now - self.last > 1.5:
            self.matches = 0
            self.candidate = view
        self.last = now
        if view is None:
            return None
        self.matches += 1
        if self.matches < 3:
            self.status = f"Bag {self.matches}/3"
            return None
        if self.matches == 3:
            counts = view["counts"]
            self.status = "Bag checked"
            if self.previous is not None and not view["stash"]:
                changes = {k: counts.get(k, 0) - self.previous.get(k, 0)
                           for k in sorted(counts.keys() | self.previous.keys())
                           if counts.get(k) != self.previous.get(k)}
                if len(changes) == 1:
                    name, delta = next(iter(changes.items()))
                    short = name.removesuffix(" Orb").removeprefix("Orb of ")
                    self.status = f"Bag {delta:+} {short}"
                elif changes:
                    self.status = f"Bag · {len(changes)} changes"
                if changes:
                    print("Bag change", datetime.now().strftime("%H:%M:%S"),
                          ", ".join(f"{v:+} {k}" for k, v in changes.items()), flush=True)
            self.previous = counts
        return view


class BalanceSync:
    """Three matching reads, once per change. No dialogs and no market capture."""

    def __init__(self, folder):
        self.folder = folder
        self.automatic = True
        self.stacks = stack_review.Reviews(folder)
        self._edits = {}
        self.audit = wealth.last_read(folder, edits=self._edits)
        self.coverage = (self.audit or {}).get("coverage", {})
        self.pending = False
        self.status = "Auto-save on"
        self.previous = self.handled = None
        self.checked = None
        self.last_read = self.audit["at"] if self.audit and not self.audit["warnings"] else None
        if self.audit and (self.audit.get("partial_edit") or self.audit.get("source") == wallet_scope.PANEL):
            self.last_read = self.audit.get("last_clear")
        saved = read_json(folder / "my_currency.json") if (folder / "my_currency.json").is_file() else {}
        # An older paired audit lists zeroes too. A saved holding absent from
        # that catalog was manually maintained and may live in another tab.
        self.prior_manual = {k for k, v in saved.items()
                             if v and self.audit and k not in self.audit["stash"]
                             and not self.coverage}
        self.prior_manual.update(self.coverage.get("manual", ()))
        self._expected = saved
        self.partial_saved = None
        self.visit = None
        self.db_path = folder / "observations.sqlite3"
        if self.db_path.exists():
            try:
                row = stash_coverage.latest_check(self.db_path)
                if row and (not self.last_read or datetime.fromisoformat(row[0]) >
                            datetime.fromisoformat(self.last_read)):
                    self.last_read = row[0]
                    scoped = self.audit and (self.audit.get("partial_edit")
                                             or self.audit.get("source") == wallet_scope.PANEL)
                    if row[2] and (not scoped or datetime.fromisoformat(row[0]) >
                                   datetime.fromisoformat(self.audit["at"])):
                        self.coverage = json.loads(row[2])
                        if scoped:
                            self.audit = None  # the clear checkpoint superseded this held receipt
                        self.prior_manual = set(self.coverage.get("manual", ()))
                        if self.coverage.get("panel") == "currency":
                            self._edits = {k: t for k, t in self._edits.items()
                                           if datetime.fromisoformat(t) > datetime.fromisoformat(row[0])}
            except (sqlite3.Error, ValueError) as error:
                print(f"Could not load last currency check: {error}", flush=True)
        self.matches = 0
        if self.coverage.get("panel") == wallet_scope.PANEL:
            self.pending = True

    def _checkpoint(self):
        """Preserve the paired bag baseline even when only the stash split changed."""
        if not self.visit or not self.db_path.is_file():
            return
        try:
            with closing(sqlite3.connect(self.db_path.resolve().as_uri()+"?mode=rw", uri=True, timeout=.1)) as db, db:
                db.execute("""CREATE TABLE IF NOT EXISTS currency_checks(
                    first_utc TEXT PRIMARY KEY, confirmed_utc TEXT NOT NULL, bag TEXT)""")
                cols = {r[1] for r in db.execute("PRAGMA table_info(currency_checks)")}
                for col in ("bag", "coverage"):
                    if col not in cols:
                        db.execute(f"ALTER TABLE currency_checks ADD COLUMN {col} TEXT")
                db.execute("""INSERT INTO currency_checks(first_utc,confirmed_utc,bag,coverage) VALUES (?,?,?,?)
                              ON CONFLICT(first_utc) DO UPDATE SET confirmed_utc=excluded.confirmed_utc""",
                           (self.visit, self.last_read, self.visit_bag,
                            json.dumps(self.coverage, separators=(",", ":"))))
        except sqlite3.Error as error:
            print(f"Could not record currency check: {error}", flush=True)

    def _confirm(self, now, balances):
        self.last_read = now.isoformat()
        self.checked = (self.last_read, balances)
        if self.visit is None:
            self.visit = self.last_read
            panel = self.previous.panel
            views = self.coverage["views"]
            if views[panel]["at"] != self.visit:
                # A revisit has its own first_utc. Don't mutate the capture
                # clock inside the previous, already issued wallet receipt.
                current = dict(views[panel], at=self.visit)
                self.coverage = dict(self.coverage, views={**views, panel: current})
            self.visit_bag = json.dumps({k:n for k,n in self.previous.bag.items() if n},
                                        sort_keys=True, separators=(",", ":"))
            self._checkpoint()

    def display_status(self, source_status):
        if source_status == "Reading" and self.matches < 3:
            return f"Reading {self.matches}/3"
        if self.pending:
            warnings = self.audit["warnings"]
            if self.audit.get("partial_edit"):
                return "Reviewed · awaiting clear read"
            if not warnings:
                return "Review changes"
            if source_status in ("Move cursor", "Covered", "Open inventory", "Check panels", "Check tab"):
                return source_status
            if self.audit.get("source") == wallet_scope.PANEL and self.audit["stash"]:
                blocked = sorted(set(self.audit["blocked"]) - set(self.coverage.get("bag_aliases", ())))
                if len(blocked) == 1:
                    short = blocked[0].removesuffix(" Orb").removeprefix("Orb of ")
                    if self.stacks.live and self.automatic:
                        split = self.stacks.split(blocked[0])
                        if split is not None:
                            return f"Held · manual {sum(split)} {short}"
                    return f"Partial · {short} held"
                return f"Partial · {len(blocked)} held"
            if len(warnings) == 2:
                locations = [w.partition(" (")[0] for w in warnings]
                if all(loc.startswith(("Extra ", "Bag R")) for loc in locations):
                    return "Check " + " + ".join(locations)
            if len(warnings) > 1:
                return f"Check {len(warnings)} slots · {warnings[0]}"
            place, _, item = warnings[0].removesuffix(")").partition(" (")
            if place == "Tab" and item:
                return "Check " + item
            if place.startswith("Bag ") and item:
                name, _, detail = item.partition(" · ")
                if detail in ("unverified unit", "unit calibration"):
                    reason = "identity"
                elif detail == "unverified vacancy":
                    reason = "vacancy"
                else:
                    reason = "icon" if name == "unknown stack" else "count"
                prefix = "Check" if source_status == "Reading" else "Held"
                return f"{prefix} {place[4:]} {reason}"
            if place.startswith(("Bag ", "Extra ")):
                return "Check " + place
            return warnings[0]
        if source_status == "Reading":
            if self.previous and self.previous.unknown:
                return f"Check {len(self.previous.unknown)} {self.previous.panel} slots"
            if self.previous and self.previous.bag_aliases:
                return f"Checked · {len(set(self.previous.bag_aliases))} held"
            if self.previous and self.previous.panel != "currency":
                return self.previous.panel.title() + " checked"
            return self.status.split(" ", 1)[0] if self.status.startswith(("Saved", "Checked")) else "Checked"
        return source_status

    def _log_hold(self, at, warnings, diagnostics):
        """Bounded troubleshooting log. Per-item evidence belongs in the scoped receipt."""
        path = self.folder / "live" / "currency_holds.log"
        try:
            path.parent.mkdir(exist_ok=True)
            if path.exists() and path.stat().st_size >= 65536:
                path.replace(path.with_suffix(".log.1"))
            with path.open("a", encoding="utf-8") as log:
                print(at, *warnings, *diagnostics, sep=" | ", file=log)
        except OSError as error:
            print(f"Could not log currency warning: {error}", flush=True)

    def observe(self, reading):
        self.partial_saved = None
        if reading is None or reading != self.previous:
            if (reading is not None and self.pending and self.audit and self.audit.get("review")
                    and reading != self.handled and not self.audit.get("partial_edit")):
                # A different visible pair retires the old form before the
                # new three-view streak. An open audit itself pauses polling.
                self.audit.pop("review")
                self.handled = None
            if self.visit and self.last_read != self.visit:
                self._checkpoint()
            self.visit = None
            self.previous, self.matches = reading, 0
        if reading is None:
            self.stacks.observe(None, 0, self.automatic)
            return False
        self.matches += 1
        self.stacks.observe(reading, self.matches, self.automatic)
        if self.matches < 3:
            return False
        now = datetime.now(timezone.utc)
        partial_visit = (self.matches == 3 and self.pending and self.audit
                         and self.audit.get("source") == wallet_scope.PANEL)
        if reading == self.handled and not partial_visit:
            # Recheck the timestamp without reapplying a view the user already corrected.
            if not self.pending and self.checked:
                if read_json(self.folder / "my_currency.json") != self.checked[1]:
                    self.checked = None
                    self.pending = True
                    self.status = "Wallet changed · review"
                    self.audit = dict(self.audit, at=now.isoformat(), warnings=[self.status])
                    self._log_hold(self.audit["at"], self.audit["warnings"], ())
                    return False
                self._confirm(now, self.checked[1])
                if self.matches == 3:
                    self.status = "Checked " + now.astimezone().strftime("%H:%M")
            return False
        saved = read_json(self.folder / "my_currency.json")
        # Verify the scope before projecting any zeros. A complete current
        # pair is authoritative even after an unexplained liquidation. Digit
        # clipping is checked on the pixels, never by guessing a previous total.
        warnings = list(reading.warnings)
        issue = reading.scope_issue()
        if issue:
            warnings.append(issue)
            updated, stash, bag, coverage, opening = saved, {}, {}, self.coverage, {}
        else:
            updated, stash, bag, coverage, opening = stash_coverage.reconcile(
                reading, saved, self.coverage, now.isoformat())
        if self.prior_manual and not issue:
            coverage["manual"] = sorted(self.prior_manual)
            for name in self.prior_manual.intersection(reading.stash):
                if (name not in stash and not self.coverage.get("views")
                        and not stash_coverage.minimum_only(name)):
                    stash[name], bag[name] = reading.stash[name], reading.bag[name]
                    updated[name] = stash[name] + bag[name]
        self.audit = dict(at=now.isoformat(), before=saved, stash=stash, bag=bag,
                          carried={k: n for k, n in reading.bag.items() if n},
                          coverage=coverage, warnings=warnings)
        if warnings and not issue and reading.review:
            review = wallet_review.proposal(reading, saved, self.coverage, self.prior_manual, stash, bag)
            if review:
                self.audit = dict(at=self.audit["at"], before=saved, warnings=warnings, review=review,
                                  stash={n: stash[n] for n in review["visible"]},
                                  bag={n: bag[n] for n in review["visible"]}, coverage=self.coverage)
        if reading.panel != "currency":
            self.audit["source"] = reading.panel
        if opening:
            self.audit["opening"] = opening
        if self.checked and self.checked[1] == saved and self.coverage.get("panel") == reading.panel:
            self.audit["beforeAt"] = self.checked[0]
        manual_change = any(saved.get(k) != updated.get(k) for k in self.prior_manual)
        self.pending = bool(warnings) or manual_change or (not self.automatic and updated != saved)
        changed = False
        if self.pending:
            if warnings and not issue and self.automatic and reading.scope:
                corrections = set(self.coverage.get("corrections", ())) | self._edits.keys()
                corrections.update(k for k in saved.keys() | self._expected.keys()
                                   if self._expected.get(k, 0) != saved.get(k, 0))
                result = wallet_scope.project(reading, saved, self.coverage, self.prior_manual,
                                              corrections, self.audit["at"], self.last_read)
                if result:
                    new, receipt = result
                    changed = wealth.save_balances(self.folder, saved, new, audit=receipt)
                    self.coverage = receipt["coverage"]
                    self.checked = None
                    self._expected = new
                    self.partial_saved = (saved, new)
                    # Optional manual entry is based on the newly committed
                    # wallet, never on the pre-save proposal.
                    review = self.audit.get("review")
                    self.audit = dict(receipt, before=new)
                    if review and not corrections and set(review["visible"]) <= receipt["stash"].keys():
                        self.audit["review"] = review
            self.status = self.display_status("Reading")
            if warnings:
                self._log_hold(self.audit["at"], warnings, reading.diagnostics)
        else:
            if (saved == updated and not self.db_path.is_file()
                    and stash_coverage.needs_receipt(self.coverage, coverage)):
                # Ascan-only profiles have no currency_checks table. Both
                # entering and leaving a hold can be quantity-neutral.
                self.audit.update(scope_recovery=True, unchanged=True)
            changed = wealth.save_balances(self.folder, saved, updated, audit=self.audit)
            if reading.panel == "currency":
                self._edits.clear()
            self._expected = updated
            self.coverage = coverage
            if reading.unknown:
                self._log_hold(self.audit["at"], reading.unknown, reading.diagnostics)
            self._confirm(now, updated)
            self.status = "Saved" if changed else "Checked"
        self.status += now.astimezone().strftime(" %H:%M")
        self.handled = reading
        return changed

    def save_partial_review(self, saved, audit, entries, verified=False):
        """Explicit approval only. Never publish this as a clear paired read."""
        if not self.pending or audit is not self.audit or not self.handled or not self.handled.review:
            raise ValueError("Review expired. Reopen Currency.")
        updated, edit = wallet_review.approval(saved, audit, entries, verified, self.coverage, self.last_read)
        changed = wealth.save_balances(self.folder, saved, updated, audit=edit)
        self.audit = edit
        if changed:
            self.coverage = edit["coverage"]
        self.checked = None
        self.status = "Reviewed · awaiting clear read"
        # Keep the pending flag to suppress publication of an incomplete
        # bag on repeated polls. A fresh complete pair resumes normal sync.
        return changed

    def reviewed_audit(self, values):
        """Corrections to a proposed total are edits, never OCR confirmations."""
        if not self.pending or not self.audit or self.audit["warnings"]:
            return None
        audit = self.audit
        proposal = dict(audit["before"])
        for name, n in audit["stash"].items():
            proposal[name] = n + audit["bag"][name]
        if inventory_value.counts(values) != inventory_value.counts(proposal):
            return None
        coverage = dict(audit["coverage"])
        approved = audit["stash"].keys()
        coverage["manual"] = sorted(self.prior_manual - approved)
        coverage["held"] = sorted(set(coverage["held"]) - approved)
        return dict(audit, coverage=coverage)

    def accept_review(self, values):
        """Only take over manual names whose visible totals were approved."""
        self.checked = None
        if audit := self.reviewed_audit(values):
            self.audit = audit
            self.coverage = audit["coverage"]
            self.prior_manual = set(self.coverage["manual"])
        elif self.pending and self.audit and not self.audit["warnings"]:
            for name, count in self.audit["stash"].items():
                if values.get(name) == count + self.audit["bag"][name]:
                    self.prior_manual.discard(name)
        self.pending = False
        self.status = "Auto-save on" if self.automatic else "Review mode"
