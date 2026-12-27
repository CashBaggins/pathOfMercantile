"""Transient teleprompter feedback from saved device_copy observations only."""
import json
import logging
import time
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont


# Allow two normal board refreshes for delayed commits. Never replay a backlog.
FRESH = 6
HOLD, FADE = 2.4, 0.6
PAGE = 4


@dataclass(frozen=True)
class Copy:
    key: tuple
    when: float
    kind: str
    name: str
    tier: int | None


def _copy(event, scope, start, now):
    if not isinstance(event, dict) or event.get("kind") != "device_copy":
        return
    if (event.get("session"), event.get("player")) != scope:
        return
    item, uid = event.get("item"), event.get("id")
    if not isinstance(uid, str) or not uid.strip() or not isinstance(item, dict):
        return
    kind = item.get("kind")
    if kind not in ("waystone", "tablet"):
        return
    try:
        stamp = datetime.fromisoformat(event.get("utc") or event.get("at"))
        if stamp.tzinfo is None:
            return
        when = stamp.timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        return
    if when < start or not 0 <= now - when <= FRESH:
        return
    name, tier = item.get("name"), item.get("tier")
    if not isinstance(name, str) or not name.isprintable() or len(name) > 200:
        name = ""
    if kind != "waystone" or not isinstance(tier, int) or isinstance(tier, bool) or not 1 <= tier <= 99:
        tier = None
    return Copy((*scope, uid), when, kind, name.strip(), tier)


def saved_copies(source, live, now):
    """Project the recent tail already in read_board's snapshot. No second reader."""
    if not source or live["ended"] is not None:
        return None, ()
    scope, found = None, []
    for state in reversed(source):
        if (state.get("stop") or 0) < now - FRESH:
            break
        raw = state.get("trace") or ""
        if scope and (not isinstance(raw, str) or '"device_v1"' not in raw):
            continue
        try:
            trace = json.loads(raw)
        except (ValueError, TypeError, RecursionError):
            trace = None
        watch = trace.get("watch") if isinstance(trace, dict) else None
        if scope is None:
            if not isinstance(watch, str) or not watch.strip():
                return None, ()
            scope = live["id"], watch
        events = trace.get("device_v1") if watch == scope[1] else None
        if isinstance(events, list):
            for event in events:
                row = _copy(event, scope, live["start"], now)
                if row:
                    found.append(row)
    return scope, sorted(found, key=lambda row: row.when)


@lru_cache(maxsize=6)
def _font(size):
    try:
        return ImageFont.truetype("seguisb.ttf", size)
    except OSError:
        return ImageFont.load_default()


def render(rows):
    """Opaque RGB, physical pixels on the 1024 x 600 prompter."""
    width, step = 544, 78
    image = Image.new("RGB", (width, step * len(rows) + 4), "#0b1519")
    draw = ImageDraw.Draw(image)
    mint, paper, gold = "#93d7b4", "#e9eef1", "#e0c38a"
    draw.rectangle((0, 0, width - 1, image.height - 1), outline="#638b80", width=2)
    for i, row in enumerate(rows):
        y = 2 + step * i
        if i:
            draw.line((17, y, width - 18, y), fill="#34484d")
        draw.ellipse((19, y + 22, 53, y + 56), outline=mint, width=2)
        draw.line([(27, y + 39), (34, y + 46), (46, y + 32)], fill=mint, width=3)
        label = row.kind.capitalize() + " recorded"
        draw.text((69, y + 24 if row.name else y + 38), label, mint, _font(19), anchor="lm")
        has_tier = row.tier and f"(Tier {row.tier})" not in row.name
        if has_tier:
            draw.text((width - 21, y + 38), f"Tier {row.tier}", gold, _font(25), anchor="rm")
        limit = width - (192 if has_tier else 92)
        name = row.name
        font = _font(25) if _font(25).getlength(name) <= limit else _font(20)
        if font.getlength(name) > limit:
            name = name[:45]
            while font.getlength(name + "…") > limit:
                name = name[:-1]
            name = name.rstrip() + "…"
        draw.text((69, y + 51), name, paper, font, anchor="lm")
    return image


def position(screen, work, size):
    """Never follow the monitor's ordinary secondary/primary fallback."""
    x, y, r, b = screen["Monitor"]
    left, top, right, bottom = work
    w, h = size
    if (
        screen["Flags"]
        or screen["Work"] != work
        or (r - x, b - y) != (1024, 600)
        or not x <= left <= right <= r
        or not y <= top <= bottom <= b
        or right - left < w
        or bottom - top < h
    ):
        return
    return left + (right - left - w) // 2, top + (bottom - top - h) // 2


class Layer:
    """An initially hidden native surface. No Tk activation or Python window procedure."""

    def __init__(self, image):
        import win32con as c
        import win32gui as gui
        from PIL import ImageWin

        self.size = image.size
        self.alpha = None
        with ExitStack() as stack:
            dc = gui.GetDC(0)
            try:
                self.mem = gui.CreateCompatibleDC(dc)
                stack.callback(gui.DeleteDC, self.mem)
                bitmap = gui.CreateCompatibleBitmap(dc, *image.size)
                stack.callback(gui.DeleteObject, bitmap)
            finally:
                gui.ReleaseDC(0, dc)
            old = gui.SelectObject(self.mem, bitmap)
            stack.callback(gui.SelectObject, self.mem, old)
            ImageWin.Dib(image).draw(int(self.mem), (0, 0, *image.size))
            style = (
                c.WS_EX_NOACTIVATE
                | c.WS_EX_TOOLWINDOW
                | c.WS_EX_TOPMOST
                | c.WS_EX_LAYERED
                | c.WS_EX_TRANSPARENT
            )
            self.hwnd = gui.CreateWindowEx(
                style, "STATIC", "", c.WS_POPUP | c.WS_DISABLED, 0, 0, *image.size, 0, 0, 0, None
            )
            stack.callback(gui.DestroyWindow, self.hwnd)
            self.resources = stack.pop_all()

    def show(self, work, alpha):
        import win32api
        import win32con as c
        import win32gui as gui

        handle = win32api.MonitorFromPoint(work[:2], c.MONITOR_DEFAULTTONULL)
        point = handle and position(win32api.GetMonitorInfo(handle), work, self.size)
        if not point:
            return False
        if self.alpha != alpha:
            gui.UpdateLayeredWindow(
                self.hwnd,
                0,
                point,
                self.size,
                self.mem,
                (0, 0),
                0,
                (c.AC_SRC_OVER, 0, alpha, 0),
                c.ULW_ALPHA,
            )
            self.alpha = alpha
        # The guide can also raise itself while the confirmation is visible.
        gui.SetWindowPos(
            self.hwnd, c.HWND_TOPMOST, *point, *self.size, c.SWP_NOACTIVATE | c.SWP_SHOWWINDOW
        )
        return True

    def close(self):
        try:
            self.resources.close()
        except Exception as exc:
            logging.warning("Copy display cleanup failed (%s)", type(exc).__name__)


class Receipts:
    """Consume only successful board reads. Schedule animation only while visible."""

    def __init__(self, root, work):
        self.root, self.work = root, work
        self.opened = time.time()
        self.scope = self.layer = self.timer = None
        self.seen = {}
        self.rows, self.pending = [], []
        root.bind("<Destroy>", self._destroy, add="+")

    def _destroy(self, event):
        if event.widget == self.root:
            self.close()

    def close(self):
        if self.timer is not None:
            self.root.after_cancel(self.timer)
            self.timer = None
        if self.layer:
            layer, self.layer = self.layer, None
            layer.close()
        self.rows.clear()
        self.pending.clear()

    def accept(self, scope, copies):
        if self.scope != scope:
            self.close()
            self.scope = scope
        now = time.time()
        self.seen = {k: t for k, t in self.seen.items() if now - t <= FRESH}
        for row in copies:
            if (
                row.key[:2] == scope
                and row.key not in self.seen
                and row.when > self.opened
                and 0 <= now - row.when <= FRESH
            ):
                self.seen[row.key] = row.when
                self.pending.append(row)
        if self.pending and len(self.rows) < PAGE:
            if self.timer is not None:
                self.root.after_cancel(self.timer)
            self._frame(rebuild=True)

    def _frame(self, rebuild=False):
        self.timer = None
        try:
            if self.layer and (rebuild or time.monotonic() - self.start >= HOLD + FADE):
                self.layer.close()
                self.layer = None
                if not rebuild:
                    self.rows.clear()
            if self.layer is None:
                now = time.time()
                self.pending = [r for r in self.pending if 0 <= now - r.when <= FRESH]
                n = PAGE - len(self.rows)
                self.rows.extend(self.pending[:n])
                del self.pending[:n]
                if not self.rows:
                    return
                self.layer = Layer(render(self.rows))
                self.start = time.monotonic()
            elapsed = time.monotonic() - self.start
            alpha = round(255 * min(1, max(0, (HOLD + FADE - elapsed) / FADE)))
            if not self.layer.show(self.work, alpha):
                self.close()
                return
            self.timer = self.root.after(150 if elapsed < HOLD else 40, self._frame)
        except Exception as exc:
            logging.warning("Copy display unavailable (%s)", type(exc).__name__)
            self.close()
