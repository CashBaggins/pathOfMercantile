"""Profile-local exchange admission hints. SQLite remains the sole receipt source.

One sampler writes the first slot. One ordered writer updates the second,
only after a packet transaction commits. Neither waits for an acknowledgement.
"""
from collections import deque
import hashlib
import json
import mmap
import os
import queue
import struct
import uuid
import zlib


_SLOT = 32768  # Metadata for the bounded 128 jobs + three queued + one in transit.
_HEADER = struct.Struct("<II")


def channel(profile):
    if os.name != "nt":
        return None
    try:
        path = os.path.normcase(os.path.abspath(profile))
        key = hashlib.sha256(os.fsencode(path)).hexdigest()
        return mmap.mmap(-1, _SLOT * 2, tagname=rf"Local\MercantileOrders-v1-{key}")
    except (OSError, ValueError, TypeError):
        return None


def _write(buffer, offset, fields):
    data = json.dumps(fields, separators=(",", ":")).encode("ascii")
    if len(data) > _SLOT - _HEADER.size:
        raise ValueError("Oversized order notice")
    blob = _HEADER.pack(len(data), zlib.crc32(data)) + data
    buffer[offset:offset + len(blob)] = blob


def _read(buffer, offset):
    if buffer is None:
        return None
    try:
        size, check = _HEADER.unpack_from(buffer, offset)
        if 0 < size <= _SLOT - _HEADER.size:
            pos = offset + _HEADER.size
            data = buffer[pos:pos + size]
            if zlib.crc32(data) == check:
                return json.loads(data)
    except (OSError, ValueError, TypeError, struct.error):
        pass
    return None


class Admissions(queue.Queue):
    """Publish after capacity checks and before the existing queue wakes its reader."""

    def __init__(self, capacity, profile, session):
        super().__init__(capacity)
        self.buffer = channel(profile)
        self.session = session
        self.run = uuid.uuid4().hex
        self.issued = self.done = self.change = 0
        self.visible = False
        self.recent = deque()

    def _put(self, item):
        if self.buffer is not None:
            try:
                # The ack can only advance while this snapshot is being made.
                # Leave acknowledgements in their own slot to avoid a shared lock.
                while self.recent and self.recent[0][0] <= self.done:
                    self.recent.popleft()
                self.issued += 1
                self.recent.append((self.issued, item["at"], item["digest"]))
                _write(self.buffer, 0, [self.run, self.session, list(self.recent)])
            except Exception:
                self.buffer = None  # Optional IPC must never discard the actual panel.
        super()._put(item)

    def published(self, seq, packet):
        if self.buffer is not None and self.done < self.issued:
            try:
                self.done += 1
                visible = bool(packet and packet.get("cards"))
                # Do not spend a leading wake on a stream of empty panels.
                # Also notify on a transition to empty or a durable failure.
                if visible or self.visible or packet is None:
                    self.change = seq
                self.visible = visible
                _write(self.buffer, _SLOT, [self.run, self.done, seq, self.change])
            except Exception:
                self.buffer = None


def outstanding(buffer):
    """Return positive witnesses only. An empty or torn slot proves nothing."""
    issued = _read(buffer, 0)
    if not isinstance(issued, list) or len(issued) != 3:
        return ()
    run, session, rows = issued
    if not isinstance(session, str) or not session or not isinstance(rows, list):
        return ()
    ack = _read(buffer, _SLOT)
    done = 0
    if isinstance(ack, list) and len(ack) in (2, 4) and ack[0] == run and isinstance(ack[1], int):
        done = ack[1]
    return [
        (session, row[1], row[2])
        for row in rows
        if isinstance(row, list) and len(row) == 3 and isinstance(row[0], int) and row[0] > done
    ]


def committed(buffer, waiting=False):
    """A lossy bell, never a checkpoint. The consumer still reads the spool."""
    ack = _read(buffer, _SLOT)
    if isinstance(ack, list) and len(ack) == 4:
        seq = ack[2] if waiting else ack[3]
        if isinstance(seq, int) and seq > 0:
            return seq
    return 0


class Wake:
    """Advance one poll per normal interval, retaining the regular trailing poll.

    Inspect only the small ack slot on an existing editor pulse. A busy or
    disconnected reader retries on its existing schedule, even if a hint sticks.
    """

    def __init__(self):
        self.seen = 0
        self.due = 0
        self.armed = False

    def deadline(self, now, backlog):
        if backlog:
            self.armed = False
            self.due = now + 0.25
        elif now >= self.due:
            self.armed = True
            self.due = now + 5
        return self.due

    def advance(self, buffer, health):
        if not self.armed:
            return False
        waiting = health.get("volatile_panel_utc") or health.get("decode_pending_utc")
        seq = committed(buffer, waiting)
        if seq <= max(self.seen, health.get("last_sequence", 0)):
            return False
        self.seen = seq
        self.armed = False
        return True
