"""Volatile panel FIFO. One recognizer, one ordered SQLite owner."""
from collections import deque
from dataclasses import dataclass, field
import threading
import time

from .archive import metadata, tile


@dataclass
class Panel:
    meta: dict
    sample: dict
    started: float = field(default_factory=time.monotonic)
    body: bytes = b""
    tiles: dict = field(default_factory=dict)
    ready: threading.Event = field(default_factory=threading.Event)
    checkpoint: int | None = None
    omitted: str | None = None

    @property
    def size(self):
        return sum(v.nbytes for v in self.tiles.values()) + (
            self.sample["pixels"].nbytes if "pixels" in self.sample else 0
        )


class Pending:
    """Count the writer's head until commit. No disk or decoding under this lock."""

    def __init__(self, records=128, bodies=2 << 20, images=8 << 20):
        self.records, self.bodies, self.images = records, bodies, images
        self.cv = threading.Condition()
        self.items = deque()
        self.n = self.raw = self.high = self.max_raw = self.max_body = 0
        self.finished = self.aborted = False
        self.last_commit = None
        self.max_lag_ms = self.omitted = self.missing_cards = 0

    def room(self):
        with self.cv:
            self.cv.wait_for(lambda: self.aborted or len(self.items) < self.records)
            return not self.aborted

    def begin(self, sample, calibration):
        meta = metadata(sample, calibration)
        with self.cv:
            if self.aborted:
                return None
            if len(self.items) >= self.records:
                raise RuntimeError("FIFO admission without room")
            keep = self.raw + sample["pixels"].nbytes <= self.images
            job = Panel(meta, sample if keep else meta)
            if not keep:
                job.omitted = "buffer_limit"
            self.items.append(job)
            self.raw += job.size
            self.max_raw = max(self.raw, self.max_raw)
            self.high = max(self.high, len(self.items))
            self.cv.notify_all()
            return job

    def complete(self, job, sample, packet, text):
        body = text.encode("utf-8")
        if len(body) > self.bodies:
            raise ValueError("Panel exceeds packet budget")
        # Only this producer reserves bytes. Free capacity can increase during copying.
        if "pixels" not in job.sample and packet:
            free = self.images - self.raw
            for card in packet["cards"]:
                key = card["card_digest"]
                _, _, w, h = card["xywh"]
                if key not in job.tiles and 3 * w * h <= free:
                    job.tiles[key] = tile(sample, card)
                    free -= job.tiles[key].nbytes
        with self.cv:
            self.cv.wait_for(lambda: self.aborted or self.n + len(body) <= self.bodies)
            if self.aborted:
                return
            self.raw += sum(v.nbytes for v in job.tiles.values())
            self.n += len(body)
            self.max_raw = max(self.max_raw, self.raw)
            self.max_body = max(self.max_body, self.n)
            job.body = body
            job.ready.set()

    def head(self):
        with self.cv:
            self.cv.wait_for(lambda: self.items or self.finished)
            return self.items[0] if self.items else None

    def ack(self, job, retention):
        with self.cv:
            assert self.items[0] is job
            self.items.popleft()
            self.raw -= job.size
            self.n -= len(job.body)
            self.omitted += int("panel" in retention)
            self.missing_cards += len(retention.get("missing_cards", ()))
            self.last_commit = job.meta["at"]
            self.max_lag_ms = max(
                self.max_lag_ms, round((time.monotonic() - job.started) * 1000)
            )
            self.cv.notify_all()

    def end(self, *, abort=False):
        with self.cv:
            self.finished = True
            self.aborted |= abort
            self.cv.notify_all()

    def status(self):
        with self.cv:
            head = self.items[0] if self.items else None
            return dict(
                pending=len(self.items),
                high_water=self.high,
                oldest=head.meta["at"] if head else None,
                oldest_ms=round((time.monotonic() - head.started) * 1000)
                if head
                else 0,
                checkpoint=head.checkpoint if head else None,
                body_bytes=self.n,
                image_bytes=self.raw,
                max_body_bytes=self.max_body,
                max_image_bytes=self.max_raw,
                committed_through=self.last_commit,
                max_lag_ms=self.max_lag_ms,
                panels_omitted=self.omitted,
                missing_cards=self.missing_cards,
            )
