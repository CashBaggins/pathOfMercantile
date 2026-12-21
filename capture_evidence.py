"""Bounded, best-effort local OCR diagnostics. A crop is never a wallet event."""
import io
import json
import os
from pathlib import Path
from queue import Full, Queue
import random
from threading import Thread
import time

from PIL import Image, PngImagePlugin

# Each producer owns one independent ring. Fixed filenames bound storage across
# restarts, including after a crash during a write.
LIMITS = {"currency": (1024, 16 * 1024), "gold": (512, 32 * 1024)}
CURRENCY_SOURCES = ("bag", "tab", "essence", "ritual", "runes")
SIZES = {**dict.fromkeys(CURRENCY_SOURCES, (68, 68)), "wallet": (150, 60), "map": (136, 40)}
VERSION = "native-1"


class Evidence:
    """One producer thread. Never wait for the filesystem in the polling loop."""

    def __init__(self, profile, writer, session=None):
        self.folder = Path(profile) / "live" / "capture-evidence" / writer
        self.slots, self.max_bytes = LIMITS[writer]
        self.writer = writer
        self.session = session
        self.queue = Queue(maxsize=48)
        self.failed = self.skipped = self.written = 0
        self.previous = {}
        self.rejected_pixels = {}
        self.capacity = 40 if writer == "currency" else 12
        self.tokens = self.capacity
        self.tick = self.next_sample = time.monotonic()
        self.enabled = os.getenv("POM_CAPTURE_EVIDENCE", "1") != "0"
        self.reader_revision = None
        if self.enabled and writer == "currency":
            # Read once at startup, never in the polling loop. Diagnostics
            # must not disable the reader on a partially updated checkout.
            try:
                from currency_validation import revision
                self.reader_revision = revision()
            except Exception as exc:
                print(f"Currency revision unavailable: {exc}")
        self.thread = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self.enabled = False
        if self.thread:
            try:
                self.queue.put_nowait(None)
            except Full:
                pass
            if self.thread.is_alive():
                self.thread.join(timeout=0.4)
        if self.skipped or self.failed:
            print(
                f"OCR evidence {self.writer} saved {self.written}, "
                f"skipped {self.skipped}, failed {self.failed}",
                flush=True,
            )

    def record(
        self,
        source,
        xy,
        rgb,
        value,
        *,
        at,
        item=None,
        reason=None,
        match=None,
        paired=None,
        signature=None,
    ):
        """Only the selected crop is copied, synchronously, before queuing bytes."""
        if not self.enabled:
            return
        try:
            now = time.monotonic()
            key = source, xy
            state = item, value, reason
            old = self.previous.get(key)
            changed_failure = bool(reason and signature and signature != self.rejected_pixels.get(key))
            if old == state and not changed_failure:
                # One occasional control across this whole writer, not per slot.
                if (
                    reason
                    or now < self.next_sample
                    or (not item and source in CURRENCY_SOURCES)
                ):
                    return
                if self.writer == "currency" and random.randrange(12):
                    return  # Avoid always sampling the first occupied stash slot.
                trigger = "control"
            elif (
                old is None
                and value == 0
                and item is None
                and reason is None
                and source in CURRENCY_SOURCES
            ):
                return
            else:
                trigger = "rejected" if reason else "changed" if old else "first"
            self.tokens = min(self.capacity, self.tokens + now - self.tick)
            self.tick = now
            if self.tokens < 1 or self.queue.full():
                self.skipped += 1
                return
            if (source in CURRENCY_SOURCES) != (self.writer == "currency"):
                raise ValueError("Wrong evidence writer")
            size = SIZES[source]
            data = rgb()
            if not isinstance(data, bytes) or len(data) != size[0] * size[1] * 3:
                raise ValueError("Unexpected native RGB crop")
            meta = dict(
                version=VERSION,
                session=self.session,
                utc=at,
                monotonic=now,
                source=source,
                origin=xy,
                item=item,
                value=value,
                reason=reason,
                icon_score=match,
                paired=paired,
                trigger=trigger,
                previous=old,
            )
            if self.writer == "currency":
                meta.update(reader=self.reader_revision, skipped=self.skipped, failed=self.failed)
            if self.thread is None:
                self.thread = Thread(
                    target=self._write, daemon=True, name="ocr-evidence"
                )
                self.thread.start()
            self.queue.put_nowait((size, data, meta))
            self.tokens -= 1
            self.previous[key] = state
            if reason and signature:
                self.rejected_pixels[key] = signature
            else:
                self.rejected_pixels.pop(key, None)
            if trigger == "control" or self.next_sample <= now:
                self.next_sample = now + random.uniform(45, 90)
        except Exception as exc:
            self._error(exc)

    def _error(self, exc):
        self.failed += 1
        if self.failed == 1:
            print(
                f"OCR diagnostics unavailable for {self.writer}. Tracking continues. {exc}",
                flush=True,
            )

    def _write(self):
        index = None
        while self.enabled or not self.queue.empty():
            packet = self.queue.get()
            if packet is None:
                return
            try:
                if index is None:
                    self.folder.mkdir(parents=True, exist_ok=True)
                    latest = max(
                        self.folder.glob("[0-9][0-9][0-9][0-9].png"),
                        key=lambda p: p.stat().st_mtime_ns,
                        default=None,
                    )
                    index = (int(latest.stem) + 1) % self.slots if latest else 0
                size, data, meta = packet
                info = PngImagePlugin.PngInfo()
                info.add_itxt("observation", json.dumps(meta, separators=(",", ":")))
                buf = io.BytesIO()
                Image.frombytes("RGB", size, data).save(
                    buf, "PNG", pnginfo=info, compress_level=1
                )
                if buf.tell() > self.max_bytes:
                    raise ValueError("Oversize OCR evidence")
                tmp = self.folder / "pending.tmp"
                tmp.write_bytes(buf.getbuffer())
                tmp.replace(self.folder / f"{index:04d}.png")
                self.written += 1
                index = (index + 1) % self.slots
            except Exception as exc:
                self._error(exc)


if __name__ == "__main__":
    from ascan_settings import PROFILE

    root = PROFILE / "live" / "capture-evidence"
    for name in LIMITS:
        files = sorted(
            (root / name).glob("*.png"),
            key=lambda p: p.stat().st_mtime_ns,
            reverse=True,
        )
        print(name, len(files), "crops,", sum(p.stat().st_size for p in files), "bytes")
        for path in files[:10]:
            with Image.open(path) as pic:
                print(path.name, pic.info["observation"])
