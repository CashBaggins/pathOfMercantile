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
LIMITS = {"currency": (1024, 16 * 1024), "gold": (512, 32 * 1024),
          "inventory": (256, 16 * 1024), "labels": (128, 8 * 1024)}
CURRENCY_SOURCES = ("bag", "tab", "essence", "ritual", "runes")
SIZES = {**dict.fromkeys(CURRENCY_SOURCES, (68, 68)), "wallet": (150, 60),
         "map": (136, 40), "inventory": (68, 68), "label": (600, 64)}
VERSION = "native-1"
# Separate from the currency ring of individually replayable 68px cells.
LAYOUT_LIMIT = (8, 1536 * 1024)


def scalar(value):
    """Only convert native numeric scalars. Never serialize image arrays or arbitrary objects."""
    import numpy as np

    if isinstance(value, (np.bool_, np.integer, np.floating)):
        return value.item() if not isinstance(value, np.floating) else float(value)
    raise TypeError(f"Unsupported diagnostic field: {type(value).__name__}")


class Evidence:
    """One producer thread. Never wait for the filesystem in the polling loop."""

    def __init__(self, profile, writer, session=None, *, shadow=False):
        self.folder = Path(profile) / "live" / "capture-evidence" / writer
        self.slots, self.max_bytes = LIMITS[writer]
        self.writer = writer
        self.session = session
        self.queue = Queue(maxsize=48)
        self.failed = self.skipped = self.written = 0
        self.previous = {}
        self.rejected_pixels = {}
        self.wallet_tick = self.wallet_reject = None
        self.capacity = 40 if writer == "currency" else 12
        self.tokens = self.capacity
        self.tick = self.next_sample = time.monotonic()
        self.enabled = os.getenv("POM_CAPTURE_EVIDENCE", "1") != "0"
        self.reader_revision = None
        self.layouts = {}
        if self.enabled and writer == "currency":
            # Read once at startup, never in the polling loop. Diagnostics
            # must not disable the reader on a partially updated checkout.
            try:
                from currency_validation import revision
                self.reader_revision = revision()
            except Exception as exc:
                print(f"Currency revision unavailable: {exc}")
        self.thread = None
        self.shadow = None
        if (shadow and writer == "currency" and self.enabled
                and os.getenv("POM_QUANTITY_SHADOW", "1") != "0"):
            try:
                from quantity_shadow import Study
                self.shadow = Study(self.folder.parent.parent, self.reader_revision)
            except Exception as exc:
                print(f"Quantity shadow unavailable: {exc}", flush=True)

    def finish_poll(self, reading, sync, previous_stamp):
        # Only scalar facts leave the producer. No worker reference to either
        # object, and no result is returned to the wallet or the displays.
        if self.shadow is not None:
            try:
                if reading is None:
                    self.shadow.finish()
                else:
                    self.shadow.finish(
                        reading.panel, sync.matches, sync.last_read != previous_stamp,
                        len(reading.warnings), len(reading.unknown),
                        bool(sync.prior_manual or not sync.automatic or
                             (sync.pending and len(sync.audit["warnings"]) != len(reading.warnings))))
            except Exception as exc:
                self._stop_shadow(exc)

    def _stop_shadow(self, exc=None):
        study, self.shadow = self.shadow, None
        if exc is not None:
            print(f"Quantity shadow paused: {exc}", flush=True)
        if study is not None:
            try:
                if exc is None:
                    study.close()
                else:
                    study.stop.set()  # never join a worker during gameplay
            except Exception as error:
                print(f"Quantity shadow close failed: {error}", flush=True)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self.enabled = False
        self._stop_shadow()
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
        layout=None,
    ):
        """Only the selected crop is copied, synchronously, before queuing bytes."""
        if not self.enabled:
            return
        if self.shadow is not None:
            try:
                self.shadow.observe(at, source, layout or 1, xy, paired, rgb,
                                    (item, value, reason, match), signature)
            except Exception as exc:
                self._stop_shadow(exc)
            if source in ("essence", "ritual", "runes") and value == 0 and not reason:
                return  # These vacancy controls were never part of the primary ring.
        try:
            now = time.monotonic()
            key = (source, xy) if layout is None else (source, layout, xy)
            # Field coordinates move continuously. The label probe has its
            # own cooldown. Never grow the state map per screen coordinate
            # or collapse unrelated labels displayed at the same position.
            if source == "label":
                key = ("label", None)
            state = item, value, reason
            old = self.previous.get(key) if source != "label" else None
            changed_failure = bool(reason and signature and signature != self.rejected_pixels.get(key))
            # Re-anchor a still unreadable wallet after a break, even when
            # the exact same pixels were first seen many minutes earlier.
            # Keep the existing per-writer token bucket and bounded ring.
            if source == "wallet":
                if (reason and self.wallet_reject is not None
                        and (now - self.wallet_reject >= 60 or
                             (now - self.wallet_reject >= 5 and now - self.wallet_tick >= 1))):
                    changed_failure = True
                self.wallet_tick = now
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
            if ((source in CURRENCY_SOURCES) != (self.writer == "currency")
                    or (source == "inventory") != (self.writer == "inventory")
                    or (source == "label") != (self.writer == "labels")):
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
            if layout is not None:
                meta["layout"] = layout
            if self.writer == "currency":
                meta.update(reader=self.reader_revision, skipped=self.skipped, failed=self.failed)
            if source == "wallet" and reason and signature:
                meta["print"] = signature.hex()
            self._enqueue(size, data, meta)
            self.tokens -= 1
            self.previous[key] = state
            if source == "wallet":
                self.wallet_reject = now if reason else None
            if reason and signature:
                self.rejected_pixels[key] = signature
            else:
                self.rejected_pixels.pop(key, None)
            if trigger == "control" or self.next_sample <= now:
                self.next_sample = now + random.uniform(45, 90)
        except Exception as exc:
            self._error(exc)

    def _enqueue(self, size, data, meta):
        if self.thread is None:
            self.thread = Thread(target=self._write, daemon=True, name="ocr-evidence")
            self.thread.start()
        self.queue.put_nowait((size, data, meta))

    def record_layout(self, tab, origin, anchors, grid, reason, errors, *, at):
        """Two time-separated controls per failure mode per launch, on the existing writer."""
        if not self.enabled or self.writer != "currency":
            return
        try:
            from currency_layout import private_pixels

            now = time.monotonic()
            count, last = self.layouts.get(reason, (0, -1))
            if count >= 2 or now - last < .65 or self.queue.qsize() >= 6:
                return
            if tab.shape != (940, 847, 3) or tab.dtype.name != "uint8":
                raise ValueError("Unexpected currency tab crop")
            data = private_pixels(tab, origin, anchors)
            meta = dict(
                version=VERSION, reader=self.reader_revision, session=self.session,
                source="currency-layout", utc=at, origin=origin[:2], reason=reason,
                edges=grid.edges, native_edges=grid.native_edges, anchor_mae=errors,
            )
            self._enqueue(None, data, meta)
            self.layouts[reason] = count + 1, now
        except Exception as exc:
            self._error(exc)

    def record_dedicated(self, tab, hint, reason, *, at):
        """A separate bounded ring keeps failed identification out of the Currency controls."""
        if not self.enabled or self.writer != "currency":
            return
        try:
            from dedicated_tabs import private_pixels

            panel = hint["panel"]
            key = panel, reason
            now = time.monotonic()
            count, last = self.layouts.get(key, (0, -1))
            if count >= 2 or now - last < .65 or self.queue.qsize() >= 6:
                return
            if tab.shape != (940, 847, 3) or tab.dtype.name != "uint8":
                raise ValueError("Unexpected dedicated tab crop")
            data = private_pixels(tab, panel)
            meta = dict(version=VERSION, reader=self.reader_revision, session=self.session,
                        source="dedicated-layout", utc=at, origin=(20, 70), reason=reason, **hint)
            self._enqueue(None, data, meta)
            self.layouts[key] = count + 1, now
        except Exception as exc:
            self._error(exc)

    def _error(self, exc):
        self.failed += 1
        if self.failed == 1:
            print(
                f"OCR diagnostic skipped for {self.writer}. Tracking continues. {exc}",
                flush=True,
            )

    def _write(self):
        indices = {}
        while self.enabled or not self.queue.empty():
            packet = self.queue.get()
            if packet is None:
                return
            try:
                size, data, meta = packet
                folder, slots, limit = self.folder, self.slots, self.max_bytes
                if size is None:
                    size = (847, 940)
                    folder = self.folder.with_name(meta["source"])
                    slots, limit = LAYOUT_LIMIT
                if folder not in indices:
                    folder.mkdir(parents=True, exist_ok=True)
                    latest = max(
                        folder.glob("[0-9][0-9][0-9][0-9].png"),
                        key=lambda p: p.stat().st_mtime_ns,
                        default=None,
                    )
                    indices[folder] = (int(latest.stem) + 1) % slots if latest else 0
                index = indices[folder]
                info = PngImagePlugin.PngInfo()
                info.add_itxt("observation", json.dumps(meta, separators=(",", ":"),
                                                        default=scalar, allow_nan=False))
                buf = io.BytesIO()
                Image.frombytes("RGB", size, data).save(
                    buf, "PNG", pnginfo=info, compress_level=1
                )
                if buf.tell() > limit:
                    raise ValueError("Oversize OCR evidence")
                tmp = folder / "pending.tmp"
                tmp.write_bytes(buf.getbuffer())
                tmp.replace(folder / f"{index:04d}.png")
                self.written += 1
                indices[folder] = (index + 1) % slots
            except Exception as exc:
                self._error(exc)


if __name__ == "__main__":
    from ascan_settings import PROFILE

    root = PROFILE / "live" / "capture-evidence"
    for name in (*LIMITS, "currency-layout", "dedicated-layout"):
        files = sorted(
            (root / name).glob("*.png"),
            key=lambda p: p.stat().st_mtime_ns,
            reverse=True,
        )
        print(name, len(files), "crops,", sum(p.stat().st_size for p in files), "bytes")
        for path in files[:10]:
            with Image.open(path) as pic:
                print(path.name, pic.info["observation"])
