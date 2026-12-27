"""Opt-in NPC offer evidence on the inventory probe. No screen loop or accounting."""
from contextlib import closing
from datetime import datetime, timezone
import json
from queue import Empty, Queue
from threading import Thread
import time
from uuid import uuid4

import cv2
import numpy as np

import activity_reader
from npc_tooltip import BOX, Reader


def vendor(capture):
    # The ordinary confirmed heading can be cached for 550 ms. Recheck on
    # this sample, including the buyback underline, before retaining anything.
    box = tuple(v*4//3 for v in activity_reader.HEADINGS)
    shot = capture(*box)
    if shot is None:
        return False
    gray = cv2.cvtColor(np.asarray(shot), cv2.COLOR_BGRA2GRAY)
    gray = cv2.resize(gray, activity_reader.HEADINGS[2:], interpolation=cv2.INTER_AREA)
    # A lit Buyback underline with an obscured label can pass the shared
    # panel classifier as vendor. Abstain locally on that conflict.
    return activity_reader.heading(gray) == "vendor" and gray[222:225, 441:511].mean() <= 100


class Offers:
    """Recorder owns metadata and acquisition. One expendable decoder, one waiting slot."""
    def __init__(self, session):
        self.session = session
        self.reader = Reader()
        self.todo, self.done = Queue(1), Queue(2)
        self.worker = None
        self.closed = False
        self.pending = {}
        self.rows = []
        self.scope = self.visit = self.previous = None
        self.next = self.serial = 0

    def _work(self):
        with closing(self.reader.engine) as engine:
            # First verified NPC crop can precede the first hover. Warm the
            # private engine here, never at login or on the recorder thread.
            try:
                engine.start()
            except Exception:
                pass  # Reader still retains highlights and reports unavailable OCR.
            self._decode()

    def _decode(self):
        while not self.closed:
            try:
                seq, pixels, visit = self.todo.get(timeout=.25)
            except Empty:
                continue
            try:
                result = self.reader.read(pixels, visit)
                json.dumps(result, allow_nan=False)
            except Exception as exc:
                result = dict(gap="decode "+type(exc).__name__)
            finally:
                del pixels
            self.done.put_nowait((seq, result))

    def _emit(self, seq, result):
        meta = self.pending.pop(seq)
        # Suppress identical adjacent reads only. Never compare through a
        # missing sample, an opening boundary, or an out-of-order completion.
        if self.previous != (seq-1, meta["visit"], result):
            self.rows.append(dict(meta, **result))
        self.previous = seq, meta["visit"], result

    def drain(self, *, final=False):
        if final:
            self.closed = True
        while True:
            try:
                self._emit(*self.done.get_nowait())
            except Empty:
                break
        if final:
            for seq in list(self.pending):
                self._emit(seq, dict(gap="unfinished at shutdown"))
        rows, self.rows = self.rows, []
        for row in rows:
            row["receipt"] = time.time()
        return rows

    def sample(self, probe, key, area, seed, panel, visibility, capture, cursor, clear,
               *, pressured=False, budget=.08):
        """Only after primary work, on its thread. Never wait for optional capacity."""
        if (self.closed or panel != "vendor" or key is None or not probe.opening
                or probe.audit or visibility not in ("visible", "unreadable")):
            self.scope = None
            return
        scope = key, probe.opening, area, seed
        if self.scope != scope:
            self.scope = scope
            self.visit = uuid4().hex
        if time.monotonic() < self.next:
            return
        started = time.monotonic()
        self.next = started+1/6
        self.serial += 1
        seq = self.serial
        meta = dict(id=f"{self.visit}/{seq}", visit=self.visit, opening=probe.opening,
                    session=self.session, area=area, seed=seed, panel=panel,
                    utc=datetime.now(timezone.utc).isoformat())
        self.pending[seq] = meta
        try:
            if pressured:
                self._emit(seq, dict(gap="recorder busy"))
                return
            if probe.pending.full() or self.todo.full() or len(self.pending) > 2:
                self._emit(seq, dict(gap="busy"))
                return
            x, y, w, h = BOX

            def owned():
                cursor()  # Existing foreground and stationary client-origin guard.
                return all(clear(x+i, y+j) for i in (*range(0, w, 64), w-1)
                           for j in (*range(0, h, 64), h-1))

            if not owned():
                self._emit(seq, dict(gap="covered"))
                return
            if time.monotonic()-started >= budget:
                self._emit(seq, dict(gap="no idle budget"))
                return
            self.next = time.monotonic()+1/6
            meta["utc"] = datetime.now(timezone.utc).isoformat()
            shot = capture(*BOX)
            if shot is None or not owned() or not vendor(capture):
                self._emit(seq, dict(gap="guard or panel changed"))
                return
            pixels = np.asarray(shot)  # MSS owns this grab. No disk or RGB copy.
            if pixels.shape != (h, w, 4) or pixels.dtype != np.uint8:
                self._emit(seq, dict(gap="unsupported crop"))
                return
            if not self.worker:
                worker = Thread(target=self._work, daemon=True, name="npc-tooltip")
                worker.start()
                self.worker = worker
            elapsed = time.monotonic()-started
            meta["grab_ms"] = round(1000*elapsed, 2)
            if elapsed > budget:
                meta["overrun"] = True
                self.next = time.monotonic()+1/6
            self.todo.put_nowait((seq, pixels, self.visit))
        except Exception as exc:
            self._emit(seq, dict(gap="sample "+type(exc).__name__))
