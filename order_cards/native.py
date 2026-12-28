"""Native proofs for currency cards. No editor, wallet or order inputs."""
from hashlib import sha256

import cv2 as cv
import numpy as np

from stack_marks import FAMILIES, TIERS


# Connected, pure-white cores in the 1440p face. The same type is printed
# over the centre parchment and inside outlined badges. No fuzzy match.
# Other digits still require the independent calibrated reader.
_CORES = {
    (12, 15, "2962e40e56dcf6"): "0",
    (6, 15, "f06bbaf1f8cd73"): "1",
    (9, 15, "057dfaa86e1d16"): "2",
    (11, 17, "d85893e87683ec"): "4",
    (9, 17, "55e7e81ac1de71"): "5",
    (10, 17, "24c768d4462a5b"): "8",
}
PROVEN = frozenset(_CORES.values())

# Keep the mandatory cross-check alphabet above independent of additional
# positive readings. A new glyph alone cannot invalidate a calibrated badge.
_CLEAN = {
    **_CORES,
    (9, 17, "db01ef939f2a0d"): "3",
    (10, 17, "9361081773f5c4"): "6",
    (9, 17, "2873c13096c461"): "7",
    (11, 17, "26574fe33efeee"): "9",
}
# The centre strip also has a lighter listed face. Exact connected ink only.
# Commas are visible here, never in the numeric badges on the two icons.
_TERMS = {
    **_CLEAN,
    (12, 16, "c78ab068007a10"): "0",
    (12, 15, "dc60c7ecbebf05"): "0",
    (12, 16, "6e185bebc468d1"): "0",
    (12, 16, "52f3e5bb44f607"): "0",
    (6, 15, "a6923bebd74c5d"): "1",
    (10, 15, "3910f092658a81"): "2",
    (10, 17, "7bb12cc84a11fb"): "3",
    (11, 17, "10dbd433ecd692"): "4",
    (11, 17, "81e267e26f894f"): "4",
    (9, 17, "814b0da29b9569"): "5",
    (12, 18, "cfcbb64eb81798"): "6",
    (9, 17, "b94d7cacf46761"): "7",
    (9, 17, "665b057def5b0d"): "7",
    (11, 18, "957143177f60f6"): "8",
    (3, 5, "d0526f10c528da"): ",",
    (3, 6, "8b7b02db306450"): ",",
    (4, 7, "47739e22a34ec0"): ",",
}

# Editor uses a different face from the card. Each fingerprint describes
# a single connected component, never a whole amount or a currency.
_FEE = {
    "94a09b77042c4a": ",",
    "4afe37da2aa730": "0",
    "4f81c925623d57": "1",
    "9183dcc027ec3d": "2",
    "db9feb6bc68f30": "3",
    "03bf2c7b39ee41": "4",
    "b28fee82bac14a": "5",
    "067b167933026e": "6",
    "e5edba34f4ded2": "7",
    "9cdd22c704d122": "8",
    "ee6a98ec44bd79": "9",
}
_QUANTITY = {
    "b119648c13511b": "0",
    "f53fb3d75cb398": "1",
    "426bf4628d3eec": "2",
    "e9277baf2dc07f": "4",
    "6905d450e1e283": "5",
    "09dc6a0cd6a4cc": "8",
}


def editor_text(pixels, key):
    if (
        pixels is None
        or pixels.shape[:2] not in ((1019, 1010), (1019, 1011))
        or key not in ("fee", "offered", "requested")
    ):
        return None
    fee = key == "fee"
    if fee:
        blue, green, red = cv.split(pixels[165:193, 414:608])
        mask = (
            (red > 175) & (green > 156) & (blue < 170) & (cv.subtract(red, blue) > 65)
        )
    else:
        x = 335 if key == "requested" else 578
        mask = cv.inRange(pixels[97:133, x : x + 102], (255,) * 3, (255,) * 3)
    _, labels, stats, _ = cv.connectedComponentsWithStats(mask.astype(np.uint8))
    marks = []
    for i, (x, y, w, h, _) in enumerate(stats[1:], 1):
        core = labels[y : y + h, x : x + w] == i
        marks.append((x, y, w, h, sha256(core).hexdigest()[:14]))
    start = 0
    if fee:
        # Locate the right edge of the coin independently of text length.
        ends = [
            x + w
            for x, y, w, h, code in marks
            if code == "c58abeee6c4589" and (y, w, h) == (16, 12, 6)
        ]
        if len(ends) != 1:
            return None
        start = ends[0]
    end = 0
    text = ""
    for x, y, w, h, code in sorted(marks):
        if x + w <= start:
            continue
        digit = (_FEE if fee else _QUANTITY).get(code)
        if not digit or x < start or not 3 <= w <= 13 or not 5 <= h <= 18:
            return None
        if text and not 0 <= x - end <= 5:
            return None
        text += digit
        end = x + w
    return text or None


# Grouped terms on bright parchment use the same type as the badges.
# For every numeral require both the complete opaque core and the exact
# expanded silhouette (the 243-coverage shade on the outlined face).
# Only the intervening antialias pixels may saturate into the core.
_SHADED = {
    (12, 15, "72450293d34256"): ("0", "0f81fc31e70e607e07e07e03e03e03e07f0670e79c3f80"),
    (6, 15, "a6923bebd74c5d"): ("1", "09ffc71c71c71c71c71c71c0"),
    (9, 15, "e3603b1d1cc43b"): ("2", "3c7fb1d870381c1c0e0e0606060607fffe"),
    (9, 17, "348bfab7559d5e"): ("3", "3c7fb1d8607038383c0f03c0e07038381c7cf800"),
    (11, 17, "c939952bb518ae"): ("4", "0380701c0781b0360cc198630c638efffffc0600c01c0380"),
    (9, 17, "814b0da29b9569"): ("5", "7f3fd808040301f03e0703c0e07038381c3cf800"),
    (10, 17, "894baa28d4b4fe"): ("6", "0f87f385c0e0380e03fee3f07c1f83e0f83e1dc63f00"),
    (9, 17, "b94d7cacf46761"): ("7", "c07fdfe060703018180c0e060703018180c0c000"),
    (10, 17, "cbddddd6cc65cc"): ("8", "1e1fce3b06e1b8c7b1f03e1fcc7b0fc1f07c1b8e7f00"),
    (11, 17, "8a29bab9960ffd"): ("9", "0f07f1c730e60fc1f83f0770effcfb80700c0380633c7f00"),
}


def _shaded_digit(patch, ink):
    h, w = ink.shape
    outer = patch.min(axis=2) >= 250
    signature = w, h, sha256(outer).hexdigest()[:14]
    candidate = _SHADED.get(signature)
    # A fully lit rim can expand the component. Allow this only if its
    # *entire* silhouette is already calibrated for the same term digit,
    # and exactly one placement contains its complete two-layer glyph.
    expanded = _TERMS.get(signature)
    if not candidate and expanded is None:
        return None
    matches = []
    for (width, height, digest), (digit, packed) in _SHADED.items():
        if candidate and digit != candidate[0] or expanded and expanded != digit:
            continue
        if not (0 <= w-width <= 2 and 0 <= h-height <= 2):
            continue
        core = np.unpackbits(np.frombuffer(bytes.fromhex(packed), np.uint8))[:height*width]
        for y in range(h-height+1):
            for x in range(w-width+1):
                area = np.s_[y:y+height, x:x+width]
                if (sha256(outer[area].tobytes()).hexdigest()[:14] == digest
                        and np.all(ink[area].reshape(-1)[core.astype(bool)])):
                    matches.append(digit)
    return matches[0] if len(matches) == 1 else None


def _print(strip, alphabet=_CLEAN):
    mask = cv.inRange(strip, (255,) * 3, (255,) * 3)
    _, labels, stats, _ = cv.connectedComponentsWithStats(mask)
    found, shaded = [], []
    for i, (x, y, w, h, area) in enumerate(stats[1:], 1):
        if not (6 <= w <= 12 and 15 <= h <= 18 or 3 <= w <= 4 and 5 <= h <= 7):
            continue
        ink = labels[y : y + h, x : x + w] == i
        digit = alphabet.get((w, h, sha256(ink).hexdigest()[:14]))
        if digit:
            found.append((int(x), int(y), int(w), int(h), digit))
            mask[labels == i] = 0
        elif alphabet is _TERMS and h >= 15:
            digit = _shaded_digit(strip[y:y+h, x:x+w], ink)
            if digit:
                shaded.append((i, (int(x), int(y), int(w), int(h), digit)))
    # Only a fully accounted-for grouped term can use this extra proof.
    # The ordinary parser still checks grouping, baseline, gaps, centring
    # and agreement. Never change the badge or editor alphabet.
    if shaded and any(mark[-1] == "," for mark in found):
        tail = mask.copy()
        for i, _ in shaded:
            tail[labels == i] = 0
        if not tail.any():
            found.extend(mark for _, mark in shaded)
            mask = tail
    return sorted(found), mask


def _string(marks):
    baseline = end = 0
    word = ""
    for x, y, w, h, digit in marks:
        line = y + (2 if digit in "68" else 0)
        if word and (line != baseline or not 0 <= x - end <= 4):
            return None
        baseline, end = line, x + w
        word += digit
    return word if word and (len(word) == 1 or word[0] != "0") else None


def term(tile, center):
    return resolve_term(tile, center)[0]


def resolve_term(tile, center, prior=(None, 0.0)):
    """Reconcile the native print with the reduced reading of the same pixels."""
    band = tile[36:63, center - 33 : center + 33]
    marks, residue = _print(band, _TERMS)
    unknown = None, 0.0
    commas = [i for i, m in enumerate(marks) if m[-1] == ","]
    if commas:
        # One complete group, with punctuation on its own lower baseline.
        # Never collapse disconnected fragments into a plausible amount.
        if not 5 <= len(marks) <= 7 or commas != [len(marks) - 4]:
            return unknown
        x, y, w, h, _ = marks[-4]
        base = marks[0][1] + (2 if marks[0][-1] in "68" else 0)
        if y - base not in (12, 13) or y + h - base not in (18, 19):
            return unknown
        marks[-4] = (x, base, w, h, ",")
    word = _string(marks)
    if not word or word == "0":
        return prior
    x0, x1 = marks[0][0], marks[-1][0] + marks[-1][2]
    # Pixel rounding differs between the two printed columns. Keep each
    # span narrower than the loss of even one 6px numeral with zero gap.
    # At the new extreme require a clean native word AND agreement from
    # the reduced reader. A surviving fragment cannot validate itself.
    value = int(word.replace(",", ""))
    offset = x0 + x1 - 66
    low, high = {155: (-2, 2), 280: (0, 5)}.get(center, (-1, 4))
    if not low <= offset <= high or x0 < 2 or x1 > 64:
        return unknown if prior[0] == value else prior
    dirty = residue.any() or any(not 2 <= y <= 7 for _, y, _, _, _ in marks)
    if offset in (-2, 5):
        return prior if not dirty and prior[0] == value else unknown
    if dirty:
        return prior
    return (value, 1.0) if prior[0] in (None, value) else unknown


def _corr(a, b):
    return float(cv.matchTemplate(a, b, cv.TM_CCOEFF_NORMED)[0, 0])


def badge(tile, left, strip, tails, prior=(None, 0.0)):
    """Additional positive route. Prove glyphs AND the exposed artwork.

    The tail is the independently calibrated, count-free area in reference
    space. A short prefix must explain all remaining columns as bare art.
    """
    band = tile[33:58, left - 2 : left + 66]
    marks, _ = _print(band)
    word = _string(marks)
    if not word or not 1 <= marks[0][0] <= 4 or len(word) > 5:
        return None
    end = marks[-1][0] + marks[-1][2]
    if end > 52 or any(not 2 <= y <= 7 for _, y, _, _, _ in marks):
        return None
    # Neutral outline and shading distinguish print from specular glints.
    black = cv.inRange(band, (0,) * 3, (0,) * 3)
    for x, y, w, h, _ in marks:
        area = black[y - 1 : y + h + 1, x - 1 : x + w + 1]
        if np.count_nonzero(area) < 2 * h or not area[0].any() or not area[-1].any():
            return None
    if word == "0":
        # Grey zero art can itself contain neutral outline colours. Require
        # the old full-tail, zero and saturation checks as well as this core.
        return prior if prior[0] == 0 else None
    tail = band[2:24, end + 1 :]
    if any(
        cv.countNonZero(cv.inRange(tail, (k,) * 3, (k,) * 3))
        for k in (0, 183, 216, 243)
    ):
        return None
    if any(
        np.max(np.ptp(tail[:, k : k + 5], axis=(0, 1))) < 6
        for k in range(min(10, tail.shape[1] - 4))
    ):
        return None
    available = 50 - round(0.75 * (end - 1))
    return _tail_match(strip, tails, available, 2, word)


def _tail_match(strip, tails, available, overlap, word):
    gray = cv.cvtColor(strip, cv.COLOR_BGR2GRAY)
    fit = 0.0
    for t in tails:
        width = min(available, t.shape[1])
        if width < max(11, available - overlap):
            continue
        ref = cv.cvtColor(t[:, -width:], cv.COLOR_BGR2GRAY)
        part = gray[:, -width:]
        if _corr(part[:, :10], ref[:, :10]) >= 0.75:
            fit = max(fit, _corr(part, ref))
    return (int(word), fit) if fit >= 0.87 else None


# Native badge font, independent of currency. Each pair describes a
# single numeral with a one-pixel rim. The packed mask marks the invariant
# print pixels across different backgrounds. The signature covers *all*
# three channels of those pixels, including black outline and antialiasing.
# A template for a stack digit or a centre term is not interchangeable.
_BADGE_FONT = {
    "0": ("07c07f83ff1ffe7cffe1ff87fe1ff87fe1ff87fe1ffc7dffe7ff0ff81fc0", "1be801b867926ecd"),
    "1": ("0e3f7f7f7f1f1f1f1f1f1f1f1f1f1f1f0e", "001b9c0a4e8d7aca"),
    "2": ("3f0ff3ff7fff7ec7c0f83e07c1f03c0f83e0ffffffffffc0", "08d2c566f299abea"),
    "3": ("3f0ff3ff7fef7ccf81f07c0f81f81f81f03e07c1f8feff9fe3f000", "a4d610f871a28b18"),
    "4": ("01c01f01f80fc0fe0ff07f87fc7fe3df3ffdfffffffffdffc07c03e01f00f0", "91717640af770444"),
    "5": ("3fcffdffbfe7f9f03fc7fc7fc3fc1f81f03e0fc1f0fe7f8fe1f800", "dcf96001b8195df3"),
    "6": ("07c1fe3ff7ff7c6f80fb0ffcffeffff9ff9ff9ff9ff9ffdf7fe3fc1f80", "1caadd9273fea2f0"),
    "7": ("7fdffffffff7fc0f81f07c0f81e07c0f03e07c1f03e0f81f01c000", "76fab25b105c0c82"),
    "8": ("1f03f87fcffef9ef9effeffc7fc7fc7feffef3ff1ff1ffbfffe7fc3f80", "f962ec8ff9be95bc"),
    "9": ("0f80fe0ff8ffe7dffc7fe3ff1ffcffffdffe7ff1ff80fc07cffe7fe3fe0fe0", "8987cccecdb7c1b5"),
}
_OUTLINES = {
    k: (np.unpackbits(np.frombuffer(bytes.fromhex(mask), np.uint8)).astype(bool), digest)
    for k, (mask, digest) in _BADGE_FONT.items()
}


def outlined_badge(tile, left, strip, tails):
    """Native-only counter for icons without a compatible calibrated tail.

    The face, its tier and the card's visibility are separate reader checks.
    Require complete, aligned print, a continuous frame and exposed artwork
    in the entire next-character space. Never infer a zero from grey art.
    """
    band = tile[33:58, left - 2 : left + 66]
    if band.shape != (25, 68, 3):
        return None
    marks, _ = _print(band)
    word = _string(marks)
    if not word or len(word) > 5 or not 1 <= marks[0][0] <= 4:
        return None
    line = marks[0][1] + (2 if word[0] in "68" else 0)
    if line not in (5, 6):
        return None
    rim = tile[27 + line, left + 2 : left + 60]
    if rim[:, 1:].min() < 240 or np.ptp(rim, axis=0).max() > 12:
        return None
    for x, y, w, height, digit in marks:
        mask, expected = _OUTLINES[digit]
        area = band[y-1:y+height+1, x-1:x+w+1]
        ink = mask[:(height+2)*(w+2)].reshape(height+2, w+2)
        if sha256(area[ink]).hexdigest()[:16] != expected:
            return None
    end = marks[-1][0] + marks[-1][2]
    # A following digit occupies at most 12 columns plus a four-pixel
    # gap. A fragment of its outline or any opaque strip vetoes the prefix.
    tail = band[2:24, end+1:end+17]
    if tail.shape[1] != 16 or np.any(np.ptp(tail, axis=0).max(axis=1) < 6):
        return None
    # Two neighbouring columns uniformly covered at the height of the
    # shortest digit can still have a textured top or bottom margin.
    flat = np.ptp(tail[line-2:line+13], axis=0).max(axis=1) < 6
    if (flat[:-1] & flat[1:]).any():
        return None
    # Only a verified antialias pixel on the last glyph can extend
    # its black rim into column 0. Keep the rest of this column.
    neutral = np.ptp(tail, axis=2) == 0
    edge = ink[:, -1] & np.isin(area[:, -1, 0], (183, 216, 243))
    if edge.any():
        # Glyph patch starts at y-1 in band, tail at row 2.
        rows = np.flatnonzero(edge) + (y - 1) - 2
        neutral[rows, 0] &= tail[rows, 0, 0] != 0
    levels = tail[neutral, 0]
    # Bright art may expose white glints. Fully chromatic, textured
    # art exposes the same space without a single neutral print pixel.
    if not np.any(levels == 255) and (word == "0" or levels.size):
        return None
    if np.any(levels == 0):
        return None
    shades = np.count_nonzero(np.isin(levels, (183, 216, 243)))
    # A printed zero cannot prefix another digit. A lone grey art
    # pixel still needs independent, calibrated tail agreement below.
    if shades and not (word == "0" and tails and shades == 1):
        return None
    saturation = np.ptp(tile[58:91, left+7:left+61], axis=2).mean()
    if (word == "0") != (saturation <= 16):
        return None
    if tails:
        # The independent 16px suffix proof covers 12 reduced columns.
        # Require the saved art to cover the rest with six columns of
        # overlap. Keep both existing correlation tests.
        available = 50 - round(.75 * (end - 1))
        return _tail_match(strip, tails, available, 6, word)
    return int(word), 1.0


def _aligned_stems(bars, ink, suspect):
    """Require exact pitch and baseline. Only the antialiased cap may vary."""
    x0, y0, _, h0 = bars[0]
    bottom = y0 + h0
    for i, (x, y, _, h) in enumerate(bars):
        if x != x0 + 6 * i or y + h != bottom:
            return False
    if all(y == y0 for _, y, _, _ in bars):
        return True
    # The threshold may include one pixel of a two-pixel cap or
    # neither. Require the whole cap at the existing bright threshold
    # and at least 13 uninterrupted white rows below on every stem.
    top = min(y for _, y, _, _ in bars)
    for x, y, w, _ in bars:
        if (w != 2 or y > top + 1
                or not suspect[top, x:x+w].all()
                or ink[top, x:x+w].all()
                or not ink[top+1:bottom, x:x+w].all()):
            return False
    return True


def currency(name, score, tile, left, sprite):
    """The art is shared across tiers, including grey zero-count icons."""
    if name not in FAMILIES:
        return name, score
    # Relative to a 68px square. A valid III or II has full-height
    # strokes on a six-pixel pitch. One stem or a fragment is uncertain.
    area = tile[33:101, left : left + 68]
    if area.shape[:2] != (68, 68):
        return None, 0.0
    corner = area[42:62, 45:65]
    ink = cv.inRange(corner, (250,) * 3, (255,) * 3)
    suspect = cv.inRange(corner, (218,) * 3, (255,) * 3)
    bars = []
    for x, y, w, h, n in cv.connectedComponentsWithStats(ink)[2][1:]:
        if h < 6:
            continue
        if not (2 <= w <= 3 and 13 <= h <= 15 and 1 <= y <= 5 and n >= 0.88 * w * h):
            return None, 0.0
        bars.append((int(x), int(y), int(w), int(h)))
    bars.sort()
    if bars and (
        len(bars) not in (2, 3)
        or not 14 <= bars[-1][0] <= 16
        or not _aligned_stems(bars, ink, suspect)
    ):
        return None, 0.0
    # Verify exposed base art where a hidden higher tier could have been.
    if len(bars) < 3:
        stop = bars[0][0] - 1 if bars else 16
        gray = cv.cvtColor(area, cv.COLOR_BGR2GRAY)
        _, fit, _, (dx, dy) = cv.minMaxLoc(
            cv.matchTemplate(gray, sprite, cv.TM_CCOEFF_NORMED)
        )
        if fit < 0.62 or abs(dx - 7) > 2 or abs(dy - 24) > 2:
            return None, 0.0
        width = min(53, 45 + stop - dx)
        ref = sprite[22:35, 40:width]
        patch = gray[dy + 22 : dy + 35, dx + 40 : dx + width]
        # A flat cover across an entire stem cannot certify its absence.
        if any(gray[45:59, x : x + 3].std() < 4 for x in ([48] if bars else [48, 54])):
            return None, 0.0
        # A bright streak in desaturated art can resemble a damaged mark.
        # Require the exposed art itself to account for it.
        threshold = (
            0.97 if np.count_nonzero(suspect[:, :stop], axis=0).max() >= 6 else 0.41
        )
        if (
            width < 45
            or ref.std() < 5
            or patch.std() < 5
            or _corr(patch, ref) < threshold
        ):
            return None, 0.0
    if not bars:
        return name, score
    return next((s for s, v in TIERS.items() if v == (name, len(bars))), None), score


def reduced_tier_suspect(card, left):
    """At recording resolution a thin or merged Roman mark is not proof of base."""
    # Both a partial stroke and a complete mark require native validation.
    corner = card[58:69, left + 36 : left + 49]
    return bool((corner.min(axis=2) > 178).sum(axis=0).max() >= 7)
