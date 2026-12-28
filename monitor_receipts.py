"""Transient teleprompter feedback from saved device_copy observations only."""
import json
from tablet_choices import Choices, CHOICES_FILE, SLOT_LIMIT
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
    if tablet.gaps:
        return "Check uses"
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
    labels = {
        "Item Rarity": "Item rarity",
        "Pack Size": "Pack size",
        "Monster Rarity": "Monster rarity",
        "Monster Effectiveness": "Effectiveness",
        "Waystone Drop Chance": "Drop chance",
    }
    bonuses = [(labels[key], value) for key, value in stats.items() if key in labels]
    stride = 66 if any(t.copy.detail for t in tablets) else 45
    foot = 47 + stride * len(tablets) if tablets else 0
    height = header + (body if row else 0) + (band if bonuses else 0) + foot
    image = Image.new("RGB", (width, height), paper)
    draw = ImageDraw.Draw(image)
    accent = "#ffce59" if row else "#95e4ca"
    draw.rectangle((0, 0, width - 1, header - 1), fill=accent)
    draw.ellipse((20, 10, 56, 46), fill=ink)
    draw.line([(29, 28), (35, 33), (47, 23)], fill=accent, width=4, joint="curve")
    new_tablet = any(t.copy.key in fresh for t in tablets)
    title = "Waystone recorded" if row else "Tablet recorded"
    if not fresh:
        title = "Current setup"
    elif row and row.key not in fresh and new_tablet:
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
                    (center, y + 55),
                    f"{value:+d}%" if value else "0%",
                    ink,
                    _font(34, True),
                    anchor="mm",
                )
            y += band
    if tablets:
        draw.rectangle((0, y, width - 1, height - 1), fill="#eef7f1")
        draw.rectangle((0, y, width - 1, y + 40), fill="#98dfc7")
        label = (
            "TABLET RECORDED"
            if row and new_tablet and row.key not in fresh
            else "ACTIVE TABLETS"
        )
        if any(t.left == 0 for t in tablets):
            label = "TABLETS"
        for x, text, a in [
            (24, label, "lm"),
            (width - 183, "COUNT SOURCE", "rm"),
            (width - 25, "USES LEFT", "rm"),
        ]:
            draw.text((x, y + 20), text, ink, _font(16, True), anchor=a)
        for i, t in enumerate(tablets):
            line = y + 41 + i * stride
            if i:
                draw.line((23, line + 2, width - 23, line + 2), "#bacec6")
            name, font = _fit(str(t.slot) + "   " + (t.copy.name or "Tablet"), 23, 396)
            draw.text((24, line + 22), name, ink, font, anchor="lm")
            if t.copy.detail:
                sub, small = _fit(t.copy.detail, 17, width - 80)
                draw.text((55, line + 48), sub, muted, small, anchor="lm")
            basis = count_source(t, fresh)
            if row and row.capacity is not None and t.slot > row.capacity:
                basis = "Inactive this map"
            color = (
                "#8b3d27"
                if t.left == 0
                else "#885412"
                if t.maps or t.carried
                else muted
            )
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
                style,
                "STATIC",
                "",
                c.WS_POPUP | c.WS_DISABLED,
                0,
                0,
                *image.size,
                0,
                0,
                0,
                None,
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
            self.hwnd,
            c.HWND_TOPMOST,
            *point,
            *self.size,
            c.SWP_NOACTIVATE | c.SWP_SHOWWINDOW,
        )
        return True

    def close(self):
        try:
            self.resources.close()
        except Exception as exc:
            logging.warning("Copy display cleanup failed (%s)", type(exc).__name__)


def conflict_card(setup, demo=False):
    pending = setup.pending
    row = pending.row
    width = 824
    height = 234 + 85 * len(setup.tablets)
    paper, ink, muted = "#fff8e7", "#132127", "#445858"
    image = Image.new("RGB", (width, height), paper)
    draw = ImageDraw.Draw(image)
    buttons = {}

    def button(action, slot, rect, label, bg, fg):
        if (action, slot) not in pending.options:
            return
        x, y, r, b = rect
        draw.rounded_rectangle(rect, 7, fill=bg)
        draw.text(
            ((x + r) // 2, (y + b) // 2 - 1), label, fg, _font(19, True), anchor="mm"
        )
        buttons[(action, slot)] = rect

    draw.rectangle((0, 0, width, 53), fill="#ffce59")
    title = (
        "Which slot did you use?" if not pending.matches else "Which slot did you copy?"
    )
    draw.text((22, 26), title, ink, _font(27, True), anchor="lm")
    draw.text(
        (width - 22, 26),
        "SIMULATION" if demo else "TABLET CHECK",
        ink,
        _font(16, True),
        anchor="rm",
    )
    label, f = _fit(row.name or "Tablet", 25, 615)
    draw.text((22, 84), label, ink, f, anchor="lm")
    draw.text(
        (width - 22, 84),
        ("Uses unknown" if row.remaining is None else f"{row.remaining} uses"),
        ink,
        _font(21, True),
        anchor="rm",
    )
    draw.text(
        (22, 140), "TRACKED BEFORE THIS COPY", muted, _font(15, True), anchor="lm"
    )
    if row.detail:
        text, small = _fit(row.detail, 17, width - 60)
        draw.text((22, 111), text, muted, small, anchor="lm")
    for j, t in enumerate(setup.tablets):
        y = 157 + j * 85
        draw.rectangle((0, y, width, y + 83), fill="#e7f2ec")
        draw.text((22, y + 34), str(t.slot), ink, _font(26, True), anchor="lm")
        title, f = _fit(t.copy.name or "Tablet", 21, 403)
        draw.text((59, y + 20), title, ink, f, anchor="lm")
        if t.copy.detail:
            text, small = _fit(t.copy.detail, 17, 400)
            draw.text((59, y + 42), text, muted, small, anchor="lm")
        basis = count_source(t, ())
        draw.text(
            (59, y + 65 if t.copy.detail else y + 51),
            f"{t.left if t.left is not None else '?'} left  ·  {basis}",
            muted,
            _font(16),
            anchor="lm",
        )
        button("replace", t.slot, (479, y + 11, 601, y + 59), "Replace", ink, "white")
        button(
            "already_empty",
            t.slot,
            (612, y + 11, 803, y + 59),
            "Was already empty",
            "#a2e2d1",
            ink,
        )
        button("refresh", t.slot, (612, y + 11, 803, y + 59), "Refresh", "#a2e2d1", ink)
    hint = (
        "Cancel leaves both counts alone."
        if pending.matches
        else "“Was already empty” corrects the record. No spare is added."
    )
    draw.text((22, height - 39), hint, muted, _font(17), anchor="lm")
    button("cancel", 0, (674, height - 60, 803, height - 16), "Cancel", "#e4ddcc", ink)
    return image, buttons


class Prompt:
    """Clickable only on the dedicated prompter. Never request game focus or a modal grab."""

    def __init__(self, root, work, setup, on_choose):
        import tkinter as tk
        import win32api
        import win32con as wc
        import win32gui as gui
        from PIL import ImageTk

        self.pending = setup.pending
        self.on_choose = on_choose
        image, self.buttons = conflict_card(setup)
        handle = win32api.MonitorFromPoint(work[:2], wc.MONITOR_DEFAULTTONULL)
        point = handle and position(win32api.GetMonitorInfo(handle), work, image.size)
        if not point:
            raise ValueError("Dedicated prompter unavailable")
        self.win = win = tk.Toplevel(root)
        try:
            win.withdraw()
            win.overrideredirect(True)
            win.attributes("-topmost", True)
            self.bitmap = ImageTk.PhotoImage(image, master=win)
            view = tk.Label(
                win, image=self.bitmap, bd=0, highlightthickness=0, cursor="hand2"
            )
            view.pack()
            view.bind("<ButtonRelease-1>", self.click)
            win.protocol(
                "WM_DELETE_WINDOW", lambda: self.on_choose(self.pending, "cancel", 0)
            )
            win.update_idletasks()
            h = int(win.wm_frame(), 0)
            style = gui.GetWindowLong(h, wc.GWL_EXSTYLE)
            gui.SetWindowLong(
                h, wc.GWL_EXSTYLE, style | wc.WS_EX_NOACTIVATE | wc.WS_EX_TOOLWINDOW
            )
            win.deiconify()
            win.update_idletasks()
            gui.SetWindowPos(
                h,
                wc.HWND_TOPMOST,
                *point,
                *image.size,
                wc.SWP_NOACTIVATE | wc.SWP_SHOWWINDOW,
            )
        except Exception:
            self.close()
            raise

    def click(self, event):
        for choice, (x, y, r, b) in self.buttons.items():
            if x <= event.x <= r and y <= event.y <= b:
                self.on_choose(self.pending, *choice)
                return

    def close(self):
        if self.win is not None:
            win, self.win = self.win, None
            if win.winfo_exists():
                win.destroy()


class Receipts:
    """Consume only successful board reads. Schedule animation only while visible."""

    def __init__(
        self,
        root,
        work,
        *,
        limit=SLOT_LIMIT,
        league="conquerors-of-wraeclast",
        choices=None,
    ):
        self.root, self.work = root, work
        self.limit, self.league = limit, league
        self.opened = time.time()
        self.scope = self.layer = self.timer = None
        self.seen = {}
        self.rows = []
        self.setup = Setup(limit=self.limit, league=self.league)
        self.history = AtlasHistory(
            choices or Choices(CHOICES_FILE),
            limit,
            league,
        )
        self.prompt = None
        self.latest = None
        root.bind("<Destroy>", self._destroy, add="+")

    def _destroy(self, event):
        if event.widget == self.root:
            self.dismiss()
            self.close()

    def close(self):
        if self.timer is not None:
            self.root.after_cancel(self.timer)
            self.timer = None
        if self.layer:
            layer, self.layer = self.layer, None
            layer.close()
        self.rows.clear()
        self.setup = Setup(limit=self.limit, league=self.league)

    def dismiss(self):
        if self.prompt is not None:
            prompt, self.prompt = self.prompt, None
            prompt.close()

    def choose(self, pending, action, slot):
        if not self.prompt or self.prompt.pending != pending:
            return
        try:
            self.history.resolve(pending, action, slot)
        except Exception as exc:
            logging.warning("Tablet answer not saved (%s)", type(exc).__name__)
            return
        self.dismiss()
        self.awaiting_result = True

    def accept(self, scope, copies, setup=None):
        if self.scope != scope:
            self.dismiss()
            self.awaiting_result = False
            self.close()
            self.scope = scope
            self.latest = None
        if setup is not None and setup.pending:
            if not self.prompt or self.prompt.pending != setup.pending:
                self.dismiss()
                self.close()
                try:
                    self.prompt = Prompt(self.root, self.work, setup, self.choose)
                except Exception as exc:
                    logging.warning(
                        "Tablet choice unavailable (%s)", type(exc).__name__
                    )
            return
        if self.prompt and setup is None:
            return
        self.dismiss()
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
        resolved = bool(setup is not None and getattr(self, "awaiting_result", False))
        if resolved:
            self.awaiting_result = False
        if not fresh and not resolved:
            return
        if setup is not None:
            self.setup = setup
        rows = [self.setup.stone] if self.setup.stone else []
        rows.extend(t.copy for t in self.setup.tablets)
        if not rows or (not resolved and not any(r.key in fresh for r in rows)):
            if fresh:
                self.close()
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
            self.hold = (
                4.0 if self.setup.tablets or any(r.stats for r in rows) else HOLD
            )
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
            self.timer = self.root.after(
                150 if elapsed < self.hold else 40, self._frame
            )
        except Exception as exc:
            logging.warning("Copy display unavailable (%s)", type(exc).__name__)
            self.close()
