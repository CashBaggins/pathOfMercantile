"""Transient teleprompter feedback from saved device_copy observations only."""
import json
import logging
import time
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

from map_device import waystone_stats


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
    rarity: str = ""
    stats: tuple = ()
    remaining: int | None = None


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
    rarity = item.get("rarity")
    if rarity not in ("Normal", "Magic", "Rare", "Unique"):
        rarity = ""
    remaining = event.get("remaining")
    if (
        kind != "tablet"
        or not isinstance(remaining, int)
        or isinstance(remaining, bool)
        or not 0 <= remaining <= 99999
    ):
        remaining = None
    return Copy(
        (*scope, uid),
        when,
        kind,
        name.strip(),
        tier,
        rarity,
        tuple(waystone_stats(item).items()),
        remaining,
    )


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


@lru_cache(maxsize=24)
def _font(size, bold=False):
    try:
        return ImageFont.truetype("segoeuib.ttf" if bold else "seguisb.ttf", size)
    except OSError:
        return ImageFont.load_default()


def _fit(label, size, width):
    while size > 17 and _font(size, True).getlength(label) > width:
        size -= 1
    font = _font(size, True)
    if font.getlength(label) > width:
        label = label[:85]
        while font.getlength(label + "…") > width:
            label = label[:-1]
        label = label.rstrip() + "…"
    return label, font


def _details(row, stats):
    facts = [row.rarity] if row.rarity else []
    if "Monster Level" in stats:
        facts.append(f"Monster level {stats['Monster Level']}")
    if "Revives Available" in stats:
        n = stats["Revives Available"]
        facts.append(f"{n} revive" if n == 1 else f"{n} revives")
    return "   ·   ".join(facts)


def render(rows):
    """Physical pixels. Keep up to four complete receipts inside one work area."""
    width = 824
    compact = len(rows) >= 3
    header, body, band = (35, 41, 52) if compact else (57, 76, 88)
    ink, paper, muted = "#132127", "#fff8e7", "#485450"
    cards = []
    for row in rows:
        stats = dict(row.stats)
        bonuses = [
            (label, stats[key])
            for key, label in (
                ("Waystone Drop Chance", "Drop chance"),
                ("Pack Size", "Pack size"),
                ("Item Rarity", "Item rarity"),
                ("Monster Rarity", "Monster rarity"),
                ("Monster Effectiveness", "Monster effectiveness"),
            )
            if key in stats
        ]
        cards.append((row, stats, bonuses))
    height = sum(header + body + (band if bonuses else 0) for _, _, bonuses in cards)
    image = Image.new("RGB", (width, height + 6 * (len(rows) - 1)), ink)
    draw = ImageDraw.Draw(image)
    y = 0
    for row, stats, bonuses in cards:
        accent = "#ffce59" if row.kind == "waystone" else "#95e4ca"
        draw.rectangle((0, y, width - 1, y + header - 1), fill=accent)
        mid = y + header // 2
        x, radius = (28, 12) if compact else (38, 18)
        draw.ellipse((x - radius, mid - radius, x + radius, mid + radius), fill=ink)
        dx = radius // 2
        draw.line(
            [(x - dx, mid), (x - dx // 3, mid + dx // 2), (x + dx, mid - dx // 2 - 1)],
            fill=accent,
            width=3 if compact else 4,
            joint="curve",
        )
        draw.text(
            (x + radius + 12, mid - 1),
            row.kind.capitalize() + " recorded",
            ink,
            _font(21 if compact else 29, True),
            anchor="lm",
        )
        draw.text((width - 24, mid), _details(row, stats), ink, _font(17 if compact else 21), anchor="rm")
        y += header
        draw.rectangle((0, y, width - 1, y + body - 1), fill=paper)
        mid = y + body // 2 - 2
        side = ""
        if row.tier:
            side = f"Tier {row.tier}"
        elif row.remaining is not None:
            side = f"{row.remaining} use left" if row.remaining == 1 else f"{row.remaining} uses left"
        name = row.name or row.kind.capitalize()
        if row.tier:
            name = name.replace(f"(Tier {row.tier})", "").strip()
        f = _font(24 if compact else 35, True)
        label, font = _fit(name, 26 if compact else 40, width - 76 - f.getlength(side))
        draw.text((23, mid), label, ink, font, anchor="lm")
        draw.text((width - 23, mid), side, ink, f, anchor="rm")
        y += body
        if bonuses:
            draw.rectangle((0, y, width - 1, y + band - 1), fill=paper)
            draw.line((22, y, width - 23, y), "#c3b998", width=1)
            heading = _font(15 if compact else 17)
            widths = [max(120, heading.getlength(label) + 20) for label, _ in bonuses]
            extra = (width - 24 - sum(widths)) / len(widths)
            x = 12
            for i, (label, value) in enumerate(bonuses):
                left = round(x)
                x += widths[i] + extra
                center = round((left + x) / 2)
                if i:
                    draw.line((left, y + 9, left, y + band - 10), "#d5cdb5")
                draw.text((center, y + (13 if compact else 23)), label, muted, heading, anchor="mm")
                draw.text(
                    (center, y + (35 if compact else 55)),
                    f"{value:+d}%" if value else "0%",
                    ink,
                    _font(23 if compact else 34, True),
                    anchor="mm",
                )
            y += band
        y += 6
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
            if self.layer and (rebuild or time.monotonic() - self.start >= self.hold + FADE):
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
                self.hold = 4.0 if any(r.stats for r in self.rows) else HOLD
                self.start = time.monotonic()
            elapsed = time.monotonic() - self.start
            alpha = round(255 * min(1, max(0, (self.hold + FADE - elapsed) / FADE)))
            if not self.layer.show(self.work, alpha):
                self.close()
                return
            self.timer = self.root.after(150 if elapsed < self.hold else 40, self._frame)
        except Exception as exc:
            logging.warning("Copy display unavailable (%s)", type(exc).__name__)
            self.close()
