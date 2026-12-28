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
        self.issued = self.done = 0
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

    def published(self):
        if self.buffer is not None and self.done < self.issued:
            try:
                self.done += 1
                _write(self.buffer, _SLOT, [self.run, self.done])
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
    if isinstance(ack, list) and len(ack) == 2 and ack[0] == run and isinstance(ack[1], int):
        done = ack[1]
    return [
        (session, row[1], row[2])
        for row in rows
        if isinstance(row, list) and len(row) == 3 and isinstance(row[0], int) and row[0] > done
    ]
