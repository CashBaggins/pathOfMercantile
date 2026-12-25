"""Supplementary *points* from the recorder. No bag, wallet or attribution API.

The coin poll is earlier and more frequent than the paired reader. Catch the
opening and brief changes, then stand down while the ordinary feed is useful.
Only the recorder thread may call capture. The decoder uses private copies.
"""
from datetime import datetime, timezone
import os
from queue import Empty, Full, Queue
from threading import Thread
import time
from uuid import uuid4

import cv2
import numpy as np
from PIL import Image

from capture_evidence import Evidence
import currency_tab as ct
from inventory_evidence import Reader, _coverage
from loot_labels import Labels
from wallet_reader import BOX, has_wallet_icon


def _rgb(shot, width, height):
    if shot is None:
        return None
    raw = shot.rgb
    if len(raw) != width * height * 3:
        return None
    return np.frombuffer(raw, np.uint8).reshape(height, width, 3)


def _anchor(capture, reader, index):
    x, y, r, b = ct.ANCHORS[index]
    patch = _rgb(capture(x, y, r-x, b-y), r-x, b-y)
    return patch is not None and reader.matches(patch, index)


def _clear_rows(clear):
    # The wallet checks the entire panel. Here the unit of exclusion for
    # external windows is a whole row. Sample each column as well as edges.
    return tuple(all(clear(x+dx, y+dy) for x, y in ct.BAG[i:i+12]
                     for dx, dy in ((0, 0), (34, 34), (67, 67)))
                 for i in range(0, 60, 12))


def _pointer(points):
    xs, ys = zip(*points)
    def intersects(x, y, pad):
        return (x <= max(xs)+pad and x+68 >= min(xs)-pad and
                y <= max(ys)+pad and y+68 >= min(ys)-pad)
    # Never publish a number beneath the pointer. Keep near hits in an
    # explicitly separate candidate list, even if every digit reads cleanly.
    return "".join("c" if intersects(x, y, 32) else "!" if intersects(x, y, 180)
                   else " " for x, y in ct.BAG)


def guarded_frame(capture, cursor, clear, reader):
    """Coin already validated this tick. Recheck after one contiguous grab.

    Do not join rows sampled at different times. Prefer a large clear run to
    retrying different rectangles. The old top border is optional here.
    """
    start = time.monotonic()
    if not (_anchor(capture, reader, 3) or _anchor(capture, reader, 4)):
        return "heading and rim unavailable"
    before = cursor()
    rows = _clear_rows(clear)
    runs = [(end-i, i) for i in range(5) for end in range(i+1, 6) if all(rows[i:end])]
    if not runs:
        return "covered"
    length, i = max(runs)
    x, y = ct.BAG[i*12]
    r, b = ct.BAG[(i+length)*12-1]
    width, height = r+68-x, b+68-y
    stamp = time.time()
    shot = capture(x, y, width, height)
    if shot is None:
        return "grid guard"
    again = _clear_rows(clear)
    after = cursor()
    coin = capture(*BOX)
    if (not all(again[i:i+length]) or coin is None or
            not has_wallet_icon(Image.frombytes("RGB", BOX[2:], coin.rgb))):
        return "panel changed"
    if time.monotonic()-start > .100:
        return "slow capture"
    # Queue a detached BGRA frame, avoiding MSS's Python RGB conversion
    # on the recorder. An MSS ScreenShot owns the pixels of a single grab.
    pixels = np.asarray(shot)
    if pixels.shape != (height, width, 4) or pixels.dtype != np.uint8:
        return "shape"
    return stamp, x, y, pixels, _pointer((before, after))


class Decoder:
    """Native recognizer and exact-tile reuse, owned by one worker."""

    def __init__(self, reader, evidence=None):
        self.reader = reader
        self.evidence = evidence
        self.cache = {}
        self.last = None
        self.sent = 0
        self.same = self.snapshot = None

    def invalidate(self):
        # A dropped delivery or failed decode cannot stand in for a sample.
        self.same = self.last = None

    def _read(self, tile, pos):
        # A stack count requires a first stroke at x<=11. On gear without
        # even a plausible prefix, spend a bounded search on strong body
        # evidence only. This gate can only abstain. It can never choose a
        # winner, suppress a rival or certify a vacancy.
        if (tile[4:64, 4:64].max() >= 136 and
                not any(x <= 11 and y > 0 for x, y, _ in ct.ink_regions(tile))):
            region = tile[20:67, 2:67]
            # Prefer leaving a covered stack unknown to scanning the
            # catalogue for each interior cell of a large piece of gear.
            if next(self.reader.index.possible(region), (None, 0))[1] < .93:
                return None, None, None, None
        return self.reader.read_slot(tile, pos, None, bag=True)

    def decode(self, meta, frame):
        stamp, x0, y0, pixels, pointers = frame
        # Compare only after all guards. One detached, exact snapshot, never a
        # perceptual hash. A cursor movement or a newly available row matters
        # even if the game pixels did not change. Never defer a heartbeat.
        scope = (meta["opening"], meta.get("generation"), meta["panel"])
        view = (scope, x0, y0, pixels.shape, pointers)
        if (self.same == view and 0 <= stamp-self.sent < 3
                and cv2.norm(self.snapshot, pixels, cv2.NORM_INF) == 0):
            return None
        rgb = cv2.cvtColor(pixels, cv2.COLOR_BGRA2RGB)
        utc = datetime.fromtimestamp(stamp, timezone.utc).isoformat()
        rows, available = [], {}
        mask = list(pointers)
        for i, pos in enumerate(ct.BAG):
            x, y = pos[0]-x0, pos[1]-y0
            result = (None, None, "obscured", None)
            if y < 0 or y+68 > pixels.shape[0]:
                mask[i] = "-"
            elif mask[i] != "c":
                tile = rgb[y:y+68, x:x+68]
                prior = self.cache.get(i)
                if prior is None or not np.array_equal(prior[0], tile):
                    tile = tile.copy()
                    result = self._read(tile, pos)
                    self.cache[i] = tile, result
                else:
                    tile, result = prior
                available[i] = tile
            rows.append((pos, result))
        data = _coverage(self.reader, rows, None)
        near = []
        items = []
        for item in data["items"]:
            i = item[0]
            if pointers[i] == "!":
                near.append(item)
            else:
                items.append(item)
        for i, code in enumerate(data["mask"]):
            if mask[i] == " ":
                mask[i] = code
        data.update(mask="".join(mask), items=items, candidates=near)
        # Bound unexplained texture churn (e.g. a tooltip over equipment).
        # Do not emit raw pixels or unstable texture hashes into the trace.
        data.pop("art")
        signature = scope, data
        if self.snapshot is None or self.snapshot.shape != pixels.shape:
            self.snapshot = np.empty_like(pixels)
        np.copyto(self.snapshot, pixels)
        self.same = view
        if self.last == signature and 0 <= stamp-self.sent < 3:
            return None
        self.last, self.sent = signature, stamp
        point = dict(meta, utc=utc, **data)
        if self.evidence is not None:
            for i, name, qty, score in sorted(items + near, key=lambda it: it[2] is not None):
                if score >= .89:
                    # Guarded, individually identified cells only. This ring
                    # is independent of the wallet and quantity study.
                    self.evidence.record("inventory", ct.BAG[i], available[i].tobytes,
                                         qty, at=utc, item=name, match=score,
                                         reason="near cursor" if mask[i] == "!" else
                                         "quantity" if qty is None else None)
        return point


class Probe:
    """One optional worker, no independent screen source or polling loop."""

    def __init__(self, profile, session):
        self.reader = Reader()
        self.evidence = Evidence(profile, "inventory", session)
        self.labels = Labels(profile, session)
        self.decoder = Decoder(self.reader, self.evidence)
        self.pending, self.done = Queue(2), Queue(8)
        self.worker = None
        self.opening = self.last_gap = self.key = None
        self.generation = self.serial = 0
        self.started = self.next = self.fed = 0.
        self.closed = self.audit = False
        self.lost = self.errors = 0
        self.reported = 0

    def _run(self):
        while True:
            try:
                packet = self.pending.get(timeout=.5)
            except Empty:
                if self.closed:
                    return
                continue
            try:
                if packet is None:
                    return
                meta, frame = packet
                # An overflow gap is reported before draining queued points.
                # Fence later deliveries from any pre-loss points still in flight.
                if self.lost:
                    meta["loss_epoch"] = self.lost
                try:
                    point = self.decoder.decode(meta, frame)
                except Exception as exc:
                    self.decoder.invalidate()
                    self.errors += 1
                    point = dict(meta, gap="decoder "+type(exc).__name__,
                                 utc=datetime.fromtimestamp(frame[0], timezone.utc).isoformat())
                if point:
                    try:
                        self.done.put_nowait(point)
                    except Full:
                        self.decoder.invalidate()
                        self.lost += 1
            finally:
                self.pending.task_done()

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.worker:
            try:
                self.pending.put(None, timeout=.15)
            except Full:
                pass
            self.worker.join(timeout=.35)
        self.evidence.close()
        self.labels.writer.close()
        if self.errors or self.lost or not self.done.empty() or not self.pending.empty():
            print(f"Inventory probe errors {self.errors}, overflow {self.lost}, "
                  f"unpublished at stop {self.done.qsize()+self.pending.qsize()}", flush=True)

    def _drain(self, key, area, seed):
        results = []
        if self.lost != self.reported:
            results.append(dict(gap="result overflow", lost=self.lost-self.reported,
                                receipt=time.time()))
            self.reported = self.lost
        while True:
            try:
                point = self.done.get_nowait()
            except Empty:
                return results
            point["receipt"] = time.time()
            # Never project a receipt context onto an earlier observation.
            # A revision change (including a focus break) invalidates the hint.
            age = point["receipt"] - datetime.fromisoformat(point["utc"]).timestamp()
            if (point.pop("context") != key or key is None or not area
                    or (point["area"], point["seed"]) != (area, seed) or not 0 <= age <= 1.5):
                point["area"] = point["seed"] = None
            results.append(point)

    def _gap(self, results, reason):
        if self.last_gap != reason:
            self.generation += 1
            results.append(dict(gap=reason, opening=self.opening,
                                utc=datetime.now(timezone.utc).isoformat()))
        self.last_gap = reason

    def poll(self, key, area, seed, panel, visibility, points, capture, cursor, clear):
        results = self._drain(key, area, seed)
        try:
            self._poll(results, key, area, seed, panel, visibility, points, capture, cursor, clear)
        except Exception as exc:
            # A new grab failing must not discard work drained above.
            self._gap(results, "sample "+type(exc).__name__)
            self.next = time.monotonic()+.5
        return results

    def retain_next_poll(self):
        """An optional early look must not consume the scheduled opening check."""
        if self.opening:
            self.started = None

    def _poll(self, results, key, area, seed, panel, visibility, points, capture, cursor, clear):
        now = time.monotonic()
        for event in points:
            self.audit = event.get("gap") == "audit open"
            if (event.get("mask") and not event.get("cursor") and not event.get("held")
                    and not event.get("warning") and event.get("area") == area
                    and event.get("seed") == seed):
                self.fed = datetime.fromisoformat(event["utc"]).timestamp()
        if key is None or visibility not in ("visible", "unreadable") or self.audit:
            if self.opening:
                self._gap(results, "audit" if self.audit else
                          "hidden" if visibility == "hidden" else "interrupted")
            self.opening = None
            return
        if self.opening is None or key != self.key:
            self.opening = uuid4().hex
            self.key, self.started, self.next = key, now, now
            self.last_gap = None
        elif self.started is None:
            # Same opening, full guard and usual exact-repeat suppression.
            self.started = self.next = now
        if now < self.next:
            return

        # Fast during the first second. Back off in a stationary inventory.
        # The ordinary reader already has an independent post-guard check.
        age = now-self.started
        self.next = now + (1. if panel == "exchange" else
                           .115 if age < 1 else .43 if age < 5 else 1.)
        if age > 0 and 0 <= time.time()-self.fed < min(age, .42):
            return
        if self.pending.full():
            self._gap(results, "decoder busy")
            return
        frame = guarded_frame(capture, cursor, clear, self.reader)
        if isinstance(frame, str):
            self._gap(results, frame)
            return
        if not self.worker:
            worker = Thread(target=self._run, daemon=True, name="inventory-points")
            worker.start()
            self.worker = worker
        self.last_gap = None
        self.serial += 1
        meta = dict(id=f"{self.opening}/{self.serial}", opening=self.opening,
                    context=key, area=area, seed=seed, panel=panel, visibility=visibility,
                    generation=self.generation)
        self.pending.put_nowait((meta, frame))


def optional(profile, session):
    if (os.getenv("POM_CAPTURE_EVIDENCE", "1") == "0" or
            os.getenv("POM_INVENTORY_PROBE", "1") == "0"):
        return None
    return Probe(profile, session)
