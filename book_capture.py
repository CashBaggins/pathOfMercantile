"""Check the exact centered exchange frame going to OCR. No screen or input access."""
from functools import lru_cache
from pathlib import Path
import re

import cv2
import numpy as np

import exchange_labels as labels


# Same primary-client calibration as exchange_labels and the desktop navigator.
BOOK = (1163, 208, 1433, 728)
SLOTS = {labels.WANT: 858, labels.HAVE: 1524}


class Unverified(ValueError):
    """No publishable evidence in this frame."""


def _letter_bounds(gray):
    # White text, excluding the gray favourite star and the stone background.
    _, pixels, stats, _ = cv2.connectedComponentsWithStats((gray > 206).astype(np.uint8))
    # Ignore isolated highlights and horizontal cell rules behind tall names.
    letters = (stats[:, cv2.CC_STAT_HEIGHT] >= 4) & (stats[:, cv2.CC_STAT_AREA] >= 5)
    letters[0] = False
    return cv2.boundingRect(letters[pixels].astype(np.uint8))


def _ink(gray):
    x, y, w, h = _letter_bounds(gray)
    if not w or not h:
        return None
    return labels.lettering(gray[y:y+h, x:x+w])


def _row_bounds(name, gray):
    # Original full-resolution picker cells have differing icon margins.
    left = 30 if name in ("Perfect Exalted Orb", "Omen of Homogenising Exaltation") else 25
    margin = 1 if gray.shape[0] > 65 else 3
    # Wide references extend into the favourite gutter and the right hover
    # rule. Keep the lettering lane (including any tier or suffix) only.
    lane = gray[margin:-margin, left:-2][:, :labels.NAME_LANE]
    x, y, w, h = _letter_bounds(lane)
    return left + x, margin + y, w, h


def _row_ink(name, gray):
    x, y, w, h = _row_bounds(name, gray)
    if not w or not h:
        return None, None
    return labels.lettering(gray[y:y+h, x:x+w]), x


@lru_cache(maxsize=64)
def _native_cell(name, path):
    slug = re.sub("[^a-z0-9_]", "", name.lower().replace(" ", "_"))
    if Path(path).name != f"currency_{slug}.png":
        raise ValueError(f"Selector file does not match {name}")
    gray = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if gray is None:
        raise ValueError(f"Missing selector for {name}")
    x, y, w, h = _row_bounds(name, gray)
    if w * h < 200:
        raise ValueError(f"Invalid selector for {name}")
    return labels.lettering(gray[y:y+h, x:x+w]), x, y, gray.shape[1], gray.shape[0]


def _native(name, path):
    return _native_cell(name, path)[0]


def _same_name(sample, target):
    # A whole-cell match alone can survive losing several letters.
    return (sample is not None and sample.shape == target.shape
            and cv2.matchTemplate(sample, target, cv2.TM_CCORR_NORMED)[0, 0] >= .96
            and labels._local_agreement(sample, target))


def native_row(frame, location, name, path):
    """Return the observed first text pixel's screen x for an exact name."""
    x, y, w, h = location
    gray = np.asarray(frame.crop((x, y, x+w, y+h)).convert("L"))
    mask, start = _row_ink(name, gray)
    return x + start if _same_name(mask, _native(name, path)) else None


def locate_native_name(frame, name, path, region):
    """Recover a filtered row when the icon or background spoils the cell score."""
    target, dx, dy, width, height = _native_cell(name, path)
    left, top, w, h = region
    margin = 1 if height > 65 else 3
    for column in labels.COLUMNS:
        # Same first-stroke bounds as the native click geometry. Correlation
        # proposes an origin only. Require the entire lane, including any
        # extra prefix, suffix or second line, as well as the original cell.
        x = column * 4 // 3 - 1
        gray = np.asarray(frame.crop((x, top, x + labels.NAME_LANE, top+h)).convert("L"))
        band = labels.lettering(gray[:, :target.shape[1] + 9])
        scores = cv2.matchTemplate(band, target, cv2.TM_CCORR_NORMED)
        for sy, sx in np.argwhere(scores >= .96):
            start, row = x + int(sx), int(sy) - dy
            if not (left <= start-dx <= left+w-width and 0 <= row <= h-height):
                continue
            location = (start-dx, top+row, width, height)
            if (_same_name(_ink(gray[row+margin:row+height-margin]), target)
                    and native_row(frame, location, name, path) == start):
                return location
    return None


def selected(frame, side, name, path):
    if labels.is_label(path):
        return labels.selected(frame, labels.reference(name, path), side)
    target = _native(name, path)
    x = SLOTS[side]
    top, bottom = (285, 356) if target.shape[0] > 50 else (297, 346)
    sample = _ink(np.asarray(frame.crop((x, top, x+212, bottom)).convert("L")))
    return _same_name(sample, target)


@lru_cache(maxsize=2)
def _header(filename):
    source = cv2.imread(str(Path(__file__).with_name("templates") / filename), cv2.IMREAD_GRAYSCALE)
    if source is None:
        raise ValueError(f"Missing book reference {filename}")
    return source


def _heading(gray, filename, offset, top):
    # Both the title and Ratio / Stock columns must be present at their own
    # registered positions. Ignore the corner button and allow pixel rounding.
    ref = _header(filename)
    for start, end in ((top, top + 28), (top + 34, top + 62)):
        sample = gray[offset+start-2:offset+end+3, 16:249]
        target = ref[start:end, 18:246]
        if cv2.matchTemplate(sample, target, cv2.TM_CCOEFF_NORMED).max() < .80:
            raise Unverified(f"Missing or incomplete {filename.split('.')[0].replace('_', ' ')} header")


def _quote_row(fields):
    return all((part > 210).sum() >= 12 and part.min() < 38 for part in fields)


def _depth(gray, start):
    """Check paired fields and continuous paper, without guessing any digits."""
    count = 0
    for i in range(6):
        y = start + round(30.7 * i)
        row = gray[y-10:y+10, 4:246]
        fields = (row[:, :130], row[:, 132:])
        if _quote_row(fields):
            if count != i:
                raise Unverified("Gap in visible depth")
            count += 1
        elif not (row.min() >= 38 and row.max() <= 205
                  and all(np.std(np.diff(part.astype(np.float32), axis=1)) > 1 for part in fields)):
            raise Unverified("Obscured or incomplete depth")
    return min(count, 5)  # sixth stripe is summary stock


def inspect(image):
    """Return visible levels on each side. Zero requires positive panel evidence."""
    if image.size != (270, 520):
        raise Unverified("Unexpected book size")
    gray = np.asarray(image.convert("L"))
    _heading(gray, "available_trades.png", 0, 14)
    _heading(gray, "competing_trades.png", 270, 7)
    return _depth(gray, 94), _depth(gray, 355)


def verify_pair(frame, have, want, references):
    if frame.size != (2560, 1440):
        raise Unverified("Unexpected exchange resolution")
    for side, name in ((labels.HAVE, have), (labels.WANT, want)):
        path = references.get(name)
        if not path or not selected(frame, side, name, path):
            raise Unverified(f"Cannot verify {side} as {name}")


def _competing_only(frame, gray, region):
    """An upper Competing card is evidence of one side only. Never infer book depth.

    The normal lower card cannot reach this band. Keep just the heading and
    first paired row for review. The caller requires a second matching view
    before archiving the lot outside the OCR queue.
    """
    ref = _header("competing_trades.png")[7:69, 18:246]
    scores = cv2.matchTemplate(gray, ref, cv2.TM_CCOEFF_NORMED)
    _, score, _, (dx, dy) = cv2.minMaxLoc(scores)
    if score < .80:
        raise Unverified("Cannot locate the expanded Available Trades panel")
    ys, xs = np.nonzero(scores >= .80)
    if np.any(abs(xs-dx) > 2) or np.any(abs(ys-dy) > 2):
        raise Unverified("Ambiguous Competing Trades position")
    x, y = region[0] + dx - 18, region[1] + dy - 7
    image = frame.crop((x, y, x+270, y+104))
    card = np.asarray(image.convert("L"))
    _heading(card, "competing_trades.png", 0, 7)
    if not _quote_row((card[75:95, 4:134], card[75:95, 136:250])):
        raise Unverified("Incomplete leading Competing Trades row")
    return image, ()


def verified(frame, have, want, references):
    verify_pair(frame, have, want, references)
    # The expanded tooltip can move below Market Ratio. Locate it between
    # the two confirmed slots on this very frame, never on a later grab.
    region = (1090, 194, 1500, 398)
    gray = np.asarray(frame.crop(region).convert("L"))
    ref = _header("available_trades.png")[14:76, 18:246]
    scores = cv2.matchTemplate(gray, ref, cv2.TM_CCOEFF_NORMED)
    _, score, _, (dx, dy) = cv2.minMaxLoc(scores)
    if score < .80:
        return _competing_only(frame, gray, region)
    ys, xs = np.nonzero(scores >= .80)
    if np.any(abs(xs-dx) > 2) or np.any(abs(ys-dy) > 2):
        raise Unverified("Ambiguous Available Trades position")
    x, y = region[0] + dx - 18, region[1] + dy - 14
    # Preserve the calibrated OCR origin for single-pixel rounding.
    if abs(x-BOOK[0]) <= 1 and abs(y-BOOK[1]) <= 1:
        x, y = BOOK[:2]
    image = frame.crop((x, y, x+270, y+520))
    return image, inspect(image)
