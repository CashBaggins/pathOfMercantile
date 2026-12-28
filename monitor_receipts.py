"""Transient teleprompter feedback from saved device_copy observations only."""
import json
import logging
import time
from contextlib import ExitStack
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

from atlas_setup import AtlasHistory, Copy as Copy, Setup, parsed_copy


# Allow two normal board refreshes for delayed commits. Never replay a backlog.
FRESH = 6
HOLD, FADE = 2.4, 0.6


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
                row = parsed_copy(event, scope, live["start"], now)
                if row and now - row.when <= FRESH:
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


def count_source(tablet, fresh):
    if tablet.left is None:
        return "Unknown"
    if tablet.left == 0:
        return "Expired"
    if tablet.maps:
        return f"Estimated · {tablet.maps} {'map' if tablet.maps == 1 else 'maps'}"
    if tablet.carried:
        return "Prior session"
    return "Just read" if tablet.copy.key in fresh else "Last read"


def render(setup, fresh=()):
    """One selected Waystone and its declared tablets, in physical prompter pixels."""
    width = 824
    header, body, band = 57, 76, 88
    ink, paper, muted = "#132127", "#fff8e7", "#485450"
    row, tablets = setup.stone, setup.tablets
    stats = dict(row.stats) if row else {}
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
    foot = 47 + 45 * len(tablets) if tablets else 0
    height = header + (body if row else 0) + (band if bonuses else 0) + foot
    image = Image.new("RGB", (width, height), paper)
    draw = ImageDraw.Draw(image)
    accent = "#ffce59" if row else "#95e4ca"
    draw.rectangle((0, 0, width - 1, header - 1), fill=accent)
    draw.ellipse((20, 10, 56, 46), fill=ink)
    draw.line([(29, 28), (35, 33), (47, 23)], fill=accent, width=4, joint="curve")
    new_tablet = any(t.copy.key in fresh for t in tablets)
    title = "Waystone recorded" if row else "Tablet recorded"
    if row and row.key not in fresh and new_tablet:
        title = "Next Waystone"
    draw.text((68, 27), title, ink, _font(29, True), anchor="lm")
    y = header
    if row:
        draw.text((width - 24, 28), _details(row, stats), ink, _font(21), anchor="rm")
        side = f"Tier {row.tier}" if row.tier else ""
        name = row.name.replace(f"(Tier {row.tier})", "").strip() or "Waystone"
        f = _font(35, True)
        label, font = _fit(name, 40, width - 76 - f.getlength(side))
        draw.text((23, y + 36), label, ink, font, anchor="lm")
        draw.text((width - 23, y + 36), side, ink, f, anchor="rm")
        y += body
        if bonuses:
            draw.line((22, y, width - 23, y), "#c3b998")
            heading = _font(17)
            widths = [max(120, heading.getlength(label) + 20) for label, _ in bonuses]
            extra = (width - 24 - sum(widths)) / len(widths)
            x = 12
            for i, (label, value) in enumerate(bonuses):
                left = round(x)
                x += widths[i] + extra
                center = round((left + x) / 2)
                if i:
                    draw.line((left, y + 9, left, y + band - 10), "#d5cdb5")
                draw.text((center, y + 23), label, muted, heading, anchor="mm")
                draw.text(
                    (center, y + 55), f"{value:+d}%" if value else "0%", ink, _font(34, True), anchor="mm"
                )
            y += band
    if tablets:
        draw.rectangle((0, y, width - 1, height - 1), fill="#eef7f1")
        draw.rectangle((0, y, width - 1, y + 40), fill="#98dfc7")
        label = "TABLET RECORDED" if row and new_tablet and row.key not in fresh else "ACTIVE TABLETS"
        if any(t.left == 0 for t in tablets):
            label = "TABLETS"
        for x, text, a in [
            (24, label, "lm"),
            (width - 183, "COUNT SOURCE", "rm"),
            (width - 25, "USES LEFT", "rm"),
        ]:
            draw.text((x, y + 20), text, ink, _font(16, True), anchor=a)
        for i, t in enumerate(tablets):
            line = y + 41 + i * 45
            if i:
                draw.line((23, line + 2, width - 23, line + 2), "#bacec6")
            name, font = _fit(t.copy.name or "Tablet", 23, 396)
            draw.text((24, line + 22), name, ink, font, anchor="lm")
            basis = count_source(t, fresh)
            color = "#8b3d27" if t.left == 0 else "#885412" if t.maps or t.carried else muted
            draw.text((width - 183, line + 23), basis, color, _font(19), anchor="rm")
            draw.text(
                (width - 25, line + 22),
                str(t.left) if t.left is not None else "—",
                color if t.left == 0 else ink,
                _font(27, True),
                anchor="rm",
            )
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
        self.rows = []
        self.setup = Setup()
        self.history = AtlasHistory()
        self.latest = None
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
        self.setup = Setup()

    def accept(self, scope, copies, setup=None):
        if self.scope != scope:
            self.close()
            self.scope = scope
            self.latest = None
        now = time.time()
        self.seen = {k: t for k, t in self.seen.items() if now - t <= FRESH}
        fresh = set()
        for row in sorted(copies, key=lambda c: c.order):
            if (
                row.key[:2] != scope
                or row.key in self.seen
                or row.when <= self.opened
                or not 0 <= now - row.when <= FRESH
            ):
                continue
            self.seen[row.key] = row.when
            if row.kind == "waystone":
                if self.latest and row.order < self.latest:
                    continue
                self.latest = row.order
            fresh.add(row.key)
            if setup is None:
                self.setup = self.setup.declare(row)
        if not fresh:
            return
        if setup is not None:
            self.setup = setup
        rows = [self.setup.stone] if self.setup.stone else []
        rows.extend(t.copy for t in self.setup.tablets)
        if not any(r.key in fresh for r in rows):
            return
        self.rows = rows
        if self.timer is not None:
            self.root.after_cancel(self.timer)
            self.timer = None
        if self.layer:
            self.layer.close()
            self.layer = None
        try:
            self.layer = Layer(render(self.setup, fresh))
            self.start = time.monotonic()
            self.hold = 4.0 if self.setup.tablets or any(r.stats for r in rows) else HOLD
            self._frame()
        except Exception as exc:
            logging.warning("Copy display unavailable (%s)", type(exc).__name__)
            self.close()

    def _frame(self):
        self.timer = None
        try:
            elapsed = time.monotonic() - self.start
            if elapsed >= self.hold + FADE:
                self.close()
                return

            alpha = round(255 * min(1, max(0, (self.hold + FADE - elapsed) / FADE)))
            if not self.layer.show(self.work, alpha):
                self.close()
                return
            self.timer = self.root.after(150 if elapsed < self.hold else 40, self._frame)
        except Exception as exc:
            logging.warning("Copy display unavailable (%s)", type(exc).__name__)
            self.close()
