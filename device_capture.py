"""Fresh game item copies only. No keystrokes, clipboard writes or separate polling.

The recorder supplies a successful tick. Only a changed sequence in one
continuous foreground Atlas view can schedule a read. One worker, no backlog.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from queue import Queue, Empty
from threading import Thread
from types import SimpleNamespace
from uuid import uuid4

from map_device import device_copy, project


class Windows:
    def __init__(self):
        import win32clipboard
        self.clip = win32clipboard

    def sequence(self):
        return self.clip.GetClipboardSequenceNumber()

    def owns(self, hwnd, pid):
        import win32gui
        import win32process
        try:
            owner = self.clip.GetClipboardOwner()
        except self.clip.error:
            return False  # a clipboard without a verifiable owner
        return (owner and win32gui.GetForegroundWindow() == hwnd
                and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
                and win32process.GetWindowThreadProcessId(owner)[1] == pid)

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
        # Never open an unrelated owner's clipboard. Keep delayed rendering
        # off the recorder thread. No synthesized input or clipboard retries.
        if not valid():
            return
        self.clip.OpenClipboard()
        try:
            if valid() and self.clip.IsClipboardFormatAvailable(13):  # CF_UNICODETEXT
                # Even a game-owned selection need not be an item. Bound the
                # transient read before copying or decoding any text.
                import ctypes as ct
                handle = self.clip.GetClipboardDataHandle(13)
                size = ct.WinDLL("kernel32").GlobalSize
                size.restype = ct.c_size_t
                if 0 < size(ct.c_void_p(int(handle))) <= 65536 and valid():
                    return self.clip.GetClipboardData(13)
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
        self.ready = Queue(1)
        self.closed = False
        self.retry = []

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
            raise
        if not seq:
            self.armed = None
            return
        self.armed = scope, seq
        if not previous or previous[0] != scope or previous[1] == seq:
            return
        if not self.source.owns(hwnd, self.pid):
            return
        # Hidden wallets can run between two normal client-log polls. Defer
        # to that poll if the scene might have changed, without reading text.
        stat = ctx.path.stat()
        if (self.pending or self.retry or ctx.partial or ctx.identity != stat.st_ino
                or ctx.offset != stat.st_size):
            self.armed = previous
            return
        at = datetime.now(timezone.utc).isoformat()
        meta = dict(id=uuid4().hex, session=self.session, player=ctx.watch,
                    pid=str(self.pid), at=at, utc=at, source_tick=tick)
        self.pending = meta
        try:
            Thread(target=self._read, args=(scope, seq, meta), daemon=True,
                   name="device-copy").start()
        except Exception:
            self.ready.put_nowait(dict(meta, kind="gap", reason="worker unavailable"))

    def _read(self, scope, seq, meta):
        hwnd = scope[0]

        def valid():
            return (not self.closed and self.armed == (scope, seq) and self.source.sequence() == seq
                    and self.source.owns(hwnd, self.pid))

        row = None
        try:
            if self.source.eligible(self.pid, meta["player"]):
                current = valid()
                text = self.source.read(valid) if current else None
                if not current or not valid():
                    row = dict(meta, kind="gap", reason="copy superseded")
                elif isinstance(text, str) and len(text) <= 16000:
                    ctx = SimpleNamespace(scene="Atlas", pid=self.pid, watch=meta["player"])
                    row = device_copy(ctx, id=meta["id"], at=meta["at"], session=self.session,
                                      player=ctx.watch, foreground_pid=self.pid, text=text)
                    if row:
                        row.update(meta)
        except Exception:
            # Never include clipboard data or exception arguments in diagnostics.
            row = dict(meta, kind="gap", reason="copy unavailable")
        self.ready.put_nowait(row)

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
            row = self.ready.get_nowait()
        except Empty:
            if not final:
                return []
            row = dict(self.pending, kind="gap", reason="unfinished at shutdown")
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
                if e.get("kind") in ("entry", "login"):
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
