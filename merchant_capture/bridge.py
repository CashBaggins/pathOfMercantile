"""Lightweight parent end of the observer. No capture, SQLite or OCR imports."""
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time


# Share the stop budget with the companion. Expiry never kills a writer.
CHILD_WAIT = 6.0
EXCHANGE_UNFINISHED = 3


class Bridge:
    def __init__(self, profile, session):
        self.profile = Path(profile)
        self.session = session
        self.pending = queue.Queue(1)
        self.child = None
        self.sender = None
        self.game_ended = False
        self.warned = False

    def warn(self):
        if not self.warned:
            self.warned = True
            print(
                "Merchant evidence unavailable. Gold observation continues.", flush=True
            )

    def start(self):
        try:
            flags = (
                subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
                if os.name == "nt"
                else 0
            )
            self.child = subprocess.Popen(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "merchant_capture.runtime",
                    str(self.profile),
                    self.session,
                ],
                cwd=Path(__file__).resolve().parents[1],
                stdin=subprocess.PIPE,
                bufsize=0,
                creationflags=flags,
                env=dict(
                    os.environ,
                    OPENBLAS_NUM_THREADS="1",
                    OMP_NUM_THREADS="1",
                    MKL_NUM_THREADS="1",
                    OMP_THREAD_LIMIT="1",
                ),
            )
            self.sender = threading.Thread(target=self.send, daemon=True)
            self.sender.start()
        except Exception:
            if self.child is not None:
                self.child.stdin.close()
            self.warn()
        return self

    def send(self):
        try:
            with self.child.stdin as pipe:
                while True:
                    item = self.pending.get()
                    pipe.write((json.dumps(item) + "\n").encode("ascii"))
                    if "stop" in item:
                        return
        except (OSError, ValueError):
            self.warn()

    def offer(self, message):
        # The game thread must never wait on a pipe, recognition, or a stale tick.
        try:
            self.pending.get_nowait()
        except queue.Empty:
            pass
        self.pending.put_nowait(message)

    def poll(self, hwnd, pid, eligible, panel, *, exchange_hint=False, selector_hint=None):
        try:
            if not self.sender or not self.sender.is_alive():
                self.warn()
                return
            self.offer(
                dict(
                    t=time.monotonic(),
                    hwnd=int(hwnd or 0),
                    pid=int(pid or 0),
                    eligible=bool(eligible),
                    panel=panel,
                    exchange_hint=bool(exchange_hint),
                    selector_hint=selector_hint,
                )
            )
        except Exception:
            self.warn()

    def close(self):
        if not self.child:
            return
        try:
            stop = dict(stop=True, final=self.game_ended)
            try:
                self.pending.put(stop, timeout=0.2)
            except queue.Full:
                self.offer(stop)
            if self.sender:
                self.sender.join(timeout=0.25)
            # Called after the gold database commits its last state. Never hold
            # the recording lifecycle hostage to a stalled recognizer.
            code = self.child.wait(timeout=CHILD_WAIT)
            if code == EXCHANGE_UNFINISHED:
                print(
                    "Exchange capture unfinished at shutdown. Check capture health.",
                    flush=True,
                )
            elif code:
                self.warn()
        except subprocess.TimeoutExpired:
            print(
                "Capture shutdown pending. Only committed inputs are recoverable.",
                flush=True,
            )
        except Exception:
            self.warn()
