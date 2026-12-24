"""Read-only category references for offline review. Never registers a selector."""
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
import logging
import queue
import threading
from pathlib import Path

import cv2
import numpy as np

from exchange_labels import COLUMNS, heading_side
from selector_evidence import make_page, save

LOG = logging.getLogger(__name__)

# Coordinates relative to the centered picker at (480,72) in recording space.
# Also cover the left-aligned picker when inventory is open.
ORIGIN = {"centered": 480, "inventory": 147}
LIMIT = {"essences": 48, "delirium": 24, "all": 24, "other": 16}
INTERVAL = 0.35
MAX_BYTES = 64 * 1024 * 1024


@lru_cache(maxsize=3)
def _template(key):
    path = Path(__file__).parent / "templates" / f"picker_{key}.png"
    ref = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if ref is None:
        raise ValueError("Missing picker reference")
    if key == "all":
        return cv2.resize(ref, (39, 29), interpolation=cv2.INTER_AREA)
    return ref


def _tab(gray):
    # Search only the menu. Popular can disappear, changing the row numbers.
    def find(key, start, end):
        fit, (_, y) = cv2.minMaxLoc(
            cv2.matchTemplate(
                gray[start - 27 : end - 27, 2:100], _template(key), cv2.TM_CCOEFF_NORMED
            )
        )[1::2]
        if fit < 0.79:
            return None
        mid = start - 27 + y + _template(key).shape[0] // 2
        return mid, np.median(gray[mid - 6 : mid + 6, 130:161])

    tab = find("all", 69, 118)
    if not tab:
        return None
    # Owned and Popular can both precede Currency on the Have side.
    labels = [find(key, 150, 316) for key in ("essences", "delirium")]
    if not all(labels) or not 38 <= labels[1][0] - labels[0][0] <= 44:
        return None
    active = []
    for key, (_, light) in zip(("all", "essences", "delirium"), (tab, *labels)):
        if 140 <= light <= 185:
            active.append(key)
        elif not 75 <= light <= 125:
            return None
    if len(active) > 1:
        return None
    return active[0] if active else "other"


def read_page(capture, layout):
    """Capture once through the merchant foreground/coverage guard. Discard everything except labels."""
    if layout not in ORIGIN:
        return None
    # Exclude the search box below the grid. The hint never establishes identity.
    shot = capture((ORIGIN[layout] + 42) * 4 // 3, 132, 1176, 1084)
    if shot is None:
        return None
    pixels = np.frombuffer(shot.bgra, np.uint8).reshape(1084, 1176, 4)
    rgb = cv2.cvtColor(
        cv2.resize(pixels[:32, 524:636], (84, 24), interpolation=cv2.INTER_AREA),
        cv2.COLOR_BGRA2RGB,
    )
    side = heading_side(rgb)
    if not side:
        return None
    menu = cv2.resize(
        cv2.cvtColor(pixels[:388, :232], cv2.COLOR_BGRA2GRAY),
        (174, 291),
        interpolation=cv2.INTER_AREA,
    )
    tab = _tab(menu)
    if not tab:
        return None
    # Same columns and vertical phase as exchange_labels.columns. No search,
    # icon, quantity, balance, name of player or surrounding screen.
    strips = [
        cv2.cvtColor(pixels[96:, left : left + 236], cv2.COLOR_BGRA2GRAY)
        for left in ((x - 1) // 3 * 4 - 696 for x in COLUMNS)
    ]
    return make_page(side, tab, np.hstack(strips))


def same_page(first, second):
    """For collection only. Moving parchment can change the exact page digest."""
    if first[0] == second[0]:
        return True
    if first[0].rsplit("-", 1)[0] != second[0].rsplit("-", 1)[0]:
        return False
    a, b = first[1] > 190, second[1] > 190
    changed = a ^ b
    if changed.sum() > .025 * np.count_nonzero(a | b):
        return False
    # Reject concentrated change (e.g. a word or cursor) on a mostly stable page.
    blocks = cv2.resize(changed.astype(np.float32), (12, 18), interpolation=cv2.INTER_AREA)
    return blocks.max() < .03


class Collector:
    """One bounded queue. No OCR, disk or compression on the sampler's path."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.out = queue.Queue(maxsize=2)
        self.stop = threading.Event()
        self.worker = None
        self.previous = None
        self.next = 0
        self.layout = None
        self.last = None
        self.errors = self.dropped = self.saved = self.checked = self.attempts = 0
        self.state = "waiting"
        self.fault = None
        self.counts = Counter()
        self.total = 0
        self.seen = set()
        self.pending = set()

    def health(self):
        return dict(
            state=self.state,
            attempts=self.attempts,
            checked=self.checked,
            saved=self.saved,
            latest=self.last,
            errors=self.errors,
            fault=self.fault,
            dropped=self.dropped,
            pages=self.counts.copy(),
            bytes=self.total,
        )

    def _error(self, exc):
        self.errors += 1
        self.state = "error"
        self.fault = type(exc).__name__
        if self.errors == 1:
            LOG.warning("Picker reference collection unavailable (%s)", self.fault)

    def _store(self, page, stamp, layout):
        key = page[0]
        tab = key.split("-")[1]
        if key in self.seen:
            return
        if self.counts[tab] >= LIMIT[tab] or self.total + 1024**2 > MAX_BYTES:
            self.state = "limit"
            return
        if save(self.folder, page, stamp=stamp, layout=layout):
            self.saved += 1
            self.last = stamp
            self.total += (self.folder / key).stat().st_size
            self.counts[tab] += 1
        self.seen.add(key)
        self.state = "saved"

    def _write(self):
        try:
            for f in self.folder.glob("*-*-*.png"):
                self.seen.add(f.name)
                self.total += f.stat().st_size
                self.counts[f.name.split("-")[1]] += 1
            while not self.stop.is_set() or not self.out.empty():
                try:
                    args = self.out.get(timeout=0.2)
                except queue.Empty:
                    continue
                try:
                    self._store(*args)
                except Exception as exc:
                    self._error(exc)
                finally:
                    self.pending.discard(args[0][0])
        except Exception as exc:
            self._error(exc)

    def poll(self, t, hint, capture):
        if (
            not capture
            or not isinstance(hint, str)
            or hint not in ORIGIN
            or self.stop.is_set()
        ):
            self.previous = self.layout = None
            return
        if t < self.next:
            return
        previous = (
            self.previous if hint == self.layout and t - self.next < 0.5 else None
        )
        self.next = t + INTERVAL
        self.previous = None
        self.layout = hint
        self.attempts += 1
        try:
            page = read_page(capture, hint)
            if not page:
                self.state = "unconfirmed"
                return
            self.checked += 1
            self.previous = page
            if not previous or not same_page(previous, page):
                self.state = "sampling"
                return
            if previous[0] in self.seen or page[0] in self.seen:
                if previous[0] in self.seen:
                    self.previous = previous
                self.next = t + 0.65
                self.state = "seen"
                return
            if previous[0] in self.pending or page[0] in self.pending:
                if previous[0] in self.pending:
                    self.previous = previous
                return
            if self.worker is None:
                self.worker = threading.Thread(
                    target=self._write, name="picker-labels", daemon=True
                )
                self.worker.start()
            if not self.worker.is_alive():
                self.state = "write_failed"
                return
            self.pending.add(page[0])
            self.out.put_nowait((page, datetime.now(timezone.utc).isoformat(), hint))
        except queue.Full:
            self.pending.discard(page[0])
            self.dropped += 1
        except Exception as exc:
            self._error(exc)

    def close(self):
        self.stop.set()
        if self.worker and self.worker.ident is not None:
            self.worker.join(timeout=0.55)
