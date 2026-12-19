"""Independent, read-only gold widgets for campaign_gold.py --watch."""
import argparse
import ctypes
import sqlite3
import tkinter as tk
from contextlib import closing
from datetime import datetime
from pathlib import Path
from PIL import Image, ImageTk

from campaign_gold import DB
from currency_status import CurrencyFeed
from gold_sessions import add_lifetime, periods


def history_rows(db):
    """One newest unchanged reading plus changes and the current opening."""
    return db.execute(
        """
        SELECT * FROM gold_events
        WHERE seq=(SELECT max(rowid) FROM wallet) OR net<>0
           OR seq=(SELECT max(seq) FROM gold_events WHERE net IS NULL)
        ORDER BY seq DESC LIMIT 6"""
    ).fetchall()


def snapshot(path=DB, now=None):
    now = now or datetime.now()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.12)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        rows = history_rows(db)
        panel = "g.panel" if any(r[1] == "panel" for r in db.execute("PRAGMA table_info(gold_states)")) else "NULL"
        live = db.execute(
            f"""SELECT s.*,g.focus,g.wallet_state,g.scene,g.area,{panel} AS panel
            FROM gold_sessions s LEFT JOIN gold_states g ON g.session=s.id
            WHERE s.id=(SELECT id FROM gold_sessions ORDER BY start DESC LIMIT 1)
            ORDER BY g.start DESC LIMIT 1"""
        ).fetchone()
        report = periods(db, now)
    add_lifetime(report, path)
    return rows, live, report


def clock(row):
    return datetime.fromisoformat(row["observed_utc"]).astimezone().strftime("%H:%M:%S")


def change_label(row):
    where = "Mixed areas" if row["context"] == "mixed" else row["scene"] or row["area"] or "Unknown"
    label = {"initial": "Opening", "gap": "After gap", "interrupted": "Resumed"}.get(
        row["visibility"], "Visible"
    )
    return where, label


def duration(t):
    m, s = divmod(max(0, int(t)), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02}:{s:02}"


def age(t):
    if t < 60:
        return f"{max(0,int(t))}s ago"
    if t < 3600:
        return f"{int(t//60)}m {int(t%60)}s ago"
    return f"{int(t//3600)}h {int(t%3600//60)}m ago"


def compact(n):
    return f"{n/1000000:.2f}M" if abs(n) >= 1e6 else f"{n:,.0f}"


def status(live, now):
    if not live or live["ended"] is not None:
        return "Stopped", RED
    if now.timestamp() - live["seen"] > 4:
        return "No signal", RED
    if live["focus"] == "background":
        return "Away", SUB
    state = live["wallet_state"]
    if state == "unreadable":
        return "Unreadable", AMBER
    if state == "visible" and live["last_read"] and now.timestamp() - live["last_read"] < 2:
        return "Reading", MINT
    if state in ("hidden", "legacy"):
        return "Watching", GOLD
    return {"size": "Check size", "obscured": "Covered"}.get(state, "Waiting"), AMBER


BG, RULE, BRONZE = "#0e1012", "#46392c", "#9c7950"
LIGHT, SUB, GOLD = "#f3e8d1", "#c3b59e", "#ffd67e"
MINT, AMBER, RED = "#80e0bd", "#f4bd70", "#ff9280"
SERIF, MONO = "Georgia", "Consolas"
RANGE_KEY = "F10"
SHORTCUT = "Ctrl+Shift+" + RANGE_KEY
# First period goes in Gold Reserve. The remaining four go in the table.
SHORT = ("Session", "30 min", "1 hour", "2 hours", "Today")
LONG = ("Today", "24 hours", "7 days", "League", "Lifetime")


def net_label(period):
    if not period.readings:
        return "—"
    return f"{period.net:+,}" if period.net else "0"


class RangeShortcut:
    """Deliver only this chord to Tk's Windows message loop, without a keyboard hook."""

    def __init__(self, root, toggle):
        import win32api
        import win32con as wc
        import win32gui as gui

        cls = gui.WNDCLASS()
        self.instance = cls.hInstance = win32api.GetModuleHandle(None)
        cls.lpszClassName = "MercantileGoldPeriods"
        self.pending = False

        def on_hotkey(hwnd, message, key, data):
            # Do not re-enter Tcl from a native window procedure.
            self.pending = not self.pending
            return 0

        def dispatch():
            if self.pending:
                self.pending = False
                toggle()
            self.timer = root.after(80, dispatch)

        def on_destroy(event):
            if event.widget == root:
                root.after_cancel(self.timer)

        cls.lpfnWndProc = {wc.WM_HOTKEY: on_hotkey}
        atom = gui.RegisterClass(cls)
        self.hwnd = gui.CreateWindow(atom, "", 0, 0, 0, 0, 0, wc.HWND_MESSAGE, 0, cls.hInstance, None)
        try:
            # MOD_NOREPEAT prevents holding the key from cycling repeatedly.
            gui.RegisterHotKey(self.hwnd, 1, wc.MOD_CONTROL | wc.MOD_SHIFT | 0x4000, getattr(wc, "VK_" + RANGE_KEY))
            self.active = True
            self.timer = root.after(80, dispatch)
            root.bind("<Destroy>", on_destroy, add="+")
        except gui.error:
            self.active = False

    def close(self):
        import win32gui as gui

        if self.active:
            gui.UnregisterHotKey(self.hwnd, 1)
        gui.DestroyWindow(self.hwnd)
        gui.UnregisterClass("MercantileGoldPeriods", self.instance)


def delta_color(n):
    return MINT if n and n > 0 else RED if n and n < 0 else LIGHT


def scale_for(balance):
    """Keep tick marks aligned to whole millions as the wallet grows."""
    return max(1, (balance + 999_999) // 1_000_000)


class Panel(tk.Toplevel):
    """One independently movable, borderless overlay. All coordinates are screen pixels."""

    def __init__(self, owner, name, rect):
        super().__init__(owner.root)
        self.withdraw()
        self.owner = owner
        self.name = name
        self.offset = None
        self.left, self.top, self.w, self.h = rect
        self.title("Mercantile  ·  " + name)
        self.overrideredirect(True)
        self.attributes("-alpha", 0.95)
        self.attributes("-topmost", True)
        self.configure(bg=BG)
        self.geometry(f"{self.w}x{self.h}")
        self.c = tk.Canvas(self, bg=BG, highlightthickness=0, width=self.w, height=self.h)
        self.c.pack(fill="both", expand=True)
        self.c.bind("<ButtonPress-1>", self.start_drag)
        self.c.bind("<B1-Motion>", self.drag)
        self.c.bind("<Button-3>", owner.menu)
        self.c.bind("<Double-Button-1>", lambda e: owner.reset())
        self.protocol("WM_DELETE_WINDOW", owner.root.destroy)
        self.update_idletasks()
        self.hwnd = int(self.wm_frame(), 0)
        import win32gui
        import win32con as wc

        style = win32gui.GetWindowLong(self.hwnd, wc.GWL_EXSTYLE)
        win32gui.SetWindowLong(self.hwnd, wc.GWL_EXSTYLE, style | 0x08000000 | wc.WS_EX_TOOLWINDOW)
        self.deiconify()
        self.update_idletasks()
        self.move(self.left, self.top)

    def move(self, x, y):
        import win32gui
        import win32con as wc

        win32gui.SetWindowPos(
            self.hwnd, wc.HWND_TOPMOST, x, y, self.w, self.h, wc.SWP_NOACTIVATE | wc.SWP_SHOWWINDOW
        )

    def start_drag(self, e):
        self.offset = e.x, e.y

    def drag(self, e):
        if self.offset:
            self.move(e.x_root - self.offset[0], e.y_root - self.offset[1])

    def line(self, *xy, color=RULE, width=1):
        self.c.create_line(*xy, fill=color, width=width)

    def icon(self, name, x, y):
        """Cache one native inventory icon per balance panel across redraws."""
        if "balance_icon" not in vars(self):
            try:
                with Image.open(Path(__file__).with_name("monitor_icons") / (name + ".png")) as image:
                    image.thumbnail((36, 36), Image.Resampling.LANCZOS)
                    self.balance_icon = ImageTk.PhotoImage(image, master=self.c)
            except OSError:
                self.balance_icon = None
        if self.balance_icon:
            self.c.create_image(x, y, image=self.balance_icon)

    def gem(self, x, y, radius, color):
        for r, shade in [(radius + 2, "#33291d"), (radius, color)]:
            self.c.create_polygon(x - r, y, x, y - r, x + r, y, x, y + r, fill=shade)
        self.c.create_polygon(x - radius, y, x, y - radius, x, y, fill="#fff1bd")

    def text(self, x, y, value, size=19, color=LIGHT, anchor="w", font="Segoe UI", bold=False, limit=0, fit=0):
        item = self.c.create_text(
            x, y, text=value, fill=color, anchor=anchor, font=(font, -size, "bold" if bold else "normal")
        )
        if fit:
            while size > 11 and self.c.bbox(item)[2] - self.c.bbox(item)[0] > fit:
                size -= 1
                self.c.itemconfigure(item, font=(font, -size, "bold" if bold else "normal"))
        if limit:
            while len(value) > 1 and self.c.bbox(item)[2] - self.c.bbox(item)[0] > limit:
                value = value[:-1]
                self.c.itemconfigure(item, text=value + "…")

    def frame(self, label):
        c, w, h = self.c, self.w, self.h
        c.delete("all")
        c.create_rectangle(1, 1, w - 2, h - 2, outline="#604b32")
        c.create_rectangle(5, 5, w - 6, h - 6, outline="#342b21")
        c.create_rectangle(7, 7, w - 7, 47, fill="#211c17", width=0)
        for x, i in [(2, 1), (w - 3, -1)]:
            for y, j in [(2, 1), (h - 3, -1)]:
                self.line(x + 34 * i, y, x + 12 * i, y, x, y + 12 * j, x, y + 34 * j, color=BRONZE)
                self.line(x + 20 * i, y + 4 * j, x + 4 * i, y + 20 * j, color=BRONZE)
                self.gem(x + 7 * i, y + 7 * j, 3, BRONZE)
        self.line(15, 47, w - 15, 47, color="#6a4f30")
        self.gem(29, 28, 5, BRONZE)
        self.text(45, 28, label, 18, GOLD, font=SERIF)


def reading_footer(p, now, stamp, state, color, *, currency=False):
    """Place status lights together at the seam and read times on the outside."""
    y = p.h - 24
    p.line(22, y-19, p.w-22, y-19)
    dot = 24 if currency else p.w-24
    p.c.create_oval(dot-6, y-6, dot+6, y+6, fill=BG, outline=color)
    p.c.create_oval(dot-3, y-3, dot+3, y+3, fill=color, outline=color)
    p.text(38 if currency else p.w-38, y, state, 16, color,
           "w" if currency else "e", bold=True, fit=162)
    text = "Waiting for currency tab" if currency else "Waiting for inventory"
    if stamp:
        text = f"Last read  {datetime.fromtimestamp(stamp):%H:%M:%S}   {age(now.timestamp()-stamp)}"
    p.text(p.w-22 if currency else 22, y, text, 16, SUB,
           "e" if currency else "w", MONO, fit=p.w-231)


def metric_pair(p, left, right):
    """Two aligned labels and amounts above the reader status."""
    p.line(250, 124, 250, 168)
    for x, (name, note, value, color) in zip((24, 269), (left, right)):
        p.text(x, 131, name, 14, SUB, bold=True)
        if note:
            p.text(x+206, 131, note, 14, SUB, "e", MONO, fit=104)
        p.text(x, 156, value, 26, color, font=MONO, bold=True, fit=208)


def draw_wallet(p, last, live, now, error, net=None, period="Session", elapsed=False):
    p.frame("GOLD RESERVE")
    p.text(p.w - 22, 27, now.strftime("%H:%M:%S"), 20, LIGHT, "e", MONO)
    amount = last["balance"] if last else 0
    p.icon("gold", 43, 78)
    p.text(76, 76, f"{amount:,}" if last else "—", 39, GOLD, font=SERIF, fit=p.w-153)
    units = scale_for(amount)
    step = (p.w - 48) / 50
    for i in range(50):
        x = 24 + step * i
        right = x + step - (4 if i % 10 == 9 else 2)
        fraction = min(1, max(0, amount / (units * 20000) - i))
        p.c.create_rectangle(x, 104, right, 111, fill="#241f1a", outline="#48392b")
        if fraction:
            p.c.create_rectangle(x, 104, x + (right - x) * fraction, 111, fill="#d7a14f", width=0)
            p.line(x, 105, x + (right - x) * fraction, 105, color="#ffdf92")
    p.text(p.w - 22, 89, f"{units}M", 15, SUB, "e", MONO, fit=61)
    rate = net.per_hour(elapsed) if net else None
    metric_pair(p, (period.upper() + " NET", "", net_label(net) if net else "—",
                    delta_color(net.net if net else None)),
                ("GOLD / H", "Elapsed" if elapsed else "Foreground",
                 compact(rate) if rate is not None else "—", LIGHT))
    stamp = datetime.fromisoformat(last["observed_utc"]).timestamp() if last else None
    if live and live["last_read"]:
        stamp = max(stamp or 0, live["last_read"])
    name, color = ("Retrying", AMBER) if error else status(live, now)
    reading_footer(p, now, stamp, name, color)


def ex_change(n):
    if n is None:
        return "—"
    if abs(n) < 1e-9:
        return "0.00 Ex"
    if abs(n) < .005:
        return ("+" if n > 0 else "−") + "<0.01 Ex"
    return f"{n:+,.2f} Ex"


def draw_currency(p, reading, now, session=None):
    p.frame("WALLET EST." if reading.get("estimated") else "CURRENCY TAB")
    state = reading.get("state", "ascan offline")
    color = MINT if state.startswith(("Reading", "Saved", "Checked", "Bag +", "Bag -", "Bag checked", "Bag ·")) else {
        "Away": SUB, "Watching": GOLD, "ascan offline": RED, "Reader offline": RED
    }.get(state, AMBER)
    if reading.get("held") is not None:
        held, priced = reading["held"], reading["priced"]
        p.text(p.w-22, 27, f"{priced}/{held} priced", 17, SUB if priced == held else AMBER,
               "e", MONO, fit=195)
    total = reading.get("total")
    value = f"{total:,.2f} Div" if total is not None else "—"
    p.icon("divine", 43, 80)
    p.text(76, 76, value, 39, GOLD, font=SERIF, fit=233)
    if reading.get("total_ex") is not None:
        p.text(p.w-23, 81, f"≈ {reading['total_ex']:,.2f} Ex", 20, LIGHT, "e", MONO, fit=159)
    p.line(23, 108, p.w-23, 108)
    net = reading.get("session_ex") if session and reading.get("session") == session else None
    change = reading.get("change_ex")
    stamp = reading.get("changed_at")
    when = ""
    if stamp:
        dt = datetime.fromtimestamp(stamp)
        when = dt.strftime("%H:%M:%S" if dt.date() == now.date() else "%m/%d %H:%M")
    metric_pair(p, ("SESSION NET", "", ex_change(net), delta_color(net)),
                ("LAST CHANGE", when, ex_change(change), delta_color(change)))
    reading_footer(p, now, reading.get("last_read"), state, color, currency=True)


def draw_activity(p, live, s):
    p.frame("SESSION")
    if live:
        p.text(154, 28, f"Started  {datetime.fromtimestamp(live['start']):%H:%M}", 16, SUB, font=MONO)
    place = (live["scene"] or live["area"]) if live else ""
    if live and live["focus"] == "foreground" and "panel" in live.keys() and live["panel"]:
        if live["panel"] != "map":
            place = f"{place}   /   {live['panel'].title()}"
    p.text(p.w - 24, 27, place or "Waiting", 17, SUB, "e", limit=500)
    for i, (name, t, color) in enumerate(
        [
            ("Elapsed", s.elapsed, GOLD),
            ("Foreground", s.foreground, MINT),
            ("Background", s.background, LIGHT),
        ]
    ):
        x = 25 + 160 * i
        p.text(x, 62, name.upper(), 14, SUB, bold=True)
        p.text(x, 83, duration(t), 22, color, font=MONO, bold=True)
    p.line(502, 55, 502, 92)
    areas = s.areas
    other = sum(t for k, t in areas.items() if k not in {"campaign area", "town", "hideout"})
    for i, (name, t) in enumerate(
        [
            ("Campaign", areas.get("campaign area", 0)),
            ("Maps / other", other),
            ("Town / hideout", areas.get("town", 0) + areas.get("hideout", 0)),
            ("Unobserved", s.unobserved),
        ]
    ):
        x = 532 + (i % 2) * 240
        y = 62 + i // 2 * 22
        p.text(x, y, name, 16, SUB)
        p.text(x + 214, y, duration(t), 17, AMBER if i == 3 and t > 0 else LIGHT, "e", MONO)


def draw_periods(p, report, elapsed, view, shortcut_active, currency=None):
    p.frame("PERFORMANCE")
    p.text(285, 27, SHORTCUT if shortcut_active else "Click to switch", 14, SUB, "e")
    for left, label, selected in [(300, "Short", view == SHORT), (382, "Long", view == LONG)]:
        p.c.create_rectangle(left, 14, left + 79, 41, fill="#493720" if selected else BG,
                             outline=BRONZE if selected else RULE)
        p.text(left + 39, 27, label, 15, GOLD if selected else SUB, "center", bold=selected)
    for x, label, anchor in [
        (20, "PERIOD", "w"),
        (187, "NET GOLD", "e"),
        (276, "NET EX", "e"),
        (372, "ELAPSED" if elapsed else "FOCUS", "e"),
        (480, "GOLD / H", "e"),
    ]:
        p.text(x, 65, label, 14, SUB, anchor, bold=True)
    p.line(23, 79, p.w - 23, 79)
    for i, name in enumerate(view[1:]):
        s = report[name]
        y = 96 + i * 29
        t = s.elapsed if elapsed else s.foreground
        if i % 2 == 0:
            p.c.create_rectangle(15, y - 13, p.w - 15, y + 13, width=0, fill="#1f211d")
        ex = (currency or {}).get(name)
        p.text(20, y, name, 17, LIGHT)
        p.text(187, y, net_label(s), 17, delta_color(s.net), "e", MONO, True, fit=90)
        p.text(276, y, ex_change(ex).removesuffix(" Ex"), 17, delta_color(ex), "e", MONO, True, fit=81)
        p.text(372, y, duration(t) if t else "—", 17, SUB, "e", MONO, fit=88)
        rate = s.per_hour(elapsed)
        p.text(480, y, compact(rate) if rate is not None else "—", 17, LIGHT, "e", MONO, fit=100)


def draw_ledger(p, rows, today, first=0):
    p.frame("GOLD READINGS")
    p.text(p.w - 21, 27, f"Today   +{today.up:,}   /   {today.down:,}", 17, SUB, "e", MONO, fit=268)
    for x, label, anchor in [
        (22, "TIME", "w"),
        (118, "AREA", "w"),
        (362, "CHANGE", "e"),
        (p.w - 24, "BALANCE", "e"),
    ]:
        p.text(x, 65, label, 14, SUB, anchor, bold=True)
    p.line(22, 79, p.w - 22, 79)
    for i, row in enumerate(rows[first:first+4]):
        y = 96 + i * 29
        where, kind = change_label(row)
        when = clock(row)
        stamp = datetime.fromisoformat(row["observed_utc"]).astimezone()
        if stamp.date() != datetime.now().date():
            when = stamp.strftime("%m/%d")
        p.text(22, y, when, 17, SUB, font=MONO)
        p.text(118, y, where, 16, LIGHT, limit=141)
        diff = row["net"]
        label = "Opening" if diff is None else ("0" if not diff else f"{diff:+,}")
        if diff and kind in ("Resumed", "After gap"):
            label = "·" + label
        p.text(362, y, label, 17, delta_color(diff), "e", MONO, True)
        p.text(p.w - 24, y, f"{row['balance']:,}", 18, GOLD if not (i+first) else LIGHT, "e", MONO, True, fit=103)
    if not rows:
        p.text(p.w // 2, 135, "Open inventory for a second to begin.", 18, SUB, "center")
    if len(rows) > 4:
        top = 86 + 109 * first / len(rows)
        p.line(p.w-14, top, p.w-14, top+109*4/len(rows), color=BRONZE, width=2)


class Monitor:
    def __init__(self, root, target, path=DB, owner=None):
        self.root, self.path, self.owner = root, path, owner
        x, y, right, bottom = target
        x += (right - x - 1008) // 2
        y += (bottom - y - 548) // 2
        self.wallet = Panel(self, "Gold reserve", (x, y, 500, 221))
        self.currency = Panel(self, "Currency tab", (x + 508, y, 500, 221))
        self.activity = Panel(self, "Session", (x, y + 229, 1008, 103))
        self.performance = Panel(self, "Performance", (x, y + 340, 500, 208))
        self.ledger = Panel(self, "Gold readings", (x + 508, y + 340, 500, 208))
        self.panels = [self.wallet, self.currency, self.activity, self.performance, self.ledger]
        try:
            self.currency_feed = CurrencyFeed(path.parent.name)
        except OSError:
            self.currency_feed = None
        self.first = 0
        self.ledger.c.bind("<MouseWheel>", self.scroll_readings)
        self.elapsed = False
        self.view = SHORT
        self.data = None
        self.period_ex = {}
        self.shortcut = RangeShortcut(root, self.toggle_range)
        self.performance.c.bind("<ButtonPress-1>", self.press_performance)
        self.performance.c.bind("<Double-Button-1>", lambda e: self.press_performance(e, double=True))
        self.tick()

    def scroll_readings(self, event):
        if self.data and event.delta:
            rows, _, report = self.data
            self.first = max(0, min(len(rows)-4, self.first + (-1 if event.delta > 0 else 1)))
            draw_ledger(self.ledger, rows, report["Today"], self.first)

    def press_performance(self, event, double=False):
        if 14 <= event.y <= 41 and 300 <= event.x <= 461:
            self.performance.offset = None
            self.view = SHORT if event.x < 382 else LONG
            self.draw_metrics()
        elif double:
            self.reset()
        else:
            self.performance.start_drag(event)

    def toggle_range(self):
        self.view = LONG if self.view == SHORT else SHORT
        self.draw_metrics()

    def draw_metrics(self, *, reserve=True):
        if self.data:
            report = self.data[2]
            if reserve:
                self.draw_reserve(datetime.now(), False)
            draw_periods(self.performance, report, self.elapsed, self.view, self.shortcut.active,
                         self.period_ex)

    def draw_reserve(self, now, error):
        rows, live, report = self.data or ([], None, {})
        name = self.view[0]
        draw_wallet(self.wallet, rows[0] if rows else None, live, now, error,
                    report.get(name), name, self.elapsed)

    def reset(self):
        for panel in self.panels:
            panel.move(panel.left, panel.top)

    def menu(self, event):
        menu = tk.Menu(
            self.root,
            tearoff=False,
            bg=BG,
            fg=LIGHT,
            activebackground=RULE,
            activeforeground=GOLD,
            font=("Segoe UI", 11),
        )
        menu.add_command(
            label="Show long periods" if self.view == SHORT else "Show short periods",
            accelerator=SHORTCUT if self.shortcut.active else "", command=self.toggle_range,
        )
        menu.add_command(
            label="Use foreground time" if self.elapsed else "Use elapsed time", command=self.toggle_time
        )
        menu.add_command(label="Reset positions", command=self.reset)
        menu.add_command(label="Refresh readings", command=self.refresh)
        menu.add_separator()
        menu.add_command(label="Close overlays", command=self.root.destroy)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
            menu.destroy()

    def toggle_time(self):
        self.elapsed = not self.elapsed
        self.draw_metrics()

    def refresh(self):
        self.data = None

    def tick(self):
        if self.owner:
            import win32event

            if win32event.WaitForSingleObject(self.owner, 0) == 0:
                self.root.destroy()
                return
        now = datetime.now()
        error = False
        reading = self.currency_feed.read() if self.currency_feed else {}
        try:
            data = snapshot(self.path, now)
            active = data[1] and reading.get("session") == data[1]["id"] and reading.get("state") != "ascan offline"
            currency = reading.get("periods_ex", {}) if active else {}
            if data != self.data or currency != self.period_ex:
                self.period_ex = currency
                if not self.data or data[0] != self.data[0]:
                    self.first = 0
                rows, live, report = self.data = data
                draw_activity(self.activity, live, report["Session"])
                self.draw_metrics(reserve=False)
                draw_ledger(self.ledger, rows, report["Today"], self.first)
        except (OSError, sqlite3.Error):
            error = True
        self.draw_reserve(now, error)
        live = self.data[1] if self.data else None
        draw_currency(self.currency, reading, now, live["id"] if live else None)
        self.root.after(950, self.tick)


def main():
    import win32api
    import win32event
    import winerror

    ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    mutex = win32event.CreateMutex(None, False, r"Local\PathOfMercantileGoldMonitor")
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        return
    screens = [win32api.GetMonitorInfo(m[0]) for m in win32api.EnumDisplayMonitors()]
    target = next(
        (
            s
            for s in screens
            if not s["Flags"]
            and s["Monitor"][2] - s["Monitor"][0] == 1024
            and s["Monitor"][3] - s["Monitor"][1] == 600
        ),
        None,
    )
    # Avoid covering a game window if the Prompter has been disconnected.
    if not target:
        target = next((s for s in screens if not s["Flags"]), screens[0])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", type=int)
    pid = parser.parse_args().owner
    owner = win32api.OpenProcess(0x100000, False, pid) if pid else None
    root = tk.Tk()
    root.withdraw()
    monitor = Monitor(root, target["Work"], owner=owner)
    try:
        root.mainloop()
    finally:
        monitor.shortcut.close()
        mutex.Close()


if __name__ == "__main__":
    main()
