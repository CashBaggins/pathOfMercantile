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
from inventory_evidence import Reader, _coverage, observed_stack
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


def _clear_cells(clear):
    # Keep the original three ownership samples per tile. A narrow overlap
    # (e.g. along one column) need not exclude all 12 columns of a row.
    return tuple(clear(x, y) and clear(x+34, y+34) and clear(x+67, y+67)
                 for x, y in ct.BAG)


def _rectangle(cells):
    """Largest one-shot rectangle. Never stitch disjoint samples together."""
    if all(cells):
        return 0, 59
    if not any(cells):
        return None
    best = (0, 0, 0)
    for top in range(5):
        clear = [True] * 12
        for bottom in range(top, 5):
            length = 0
            for col in range(12):
                clear[col] = clear[col] and cells[bottom*12 + col]
                length = length + 1 if clear[col] else 0
                if length:
                    first = top*12 + col+1-length
                    best = max(best, ((bottom-top+1)*length, first, bottom*12+col))
    return best[1:]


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

    Do not join cells sampled at different times. One guarded rectangle
    can include a partial row. The old top border is optional here.
    """
    start = time.monotonic()
    if not (_anchor(capture, reader, 3) or _anchor(capture, reader, 4)):
        return "heading and rim unavailable"
    before = cursor()
    region = _rectangle(_clear_cells(clear))
    if region is None:
        return "covered"
    first, last = region
    x, y = ct.BAG[first]
    r, b = ct.BAG[last]
    width, height = r+68-x, b+68-y
    stamp = time.time()
    shot = capture(x, y, width, height)
    if shot is None:
        return "grid guard"
    again = _clear_cells(clear)
    after = cursor()
    coin = capture(*BOX)
    if (coin is None or
            not has_wallet_icon(Image.frombytes("RGB", BOX[2:], coin.rgb))):
        return "panel changed"
    if time.monotonic()-start > .100:
        return "slow capture"
    # Queue a detached BGRA frame, avoiding MSS's Python RGB conversion
    # on the recorder. An MSS ScreenShot owns the pixels of a single grab.
    pixels = np.asarray(shot)
    if pixels.shape != (height, width, 4) or pixels.dtype != np.uint8:
        return "shape"
    # Never decode cells lost between the two ownership checks. The second
    # check can only shrink the original rectangle, never add pixels.
    if not all(again):
        safe = _rectangle(tuple(ok and x <= a <= r and y <= d <= b
                                for ok, (a, d) in zip(again, ct.BAG)))
        if safe is None:
            return "covered"
        left, top = ct.BAG[safe[0]]
        right, bottom = ct.BAG[safe[1]]
        if safe != region:
            pixels = pixels[top-y:bottom-y+68, left-x:right-x+68].copy()
            x, y = left, top
    return stamp, x, y, pixels, _pointer((before, after))


# The horizontal rounding correction already exists in the primary reader.
# Where the grid advances an extra pixel vertically as well, a wide body can
# still miss at both original height and corrected width. Derive those cells
# from the registered geometry. Never rescale the numeral or a tier badge.
_EXPANDED = frozenset(pos for i, pos in enumerate(ct.BAG)
                      if i >= 12 and pos in ct.WIDE_BAG_SLOTS
                      and pos[1] - ct.BAG[i-12][1] > 70)


def _registered_body(reader, tile, pos, result):
    """Evidence-only recovery for a clear number and a weak, distinct body."""
    name, count, error, score = result
    if (pos not in _EXPANDED or name or error != "icon" or not count
            or score is None or not .80 <= score < .89 or ct.stack_marks.badge(tile) != 1):
        return result
    # The same read_slot call already compared the original native region.
    # Its competition tuple is pre-correction. Never rescue a close race,
    # a singleton/quest alias, badge family or a vetoed named quantity.
    cached = reader._matches.get(pos)
    if not cached or len(cached[2]) != 3:
        return result
    candidate, best, runner = cached[2]
    if (not candidate or best < .80 or best - runner < .075
            or candidate in ct.stack_marks.FAMILIES or ct.stack_marks.LIMITS.get(candidate, 0) <= 1):
        return result
    region = tile[20:67, 2:67]
    height, width = region.shape[:2]
    for w, h in ((width-1, height), (width, height-1), (width-1, height-1)):
        fitted = cv2.resize(region, (w, h), interpolation=cv2.INTER_AREA)
        other, aligned, second = reader._rank_icons(fitted, None, 1, True)
        if other != candidate or aligned < best or aligned-second < .075:
            return result
    if aligned < .89 or reader.read_count(tile, candidate, panel="bag") != (count, None):
        return result
    return candidate, count, None, aligned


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
        raw = self.reader.read_slot(tile, pos, None, bag=True)
        observed = observed_stack(self.reader, tile, pos, raw)
        return _registered_body(self.reader, tile, pos, observed)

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
            if x < 0 or x+68 > pixels.shape[1] or y < 0 or y+68 > pixels.shape[0]:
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
        self.offers = None
        if os.getenv("POM_NPC_OFFERS") == "1":
            try:
                from npc_probe import Offers
                self.offers = Offers(session)
            except Exception as exc:
                print(f"NPC observations unavailable ({type(exc).__name__}).", flush=True)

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

    def finish_points(self):
        """Use the existing bounded worker shutdown, then drain once."""
        if self.closed:
            return []
        self.close(draining=True)
        rows = self._drain(None, None, None)
        if self.worker and self.worker.is_alive():
            rows.append(dict(gap="decoder unfinished at shutdown", receipt=time.time()))
        return rows

    def close(self, *, draining=False):
        if self.closed:
            return
        self.closed = True
        if self.offers is not None:
            self.offers.closed = True
        if self.worker:
            try:
                self.pending.put(None, timeout=.15)
            except Full:
                pass
            self.worker.join(timeout=.35)
        self.evidence.close()
        self.labels.writer.close()
        if self.errors or self.lost or (not draining and (not self.done.empty() or not self.pending.empty())):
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
            original = point.pop("context")
            if key is None or original != key:
                point["context_gap"] = "recorder guard" if key is None else "revision changed"
            elif not area:
                point["context_gap"] = "missing location"
            elif (point["area"], point["seed"]) != (area, seed):
                point["context_gap"] = "location changed"
            elif not 0 <= age <= 1.5:
                point["context_gap"] = "receipt age"
            if "context_gap" in point:
                # Preserve the source hint for review only. The original
                # verified location fields must still fail closed.
                if point.get("area"):
                    point["source_hint"] = [point["area"], point["seed"]]
                point["area"] = point["seed"] = None
            elif seed is None:
                point["context_gap"] = "missing instance"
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
