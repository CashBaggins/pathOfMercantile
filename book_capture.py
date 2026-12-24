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


def _ink(gray):
    # White text, excluding the gray favourite star and the stone background.
    _, pixels, stats, _ = cv2.connectedComponentsWithStats((gray > 206).astype(np.uint8))
    # Ignore isolated highlights and horizontal cell rules behind tall names.
    letters = (stats[:, cv2.CC_STAT_HEIGHT] >= 4) & (stats[:, cv2.CC_STAT_AREA] >= 5)
    letters[0] = False
    x, y, w, h = cv2.boundingRect(letters[pixels].astype(np.uint8))
    if not w or not h:
        return None
    return labels.lettering(gray[y:y+h, x:x+w])


@lru_cache(maxsize=64)
def _native(name, path):
    slug = re.sub("[^a-z0-9_]", "", name.lower().replace(" ", "_"))
    if Path(path).name != f"currency_{slug}.png":
        raise ValueError(f"Selector file does not match {name}")
    gray = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if gray is None:
        raise ValueError(f"Missing selector for {name}")
    # Original full-resolution picker cells have differing icon margins.
    left = 30 if name in ("Perfect Exalted Orb", "Omen of Homogenising Exaltation") else 25
    margin = 1 if gray.shape[0] > 65 else 3
    target = _ink(gray[margin:-margin, left:-2])
    if target is None or target.size < 200:
        raise ValueError(f"Invalid selector for {name}")
    return target


def selected(frame, side, name, path):
    if labels.is_label(path):
        return labels.selected(frame, labels.reference(name, path), side)
    target = _native(name, path)
    x = SLOTS[side]
    top, bottom = (285, 356) if target.shape[0] > 50 else (297, 346)
    sample = _ink(np.asarray(frame.crop((x, top, x+212, bottom)).convert("L")))
    # The whole name must agree. Never accept a substring of a different tier.
    if sample is None or sample.shape != target.shape:
        return False
    return (cv2.matchTemplate(sample, target, cv2.TM_CCORR_NORMED)[0, 0] >= .96
            and labels._local_agreement(sample, target))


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


def _depth(gray, start):
    """Check paired fields and continuous paper, without guessing any digits."""
    count = 0
    for i in range(6):
        y = start + round(30.7 * i)
        row = gray[y-10:y+10, 4:246]
        fields = (row[:, :130], row[:, 132:])
        if all((part > 210).sum() >= 12 and part.min() < 38 for part in fields):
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


def verified(frame, have, want, references):
    verify_pair(frame, have, want, references)
    image = frame.crop(BOOK)
    return image, inspect(image)
