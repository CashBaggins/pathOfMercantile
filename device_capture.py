"""Fresh game item copies only. No keystrokes, clipboard writes or separate polling.

The recorder supplies a successful tick. Only a changed sequence in one
continuous foreground Atlas view can schedule a read. One worker, no backlog.
"""
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from queue import Queue, Empty
from threading import Thread
from time import sleep
from types import SimpleNamespace
from uuid import uuid4

from map_device import device_copy, project


# Off the recorder thread only. One immediate attempt, then 100 ms total
# backoff (a visible-wallet tick is 80 ms). No polling after a lost scope.
_RETRY_DELAYS = (0, .01, .03, .06)


class _Transient(Exception):
    """Only fixed, non-content reason codes cross the worker boundary."""


class Windows:
    def __init__(self):
        import win32clipboard
        self.clip = win32clipboard

    def sequence(self):
        return self.clip.GetClipboardSequenceNumber()

    def owns(self, hwnd, pid):
        import win32gui
        import win32process
        if (win32gui.GetForegroundWindow() != hwnd
                or win32process.GetWindowThreadProcessId(hwnd)[1] != pid):
            return False
        try:
            owner = self.clip.GetClipboardOwner()
        except self.clip.error as exc:
            if exc.winerror == 0:  # NULL with no Windows error
                return None
            raise
        if not owner:
            return None
        return (win32process.GetWindowThreadProcessId(owner)[1] == pid
                and win32gui.GetForegroundWindow() == hwnd)

    @staticmethod
    def eligible(pid, player):
        import ctypes as ct
        from ctypes import wintypes as wt
        import win32api
        import win32event
        import gameplay_log

        # The preparation collector has a fixed default profile. Also check
        # the active profile if the recorder is scoped to another character.
        for name in {gameplay_log.DEFAULT_CHARACTER, player}:
            try:
                mutex = win32event.OpenMutex(0x100000, False, fr"Local\{name}_CollectMaps")
            except win32api.error as exc:
                if exc.winerror != 2:  # only FILE_NOT_FOUND means definitely absent
                    raise
            else:
                mutex.Close()
                return False
        query = ct.WinDLL("kernel32").QueryFullProcessImageNameW
        buf = ct.create_unicode_buffer(2048)
        size = wt.DWORD(len(buf))
        handle = win32api.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        try:
            if not query(wt.HANDLE(int(handle)), 0, buf, ct.byref(size)):
                return False
            return Path(buf.value).name.lower() in {
                "pathofexile.exe", "pathofexilesteam.exe", "pathofexile_x64.exe",
                "pathofexile_x64steam.exe"}
        finally:
            handle.Close()

    def read(self, valid):
        # Called only by the worker. Revalidate before open and under the
        # lock. Never hold it across a retry or while parsing.
        from pywintypes import error as WinError
        if not valid():
            return
        try:
            self.clip.OpenClipboard()
        except WinError as exc:
            if exc.winerror in (0, 5):  # temporary OpenClipboard contention
                raise _Transient("busy") from None
            raise
        try:
            if valid():
                if not self.clip.IsClipboardFormatAvailable(13):  # CF_UNICODETEXT
                    raise _Transient("no_unicode")
                # Even a game-owned selection need not be an item. Bound the
                # transient read before copying or decoding any text.
                import ctypes as ct
                handle = self.clip.GetClipboardDataHandle(13)
                if not handle:
                    raise _Transient("render_unavailable")
                size = ct.WinDLL("kernel32").GlobalSize
                size.restype = ct.c_size_t
                if 0 < size(ct.c_void_p(int(handle))) <= 65536 and valid():
                    return self.clip.GetClipboardData(13)
        except WinError as exc:
            if exc.winerror in (0, 5):
                raise _Transient("render_unavailable") from None
            raise
        finally:
            self.clip.CloseClipboard()


def optional(session, pid):
    if (pid > 0 and os.getenv("POM_DEVICE_COPIES", "1") == "1"
            and os.getenv("POM_CAPTURE_EVIDENCE", "1") == "1"):
        return Copies(session, pid, Windows())


class Copies:
    def __init__(self, session, pid, source):
        self.session, self.pid, self.source = session, pid, source
        self.armed = self.pending = None
        self.pending_owned = False
        self.ready = Queue(1)
        self.closed = False
        self.retry = []
        self.deferred = False
        self.counts = Counter()

    def sample(self, ctx, hwnd, tick):
        previous = self.armed
        if (self.closed or not hwnd or ctx.scene != "Atlas" or ctx.pid != self.pid
                or not ctx.watch or ctx.offset is None):
            self.armed = None
            return
        scope = hwnd, ctx.watch, ctx.revision
        try:
            seq = self.source.sequence()
        except Exception:
            self.armed = None
            self.counts["sequence_error"] += 1
            raise
        if not seq:
            if self.armed or not self.counts["no_sequence"]:
                self.counts["no_sequence"] += 1
            self.armed = None
            return
        if not previous or previous[0] != scope:
            self.armed = scope, seq
            self.deferred = False
            self.counts["armed"] += 1
            return
        if previous[1] != seq:
            # Invalidate a slow worker immediately. Never re-use an arm across
            # a focus break, even if the same window and sequence return.
            self.armed = scope, seq
            self.deferred = False
        elif not self.deferred:
            return
        try:
            owned = self.source.owns(hwnd, self.pid)
        except Exception:
            self.counts["owner_error"] += 1
            self.deferred = False
            raise
        if owned is False:
            self.deferred = False
            self.counts["other_owner_or_focus"] += 1
            return
        # The next ordinary log poll must validate the same scope. Never
        # rewind the arm to keep an earlier worker eligible for a replacement.
        try:
            stat = ctx.path.stat()
        except OSError:
            self.counts["log_unavailable"] += 1
            self.armed = None
            raise
        if (self.pending or self.retry or ctx.partial or ctx.identity != stat.st_ino
                or ctx.offset != stat.st_size):
            if not self.deferred:
                self.counts["deferred_worker" if self.pending or self.retry else "deferred_log"] += 1
            self.deferred = True
            return
        self.deferred = False
        at = datetime.now(timezone.utc).isoformat()
        meta = dict(id=uuid4().hex, session=self.session, player=ctx.watch,
                    pid=str(self.pid), at=at, utc=at, source_tick=tick)
        self.pending = meta
        self.pending_owned = bool(owned)
        try:
            Thread(target=self._read, args=(self.armed, meta), daemon=True,
                   name="device-copy").start()
        except Exception:
            row = dict(meta, kind="gap", reason="worker unavailable") if owned else None
            self.ready.put_nowait((row, "worker_unavailable", 0))

    def _read(self, arm, meta):
        scope, seq = arm
        hwnd = scope[0]

        def valid():
            if self.closed or self.armed is not arm or self.source.sequence() != seq:
                return False
            owner = self.source.owns(hwnd, self.pid)
            if owner is None:
                raise _Transient("owner_unverified")
            if owner:
                self.pending_owned = True
            return bool(owner)

        row = None
        for retries, delay in enumerate(_RETRY_DELAYS):
            if delay:
                sleep(delay)
            try:
                if not valid():
                    status = "superseded"
                    break
                if not self.source.eligible(self.pid, meta["player"]):
                    status = "excluded_source"
                    break
                text = self.source.read(valid)
                if not valid():
                    status = "superseded"
                elif isinstance(text, str) and len(text) <= 16000:
                    ctx = SimpleNamespace(scene="Atlas", pid=self.pid, watch=meta["player"])
                    row = device_copy(ctx, id=meta["id"], at=meta["at"], session=self.session,
                                      player=ctx.watch, foreground_pid=self.pid, text=text)
                    status = "parsed" if row else "not_device"
                    if row:
                        row.update(meta)
                else:
                    status = "no_bounded_text"
                break
            except _Transient as exc:
                status = exc.args[0]
            except Exception:
                # No exception arguments, raw data, owner/window or sequence IDs.
                status = "unavailable"
                break
        # An unowned change is not evidence of a game action. In particular
        # it must not reset an existing selection in the device projection.
        if self.pending_owned and status in (
                "busy", "owner_unverified", "render_unavailable", "unavailable", "superseded"):
            reason = "copy superseded" if status == "superseded" else "copy unavailable"
            row = dict(meta, kind="gap", reason=reason)
        self.ready.put_nowait((row, status, retries))

    def drain(self, *, final=False):
        if final:
            self.closed = True
            self.armed = None
        if self.retry:
            rows, self.retry = self.retry, []
            return rows
        if not self.pending:
            return []
        try:
            row, status, retries = self.ready.get_nowait()
            self.counts[status] += 1
            if retries:
                self.counts["retries"] += retries
        except Empty:
            if not final:
                return []
            row = (dict(self.pending, kind="gap", reason="unfinished at shutdown")
                   if self.pending_owned else None)
        self.pending = None
        return [row] if row else []


def project_session(db, session, player):
    """Read-only replacement projection for one complete scoped recorder history.

    The device worker can arrive in another state. Replay against its source
    tick after that tick's client events. Keep the original client timestamps
    (whole seconds) and copy observation times, never sort on truncated UTC.
    """
    head = db.execute("SELECT ended FROM gold_sessions WHERE id=?", (session,)).fetchone()
    if not head or not player:
        raise ValueError("Expected a recorded session and player")
    order = []

    def add(t, ref, kind, **data):
        at = data.get("utc") or datetime.fromtimestamp(t, timezone.utc).isoformat()
        # A persisted downtime interval can start exactly at the last
        # successful tick, including the tick on which a copy was observed.
        phase = 2 if kind == "gap" else 0
        order.append((t, phase, dict(session=session, player=player, id=ref, kind=kind, at=at, **data)))

    gap = False
    for start, focus, encoded in db.execute(
            "SELECT start,focus,trace FROM gold_states WHERE session=? ORDER BY start", (session,)):
        trace = json.loads(encoded or "{}")
        missing = focus == "unobserved" or not trace.get("log") or trace.get("watch") != player
        if missing and not gap:
            add(start, f"gap/{start}", "gap")
        gap = missing
        # A loss of foreground or missing wallet coverage cannot invalidate
        # an independently captured entry from the scoped client log.
        if trace.get("watch") == player:
            for i, e in enumerate(trace.get("events", ())):
                if e.get("kind") in ("entry", "login", "death"):
                    add(start, f"log/{start}/{i}", **e)
        for e in trace.get("device_v1", ()):
            if (e.get("session") == session and e.get("player") == player
                    and e.get("kind") in ("device_copy", "gap")):
                order.append((e["source_tick"], 1, e))
    events = [e for _, _, e in sorted(order, key=lambda r: r[:2])]
    if head[0] is not None:
        events.append(dict(kind="end", session=session, player=player, id="end",
                           at=datetime.fromtimestamp(head[0], timezone.utc).isoformat()))
    return project(events)
