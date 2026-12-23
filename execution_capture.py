"""Pixel sampler shared by the foreground-guarded merchant worker and offline replay.

No window access here. poll accepts its capture callback. Never run on the gold thread.
"""
from datetime import datetime, timezone
import hashlib
import queue
import time

import cv2
import numpy as np

import activity_reader as ar


def layout(frame, *, region=False):
    """Validate the exchange title again in the same pixels as the order rows."""
    a = np.asarray(frame)
    sizes = ((1080, 1920), (1440, 2560)) if not region else ((1080, 1472),)
    if a.ndim != 3 or a.shape[2] not in (3, 4) or a.shape[:2] not in sizes:
        return None
    scale = 4 / 3 if region else a.shape[0] / 1080
    x, y, w, h = ar.TITLES["exchange"]
    if region:
        x, y = x - 240, y - 111
    scores = []
    for offset in (0, *ar.EXCHANGE_CENTER):
        patch = a[
            round(y * scale) : round((y + h) * scale),
            round((x + offset) * scale) : round((x + offset + w) * scale),
        ]
        gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        gray = cv2.resize(gray, (w, h), interpolation=cv2.INTER_AREA)
        half = cv2.resize(gray, (w // 2, h // 2), interpolation=cv2.INTER_AREA)
        scores.append((ar.match(half, ar.signatures()["exchange"]), offset))
    # Compare two physical layouts. Neighbouring centered alignments
    # compete only for the exact origin of that same panel.
    (best, offset), (second, _) = sorted((scores[0],max(scores[1:])), reverse=True)
    if best >= 0.83 and best - second >= 0.14:
        return offset
    return None


def crops(frame, *, region=False):
    """Keep only the editor / depth and visible order grid. Preserve native digits."""
    frame = np.asarray(frame)
    offset = layout(frame, region=region)
    if offset is None:
        return None
    scale = 4 / 3 if region else frame.shape[0] / 1080
    # The hover book overlaps both the editor and the cards. Do not stitch
    # successive frames, or read through a tooltip.
    x0, x1 = [round((x + offset) * scale) for x in (244, 1002)]
    y0, y1 = [round(y * scale) for y in (156, 920)]
    dx, dy = (320, 148) if region else (0, 0)
    pixels = frame[y0 - dy : y1 - dy, x0 - dx : x1 - dx, :3].copy()
    return dict(
        layout="centered" if offset else "inventory",
        pixels=pixels,
        xywh=[x0, y0, x1 - x0, y1 - y0],
        digest=hashlib.sha256(pixels).hexdigest(),
    )


class Sampler:
    """Bounded sink, one producer. Loss or obstruction interrupts continuity."""

    def __init__(self, *, capacity=3, interval=0.5, heartbeat=10):
        if capacity < 1 or interval <= 0 or heartbeat < interval:
            raise ValueError("Invalid sampler limits")
        self.out = queue.Queue(maxsize=capacity)
        self.interval, self.heartbeat = interval, heartbeat
        self.next_at = self.sent = 0
        self.last_digest = self.gap = self.last_tick = None
        self.clock = time.time

    def _gap(self, at, why):
        self.last_digest = None
        if not self.gap:
            self.gap = dict(start=at, reason=why, drops=0)
        if why == "queue_full":
            self.gap["drops"] += 1

    def poll(self, t, eligible, panel, capture):
        # Match merchant_capture.runtime's poll signature. t is monotonic,
        # timestamps for the journal must come from the wall clock.
        at = datetime.fromtimestamp(self.clock(), timezone.utc).isoformat(timespec="microseconds")
        if not eligible or panel != "exchange":
            if self.last_tick is not None:
                self._gap(at, "away" if not eligible else "panel_closed")
            return
        if t < self.next_at:
            return
        if self.last_tick is not None and t - self.last_tick[0] > max(2, 3 * self.interval):
            self._gap(self.last_tick[1], "sampling_gap")
        self.last_tick = (t, at)
        self.next_at = t + self.interval
        if self.out.full():
            self._gap(at, "queue_full")
            return
        try:
            # Reuse the child's foreground, process, origin and occlusion
            # checks. Never write a full frame or enqueue a view of one.
            frame = capture(320, 148, 1472, 1080)
            if frame is None or np.asarray(frame).shape[:2] != (1080, 1472):
                self._gap(at, "covered")
                return
            sample = crops(frame, region=True)
            if sample is None:
                self._gap(at, "unverified_layout")
                return
            if sample["digest"] == self.last_digest and t - self.sent < self.heartbeat:
                return
            gap = dict(self.gap, stop=at) if self.gap else None
            self.out.put_nowait(dict(sample, at=at, gap=gap))
            self.sent, self.last_digest, self.gap = t, sample["digest"], None
        except queue.Full:
            self._gap(at, "queue_full")
        except Exception:
            self._gap(at, "capture_failed")

    def close_gap(self):
        """Return a final unobserved interval if the exchange never reopened."""
        if self.gap:
            return dict(self.gap, stop=datetime.fromtimestamp(self.clock(), timezone.utc).isoformat())
