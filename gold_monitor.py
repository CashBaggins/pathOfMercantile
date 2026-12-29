"""Independent, read-only gold widgets for campaign_gold.py --watch."""
import argparse
from copy import copy
from dataclasses import replace
from desk_poll import Reader
from observation_snapshot import display_replay
import ctypes
import logging
import sqlite3
import time
import tkinter as tk
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tkinter import font as tkfont

from PIL import Image, ImageTk

from campaign_gold import DB
from currency_status import CurrencyFeed
from gold_sessions import add_lifetime, periods
from monitor_data import LONG, SHORT, Board, Row, minutes, read_board, read_current, total
from monitor_receipts import Receipts
from atlas_feedback import Feedback
from tablet_choices import Choices, choices_file
from monitor_xp import XP, BarSampler, Milestones, sample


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
        panel = (
            "g.panel"
            if any(r[1] == "panel" for r in db.execute("PRAGMA table_info(gold_states)"))
            else "NULL"
        )
        live = db.execute(
            f"""SELECT s.*,g.focus,g.wallet_state,g.scene,g.area,{panel} AS panel
            FROM gold_sessions s LEFT JOIN gold_states g ON g.session=s.id
            WHERE s.id=(SELECT id FROM gold_sessions ORDER BY start DESC LIMIT 1)
            ORDER BY g.start DESC LIMIT 1"""
        ).fetchone()
        report = periods(db, now)
    add_lifetime(report, path)
    return rows, live, report


def change_label(row):
    where = "Mixed areas" if row["context"] == "mixed" else row["scene"] or row["area"] or "Unknown"
    label = {"initial": "Opening", "gap": "After gap", "interrupted": "Resumed"}.get(
        row["visibility"], "Visible"
    )
    return where, label


def age(t):
    if t < 60:
        return f"{max(0,int(t))}s ago"
    if t < 3600:
        return f"{int(t//60)}m {int(t%60)}s ago"
    return f"{int(t//3600)}h {int(t%3600//60)}m ago"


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
    if state in ("hidden", "legacy", "visible"):
        return "Watching", MINT
    return {"size": "Check size", "obscured": "Covered"}.get(state, "Waiting"), AMBER


BG, RULE, FRAME = "#060b0e", "#29393f", "#1e3036"
LIGHT, SUB, GOLD = "#e9eef1", "#a5b6bf", "#e0c38a"
MINT, AMBER, RED = "#93d7b4", "#efc482", "#f2aeb9"
DIV, MINS, HRS = "#87d6e5", "#c8dbe6", "#9dbbd4"
FONT, DEMI = "DIN 2014", "DIN 2014 Demi"
LABEL, STRONG = "Source Sans 3", "Source Sans 3 Semibold"
RANGE_KEY, DETAIL_KEY = "F10", "F11"


def number(n, precision=0, unit=1):
    if n is None:
        return "—"
    v = abs(n) / unit
    value = f"{v:,.{precision}f}"
    if v > 1e-10 and float(value.replace(",", "")) == 0:
        value = f"<{10**(-precision):.{precision}f}"
    return f"({value})" if n < -1e-10 else value


def exalted(n):
    if n is None:
        return "—"
    magnitude = abs(n)
    if magnitude == 0 or magnitude >= 100:
        precision = 0
    elif magnitude >= 1:
        precision = 1
    elif magnitude >= 0.1:
        precision = 2
    else:
        precision = 3
    return f"{number(n, precision)} Ex"


def net_label(period):
    return number(period.net if period.readings else None)


class RangeShortcut:
    """Register both optional chords separately, with no keyboard hook."""

    def __init__(self, root, toggle, detail):
        import win32api
        import win32con as wc
        import win32gui as gui

        cls = gui.WNDCLASS()
        self.instance = cls.hInstance = win32api.GetModuleHandle(None)
        cls.lpszClassName = "MercantileGoldPeriods"
        self.keys = {}
        pending = []
        callbacks = {1: toggle, 2: detail}

        def on_hotkey(hwnd, message, key, data):
            if key in callbacks:
                pending.append(key)
            return 0

        def dispatch():
            while pending:
                callbacks[pending.pop(0)]()
            self.timer = root.after(90, dispatch)

        def on_destroy(event):
            if event.widget == root:
                root.after_cancel(self.timer)

        cls.lpfnWndProc = {wc.WM_HOTKEY: on_hotkey}
        atom = gui.RegisterClass(cls)
        self.hwnd = gui.CreateWindow(atom, "", 0, 0, 0, 0, 0, wc.HWND_MESSAGE, 0, cls.hInstance, None)
        for key, name in enumerate((RANGE_KEY, DETAIL_KEY), 1):
            try:
                gui.RegisterHotKey(
                    self.hwnd, key, wc.MOD_CONTROL | wc.MOD_SHIFT | 0x4000, getattr(wc, "VK_" + name)
                )
                self.keys[key] = "Ctrl+Shift+" + name
            except gui.error:
                logging.warning("Shortcut unavailable: Ctrl+Shift+%s", name)
        self.timer = root.after(90, dispatch)
        root.bind("<Destroy>", on_destroy, add="+")

    def close(self):
        import win32gui as gui

        for key in self.keys:
            gui.UnregisterHotKey(self.hwnd, key)
        gui.DestroyWindow(self.hwnd)
        gui.UnregisterClass("MercantileGoldPeriods", self.instance)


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
        self.attributes("-alpha", 1.0)
        self.attributes("-topmost", True)
        self.configure(bg=FRAME)
        self.geometry(f"{self.w+4}x{self.h+4}")
        self.c = tk.Canvas(self, bg=BG, highlightthickness=0, width=self.w, height=self.h)
        self.c.pack(padx=2, pady=2)
        self.c.bind("<ButtonPress-1>", self.start_drag)
        self.c.bind("<B1-Motion>", self.drag)
        self.c.bind("<Button-3>", owner.menu)
        self.c.bind("<Double-Button-1>", lambda e: owner.reset())
        self.protocol("WM_DELETE_WINDOW", owner.root.destroy)
        self.update_idletasks()
        self.hwnd = int(self.wm_frame(), 0)
        import win32con as wc
        import win32gui

        style = win32gui.GetWindowLong(self.hwnd, wc.GWL_EXSTYLE)
        win32gui.SetWindowLong(self.hwnd, wc.GWL_EXSTYLE, style | 0x08000000 | wc.WS_EX_TOOLWINDOW)
        self.deiconify()
        self.update_idletasks()
        self.move(self.left, self.top)

    def move(self, x, y):
        import win32con as wc
        import win32gui

        win32gui.SetWindowPos(
            self.hwnd,
            wc.HWND_TOPMOST,
            x - 2,
            y - 2,
            self.w + 4,
            self.h + 4,
            wc.SWP_NOACTIVATE | wc.SWP_SHOWWINDOW,
        )

    def start_drag(self, e):
        self.offset = e.x, e.y
        self.press = e.x_root, e.y_root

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
                    image.thumbnail((31, 31), Image.Resampling.LANCZOS)
                    self.balance_icon = ImageTk.PhotoImage(image, master=self.c)
            except OSError:
                self.balance_icon = None
        if self.balance_icon:
            self.c.create_image(x, y, image=self.balance_icon)

    def text(self, x, y, value, size=17, color=LIGHT, anchor="w", font=FONT, fit=0, limit=0):
        size = int(size)
        family = self.owner.fonts.get(font, font)
        item = self.c.create_text(x, y, text=value, fill=color, anchor=anchor, font=(family, -size))
        if fit:
            while size > 10 and self.c.bbox(item)[2] - self.c.bbox(item)[0] > fit:
                size -= 1
                self.c.itemconfigure(item, font=(family, -size))
        if limit:
            while len(value) > 1 and self.c.bbox(item)[2] - self.c.bbox(item)[0] > limit:
                value = value[:-1]
                self.c.itemconfigure(item, text=value + "…")
        return item

    def clear(self):
        self.c.delete("all")


def reading_footer(p, now, stamp, state, color, *, currency=False):
    y = p.h - 18
    dot = 16 if currency else p.w - 16
    p.c.create_oval(dot - 3, y - 3, dot + 3, y + 3, fill=color, outline=color)
    anchor = "w" if currency else "e"
    item = p.text(26 if currency else p.w - 26, y, state, 15, color, anchor, LABEL, fit=190, limit=190)
    text = "Waiting for currency tab" if currency else "Waiting for inventory"
    if stamp:
        dt = datetime.fromtimestamp(stamp)
        clock = dt.strftime("%H:%M" if dt.date() == now.date() else "%m/%d %H:%M")
        text = f"Updated  {clock}"
        # Attach the age to the actual fitted status, mirrored around the two lights.
        left, _, right, _ = p.c.bbox(item)
        x = right + 8 if currency else left - 8
        p.text(x, y, age(now.timestamp() - stamp), 15, SUB, anchor, LABEL, fit=105)
    p.text(p.w - 13 if currency else 13, y, text, 15, SUB, "e" if currency else "w", LABEL, fit=145)


def segments(p, x, y, width, fraction, color):
    for i in range(50):
        left = x + round(width * i / 50)
        right = x + round(width * (i + 1) / 50) - (3 if i % 5 == 4 else 1)
        p.c.create_rectangle(left, y, right, y + 10, fill="#213035", width=0)
        if fraction and fraction * 50 > i:
            extent = round((right - left) * min(1, fraction * 50 - i))
            p.c.create_rectangle(left, y, left + extent, y + 10, fill=color, width=0)


def metrics(p, left, right, color, *, equivalents=None, compact=False):
    for i, (x, (name, value)) in enumerate(zip((p.w - 140, p.w - 13), (left, right))):
        p.text(x, 9 if compact else 14, name, 12 if compact else 13, LIGHT, "e", STRONG, fit=120)
        p.text(x, 30 if compact else 36, value, 19 if compact else 24, RED if value.startswith("(") else color, "e", DEMI, fit=118)
        if equivalents is not None:
            amount = equivalents[i]
            ink = RED if amount is not None and amount < 0 else SUB
            p.text(x, 52 if compact else 62, exalted(amount), 14 if compact else 16, ink, "e", FONT, fit=118)


def draw_wallet(p, board, now, error, elapsed, recorder_exit=None):
    p.clear()
    last, live = board.latest, board.live
    amount = last["balance"] if last else None
    p.icon("gold", 27, 29)
    p.text(53, 29, number(amount), 38, GOLD, font=FONT, fit=178)
    units = scale_for(amount or 0)
    segments(p, 13, 58, p.w - 50, (amount or 0) / (units * 1e6), GOLD)
    p.text(p.w - 13, 63, f"{units}M", 14, GOLD, "e", DEMI, fit=31)
    session = board.periods.get("Session", Row(""))
    metrics(
        p,
        ("SESSION NET", number(session.gold)),
        ("GPH (K)", number(session.rates(elapsed)[0], 0, 1000)),
        GOLD,
    )
    stamp = datetime.fromisoformat(last["observed_utc"]).timestamp() if last else None
    if live and live["last_read"]:
        stamp = max(stamp or 0, live["last_read"])
    name, color = ("Retrying", AMBER) if error else status(live, now)
    if recorder_exit:
        name, color = ("Recorder failed", RED) if recorder_exit["failed"] else (recorder_exit["reason"], SUB)
    reading_footer(p, now, stamp, name, color)


def short_age(now, stamp):
    if stamp is None or stamp > now+2:
        return "—"
    seconds = max(0, int(now-stamp))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds//60}m"
    if seconds < 86400:
        return f"{seconds//3600}h"
    return f"{seconds//86400}d"


def currency_clocks(reading):
    tabs = dict(reading.get("recorded_tab", {}))
    for k, stamp in reading.get("tabs", {}).items():
        try:
            tabs[k] = max(tabs.get(k,0), datetime.fromisoformat(stamp).timestamp())
        except (ValueError, TypeError):
            continue
    bag = max(reading.get("bag_at") or 0, reading.get("recorded_bag") or 0)
    return bag or None, tabs


def stash_update(reading, tabs):
    """Keep the newest accepted partial until a complete Currency check supersedes it."""
    complete = tabs.get("currency", 0)
    candidates = (reading.get("currency_partial"), reading.get("recorded_partial"))
    return max((v for v in candidates if isinstance(v, dict)
                and type(v.get("at")) in (float, int) and v["at"] > complete
                and type(v.get("checked")) is int and v["checked"] > 0
                and type(v.get("held")) is int and v["held"] >= 0),
               key=lambda v: v["at"], default=None)


def currency_footer(p, reading, now, state, color, bag, tabs, update, detail):
    y = p.h - (11 if detail else 18)
    if detail:
        excluded = " excluded" in state
        if update and not excluded and not (state.startswith("Partial · ") or state == "Watching"):
            detail = f"{update['held']} held · {detail}"
        p.text(13, 72, detail, 15, LIGHT if excluded else AMBER, "w", LABEL, fit=475, limit=475)
    width = 125
    if update:
        age = short_age(now, update["at"])
        if state.startswith("Partial · ") or state == "Watching":
            state = f"Stash {age} · {update['checked']} confirmed · {update['held']} held"
            color, width = AMBER, 216
        else:
            # Long error messages must not clip the independent last success.
            width = 113
            p.text(239,y,f"Partial stash {age}",15,AMBER,"e",LABEL,fit=94)
    p.c.create_oval(13,y-3,19,y+3,fill=color,outline=color)
    p.text(26,y,state,15,color,"w",LABEL,fit=width,limit=width)
    source = "Replay" if reading.get("replay") else "Scan"
    clocks = ([(312,"Bag",bag,300)] if update else
              [(225,"Bag",bag,300), (312,"Stash",tabs.get("currency"),900)])
    clocks.extend([(399,source,reading.get("scan_at"),120),(488,"Feed",reading.get("feed_at"),5400)])
    for x,name,stamp,ttl in clocks:
        stale = not stamp or stamp>now+2 or (ttl and now-stamp>=ttl)
        p.text(x,y,f"{name} {short_age(now,stamp)}",15,AMBER if stale else SUB,
               "e",LABEL,fit=70 if name=="Bag" else 80)


def currency_reading(feed, board, last_full):
    """Keep the last complete estimate on a pricing failure, within this session only."""
    reading = dict(feed, **board.wallet)
    session = (board.live or {}).get("id")
    if not session or feed.get("session") != session:
        reading.pop("currency_partial", None)
        reading.pop("checked_note", None)
        if reading.get("state", "").startswith("Partial · "):
            reading["state"] = "Awaiting reader"
    if board.wallet.get("session", session) != session:
        reading.pop("recorded_partial", None)
    if reading.get("state", "").startswith("Partial · "):
        # A newer complete checkpoint can arrive before the next reader report.
        _, tabs = currency_clocks(reading)
        pending = reading.get("currency_partial")
        if (isinstance(pending, dict) and type(pending.get("at")) in (float, int)
                and pending["at"] <= (tabs.get("currency") or 0) and not stash_update(reading, tabs)):
            reading["state"] = "Full stash"
    # Compare valuation times, never heartbeat times. Reader activity alone
    # cannot advance a price, quantity or accounting period.
    newer = (feed.get("session") in (None, session)
             and (feed.get("valuation_at") or 0) > (board.sampled or 0))
    if last_full and last_full.get("session") != session:
        last_full = None
    if (newer and feed.get("missing") and session and board.wallet.get("session") == session
            and board.wallet.get("total") is not None and not board.wallet.get("missing")
            and not board.warning and not last_full):
        last_full = board.wallet.copy()
    if newer:
        for name in ("total", "total_ex", "estimated", "priced", "held", "missing", "feed_at"):
            reading[name] = feed.get(name)
        if any(feed.get(key) != board.wallet.get(key)
               for key in ("changed_at", "total", "total_ex", "session")):
            for name in ("session_div", "session_ex", "change_div", "change_ex", "changed_at"):
                reading.pop(name, None)
    if not session:
        return reading, None
    if reading.get("missing") or (not newer and board.warning == "Check wallet"):
        if last_full:
            for key in ("total", "total_ex", "change_ex", "session_ex", "session_div",
                        "change_div", "changed_at", "estimated", "session"):
                reading[key] = last_full.get(key)
            # Keep any currently available source timestamp independent.
            for key in ("feed_at", "scan_at", "scan_logged", "replay"):
                if key not in reading:
                    reading[key] = last_full.get(key)
            reading["retained"] = True
    elif (newer or not board.warning) and reading.get("total") is not None and reading.get("session")==session:
        last_full = reading.copy()
    return reading, last_full


def draw_currency(p, reading, now, session=None):
    p.clear()
    state = reading.get("state", "ascan offline")
    color = (
        MINT
        if state.startswith(("Watching", "Reading", "Saved", "Checked", "Bag"))
        else {"Away": SUB, "ascan offline": RED, "Reader offline": RED, "ascan failed": RED}.get(state, AMBER)
    )
    bag, tabs = currency_clocks(reading)
    update = stash_update(reading, tabs)
    note = reading.get("checked_note")
    detail = update.get("detail") if update else None
    if (isinstance(note, dict) and state.startswith(("Saved · ", "Checked · ")) and state.endswith(" held")
            and reading.get("session") == session and (reading.get("last_read") or 0) >= max(tabs.values(), default=0)):
        detail = note.get("text")
        if note.get("excluded") is True:
            state = state.replace(" held", " excluded")
    if not isinstance(detail, str) or len(detail) > 160:
        detail = None
    sub_y = 52 if detail else 62
    p.icon("divine", 27, 21 if detail else 29)
    total, ex = reading.get("total"), reading.get("total_ex")
    p.text(52, 21 if detail else 29, number(total, 2) + " Div" if total is not None else "—",
           30 if detail else 38, DIV, fit=172)
    p.text(13, sub_y, f"{ex:,.2f} Ex" if ex is not None else "—", 14 if detail else 16, SUB, fit=120)
    estimated = reading.get("estimated")
    if reading.get("held") is not None:
        held, priced = reading["held"], reading["priced"]
        coverage = f"{priced}/{held} " + ("· Bag est." if estimated else "priced")
        p.text(234, sub_y, coverage, 14, SUB if priced == held else AMBER, "e", LABEL, fit=96)
    match = session and session == reading.get("session")
    net = reading.get("session_div") if match else None
    change = reading.get("change_div") if match else None
    stamp = reading.get("changed_at") if match else None
    label = "CHANGE"
    if stamp:
        dt = datetime.fromtimestamp(stamp)
        label += dt.strftime(" %H:%M" if now.date() == dt.date() else " %m/%d %H:%M")
    metrics(
        p,
        ("SESSION NET", number(net, 2)),
        (label, number(change, 4)),
        DIV,
        compact=bool(detail),
        equivalents=(
            reading.get("session_ex") if net is not None else None,
            reading.get("change_ex") if change is not None else None,
        ),
    )
    if "recorded_tab" in reading or "bag_at" in reading:
        if (reading.get("missing") or reading.get("retained")) and state not in (
                "ascan failed", "Reader stopped", "Reader offline", "Feed stale", "No feed"):
            state,color = ("Last value" if reading.get("retained") else "Partial value"),AMBER
        currency_footer(p, reading, now.timestamp(), state, color, bag, tabs, update, detail)
    else:
        reading_footer(p, now, reading.get("last_read"), state, color, currency=True)


def pace_rate(rate, estimated=False):
    """Compact hourly amounts. Keep measured zero distinct from an absent rate."""
    if rate is None:
        return "—"
    amount = abs(rate)
    for unit in ("", "K", "M", "B", "T"):
        if amount < 999.5 or unit == "T":
            break
        amount /= 1000
    digits = 1 if unit and amount < 10 else 0
    value = number(amount, digits).removesuffix(".0") + unit
    if rate < 0:
        value = f"({value})"
    return ("≈" if estimated and "<" not in value else "") + value


def draw_pace(p, pace):
    # The detector supplies both denominators. Neither follows the table's
    # focus/wall toggle, and unavailable XP must not turn into a zero.
    p.line(459, 6, 459, 25)
    p.line(771, 6, 771, 25)
    p.text(473, 16, "GRIND", 13, MINT, font=STRONG)
    p.text(785, 16, "SESSION", 13, LIGHT, font=STRONG)
    duration = "—"
    if pace:
        mins = pace.grind.seconds / 60
        duration = number(mins) + "m" if mins < 999.5 else number(mins / 60) + "h"
    share = number(pace.share * 100) + "%" if pace and pace.share is not None else "—"
    p.text(546, 16, duration, 17, LIGHT, "e", DEMI, fit=35)
    p.text(586, 16, share, 16, MINS, "e", FONT, fit=38)
    for kind, gold_x, xp_x in (("grind", 636, 727), ("session", 885, 962)):
        rates = getattr(pace, kind, None)
        gold = pace_rate(rates.gph) if rates else "—"
        xp = "—"
        if rates:
            estimated = pace.xp_estimated or (kind == "grind" and pace.mixed_xp != 0)
            xp = pace_rate(rates.xph, estimated)
        p.text(gold_x, 16, gold, 17, GOLD, "e", DEMI, fit=46)
        p.text(gold_x + 5, 16, "GPH", 13, GOLD, font=STRONG)
        p.text(xp_x, 16, xp, 17, LIGHT, "e", DEMI, fit=xp_x - gold_x - 34)
    p.text(732, 16, "XPH", 13, MINS, font=STRONG)
    p.text(995, 16, "XPH", 13, MINS, "e", STRONG)


def draw_xp(p, board, pct, *, error=False, now=None):
    p.clear()
    level = board.level
    p.text(13, 16, "LV", 13, HRS, font=STRONG)
    p.text(32, 16, str(level or "—"), 17, LIGHT, font=DEMI)
    last = getattr(board, "last_progress", None)
    now = time.time() if now is None else now
    stale = last and (error or pct is None or now-last[0]>30
                      or now-(board.live or {}).get("seen", now)>4)
    if stale:
        pct = last[1]
    segments(p, 62, 10, 236, pct / 100 if pct is not None else None, "#617e79" if stale else "#98c8b8")
    draw_pace(p, None if error else board.pace)
    if stale:
        p.text(354,16,f"≈{pct:.0f}%",17,SUB,"e",DEMI,fit=52)
        p.text(445,16,"LAST "+short_age(now,last[0]),14,AMBER,"e",STRONG,fit=83)
        return
    if pct is None:
        away = (board.live or {}).get("focus") == "background"
        p.text(445, 16, "XP  ·  Away" if away else "Waiting for XP bar", 15, SUB, "e", LABEL, fit=143)
        return
    p.text(360, 16, f"≈ {pct:.0f}%", 17, LIGHT, "e", DEMI, fit=59)
    p.text(371, 16, "ETA", 13, SUB, font=STRONG)
    # The session can have a measured pace before the first level-up.
    rate = board.periods.get("Session", Row("")).rates()[2]
    eta = "—"
    if level and level < 100 and rate and rate > 0 and pct < 100 and (
            board.through is None or now - board.through <= 4):
        minutes_left = (XP[level + 1] - XP[level]) * (1 - pct / 100) * 60 / rate
        eta = number(minutes_left) + " min"
    p.text(445, 16, eta, 16, LIGHT, "e", DEMI, fit=50)


def draw_activity(p, board, elapsed, atlas=None):
    p.clear()
    s = board.periods.get("Session", Row(""))
    t = minutes(s)
    live = board.live
    if atlas:
        p.text(13, 19, "ATLAS", 13, HRS, font=STRONG)
        p.text(66, 19, atlas, 16, MINT if "saved" in atlas else LIGHT, font=STRONG, fit=278)
    else:
        p.text(13, 19, "ZONE", 13, HRS, font=STRONG)
        p.text(54, 19, board.place or "Waiting for area", 18, LIGHT, font=STRONG, limit=289)
    through = board.through
    if through is None:
        p.text(487, 19, "Stats pending", 15, SUB, "e", DEMI)
        return
    lag = time.time() - through
    if lag > 4:
        stamp = datetime.fromtimestamp(through)
        clock = stamp.strftime("%H:%M:%S" if stamp.date() == datetime.now().date() else "%m/%d %H:%M")
        p.text(487, 19, f"Stats {clock}", 15, AMBER, "e", DEMI, fit=137)
    elif live:
        a, b = (datetime.fromtimestamp(live[k]) for k in ("start", "seen"))
        p.text(487, 19, f"{a:%H:%M}   →   {b:%H:%M}", 16, LIGHT, "e", DEMI)
    p.line(504, 6, 504, 31)
    p.text(525, 21, "FOCUS", 13, LIGHT, font=STRONG)
    p.text(625, 18, number(t[3]), 25, LIGHT, "e", DEMI, fit=55)
    p.text(632, 21, "MINS", 13, LIGHT, font=STRONG)
    p.text(746, 20, "ELAPSED", 13, SUB, font=STRONG)
    p.text(839, 19, number(t[0]), 19, SUB, "e", DEMI, fit=43)
    p.text(963, 18, number(s.up) + "%" if s.up is not None else "—", 21, LIGHT, "e", DEMI)
    p.text(994, 21, "UP", 13, LIGHT, "e", STRONG)
    if elapsed:
        p.text(879, 19, "WALL", 12, AMBER, "center", STRONG)


def draw_statement(p, s, pace=None, *, error=False):
    p.clear()
    values = minutes(s)
    p.text(13, 13, "SESSION", 13, LIGHT, font=STRONG)
    if pace is None or error:
        p.text(100, 13, "—", 13, SUB, font=STRONG)
    else:
        color = MINT if pace.grinding else SUB
        if pace.activity in ("stale", "uncertain", "unobserved"):
            color = AMBER
        if pace.activity not in ("stale", "stopped"):
            p.c.create_oval(87, 10, 93, 16, fill=color, outline=color)
        p.text(100, 13, pace.activity.upper(), 13, color, font=STRONG, fit=90, limit=90)
    p.text(p.w - 13, 13, "MINS", 13, MINS, "e", STRONG)
    p.line(13, 25, p.w - 13, 25)
    entries = [
        "Elapsed",
        "Background",
        "Unobserved",
        "Focus",
        "Town",
        "Hideout",
        "Other / unknown",
        "Field time",
    ]
    order = [i for i in range(8) if i != 6 or s.unknown]
    pitch = 155 / (len(order) - 1)
    for j, i in enumerate(order):
        y = 37 + round(j * pitch)
        sub = i not in (0, 3, 7)
        if i in (3, 7):
            p.line(13, y - pitch / 2, p.w - 13, y - pitch / 2, color="#44575e")
        label = str(values[i])
        if sub and values[i]:
            label = f"({label})"
        if i == 2 and s.gap and not values[i]:
            label = "(<1)"
        p.text(
            22 if sub else 13,
            y,
            entries[i],
            17 if i != 7 else 18,
            MINS if sub else LIGHT,
            font=LABEL if sub else STRONG,
        )
        p.text(p.w - 13, y, label, 17 if i != 7 else 19, MINS if sub else LIGHT, "e", FONT if sub else DEMI)


# Heading, relative width, value, decimals, scale, ink. Shared right edges for headers and data.
AREA = (
    ("AREA · GROSS", 132, "label", 0, 1, LIGHT),
    ("ZONE", 44, "field", 1, 60, MINS),
    ("HIDEOUT", 64, "home", 1, 60, MINS),
    ("FOCUS", 48, "focus", 1, 60, LIGHT),
    ("MINS", 46, "span", 1, 60, MINS),
    ("UP %", 45, "up", 0, 1, LIGHT),
    ("GOLD (K)", 64, "gold", 1, 1e3, GOLD),
    ("GPH (K)", 60, "gph", 0, 1e3, GOLD),
    ("DIV", 61, "div", 3, 1, DIV),
    ("DPH", 57, "dph", 2, 1, DIV),
    ("XP (M)", 58, "xp", 1, 1e6, LIGHT),
    ("XPH (M)", 56, "xph", 0, 1e6, LIGHT),
)
INTERVAL = (
    ("INTERVAL (MIN)", 112, "label", 0, 1, LIGHT),
    ("FIELD", 50, "field", 1, 60, MINS),
    ("TOWN", 47, "town", 1, 60, MINS),
    ("HIDEOUT", 64, "home", 1, 60, MINS),
    ("BG", 44, "bg", 1, 60, SUB),
    ("FOCUS", 61, "focus", 1, 60, LIGHT),
    ("UP %", 49, "up", 0, 1, LIGHT),
    ("GOLD (K)", 82, "gold", 1, 1e3, GOLD),
    ("GPH (K)", 83, "gph", 0, 1e3, GOLD),
    ("DIV", 72, "div", 2, 1, DIV),
    ("DPH", 70, "dph", 2, 1, DIV),
)
PERIOD = (
    ("PERIOD", 102, "label", 0, 1, LIGHT),
    ("FOCUS", 75, "focus", 2, 3600, HRS),
    ("BG", 62, "bg", 2, 3600, SUB),
    ("HRS", 77, "span", 2, 3600, HRS),
    ("UP %", 67, "up", 0, 1, LIGHT),
    ("GOLD (K)", 110, "gold", 1, 1e3, GOLD),
    ("GPH (K)", 100, "gph", 0, 1e3, GOLD),
    ("DIV", 100, "div", 2, 1, DIV),
    ("DPH", 96, "dph", 2, 1, DIV),
    ("XP (M)", 96, "xp", 1, 1e6, LIGHT),
    ("XPH (M)", 97, "xph", 0, 1e6, LIGHT),
)


def draw_table(p, columns, rows, elapsed, summary=None, *, missing=()):
    p.clear()
    # Separate semantic groups by their last key so reordered columns stay aligned.
    dividers = {"up", "gph"}
    if columns is PERIOD or columns is AREA:
        dividers.add("dph")
    span = sum(c[1] for c in columns)
    rates = {id(r): dict(zip(("gph", "dph", "xph"), r.rates(elapsed))) for r in rows + [summary] if r}
    cursor = 0
    p.line(13, 25, p.w - 13, 25)
    if summary:
        p.line(13, 182, p.w - 13, 182)
    for i, (heading, width, key, precision, scale, color) in enumerate(columns):
        left = 13 + round((p.w - 26) * cursor / span)
        cursor += width
        right = 13 + round((p.w - 26) * cursor / span)
        if key in dividers:
            p.line(right, 4, right, p.h - 5)
            right -= 10
        if i and columns[i - 1][2] in dividers:
            left += 8
        if i == 0:
            p.text(left, 13, heading, 13, LIGHT, font=STRONG)
        else:
            p.text(right, 13, heading, 13, color, "e", STRONG, fit=right - left - 1)
        for j, row in enumerate(rows + ([summary] if summary else [])):
            subtotal = row is summary
            y = 193 if subtotal else 36 + j * (23 if columns is PERIOD else 22)
            if i == 0:
                dot = columns is AREA and not subtotal and row.provisional
                if dot:
                    p.c.create_oval(
                        left,
                        y - 3,
                        left + 6,
                        y + 3,
                        fill=DIV if row.current else BG,
                        outline=DIV if row.current else SUB,
                    )
                p.text(
                    left + (12 if dot else 0),
                    y,
                    row.label,
                    16 if columns is INTERVAL or subtotal else 17,
                    LIGHT,
                    font=STRONG if subtotal or row.current or columns is PERIOD else LABEL,
                    limit=right - left - (18 if dot else 6),
                )
                continue
            value = None if row.label in missing else rates[id(row)].get(key, getattr(row, key, None))
            negative = value is not None and value < -1e-10
            ink = SUB if value is None else RED if negative else color
            label = number(value, precision, scale)
            if columns is AREA and key in ("gold", "gph") and row.gold_estimated and value is not None:
                label = "≈" + label
            if columns is AREA and key in ("div","dph") and value is not None:
                if row.div_provisional:
                    label = "~" + label
                elif row.div_estimated:
                    label = "≈" + label
                elif row.div_partial and value > 0 and "<" not in label:
                    label = "≥" + label
            room = right - left - 4
            if key in ("xp", "xph") and row.xp_estimated and value is not None and "<" not in label:
                label = "≈" + label
            if key == "span" and row.gap >= 1:
                label = "· " + label
            p.text(
                right,
                y,
                label,
                16 if columns is INTERVAL else 17,
                ink,
                "e",
                DEMI if subtotal or key in ("up", "focus") else FONT,
                fit=room,
            )
    if not rows:
        p.text(
            p.w // 2,
            100,
            "Waiting for field time" if columns is AREA else "Waiting for observations",
            17,
            SUB,
            "center",
            LABEL,
        )


def draw_evidence(p, board, reading):
    p.clear()
    detail = board.currency_evidence
    bag, tabs = currency_clocks(reading)
    def clock(t):
        return datetime.fromtimestamp(t).strftime("%H:%M:%S") if t else "—"
    def line(i, name, value, color=LIGHT):
        y=13+i*20.5
        p.text(13,y,name,14,SUB,font=STRONG,fit=150)
        p.text(p.w-13,y,value,16,color,"e",LABEL,fit=p.w-190,limit=p.w-190)
    line(0,"CURRENCY EVIDENCE","‹ Return to areas",DIV)
    p.line(13,23,p.w-13,23)
    if not detail:
        line(1, "Movements", "Awaiting performance", SUB)
    else:
        line(1, "Movements", f"{detail.get('direct',0)} direct   ·   {detail.get('inferred',0)} inferred   ·   "
             f"{detail.get('pending',0)} pending confirmation"
             + (f"   ·   {detail['provisional']} provisional" if detail.get("provisional") else ""))
        line(2, "Unassigned", f"{detail.get('wallet',0)} wallet only   ·   {detail.get('bag',0)} crossed a boundary"
             f"   ·   {detail.get('unpriced',0)} unpriced gains", AMBER)
    largest=detail.get("largest")
    line(3,"Largest unassigned",f"{largest['delta']:,} {largest['item']}    {number(largest['div'],4)} Div"
         if largest else "—",DIV)
    update = stash_update(reading, tabs)
    if update:
        line(4,"Currency stash", f"Partial {clock(update['at'])} · {update['checked']} confirmed · "
             f"{update['held']} held     Full {clock(tabs.get('currency'))}     Bag {clock(bag)}")
    else:
        line(4,"Last successful",f"Bag {clock(bag)}   ·   Currency stash {clock(tabs.get('currency'))}")
    line(5,"Other tabs","    ".join(f"{k.title()} {clock(v)}" for k,v in tabs.items() if k!="currency") or "—")
    quote = ("Oldest quote " + clock(reading["scan_at"]) if reading.get("scan_at") else
             "Quote age unknown   ·   Logged " + clock(reading.get("scan_logged")))
    line(6,"Prices",f"{quote}   ·   Feed {clock(reading.get('feed_at'))}")
    missing=reading.get("missing",[])
    line(7,"Missing prices" if missing else "Reader"," · ".join(missing) or reading.get("state","—"),
         AMBER if missing else SUB)
    line(8,"Area amounts","~ Awaiting wallet    ≈ Inferred    ≥ Minimum    — Unknown    0 Measured zero",MINS)
    line(9,"Coverage","XP needs paired reads ≤12s apart or a level bracket. Mixed gold stays out.",SUB)


def draw_detail(p, board, intervals, elapsed):
    rows = board.intervals if intervals else board.areas
    if intervals:
        label = f"Total · {sum(r.span for r in rows)/60:.0f} min"
    else:
        label = f"Total · {len(rows)} area" + ("s" if len(rows) != 1 else "")
    detail = board.currency_evidence
    provisional = detail.get("provisional") if detail else 0
    show = not intervals and detail and (detail["increases"] or detail["decreases"] or provisional)
    if show and len(rows)>=7:
        label = ("Total · ~ provisional ›" if provisional else
                 f"Total · {detail['increases']+detail['decreases']} unassigned ›")
    draw_table(p, INTERVAL if intervals else AREA, rows, elapsed, total(rows, label) if rows else None)
    if show and len(rows)<7:
        prefix = "≥" if detail["unpriced"] and detail["gross"] else ""
        gross = None if provisional and not detail["increases"] else detail["gross"]
        p.text(13,168,f"Unassigned gross   {prefix}{number(gross,3)} Div",16,AMBER,
               font=STRONG,fit=230)
        p.text(256,168,f"{detail['increases']} increases   ·   {detail['decreases']} decreases"
               + ("   ·   ~ provisional" if provisional else "   ·   No confirmed area"),15,SUB,font=LABEL,fit=375)
        p.text(p.w-13,168,"Details ›",16,DIV,"e",STRONG)


def draw_periods(p, board, elapsed, view):
    draw_table(p, PERIOD, [board.periods.get(name, Row(name)) for name in view], elapsed,
               missing=set(view).difference(board.periods))


def _current(reader, path, milestones, points, prior):
    levels = tuple(milestones.read())
    return read_current(path, datetime.now(), levels, points, prior), levels


def _history(reader, path, feed, levels, step, points, atlas):
    with display_replay():
        board = read_board(path, datetime.now(), feed, levels, step, points, atlas=atlas)
    return board, atlas, step


def combined(current, history):
    """Use only performance from the matching run. Never let it roll back live facts."""
    if current is None:
        return history
    if not current.live or not history.live:
        return current
    if current.live["id"] != history.live["id"]:
        # A closed empty launch can legitimately be skipped by cohort eligibility.
        if current.live["ended"] is not None and current.live["id"] == history.newest:
            return history
        return current
    if (history.sampled or 0) > (current.sampled or 0) and history.live["seen"] >= current.live["seen"]:
        return history
    return replace(history, live=current.live, latest=current.latest, place=current.place,
                   level=current.level, recorded_bar=current.recorded_bar or history.recorded_bar,
                   progress=current.progress, last_progress=current.last_progress)


class Monitor:
    def __init__(self, root, target, path=DB, owner=None, stop=None):
        self.root, self.path, self.owner = root, path, owner
        self.stop = stop
        profile = Path(path).parent
        self.receipts = Receipts(root, target, league=profile.name,
                                 choices=Choices(choices_file(profile)))
        self.atlas_feedback = Feedback(Path(path), self.receipts.opened)
        x, y, right, bottom = target
        x += (right - x - 1008) // 2
        y += (bottom - y - 548) // 2
        available = set(tkfont.families(root=root))
        self.fonts = {name: name if name in available else "Segoe UI" for name in (FONT, DEMI, LABEL, STRONG)}
        self.wallet = Panel(self, "Gold reserve", (x, y, 502, 104))
        self.currency = Panel(self, "Currency tab", (x + 507, y, 501, 104))
        self.xp = Panel(self, "Experience", (x, y + 109, 1008, 31))
        self.activity = Panel(self, "Session", (x, y + 145, 1008, 37))
        self.statement = Panel(self, "Time", (x, y + 187, 242, 211))
        self.detail = Panel(self, "Efficiency", (x + 247, y + 187, 761, 211))
        self.performance = Panel(self, "Performance", (x, y + 403, 1008, 145))
        self.panels = [
            self.wallet,
            self.currency,
            self.xp,
            self.activity,
            self.statement,
            self.detail,
            self.performance,
        ]
        try:
            self.currency_feed = CurrencyFeed(path.parent.name)
        except OSError:
            self.currency_feed = None
        self.elapsed, self.intervals, self.step = False, False, 10
        self.evidence = False
        self.full_wallet = None
        self.detail.c.bind("<ButtonRelease-1>", self.open_evidence)
        self.currency.c.bind("<ButtonRelease-1>", self.open_evidence)
        self.view = SHORT
        self.data = Board()
        self.levels = Milestones()
        self.recent = Reader("Current readings", _current, dated=True)
        self.replay = Reader("Performance", _history, dated=True)
        self.current = None
        self.history = Board()
        self.replay_failed = False
        self.level_events = ()
        root.bind("<Destroy>", self.stop_reads, add="+")
        self.bar = BarSampler()
        self.xp_points = []
        self.shortcut = RangeShortcut(root, self.toggle_range, self.toggle_detail)
        self.feed_key = None
        self.next_read = 0
        self.error = False
        self.rendered = None
        self.tick()

    def stop_reads(self, event):
        if event.widget == self.root:
            self.recent.close()
            self.replay.close()

    def toggle_range(self):
        self.view = LONG if self.view == SHORT else SHORT
        draw_periods(self.performance, self.data, self.elapsed, self.view)

    def toggle_detail(self):
        self.evidence = False
        self.intervals = not self.intervals
        draw_detail(self.detail, self.data, self.intervals, self.elapsed)

    def open_evidence(self, event):
        if event.widget == self.detail.c and not self.evidence and event.y < 156:
            return
        panel = self.detail if event.widget == self.detail.c else self.currency
        if max(abs(event.x_root-panel.press[0]), abs(event.y_root-panel.press[1])) > 4:
            return
        self.evidence = not self.evidence
        self.refresh()

    def reset(self):
        for panel in self.panels:
            panel.move(panel.left, panel.top)

    def choose_step(self, step):
        self.evidence = False
        self.intervals, self.step = True, step
        self.refresh()

    def menu(self, event):
        menu = tk.Menu(
            self.root,
            tearoff=False,
            bg=BG,
            fg=LIGHT,
            activebackground=RULE,
            activeforeground=DIV,
            font=("Segoe UI", 11),
        )
        menu.add_command(
            label="Short periods" if self.view == LONG else "Long periods",
            accelerator=self.shortcut.keys.get(1, ""),
            command=self.toggle_range,
        )
        menu.add_command(
            label="Area efficiency" if self.intervals else f"{self.step} minute intervals",
            accelerator=self.shortcut.keys.get(2, ""),
            command=self.toggle_detail,
        )
        sizes = tk.Menu(menu, tearoff=False, bg=BG, fg=LIGHT, activebackground=RULE, activeforeground=DIV)
        for step in (5, 10, 15):
            sizes.add_command(label=f"{step} minutes", command=lambda s=step: self.choose_step(s))
        menu.add_cascade(label="Interval length", menu=sizes)
        menu.add_command(
            label="Use focused hours" if self.elapsed else "Use elapsed hours", command=self.toggle_time
        )
        menu.add_separator()
        menu.add_command(label="Reset positions", command=self.reset)
        menu.add_command(label="Refresh readings", command=self.refresh)
        menu.add_command(label="Close overlays", command=self.root.destroy)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
            menu.destroy()

    def toggle_time(self):
        self.elapsed = not self.elapsed
        self.refresh()

    def refresh(self):
        self.next_read = 0

    def tick(self):
        if self.owner or self.stop:
            import win32event

            if any(win32event.WaitForSingleObject(handle, 0) == 0
                   for handle in (self.stop, self.owner) if handle):
                self.root.destroy()
                return
        self.recent.request(self.path, self.levels, tuple(self.xp_points), self.current)
        # Keep the existing cadence. Give the short read a Tk turn before painting.
        self.root.after(60, self.paint)
        self.root.after(970, self.tick)

    def paint(self):
        try:
            self.update()
        except Exception:
            logging.exception("Display retry")
            self.error = True

    def update(self):
        feed = self.currency_feed.read() if self.currency_feed else {}
        tick = time.monotonic()
        fresh = self.recent.take()
        if fresh:
            if fresh.error:
                if not self.error:
                    logging.warning("Current readings unavailable: %s", fresh.error)
                self.error = True
            else:
                current, self.level_events = fresh.value
                previous = (self.current.live or {}) if self.current else {}
                live = current.live or {}
                if (previous.get("id"), previous.get("ended")) != (live.get("id"), live.get("ended")):
                    self.history = Board()
                    self.replay_failed = False
                    self.replay.invalidate()
                    self.next_read = 0
                    self.full_wallet = None
                    self.xp_points.clear()
                self.current, self.error = current, False

        result = self.replay.take()
        if result:
            self.next_read = tick + 2.5
            if result.error:
                if not self.replay_failed:
                    logging.warning("Performance unavailable: %s", result.error)
                self.replay_failed = True
            else:
                board, atlas, step = result.value
                if step != self.step or (self.current and self.current.live and
                                          board.newest != self.current.live["id"]):
                    self.next_read = 0
                else:
                    self.history = board
                    self.replay_failed = False
                    if self.receipts.history.pending == self.pending_at_read:
                        self.receipts.history = atlas
                        self.receipts.accept(*board.receipts)
        feed_key = tuple(feed.get(k) for k in ("session", "last_read", "changed_at", "total"))
        if tick >= self.next_read or self.feed_key != feed_key:
            atlas = copy(self.receipts.history)
            if self.replay.request(self.path, feed, self.level_events, self.step, tuple(self.xp_points), atlas):
                self.feed_key = feed_key
                self.pending_at_read = atlas.pending
                self.next_read = tick + 2.5

        self.data = combined(self.current, self.history)
        now = datetime.now()
        lag = self.data.through is None or now.timestamp() - self.data.through > 4
        session = self.data.periods.get("Session", Row(""))
        if self.data.through is not None:
            draw_statement(self.statement, session, self.data.pace, error=self.replay_failed or lag)
        else:
            self.statement.clear()
            self.statement.text(13, 13, "Stats unavailable" if self.replay_failed else "Stats pending",
                                14, SUB, font=STRONG)
        draw_activity(self.activity, self.data, self.elapsed, self.atlas_feedback.poll(now.timestamp()))
        # Redraw dense tables only when their data or controls change.
        rendered = (self.data.through, self.history.sampled, self.evidence, self.view, self.intervals, self.elapsed)
        if self.rendered != rendered:
            if not self.evidence:
                draw_detail(self.detail, self.data, self.intervals, self.elapsed)
            draw_periods(self.performance, self.data, self.elapsed, self.view)
            self.rendered = rendered
        live = self.data.live or {}
        exits = {}
        if self.stop:
            from desktop_workers import issues
            exits = issues()
        now = datetime.now()  # measure reader age after table composition
        draw_wallet(self.wallet, self.data, now, self.error, self.elapsed, exits.get("gold"))
        reading, self.full_wallet = currency_reading(feed, self.data, self.full_wallet)
        if (self.error and feed.get("total") is not None and not feed.get("missing")
                and feed.get("session") in (None, live.get("id"))
                and (not self.data.sampled or (feed.get("valuation_at") or 0) > self.data.sampled
                     or self.data.wallet.get("total") is None)):
            # The independent valuation remains useful during a board read failure.
            # Don't mix fresh totals with old session performance.
            reading = feed.copy()
        elif self.data.warning and feed.get("total") is None and feed.get("state") not in (
                "Reader stopped", "Reader offline", "Feed stale", "No feed"):
            reading["state"] = self.data.warning
        if "ascan" in exits:
            reading["state"] = ("ascan failed" if exits["ascan"]["failed"] else
                                "No feed" if exits["ascan"].get("unknown") else "Reader stopped")
        draw_currency(self.currency, reading, now, live.get("id"))
        if self.evidence:
            draw_evidence(self.detail, self.data, reading)
        # An already running recorder predating XP sampling can finish its
        # session without restarting. New recorders own the only HUD reader.
        if self.data.live and not self.data.recorded_bar:
            key = None
            if ("gold" not in exits and live.get("focus") == "foreground" and live.get("ended") is None
                    and now.timestamp() - live["seen"] <= 4 and not self.error):
                key = live["id"], live.get("area"), self.data.level
            try:
                point = self.bar.poll(key, now.timestamp(), sample)
                if point and (not self.xp_points or self.xp_points[-1][0] < point[0]):
                    self.xp_points.append(point)
            except Exception:
                logging.exception("XP strip unavailable")
        draw_xp(self.xp, self.data, self.data.progress, error=self.error)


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
    from session import desktop_stop
    monitor = Monitor(root, target["Work"], owner=owner, stop=desktop_stop())
    try:
        root.mainloop()
    finally:
        monitor.shortcut.close()
        mutex.Close()


if __name__ == "__main__":
    main()
