"""Opportunistic shape evidence on a play-motion sample. Never infers pickup."""
from datetime import datetime, timezone
import time

import cv2
import numpy as np

from capture_evidence import Evidence


def cue(field):
    # Reuse the centre play sample. A long flat light stripe can trigger
    # at most one narrow guarded follow-up, even when a label is moving.
    bgr = np.frombuffer(field.bgra, np.uint8).reshape(400, 480, 4)
    white = cv2.inRange(bgr[::4, ::4], (224, 224, 224, 0), (255, 255, 255, 255))
    rails = cv2.erode(white, np.ones((2, 18), np.uint8))
    hits = np.flatnonzero(rails.any(axis=1))
    return 320 + int(hits[0])*4 if hits.size else None


def glyphs(bgra):
    # Require an enclosed, complete, label-sized white rectangle around
    # distinct red-letter components. Discard colour, surroundings and
    # title, tooltip and pointer fragments instead of storing the strip.
    white = cv2.inRange(bgra, (209, 209, 209, 0), (255, 255, 255, 255))
    shapes, _ = cv2.findContours(white, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for shape in shapes:
        x, y, w, h = cv2.boundingRect(shape)
        if (not 120 <= w <= 590 or not 41 <= h <= 59 or
                x <= 2 or y <= 2 or x+w >= bgra.shape[1]-2 or y+h >= bgra.shape[0]-2):
            continue
        tile = bgra[y:y+h, x:x+w]
        coverage = white[y:y+h, x:x+w]
        if (np.mean(coverage) < 175 or np.mean(coverage[[3, -4]]) < 236 or
                np.mean(coverage[:, [2, -3]]) < 225):
            continue
        b, g, r, _ = cv2.split(tile)
        red = cv2.subtract(r, cv2.max(g, b))
        ink = red >= 95
        if (not .025 < ink.mean() < .25 or r[3:-3, 3:-3].min() < 100
                or ink[:5].any() or ink[-5:].any() or ink[:, [0, -1]].any()):
            continue
        ys, xs = np.where(ink)
        if (xs.min() > 18 or xs.max() < w-19 or np.ptp(ys) < 16
                or np.count_nonzero(np.diff(ink.any(axis=0))) < 10):
            continue
        mask = np.zeros((64, 600, 3), dtype=np.uint8)
        # The strong ink establishes the trigger. Include anti-aliased
        # edges in the private review copy. No character is classified.
        mask[:h, :w][red >= 52] = 255
        return x, y, mask


class Labels:
    def __init__(self, profile, session):
        self.writer = Evidence(profile, "labels", session)
        self.due = 0

    def observe(self, field, capture):
        now = time.monotonic()
        if field is None or now < self.due:
            return
        y = cue(field)
        if y is None:
            return
        self.due = now + 3
        stamp = datetime.now(timezone.utc).isoformat()
        strip = capture(560, y-72, 1440, 144)
        if strip is None:
            return
        result = glyphs(np.frombuffer(strip.bgra, np.uint8).reshape(144, 1440, 4))
        if result is not None:
            x0, y0, mask = result
            self.due = now + 12
            self.writer.record("label", (560+x0, y-72+y0), mask.tobytes, None, at=stamp)
            return stamp
