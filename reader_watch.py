"""Private diagnostics for a missing wallet heartbeat. Never drive the reader."""
import ctypes
from ctypes import wintypes as wt
from datetime import datetime, timezone
import json
import os
import sys
import threading
import time

from currency_status import STALE_SECONDS


class _GuiInfo(ctypes.Structure):
    _fields_ = [("size", wt.DWORD), ("flags", wt.DWORD),
                ("windows", wt.HWND * 6), ("caret", wt.RECT)]


def _ui_state(thread_id, native_id):
    # No locals, arguments, source lines, window identities or input.
    stack = []
    frame = sys._current_frames().get(thread_id)
    while frame is not None and len(stack) < 8:
        code = frame.f_code
        stack.append(f"{os.path.basename(code.co_filename)[:48]}:{code.co_name[:48]}:{frame.f_lineno}")
        frame = frame.f_back
    info = _GuiInfo()
    info.size = ctypes.sizeof(info)
    flags = None
    if ctypes.windll.user32.GetGUIThreadInfo(native_id, ctypes.byref(info)):
        flags = [label for bit, label in ((2, "move/size"), (4, "menu"), (8, "system menu"),
                                          (16, "popup"), (32, "alt-tab")) if info.flags & bit]
    return dict(stack=stack, windows_mode=flags)


class ReaderWatch:
    """Sleep until the same deadline used by displays. One sample per gap."""

    def __init__(self, profile):
        self.path = profile / "live" / "reader-health.jsonl"
        self.ui = threading.get_ident(), threading.get_native_id()
        self.changed = threading.Condition()
        self.closed = False
        self.phase = "starting"
        self.error = None
        self.last = self.dispatch = self.poll = time.monotonic()
        self.recovery = None
        self.thread = threading.Thread(target=self._run, name="Wallet diagnostics", daemon=True)
        self.thread.start()

    def published(self):
        now = time.monotonic()
        with self.changed:
            gap = now - self.last
            if gap >= STALE_SECONDS:
                # The process itself may have been suspended through the deadline.
                self.recovery = gap
                self.changed.notify()
            self.last = now
            self.error = None

    def _record(self, event, **fields):
        try:
            row = dict(at=datetime.now(timezone.utc).isoformat(), pid=os.getpid(), event=event, **fields)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size >= 32768:
                self.path.replace(self.path.with_suffix(".previous.jsonl"))
            with self.path.open("a", encoding="utf8") as stream:
                stream.write(json.dumps(row, separators=(",", ":")) + "\n")
        except OSError:
            pass  # An unavailable diagnostic log must not affect publication.

    def _run(self):
        while True:
            with self.changed:
                if self.closed:
                    return
                if self.recovery is not None:
                    event, fields = "resumed", dict(gap_s=round(self.recovery, 3))
                    self.recovery = None
                else:
                    now = time.monotonic()
                    elapsed = now - self.last
                    if elapsed < STALE_SECONDS:
                        self.changed.wait(STALE_SECONDS - elapsed)
                        continue
                    event = "stale"
                    fields = dict(gap_s=round(elapsed, 3), phase=self.phase, error=self.error,
                                  dispatch_age_s=round(now-self.dispatch, 3),
                                  poll_age_s=round(now-self.poll, 3))
            if event == "stale":
                try:
                    fields.update(_ui_state(*self.ui))
                except Exception:
                    fields["stack"] = None
            self._record(event, **fields)
            if event == "stale":
                with self.changed:
                    self.changed.wait_for(lambda: self.closed or self.recovery is not None)

    def close(self):
        with self.changed:
            self.closed = True
            self.changed.notify()
        self.thread.join()
