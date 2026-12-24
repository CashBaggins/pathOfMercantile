"""Bounded, one-way transport to gold_states.trace.inventory_v1. No wallet API."""
from collections import deque
from datetime import datetime, timedelta
import json
import mmap
import struct
import time
from uuid import uuid4
from zlib import crc32


SIZE = 128 * 1024
WINDOW = 16
HEADER = struct.Struct("<16sQII")


def _open(league, buffer):
    if buffer is not None:
        return buffer
    return mmap.mmap(-1, SIZE, tagname=rf"Local\ascan-inventory-v1-{league}")


class Writer:
    def __init__(self, league, *, buffer=None):
        self.buffer = _open(league, buffer)
        self.boot = uuid4().bytes
        self.seq = 0
        self.rows = deque(maxlen=WINDOW)

    def append(self, row):
        self.seq += 1
        raw = json.dumps(dict(row, seq=self.seq), separators=(",", ":"), allow_nan=False).encode()
        if len(raw) + HEADER.size + 2 > SIZE:
            raise ValueError("oversize inventory sample")
        self.rows.append(raw)
        while True:
            data = b"[" + b",".join(self.rows) + b"]"
            if len(data) + HEADER.size <= SIZE:
                break
            self.rows.popleft()
        # Commit last. Neither a torn sample nor a stalled consumer can block capture.
        self.buffer[HEADER.size:HEADER.size + len(data)] = data
        self.buffer[:HEADER.size] = HEADER.pack(self.boot, self.seq, len(data), crc32(data))


def _integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _validate(row):
    if (not _integer(row["seq"]) or row["seq"] < 1 or not 0 < row["mono"] < float("inf")
            or datetime.fromisoformat(row["utc"]).utcoffset() != timedelta(0)):
        raise ValueError("bad observation clock")
    if row.get("gap"):
        if "mask" in row or "items" in row:
            raise ValueError("contradictory gap")
        return
    mask = row["mask"]
    if (len(mask) != 60 or set(mask) - set("+qhicosug?.~")
            or (row["cursor"] and set(mask) - set("+cs~"))
            or (not row["cursor"] and set(mask) & set("~c"))):
        raise ValueError("invalid coverage")
    required = {i for i, code in enumerate(mask) if code in "+qh"}
    for i, name, qty, score in row["items"]:
        if (not _integer(i) or i not in required or not isinstance(name, str) or not name
                or not 0 <= score <= 1.00001 or
                (mask[i] == "+" and (not _integer(qty) or qty <= 0)) or
                (mask[i] != "+" and qty is not None)):
            raise ValueError("invalid slot observation")
        required.remove(i)
    if required:
        raise ValueError("missing slot")


class Recorder:
    """Persist early samples, changes and periodic repeat evidence. Never extend in time."""

    def __init__(self, league, *, buffer=None):
        self.buffer = _open(league, buffer)
        self.header = self.buffer[:HEADER.size]
        self.boot, self.seq, _, _ = HEADER.unpack(self.header)
        self.start = time.monotonic()
        self.prior = self.signature = None
        self.repeats = 0
        self.last = self.emitted = 0
        self.bad = False

    def _read(self):
        header = self.buffer[:HEADER.size]
        if header == self.header:
            return
        boot, seq, n, checksum = HEADER.unpack(header)
        if not 0 < n <= SIZE - HEADER.size:
            raise ValueError("invalid length")
        data = self.buffer[HEADER.size:HEADER.size + n]
        if header != self.buffer[:HEADER.size] or crc32(data) != checksum:
            raise ValueError("torn sample")
        frames = json.loads(data)
        if not 1 <= len(frames) <= WINDOW or frames[-1]["seq"] != seq:
            raise ValueError("invalid window")
        for frame in frames:
            if not _integer(frame["seq"]):
                raise ValueError("invalid sequence")
        if any(a["seq"] >= b["seq"] for a, b in zip(frames, frames[1:])):
            raise ValueError("invalid sequence")
        if boot == self.boot and seq <= self.seq:
            raise ValueError("replayed window")
        self.header = header
        return boot, frames

    def take(self, key, area, seed, panel, visibility):
        """key is the recorder's valid foreground revision or None during uncertainty."""
        try:
            payload = self._read()
        except (KeyError, TypeError, ValueError, IndexError, OverflowError, RecursionError):
            self.signature = self.prior = None
            if not self.bad:
                self.bad = True
                return [{"gap": "invalid inventory window", "receipt": time.time()}]
            return []
        mono, now = time.monotonic(), time.time()
        previous = self.prior
        self.prior = key, mono, now
        if not previous or previous[0] != key or mono - previous[1] > 1.5:
            self.signature = None
        if not payload:
            return []
        self.bad = False
        boot, frames = payload
        events = []
        if boot != self.boot:
            if any(self.boot):
                events.append({"gap": "source restarted", "receipt": now})
            self.boot, self.seq, self.signature = boot, 0, None
        for row in frames:
            seq = row["seq"]
            if seq <= self.seq:
                continue
            lost = seq - self.seq - 1
            self.seq = seq
            if lost:
                events.append({"gap": "overrun", "lost": lost, "receipt": now})
                self.signature = None
            try:
                _validate(row)
            except (KeyError, TypeError, ValueError, IndexError, OverflowError):
                events.append({"gap": "invalid inventory sample", "receipt": now})
                self.signature = None
                continue
            del row["seq"]
            stamp = row.pop("mono")
            if stamp < self.start:
                continue  # prior session or in flight at recorder startup
            age = mono - stamp
            utc = row.pop("utc")
            wall_age = now - datetime.fromisoformat(utc).timestamp()
            if age < 0 or age > 8 or abs(age-wall_age) > 1:
                events.append({"gap": "late or clock mismatch", "utc": utc, "receipt": now})
                self.signature = None
                continue
            # Context is a bracket from recorder polls. Never assign the new
            # zone to buffered observations from before a transition.
            bracket = bool(key is not None and area and previous and previous[0] == key
                           and 0 <= age <= mono-previous[1] <= 1.5
                           and 0 <= wall_age <= now-previous[2] <= 1.5)
            if stamp - self.last > 1.5:
                self.signature = None
            self.last = stamp
            signature = (row, key, bracket, area, seed, panel, visibility)
            self.repeats = self.repeats + 1 if signature == self.signature else 0
            self.signature = signature
            if self.repeats >= 2 and stamp - self.emitted < 5:
                continue
            self.emitted = stamp
            events.append(dict(row, id=f"{boot.hex()}/{seq}", utc=utc, receipt=now,
                               repeated=self.repeats, area=area if bracket else None,
                               seed=seed if bracket else None, panel_at_receipt=panel,
                               visibility_at_receipt=visibility))
        return events
