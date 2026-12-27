"""Passive session companion. No OBS, input hooks, overlay or separate launcher."""
from collections import deque
from contextlib import closing, contextmanager
from hashlib import sha256
import logging
import math
from pathlib import Path
import queue
import shutil
import statistics
import threading
import time

import cv2 as cv
import numpy as np

from .balances import Reader
from .contention import Deferred, Writes
from .ocr import LocalOCR
from .producer import begin, closed_sessions, complete, drained, ownership
from .store import Archive
from .vision import buttons, gray, similarity

LOG = logging.getLogger(__name__)

# Window hit tests at the monitor seam can hit an adjacent resize border.
# The inventory ROI ends at 2550 exclusive. Never bypass an occlusion test.
RIGHT = 2550


class Unavailable(Exception):
    """Only controlled diagnostic codes, never exception text from the desktop."""


def grab(capture, x, y, w, h):
    pixels = capture(x, y, w, h)
    if pixels is None:
        raise Unavailable(getattr(capture, "rejection", None) or "covered")
    view = np.asarray(pixels)
    if view.shape[:2] != (h, w):
        raise Unavailable("short grab")
    return view


def patch(capture, x, y, w, h, *, keep_pixels=False):
    box = [round(v * 4 / 3) for v in (x, y, x + w, y + h)]
    left, top, right, bottom = box
    im = grab(capture, left, top, right - left, bottom - top)
    view = cv.resize(gray(im), (w, h), interpolation=cv.INTER_AREA)
    return (view, im) if keep_pixels else view


def page_interruption(view, pixels):
    """Classify a missed page control only after a verified opening.

    A green Shop tab spans most of the top band, above a dark grid.
    The Earnings bevel can remain visible under a cursor or dim tooltip.
    Neither hint can admit a frame or read a balance.
    """
    if pixels.ndim != 3:
        return "unknown"
    band = cv.resize(pixels, (105, 67), interpolation=cv.INTER_AREA)
    b, g, r = cv.split(band[:, :, :3].astype(np.int16))
    green = (g > r + 8) & (g > b + 8)
    if green[:22].mean() > 0.5 and green[25:45].mean() < 0.25:
        return "shop"
    # In this existing 105 x 67 landmark the lower rim falls twice in
    # the same columns. Require both steps over most of its span. Generic
    # horizontal edges also occur on stash grids and unrelated tooltips.
    top, middle, bottom = view[26:29].astype(np.int16)
    if ((top - middle >= 8) & (middle - bottom >= 8)).mean() > 0.5:
        return "covered"
    return "unknown"


def pair(capture):
    # The two grids must come from the same instant. Skip the centre entirely
    # during conversion. Only the two ROIs may be queued.
    view = grab(capture, 0, 0, RIGHT, 1152)
    # Preserve the native archive shape. Padding is outside every read ROI.
    grids = np.zeros((1462, 880, 3), np.uint8)
    grids[:1080] = view[:1080, :880, :3]
    grids[1080:, : RIGHT - 1680] = view[770:, 1680:, :3]
    return grids


class Probe:
    def __init__(self, refs, submit):
        self.refs, self.submit = refs, submit
        self.next = self.active = 0.0
        self.next_page = 0.0
        self.opening = None
        self.page_gap = False
        self.page_since = None
        self.last = self.quiet = self.away = None
        self.recent = {}
        self.dropped = None
        self.attempts = self.complete = self.consecutive_failures = 0
        self.last_success = self.last_failure = None
        self.failures = {}
        self.faults = []
        self.pending_gaps = {}
        self.inactive_ticks = self.observed = 0

    def health(self):
        if not self.attempts:
            status = "inactive" if self.inactive_ticks else "waiting"
        elif not self.complete and not self.observed:
            status = "gaps_only"
        elif self.consecutive_failures:
            status = "degraded"
        else:
            status = "observing"
        return dict(
            status=status,
            attempts=self.attempts,
            complete=self.complete,
            inactive_ticks=self.inactive_ticks,
            consecutive_failures=self.consecutive_failures,
            last_success=self.last_success,
            last_failure=self.last_failure,
            failures=self.failures.copy(),
            inactive_since=self.away,
        )

    def failed(self, t, stage, error):
        code = str(error) if isinstance(error, Unavailable) else type(error).__name__
        reason = f"{stage}: {code}"
        self.faults.append(reason)
        self.failures[reason] = self.failures.get(reason, 0) + 1
        self.last_failure = dict(t=t, reason=reason)
        # Report immediately, then bound disk writes during continuous blockage.
        if reason not in self.pending_gaps:
            self.emit(t, "gap", reason="capture unavailable: " + reason)
            self.pending_gaps[reason] = None
        else:
            old = self.pending_gaps[reason]
            self.pending_gaps[reason] = (old[0], t, old[2] + 1) if old else (t, t, 1)

    def finish_gaps(self, t, active=()):
        for reason, span in list(self.pending_gaps.items()):
            if reason in active and (not span or t - span[0] < 15):
                continue
            if span:
                start, end, n = span
                self.emit(
                    start,
                    "gap",
                    through=end,
                    samples=n,
                    reason="capture unavailable: " + reason,
                )
            del self.pending_gaps[reason]

    def emit(self, t, kind, pixels=None, **meta):
        if self.dropped is not None:
            if not self.submit(
                self.dropped, "gap", None, through=t, reason="queue full"
            ):
                return
            self.dropped = None
        if not self.submit(t, kind, pixels, **meta):
            self.dropped = t
        elif kind != "gap":
            self.observed += 1

    def flush(self, t):
        self.finish_gaps(t)
        self.flush_intervals(t)

    def flush_intervals(self, t):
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
        due = eligible and t >= self.next
        self.faults = []
        try:
            self._poll(t, eligible, panel, capture)
        except Exception as exc:
            self.flush(t)
            self.failed(t, "probe", exc)
            self.next = t + 0.5
            self.recent.clear()
        if due:
            self.finish_gaps(t, self.faults)
            self.attempts += 1
            if self.faults or self.dropped is not None:
                self.consecutive_failures += 1
            else:
                self.complete += 1
                self.consecutive_failures = 0
                self.last_success = t

    def _poll(self, t, eligible, panel, capture):
        if eligible and panel and panel not in ("merchant", "inventory"):
            self._leave_page()
        elif self.opening is not None and (not eligible or not panel):
            self.page_gap = True
            self.page_since = None
        if not eligible:
            self.inactive_ticks += 1
            if self.away is None:
                self.flush(t)
                self.away = t
                self.recent.clear()
            return
        if self.away is not None:
            self.flush(t)
            self.last = None
        if t < self.next:
            self._check_page(t, panel, capture)
            return
        if self.last is not None and t - self.last > 1.6:
            self.flush(t)
            self.emit(self.last, "gap", through=t, reason="polling paused")
            self.page_gap = True
            self.page_since = None
        groups = []
        for side, width in ((1220, 39), (1881, 31)):
            try:
                strip = patch(capture, side, 278, width, 548)
                ys = buttons(strip, self.refs, inset=side == 1881)
            except Exception as exc:
                self.flush_intervals(t)
                self.failed(t, f"strip {side}", exc)
                continue
            if ys:
                groups.append((side, width, ys))
        if groups:
            self.active = t + 1.0
            self.flush_intervals(t)
            if len(groups) > 1:
                self.failed(t, "notices", Unavailable("multiple notification columns"))
                groups.clear()
            for side, width, ys in groups:
                # Re-read the control in the same capture as the text.
                top = min(ys) - 56
                try:
                    area = patch(
                        capture, side - 552, top, 552 + width, max(ys) + 22 - top
                    )
                    same = buttons(area[:, -width:], self.refs, top, inset=side == 1881)
                except Exception as exc:
                    self.failed(t, f"notice {side}", exc)
                    continue
                if len(same) != len(ys) or any(
                    abs(i - j) > 2 for i, j in zip(same, ys)
                ):
                    self.failed(t, f"notice {side}", Unavailable("moving notification"))
                    continue
                strip = area[:, :562].copy()
                if self.changed("notice", t, strip):
                    self.emit(t, "notice", strip, side=side, ys=ys)
        elif not self.faults:
            self.recent.pop("notice", None)
            if self.quiet is None:
                self.quiet = t
            elif t - self.quiet >= 20:
                self.flush_intervals(t)
                self.quiet = t
        self.last = t
        self._check_page(t, panel, capture)
        self.next = t + (
            0.16 if panel == "merchant" else 0.33 if t < self.active else 0.5
        )

    def _leave_page(self):
        self.opening = None
        self.page_gap = False
        self.page_since = None
        self.recent.pop("balance", None)

    def _miss(self, view, pixels):
        # Resume the normal fast opening cadence on reacquisition. Sampling
        # age is independent of the identity of the last verified visit.
        self.page_since = None
        self.recent.pop("balance", None)
        if self.opening is None:
            return
        state = page_interruption(view, pixels)
        if state == "shop":
            self._leave_page()
        elif state == "unknown":
            # Do not infer a departure. Fence off an unobservable interval
            # for this page without splitting the independent notice stream.
            self.page_gap = True

    def _check_page(self, t, panel, capture):
        # An inventory hint can arrive just after a quiet notification tick.
        # Check only the small page landmark on existing guarded callbacks.
        if panel not in ("merchant", "inventory") or t < self.next_page:
            return
        self.next_page = t + 0.16
        try:
            self._balance(t, capture)
        except Exception as exc:
            self.page_gap = True
            self.page_since = None
            self.recent.pop("balance", None)
            self.failed(t, "balance", exc)
            if panel != "merchant":
                self.next_page = t + 0.5
        if (
            self.page_since is not None
            and panel != "merchant"
            and t - self.page_since >= 1.5
        ):
            self.next_page = t + 0.33

    def _balance(self, t, capture):
        header, pixels = patch(capture, 280, 140, 105, 67, keep_pixels=True)
        if similarity(header, self.refs["page"]) < 0.88:
            self._miss(header, pixels)
            return
        self.active = t + 1.0
        grids = pair(capture)
        header = cv.resize(gray(grids[:276]), (660, 207), interpolation=cv.INTER_AREA)
        control = header[140:207, 280:385]
        page_ok = similarity(control, self.refs["page"]) >= 0.91
        if self.opening is not None and not page_ok:
            self._miss(control, grids[187:276, 373:513])
            return
        if not (
            page_ok
            and similarity(header[49:88, 260:400], self.refs["merchant"]) >= 0.89
            and similarity(header[85:130, 254:489], self.refs["earnings"]) >= 0.72
        ):
            raise Unavailable("unverified paired controls")
        if self.opening is None:
            self.opening = t
            self.page_gap = False
        if self.page_since is None:
            self.page_since = t
        if self.page_gap:
            self.recent.pop("balance", None)
        if self.changed("balance", t, grids):
            self.emit(
                t,
                "balance",
                grids,
                native=True,
                right_padding=2560 - RIGHT,
                opening=self.opening,
                **({"page_gap": True} if self.page_gap else {}),
            )
            self.page_gap = False


class Session:
    def __init__(self, folder, session, tess):
        self.folder, self.gold, self.tess = Path(folder), str(session), tess
        self.path = self.folder / "observations.sqlite3"
        self.queue = queue.Queue(12)
        self.writes = Writes()
        self.finish = self.writes.stopping
        self.stop_at = None
        self.recognized = 0
        self.saving = False
        self.wake = threading.Event()
        self.written = threading.Event()
        self.abort = threading.Event()
        self.failure = None
        self.probe = None
        self.metrics = Timings()
        self.high_water = self.drops = 0
        self.pixel_bytes = self.omitted = self.recognition_errors = 0
        self.stored = dict(gap=0, quiet=0, notice=0, balance=0)
        self.ocr_mode = "idle"
        self.sid = self.gold
        self.threads = []

    def enqueue(self, t, kind, *args, **kwargs):
        # Focus loss, capture failure and a pipe disconnect can share the
        # same system clock tick. They carry different evidence.
        if kind == "gap":
            kwargs.setdefault("role", kwargs.get("reason"))
        try:
            self.queue.put_nowait(((t, kind, *args), kwargs))
            self.high_water = max(self.high_water, self.queue.qsize())
            return True
        except queue.Full:
            self.drops += 1
            return False

    def persistence(self):
        return dict(
            input_queue=self.queue.qsize(),
            saving=self.saving,
            recognized_this_run=self.recognized,
            blocked_since=self.writes.blocked.copy(),
            retries=self.writes.retries.copy(),
            last_sqlite_code=self.writes.last.copy(),
            writer_drained=self.written.is_set(),
            workers=[thread.name for thread in self.threads if thread.is_alive()],
        )

    def guard(self, fn):
        try:
            fn()
        except Deferred as exc:
            self.failure = self.failure or f"deferred: {exc}"
            LOG.warning("Merchant shutdown deferred (%s)", exc)
            self.abort.set()
            self.wake.set()
        except Exception as exc:
            self.failure = fn.__name__ + ": " + getattr(exc, "sqlite_errorname", type(exc).__name__)
            LOG.exception("Merchant worker stopped")
            self.abort.set()
            self.wake.set()

    def _worker(self, stage):
        def commit(insert):
            self.writes.run(stage, insert, commit=True)

        store = self.writes.run(
            stage, lambda: Archive(self.path, timeout=0.05, worker=commit)
        )
        return closing(store)

    def writer(self):
        with self._worker("input") as store:
            while not self.finish.is_set() or not self.queue.empty():
                try:
                    args, kw = self.queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                tick = time.perf_counter()
                before = store.db.total_changes
                self.saving = True
                self.writes.run(
                    "input read",
                    lambda: store.add(self.stream, *args, pack_id=self.calibration, **kw),
                )
                self.saving = False
                if store.db.total_changes > before:
                    kind = "quiet" if kw.get("role") == "quiet" else args[1]
                    self.stored["gap" if store.omitted > self.omitted else kind] += 1
                self.pixel_bytes = store.used.get(self.stream, 0)
                self.omitted = store.omitted
                self.metrics.record("store", tick)
                self.wake.set()
            if self.probe.dropped is not None:
                self.writes.run(
                    "input read",
                    lambda: store.add(
                        self.stream, self.probe.dropped, "gap", through=self.stop_at,
                        reason="queue full", role="final",
                    ),
                )
                self.stored["gap"] += 1
            # No more input inserts. Include an empty stream's gap and
            # its producer boundary in the same transaction on this thread.
            store.worker = None
            self.writes.run(
                "drain", lambda: drained(store, self.sid, self.stop_at, final=self.final),
                commit=True,
            )
        self.written.set()
        self.wake.set()

    def recognize(self):
        with self._worker("fact") as store, closing(LocalOCR(self.tess)) as ocr:
            reader = Reader(self.refs)
            recovering = True
            while not self.abort.is_set():
                # Recheck after seeing the writer's fence to avoid a last-insert race.
                finished = self.written.is_set()
                self.wake.clear()
                tick = time.perf_counter()
                if self.writes.run("fact read", lambda: store.recognize(reader, ocr)):
                    self.recognized += 1
                    self.recognition_errors = store.recognition_errors
                    if ocr.disabled or ocr.handle:
                        self.ocr_mode = "command" if ocr.disabled else "library"
                    self.metrics.record("recognize", tick)
                    continue
                # Only previously drained producers and the final writer
                # fence need a completion check. Never write on idle polls.
                if recovering or finished:
                    self.writes.run("seal", lambda: complete(store.db), commit=True)
                    recovering = False
                if finished:
                    break
                if not self.abort.is_set():
                    self.wake.wait(2)

    def start(self):
        config = self.folder / "refs.npz"
        self.calibration = sha256(config.read_bytes()).hexdigest()
        with np.load(config, allow_pickle=False) as source:
            self.refs = dict(source)
        expected = {
            "close": (22, 23),
            "merchant": (26, 116),
            "earnings": (20, 197),
            "page": (37, 71),
            "ex": (23, 34),
            "empty": (38, 38),
        }
        for k, shape in expected.items():
            v = self.refs[k]
            if v.shape != shape or v.dtype != np.uint8 or not np.ptp(v):
                raise ValueError("invalid private control: " + k)
        started = time.time()

        def open_stream():
            with closing(Archive(self.path, timeout=0.05)) as store:
                return begin(store, self.gold, started)

        # Only the isolated companion starts a producer. Bound startup,
        # even if another process has a long-lived transaction.
        self.sid = self.writes.run("startup", open_stream, deadline=time.monotonic() + 5)
        self.stream = "live/" + self.sid
        self.probe = Probe(self.refs, self.enqueue)
        for fn in [self.writer, self.recognize]:
            thread = threading.Thread(
                target=self.guard,
                args=(fn,),
                name="merchant-" + fn.__name__,
                daemon=True,
            )
            thread.start()
            self.threads.append(thread)

    def poll(self, t, eligible, panel, capture):
        if not self.probe or not self.threads[0].is_alive():
            return
        tick = time.perf_counter()
        grabs = 0

        def measured(*args):
            nonlocal grabs
            grabs += 1
            start = time.perf_counter()
            try:
                pixels = capture(*args)
                measured.rejection = getattr(capture, "rejection", None)
                return pixels
            finally:
                self.metrics.record(
                    "paired_grab" if args[2] == RIGHT else "strip_grab", start
                )

        self.probe.poll(t, eligible, panel, measured)
        if grabs:
            self.metrics.record("trigger" if grabs > 2 else "idle", tick)

    def close(self, final=True, timeout=3.5):
        if not self.probe or self.finish.is_set():
            return False
        self.stop_at = time.time()
        self.final = final
        self.probe.flush(self.stop_at)
        deadline = time.monotonic() + timeout
        self.writes.stop_by(deadline)
        self.wake.set()
        for worker in self.threads:
            worker.join(max(0, deadline - time.monotonic()))
        if not self.written.is_set() or not final:
            return False
        try:
            return self.writes.run(
                "closure check", lambda: self.sid in closed_sessions(self.path, timeout=0.02)
            )
        except Deferred:
            return False


class Timings:
    """Bounded per-stage samples for local diagnostics, in milliseconds."""

    def __init__(self):
        self.times = {}
        self.counts = {}
        self.lock = threading.Lock()

    def record(self, name, start):
        elapsed = (time.perf_counter() - start) * 1000
        with self.lock:
            if name not in self.times:
                self.times[name] = deque(maxlen=256)
            self.times[name].append(elapsed)
            self.counts[name] = self.counts.get(name, 0) + 1

    def snapshot(self):
        with self.lock:
            return {
                k: dict(
                    count=self.counts[k],
                    median_ms=round(statistics.median(v), 3),
                    p95_ms=round(sorted(v)[math.ceil(0.95 * len(v)) - 1], 3),
                )
                for k, v in self.times.items()
            }


@contextmanager
def companion(folder, session, tess=None):
    """Injected capture entry point used by the private offline replay."""
    instance = Session(folder, session, tess or ocr_binary())
    with ownership(folder):
        instance.start()
        try:
            yield instance
        finally:
            instance.close()


def ocr_binary():
    local = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
    return str(local) if local.is_file() else shutil.which("tesseract") or "tesseract"
