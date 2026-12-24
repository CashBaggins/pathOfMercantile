"""English 2560 x 1440 picker and selected-slot checks. No screen or input access.

Use the same 3/4 scale for native frames and reviewed 1080p recordings. Only
the lettering participates. Stack counts, item icons and tier badges are
outside the label. Absolute columns prevent a suffix from matching mid-row.
"""
from functools import lru_cache
from pathlib import Path
import re

import cv2
import numpy as np


HAVE = "currency_have_window"
WANT = "currency_want_window"
NAME_LANE = 220  # Client pixels between icon and favourite gutter.
# Geometry below is at the normalized resolution.
COLUMNS = (778, 1001, 1224)
TOP, BOTTOM = 171, 912
WIDTH, HEIGHT = 171, 37
SLOTS = {WANT: 643, HAVE: 1143}


def is_label(path):
    return Path(path).name.startswith("label_")


@lru_cache(maxsize=512)
def reference(name, path):
    slug = re.sub("[^a-z0-9_]", "", name.lower().replace(" ", "_"))
    if Path(path).name != f"label_{slug}.png":
        raise ValueError(f"Selector file does not match {name}")
    target = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if target is None or target.shape != (HEIGHT, WIDTH) or (target > 140).sum() < 80:
        raise ValueError(f"Invalid exchange label for {name}")
    return target


def _crop(frame, rect):
    if frame.size != (2560, 1440):
        raise ValueError("Unexpected exchange resolution")
    # Boundaries divide by three so resampling has the same phase everywhere.
    image = frame.crop(tuple(v * 4 // 3 for v in rect))
    return cv2.resize(np.asarray(image.convert("RGB")), None, fx=.75, fy=.75,
                      interpolation=cv2.INTER_AREA)


def picker_side(frame):
    # The centered I Have heading is orange and I Want is yellow.
    return heading_side(_crop(frame, (915, 99, 999, 123)))


def heading_side(rgb):
    """Color cue for a picker. Only the navigator can authorize a selection."""
    red, green, blue = cv2.split(rgb.astype(np.int16))
    ink = (red > 205) & (red - blue > 75)
    if 150 <= ink.sum() <= 550:
        orange = np.mean((red - green)[ink] > 25)
        if orange > .9:
            return HAVE
        if orange < .1:
            return WANT
    return None


def picker_hint(bgra, centered):
    """Cheap hint in the existing native activity probe, relative to (240,48)."""
    x = 915 if centered else 582
    left = (x - 240) * 4 // 3
    patch = bgra[68:100, left:left + 112]
    if patch.shape != (32, 112, 4):
        return None
    rgb = cv2.cvtColor(cv2.resize(patch, (84, 24), interpolation=cv2.INTER_AREA),
                       cv2.COLOR_BGRA2RGB)
    if heading_side(rgb):
        return "centered" if centered else "inventory"
    return None


def lettering(gray):
    return np.clip((gray.astype(np.float32) - 135) * 2.4, 0, 255).astype(np.uint8)


def columns(frame):
    lefts = [(x - 1) // 3 * 3 for x in COLUMNS]
    return [cv2.cvtColor(_crop(frame, (left, TOP, left + 177, BOTTOM)), cv2.COLOR_RGB2GRAY)
            for left in lefts]


def _blur(mask):
    return cv2.GaussianBlur(mask, (5, 5), .75, borderType=cv2.BORDER_CONSTANT)


def _explained(a, b):
    # A long shared prefix can dominate correlation. Require local agreement
    # in both directions, allowing one pixel for antialiasing and resampling.
    extra = (a > 140) & (cv2.dilate(b, None) < 48)
    return not extra.any() or (extra.sum() <= 8 and cv2.boxFilter(
        extra.astype(np.uint8), -1, (13, 13), normalize=False).max() <= 3)


def _local_agreement(sample, target):
    # Resampling can spread a bright stem into the one-pixel allowance of
    # a different letter. A long identical first line can then hide a wrong
    # second line (Ancient Liquid Disgust vs Despair). Bound the squared
    # difference in every glyph-sized patch to eight full-contrast pixels.
    delta = cv2.absdiff(_blur(sample), _blur(target)).astype(np.float32) / 255
    energy = cv2.boxFilter(delta * delta, -1, (13, 13), normalize=False,
                           borderType=cv2.BORDER_CONSTANT)
    return energy.max() <= 8


def matches(band, target):
    """Return only complete rows, even if Popular repeats a currency."""
    scores = cv2.matchTemplate(_blur(band), _blur(target), cv2.TM_CCORR_NORMED)
    for y in np.flatnonzero(scores.max(axis=1) >= .916):
        x = int(scores[y].argmax())
        sample = band[y:y + HEIGHT, x:x + WIDTH]
        if (_explained(target, sample) and _explained(sample, target)
                and _local_agreement(sample, target)):
            yield int(y)


def locate(frame, target, side, *, previous=None):
    if side not in SLOTS or picker_side(frame) != side:
        return None
    return _row(frame, target, previous)


def _row(frame, target, previous):
    for x, band in zip(COLUMNS, columns(frame)):
        for y in matches(lettering(band), target):
            # A visible top rule distinguishes an actual cell from a tooltip
            # or a clipped row. Never accept the middle of a taller label.
            if y < 1 or np.median(band[max(0, y-2):y, 4:-4], axis=1).max() < 125:
                continue
            point = ((x + WIDTH // 2) * 4 // 3, (TOP + y + HEIGHT // 2) * 4 // 3)
            if previous is None or (point[0] == previous[0] and abs(point[1]-previous[1]) <= 2):
                return point
    return None


def _shaded_text(ref, live, ink):
    # The tooltip transmits about a quarter of the underlying colours.
    # Compare the letters separately from the background. A dark rectangle
    # at the right brightness is not evidence of a visible control.
    if ink.sum() < 40 or ink.all():
        return False
    match = np.max(np.abs(live - ref * .25), axis=2) <= 13
    red = live[:, :, 0]
    return (match.mean() >= .70 and match[ink].mean() >= .70
            and np.median(red[ink]) - np.median(red[~ink]) >= 15)


def same_heading(before, frame, side):
    if side not in SLOTS or picker_side(before) != side:
        return False
    region = (915, 99, 999, 123)
    ref, live = (_crop(f, region).astype(np.float32) for f in (before, frame))
    ink = (ref[:, :, 0] > 205) & (ref[:, :, 0] - ref[:, :, 2] > 75)
    current = picker_side(frame)
    if current is not None:
        # A fragment can still have enough colour to indicate a side.
        return current == side and (np.max(abs(live - ref), axis=2)[ink] <= 24).mean() >= .9
    if not _shaded_text(ref, live, ink):
        return False
    # Even with similar brightness the orange Have and yellow Want inks
    # must remain distinguishable. Leave a dead band for uncertain colour.
    hue = np.median((live[:, :, 0] - live[:, :, 1])[ink])
    return bool(hue >= 8 if side == HAVE else hue <= 4)


def shaded_all(before, frame, highlight):
    """Verify both the lettering and the selected parchment through a tooltip."""
    x, y, w, h = highlight
    rect = (x, y, x + w, y + h)
    original, live = (np.asarray(f.crop(rect).convert("L"), dtype=np.float32)
                      for f in (before, frame))
    if not 140 <= np.median(original) <= 185:
        return False
    if np.mean(np.abs(live - original * .25) <= 6) < .90:
        return False
    if (original.std() < 4 or live.std() < 1
            or cv2.matchTemplate(live, original, cv2.TM_CCOEFF_NORMED)[0, 0] < .55):
        return False
    ref, word = (_crop(f, (534, 157, 564, 175)).astype(np.float32) for f in (before, frame))
    return (_shaded_text(ref, word, ref.min(axis=2) > 204)
            and cv2.matchTemplate(word, ref, cv2.TM_CCOEFF_NORMED)[0, 0] >= .8)


def stationary(before, after, column, center_y, half_height):
    """Detect displacement or covering of a previously identified result.

    Compare the same interior pixels, never locate a second result on hover.
    Exclude the cursor, favourite control, outer rules and icon glow. Check
    both added and missing strokes so a shared prefix cannot hide a change.
    """
    box = (column, center_y - half_height, column + NAME_LANE, center_y + half_height)
    old, new = (lettering(np.asarray(frame.crop(box).convert("L"))) for frame in (before, after))
    return (_explained(old, new) and _explained(new, old)
            and _local_agreement(old, new))


def selected(frame, target, side):
    """Re-read the actual selected field independently of the search results."""
    x = SLOTS[side]
    left = (x - 1) // 3 * 3
    gray = cv2.cvtColor(_crop(frame, (left, 219, left + 177, 261)), cv2.COLOR_RGB2GRAY)
    band = lettering(gray)
    return next(matches(band, target), None) is not None
