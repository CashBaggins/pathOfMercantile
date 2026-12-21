"""Passive session companion. No OBS, input hooks, overlay or separate launcher."""
from contextlib import contextmanager
from hashlib import sha256
import logging
from pathlib import Path
import queue
import shutil
import threading
import time

import cv2 as cv
import numpy as np

from .store import Archive, process_pending
from .vision import buttons, gray, similarity

LOG = logging.getLogger(__name__)


def patch(capture, x, y, w, h):
    box = [round(v * 4 / 3) for v in (x, y, x + w, y + h)]
    left, top, right, bottom = box
    im = capture(left, top, right - left, bottom - top)
    if im is None:
        raise ValueError("covered")
    return cv.resize(gray(np.asarray(im)), (w, h), interpolation=cv.INTER_AREA)


def pair(capture):
    # The two grids must come from the same instant. Skip the centre entirely
    # during conversion. Only the two ROIs may be queued.
    pixels = capture(0, 0, 2560, 1152)
    if pixels is None:
        raise ValueError("covered")
    view = np.asarray(pixels)
    return np.vstack([view[:1080, :880, :3], view[770:, 1680:, :3]])


class Probe:
    def __init__(self, refs, submit):
        self.refs, self.submit = refs, submit
        self.next = self.active = 0.0
        self.last = self.quiet = self.away = None
        self.recent = {}
        self.dropped = None

    def emit(self, t, kind, pixels=None, **meta):
        if self.dropped is not None:
            if not self.submit(
                self.dropped, "gap", None, through=t, reason="queue full"
            ):
                return
            self.dropped = None
        if not self.submit(t, kind, pixels, **meta):
            self.dropped = t

    def flush(self, t):
        if self.quiet is not None:
            self.emit(self.quiet, "notice", through=self.last, role="quiet")
            self.quiet = None
        if self.away is not None:
            self.emit(
                self.away, "gap", through=t, reason="inactive or unsupported layout"
            )
            self.away = None

    def changed(self, key, t, image):
        old, at, n = self.recent.get(key, (None, 0, 0))
        same = old is not None and np.array_equal(old, image)
        if same and n >= 2 and t - at < 1:
            return False
        self.recent[key] = (image, t, n + 1 if same else 1)
        return True

    def poll(self, t, eligible, panel, capture):
        try:
            self._poll(t, eligible, panel, capture)
        except Exception as exc:
            self.flush(t)
            self.emit(t, "gap", reason="capture unavailable: " + type(exc).__name__)
            self.next = t + 0.5
            self.recent.clear()

    def _poll(self, t, eligible, panel, capture):
        if not eligible:
            if self.away is None:
                self.flush(t)
                self.away = t
                self.recent.clear()
            return
        if t < self.next:
            return
        if self.away is not None:
            self.flush(t)
            self.last = None
        if self.last is not None and t - self.last > 1.6:
            self.flush(t)
            self.emit(self.last, "gap", through=t, reason="polling paused")
        groups = []
        for side in (1220, 1881):
            ys = buttons(patch(capture, side, 278, 39, 548), self.refs)
            if ys:
                groups.append((side, ys))
        if groups:
            self.active = t + 1.0
            self.flush(t)
            if len(groups) > 1:
                self.emit(t, "gap", reason="multiple notification columns")
                self.next = t + 0.25
                return
            for side, ys in groups:
                # Re-read the control in the same capture as the text.
                top = min(ys) - 56
                area = patch(capture, side - 552, top, 591, max(ys) + 22 - top)
                same = buttons(area[:, -39:], self.refs, top)
                if len(same) != len(ys) or any(
                    abs(i - j) > 2 for i, j in zip(same, ys)
                ):
                    self.emit(t, "gap", reason="moving notification", role=str(side))
                    continue
                strip = area[:, :562].copy()
                if self.changed("notice", t, strip):
                    self.emit(t, "notice", strip, side=side, ys=ys)
        else:
            self.recent.pop("notice", None)
            if self.quiet is None:
                self.quiet = t
            elif t - self.quiet >= 20:
                self.flush(t)
                self.quiet = t
        self.last = t
        if panel in ("merchant", "inventory"):
            header = patch(capture, 280, 140, 105, 67)
            if similarity(header, self.refs["page"]) >= 0.88:
                self.active = t + 1.0
                grids = pair(capture)
                header = cv.resize(
                    gray(grids[:180]), (660, 135), interpolation=cv.INTER_AREA
                )
                if (
                    similarity(header[49:88, 260:400], self.refs["merchant"]) >= 0.89
                    and similarity(header[85:130, 254:489], self.refs["earnings"])
                    >= 0.72
                    and self.changed("balance", t, grids)
                ):
                    self.emit(t, "balance", grids, native=True)
        else:
            self.recent.pop("balance", None)
        self.next = t + (
            0.16 if panel == "merchant" else 0.33 if t < self.active else 0.5
        )


class Session:
    def __init__(self, folder, session, tess):
        self.folder, self.stream, self.tess = Path(folder), "live/" + str(session), tess
        self.queue = queue.Queue(12)
        self.finish = threading.Event()
        self.wake = threading.Event()
        self.threads = []
        self.probe = None

    def enqueue(self, *args, **kwargs):
        try:
            self.queue.put_nowait((args, kwargs))
            return True
        except queue.Full:
            return False

    def writer(self):
        store = Archive(self.path)
        try:
            while not self.finish.is_set() or not self.queue.empty():
                try:
                    args, kw = self.queue.get(timeout=0.25)
                except queue.Empty:
                    continue
                with store.db:
                    store.add(self.stream, *args, pack_id=self.calibration, **kw)
                self.wake.set()
        finally:
            store.close()

    def start(self):
        config = self.folder / "refs.npz"
        self.calibration = sha256(config.read_bytes()).hexdigest()
        refs = dict(np.load(config, allow_pickle=False))
        self.path = self.folder / "observations.sqlite3"
        # Initialize WAL and tables before the two connections can race.
        Archive(self.path).close()
        self.probe = Probe(refs, self.enqueue)
        for fn, args in [
            (self.writer, ()),
            (process_pending, (self.path, refs, self.tess, self.finish, self.wake)),
        ]:
            thread = threading.Thread(target=fn, args=args, daemon=True)
            thread.start()
            self.threads.append(thread)

    def poll(self, *args):
        if self.probe and self.threads[0].is_alive():
            self.probe.poll(*args)

    def close(self):
        if self.probe:
            self.probe.flush(time.time())
        self.finish.set()
        self.wake.set()
        for thread in self.threads:
            thread.join(timeout=1)


@contextmanager
def companion(folder, session, tess=None):
    instance = Session(
        folder,
        session,
        tess
        or shutil.which("tesseract")
        or r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    )
    try:
        instance.start()
    except Exception:
        LOG.exception("Merchant capture unavailable")
    try:
        yield instance
    finally:
        instance.close()
