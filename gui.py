import tkinter as tk
import ctypes
from ctypes import wintypes
import os
from tkinter import font as tkFont, messagebox, simpledialog
import json
import sqlite3
import time
import csv
import subprocess
import sys # Added sys
import pandas as pd # Added pandas
from dateutil import parser as dateParser # Added dateutil.parser
from pathlib import Path
from datetime import datetime
import pytz
import win32api
import win32con
import win32event
from uuid import uuid4
import win32gui
import win32process
from queue import SimpleQueue
from contextlib import ExitStack
from desk_shortcuts import Shortcuts
from PIL import Image, ImageTk
import wealth
import trade_log
import alert_panel
import scan_desk
import desk_poll
from display_refresh import WalletRefresh
import scan_protocol
import desk_shortlist
import early_check
import desk_observer
import desk_assessment
import desk_sequence
import sequence_panel
import scan_planner
import wallet_panel
from wallet_feedback import checked_hold, current_check, full_currency
from currency_status import CurrencyFeed
from ascan_settings import get_settings, read_json, matches_run

# --- Configuration & Style Constants ---
# Shared files (ensure paths match arbitrage_opportunity.py)
SETTINGS = get_settings()
BASE_SHARED_DIR = SETTINGS.active_share
PROFILE = SETTINGS.profile or Path(".")
LOG_DIR = SETTINGS.log_dir
ARBITRAGE_ALERT_FILE = BASE_SHARED_DIR / 'arbitrage_alert.json'
TRADE_CONFIG_FILE = BASE_SHARED_DIR / 'trade_config.json'

# Local files (in the same directory as this script)
MY_CURRENCY_FILE = PROFILE / 'my_currency.json'
EXECUTED_TRADES_FILE = LOG_DIR / 'executed_trades.csv'
GAME_SCANNER_SCRIPT = Path('game_data_get.py') # Adjust if it's elsewhere

# --- [ NEW ] ---
# Log files to read
WEALTH_LOG_FILE = LOG_DIR / 'wealth_log.csv'
ROBUST_RATES_LOG_FILE = LOG_DIR / 'robust_rates_log.csv'
# --- [ END NEW ] ---


POLL_INTERVAL_MS = 1000      # Check for updates every 1 second
WEALTH_POLL_INTERVAL_MS = 10000 # Check for wealth updates every 10 seconds

TEXT_COLOR = wallet_panel.TEXT
BACKGROUND_COLOR = wallet_panel.BG
WINDOW_OPACITY = 0.97
FONT_FAMILY = "Consolas"
FONT_SIZE = 11
LINE_SPACING = 18

# Main overlay window dimensions
WINDOW_WIDTH = wallet_panel.WIDTH
WINDOW_HEIGHT = scan_desk.HEIGHT + 56 if scan_planner.planned(SETTINGS.session) else 300


def overlay_work_area(screens):
    """Use the display immediately right of the primary, before the gold monitor."""
    main = next((s for s in screens if s["Flags"] & 1), screens[0])
    _, top, right, bottom = main["Monitor"]
    candidates = [s for s in screens if s["Monitor"][0] >= right
                  and s["Monitor"][1] < bottom and s["Monitor"][3] > top]
    target = min(candidates, key=lambda s: (s["Monitor"][0], abs(s["Monitor"][1]-top)),
                 default=main)
    return target["Work"]


def visible_frame(hwnd, outer):
    """DWM excludes the invisible resize margins in GetWindowRect."""
    rect = wintypes.RECT()
    try:
        result = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd), 9, ctypes.byref(rect), ctypes.sizeof(rect))  # EXTENDED_FRAME_BOUNDS
        if (result == 0 and outer[0] <= rect.left < rect.right <= outer[2]
                and outer[1] <= rect.top < rect.bottom <= outer[3]):
            return rect.left, rect.top, rect.right, rect.bottom
    except OSError:
        pass
    return outer


# A fixed-size Tk window clamps ordinary SetWindowPos requests to its old
# dimensions in WM_WINDOWPOSCHANGING. Bypass that constraint only for our
# explicit dock placements. Windows still delivers WM_WINDOWPOSCHANGED to Tk.
_DOCK_FLAGS = win32con.SWP_NOACTIVATE | win32con.SWP_NOZORDER | win32con.SWP_NOSENDCHANGING


class DeskStack:
    """Expand a still-docked desk. Leave manually moved or resized windows alone."""
    def __init__(self, frames, bottom, wallet_min):
        self.frames = frames
        self.bottom, self.wallet_min = bottom, wallet_min
        self.extra = 0
        self.requested = scan_desk.HEIGHT

    def fit(self, height):
        if height == self.requested or not self.frames:
            return
        self.requested = height
        (desk, x, y, w, h), (wallet, u, v, a, b) = self.frames
        extra = min(height - scan_desk.HEIGHT, max(0, self.bottom - v - self.wallet_min))
        if extra == self.extra:
            return

        def wallet_frame(delta):
            top = v + delta
            return u, top, a, min(b, self.bottom - top)

        try:
            # Match the last placements, including invisible resize borders.
            expected = ((desk, x, y, w, h + self.extra), (wallet, *wallet_frame(self.extra)))
            for hwnd, l, t, width, size in expected:
                if win32gui.GetWindowRect(hwnd) != (l, t, l+width, t+size):
                    self.frames = None
                    return
            win32gui.SetWindowPos(desk, 0, x, y, w, h + extra, _DOCK_FLAGS)
            # Move the wallet by the height actually granted, even if the
            # canvas is still waiting for its Configure event.
            _, top, _, bottom = win32gui.GetWindowRect(desk)
            granted = bottom - top - h
            if granted != self.extra:
                self.extra = granted
                win32gui.SetWindowPos(wallet, 0, *wallet_frame(granted), _DOCK_FLAGS)
        except win32gui.error:
            self.frames = None  # The canvas can still fit the current client area.


def stack_windows(overlay, wallet, work):
    """Place only our two mapped windows, once. Include native captions, skip shadows."""
    x, y, right, bottom = work
    frames = []
    for window in (overlay, wallet):
        hwnd = win32gui.GetAncestor(window.winfo_id(), win32con.GA_ROOT)
        outer = win32gui.GetWindowRect(hwnd)
        left, top, r, b = visible_frame(hwnd, outer)
        width = min(r - left, right - x)
        height = min(b - top, bottom - y)
        if window is overlay and getattr(overlay, "desk", None):
            # On short displays share the available height with the scalable wallet.
            total = height + wallet_panel.MIN_HEIGHT + (b - top - WINDOW_HEIGHT)
            if total > bottom - y:
                height = int(height * (bottom - y) / total)
        frame = (x - (left - outer[0]), y - (top - outer[1]),
                 width + (outer[2] - outer[0]) - (r - left),
                 height + (outer[3] - outer[1]) - (b - top))
        frames.append((hwnd, *frame))
        win32gui.SetWindowPos(hwnd, 0, *frame, _DOCK_FLAGS)
        y += height
    # Convert the work edge and minimum wallet client height to native outer bounds.
    return DeskStack(frames, bottom + outer[3] - b,
                     wallet_panel.MIN_HEIGHT + max(0, outer[3] - outer[1] - wallet_panel.HEIGHT))


def open_stack(root, overlay, wallet):
    screens = [win32api.GetMonitorInfo(m) for m, _, _ in win32api.EnumDisplayMonitors()]
    work = overlay_work_area(screens)
    # Start mapping on the destination display so the frame sizes reflect its DPI.
    x, y = work[:2]
    if x >= 0 and y >= 0:
        overlay.geometry(f"+{x}+{y}")
        wallet.geometry(f"+{x}+{y + WINDOW_HEIGHT}")
    root.update_idletasks()
    overlay.dock = stack_windows(overlay, wallet, work)
    if overlay.desk:
        overlay.update_display()


# --- Helper Function for CSV Logging (Unchanged) ---
def append_to_csv(filepath, header, data_row):
    """Appends a row to a CSV file, creating it with header if needed."""
    file_exists = filepath.exists()
    try:
        with open(filepath, 'a', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            if not file_exists or filepath.stat().st_size == 0:
                writer.writerow(header)
            writer.writerow(data_row)
        return True
    except IOError as e:
        print(f"Error writing to {filepath}: {e}")
        return False

def alert_key(alert):
    return str(alert.get("scan_id")), alert.get("session"), alert.get("timestamp")


def saved_for_alert(alert):
    return next((r for r in reversed(trade_log.history(PROFILE))
                 if trade_log.key(r) == alert_key(alert)), None)


def finished_quote(desk):
    return bool(desk and desk.attempt_key and (desk.marks.identity or {}).get("attempt_id") == desk.attempt_key
                and desk.marks.confirmed)


def update_views(overlay):
    if getattr(overlay, "views", None):
        try:
            overlay.views.update(overlay)
        except Exception as exc:
            overlay.views = None
            print(f"Desktop window links unavailable. {exc}", flush=True)


class ArbitrageOverlay(tk.Toplevel):
    def __init__(self, master):
        super().__init__(master)
        self.master = master # Keep reference to root

        self.last_alert_timestamp = None
        self.dismissed_timestamp = None
        self.saved_trade = None
        self.current_alert_data = None
        self.alert_record = {}
        self.desk = scan_desk.Desk(SETTINGS.session) if scan_planner.planned(SETTINGS.session) else None
        self.preview_keys = None
        self.dock = None
        self.desk_scale = 1
        self.desk_hits = []
        self.editor = None

        # --- Window Configuration ---
        self.overrideredirect(False)
        self.attributes("-topmost", True)
        self.attributes("-alpha", WINDOW_OPACITY)
        self.configure(bg=BACKGROUND_COLOR)
        self.title(f"Arbitrage Alert | {PROFILE.name}" if PROFILE.name else "Arbitrage Alert")

        self.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}")

        # --- Widgets ---
        main_frame = tk.Frame(self, bg=BACKGROUND_COLOR)
        main_frame.pack(fill=tk.BOTH, expand=True)

        self.canvas = tk.Canvas(
            main_frame, bg=BACKGROUND_COLOR, highlightthickness=0,
            width=WINDOW_WIDTH, height=alert_panel.HEIGHT
        )
        self.display_font = tkFont.Font(family=FONT_FAMILY, size=FONT_SIZE)
        self.canvas.bind("<Configure>", lambda event: self.update_display())
        if self.desk:
            self.resizable(False, False)
            self.canvas.bind("<Button-1>", self.choose_market)
            self.canvas.bind("<Double-Button-1>", lambda e: self.choose_market(e, repeat=True))
            self.canvas.bind("<KeyPress>", self.filter_routes)
            self.canvas.bind("<Motion>", lambda e: self.canvas.configure(
                cursor="hand2" if self.desk_target(e) is not None else ""))

        button_frame = tk.Frame(main_frame, bg=BACKGROUND_COLOR, height=56)
        button_frame.pack(side=tk.BOTTOM, fill=tk.X, padx=24)
        button_frame.pack_propagate(False)
        self.canvas.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        def action(label, command):
            return tk.Button(button_frame, text=label, command=command, relief="flat", borderwidth=0,
                             padx=10 if self.desk else 15, pady=6, font=("Segoe UI", -15, "bold"), cursor="hand2",
                             bg=wallet_panel.RULE, fg=TEXT_COLOR,
                             activebackground=wallet_panel.GOLD, activeforeground=BACKGROUND_COLOR)

        self.log_trade_button = action("Log Trade", self.on_log_trade)
        self.trade_window = None
        if SETTINGS.profile:
            self.history_button = action("Trade history", lambda: self.open_trades(self.saved_trade))
            self.history_button.pack(side=tk.LEFT)
        if self.desk:
            self.plan_button = action("Plans", lambda: self.desk_action(self.plan_target))
            self.markets_button = action("Edit search", lambda: self.desk_action("markets"))
            self.markets_button.pack(side=tk.LEFT, padx=(8, 0))
            self.mode_button = action("Discovery", lambda: self.desk_action(
                0 if self.desk.model else "candidates" if self.desk.offer_refresh() else "discover"))
        self.dismiss_button = action("Skip trade", self.on_dismiss)

        self.scan_process = self.cancel_event = None
        self.quit_until = 0
        self.display_trace = None
        self.scan_status = tk.Label(button_frame, text="Ctrl+Shift+F8 to scan", fg=wallet_panel.MUTED,
                                    bg=BACKGROUND_COLOR, font=("Segoe UI", -14))
        self.scan_status.pack(side=tk.LEFT, expand=True)
        self.setup_poll()
        self.update_actions()

        # --- Start Polling ---
        self.bind("<Destroy>", self.stop_poll, add="+")
        if self.desk:
            import desk_goal
            if desk_goal.available():
                self.desk.goal = desk_goal.Goal()
            self.desk.marks.start()
            self.desk.start_journal()
            self.desk.editor_feed = desk_observer.EditorPoll(PROFILE)
            self.desk.sequence = desk_sequence.Feed(PROFILE, SETTINGS)
            self.desk.shortlist = desk_shortlist.connect(PROFILE, BASE_SHARED_DIR, SETTINGS.session)
            self.bind("<Destroy>", self.stop_editor_poll, add="+")
            self.bind("<Unmap>", self.hide_preview_keys, add="+")
            self.after(100, self.poll_editor)
        self.update_loop()

    def hide_preview_keys(self, event):
        if event.widget is self:
            disarm_preview(self, "hidden")

    def stop_editor_poll(self, event):
        if event.widget is self:
            self.desk.marks.close()
            self.desk.editor_feed.stop.set()
            if self.desk.goal:
                self.desk.goal.reader.close()
            if self.desk.shortlist:
                self.desk.shortlist.close()

    def poll_editor(self):
        """Retire comparisons on their capture clock even between regular GUI polls."""
        try:
            library_changed = self.desk.catalog.pending and self.desk.catalog.poll(self.desk)
            marks_changed = self.desk.marks.collect()
            if marks_changed and self.trade_window and self.trade_window.winfo_exists():
                self.trade_window.refresh()
            feed = self.desk.shortlist
            # Consume the worker's in-memory notification on this existing Tk tick.
            # A stalled file read must never stand between revocation and the desk.
            preview_changed = (self.scan_process and feed and feed.service
                               and feed.service.changed and not self.link and self.desk.progress
                               and self.desk.capture_state.get("phase") == "capturing")
            if preview_changed:
                feed.poll(self.desk.capture_state, self.desk.record)
            if self.desk.receive_journal() or library_changed or marks_changed or preview_changed:
                self.update_actions()
                self.update_display()
            key = desk_observer.editor_key(self.desk)
            self.desk.editor_feed.select(key)
            check = desk_observer.compare(self.desk, time.time()) if key else None
            if self.desk.rendered_check != check:
                self.update_display()
        finally:
            self.after(100, self.poll_editor)

    def desk_target(self, event):
        x, y = int(event.x / self.desk_scale), int(event.y / self.desk_scale)
        for (l, t, r, b), target in self.desk_hits:
            if l <= x <= r and t <= y <= b:
                return target

    def filter_routes(self, event):
        # Only keys typed into this explicitly selected canvas field. No global hook.
        view = self.desk.catalog.view
        if (view and self.desk.shelf is not None and not self.desk.progress
                and not self.editor and view.type_filter(event.char, event.keysym)):
            self.update_display()
            return "break"

    def choose_market(self, event, repeat=False):
        target = self.desk_target(event)
        if isinstance(target, tuple) and target[0] == "mark":
            # Tk's native double-click recognition also covers a page advancing under the pointer.
            if not repeat:
                self.desk.action(target)
                self.update_display()
            return "break"
        if target is not None:
            self.desk_action(target)
            if isinstance(target, tuple) and target[:2] == ("library", "find"):
                self.canvas.focus_set()

    def choose_search(self, target):
        _, key, revision, report_id = target
        d = self.desk
        feed = d.sequence
        if self.editor or d.progress:
            return
        report = feed.report
        try:
            if key == "retry":
                feed.invalidate()
                feed.note = ""
                return self.sync_desk()
            if key == "local":
                if (not feed.last or revision != feed.revision or id(report) != report_id
                        or (d.request and not scan_desk.planner.discovery(d.request))):
                    raise ValueError("Selection changed. Review the current choices.")
                d.refresh_coverage()
                d.use_search(desk_sequence.checked(feed.last["draft"], d)[0])
                feed.note = ""
                feed.invalidate()
                self.update_actions()
                return self.update_display()
            if key != "open":
                if revision != feed.revision or id(report) != report_id:
                    raise ValueError("Suggestions updated. Review the new search.")
                feed.require(d, report)
            if key in ("use", "edit", "repeat"):
                row = report["repeat"] if key == "repeat" else sequence_panel.primary(feed)
                d.refresh_coverage()
                doc = desk_sequence.checked(row["draft"], d)[0]
                if key == "edit":
                    self.desk_action("markets")
                    self.editor.load(doc)
                else:
                    d.use_search(doc)
                    feed.note = ""
                    feed.invalidate()
            else:
                if key == "add":
                    base = desk_sequence.addition_base(report, d)
                    if any(
                        base.get(k) != report["editor"].get(k)
                        for k in ("pairs", "pinned", "excluded", "exclude_pairs")
                    ):
                        feed.change_base(base)
                d.edit = set()

                def finish(doc, edit):
                    if feed.override is not None:
                        feed.change_base()
                    d.edit = None
                    self.update_actions()
                    if doc and edit:
                        self.desk_action("markets")
                        self.editor.load(doc)
                    elif doc:
                        d.use_search(doc)
                        feed.note = ""
                        feed.invalidate()
                    else:
                        d.prepare()
                    self.update_actions()
                    self.update_display()

                self.editor = sequence_panel.Review(self.canvas, d, finish, add=key == "add")
                if key == "broad":
                    self.editor.show_broad()
        except (ValueError, KeyError, TypeError, OSError) as exc:
            d.warn(str(exc))
        self.update_actions()
        self.update_display()

    def desk_action(self, target):
        if target == "stop_capture":
            return self.cancel_scan(self.cancel_event)
        self.desk.sequence.touch()
        if target == "target_goal":
            if self.editor or self.desk.progress or self.desk.picker is None or self.desk.goal is None:
                return
            import desk_goal

            def finish(doc):
                self.editor.destroy()
                self.editor = None
                if doc is not None:
                    self.desk.use_search(doc)
                    self.desk.sequence.note = ""
                    self.desk.sequence.invalidate()
                self.update_actions()
                self.update_display()

            self.editor = desk_goal.Editor(self.canvas, self.desk, PROFILE, finish)
            self.editor.place(x=0, y=0, relwidth=1, relheight=1)
            self.update_actions()
            self.update_display()
            return
        if isinstance(target, tuple) and target[0] == "sequence":
            return self.choose_search(target)
        if isinstance(target, tuple) and target[0] == "check_entry" and not self.editor:
            if (not desk_observer.showing_orders(self.desk) or not desk_assessment.fresh(self.desk.record)
                    or self.desk.plans.reference_only(self.desk.attempt_key)):
                return
            from entry_check import Entry

            self.desk.edit = set()
            self.editor = Entry(
                self.canvas, self.desk.record, target[1], lambda: self.desk_action("cancel")
            )
            self.editor.place(x=0, y=0, relwidth=1, relheight=1)
            self.update_actions()
            self.update_display()
            return
        self.desk.action(target)
        if target == "markets" and self.desk.edit is not None and not self.editor:
            from search_editor import Editor
            def close(doc):
                if doc is None:
                    self.desk.action("cancel")
                else:
                    self.desk.use_search(doc)
                    self.desk.sequence.note = ""
                    self.desk.sequence.invalidate()
                self.update_actions()
                self.update_display()
            self.editor = Editor(self.canvas, self.desk, PROFILE, BASE_SHARED_DIR, close)
            self.editor.place(x=0, y=0, relwidth=1, relheight=1)
        self.update_actions()
        self.update_display()

    def sync_desk(self):
        from session import analysis_unavailable
        inputs = self.packet.inputs if self.packet else None
        self.desk.poll(PROFILE, BASE_SHARED_DIR, self.alert_record if inputs else {},
                       self.saved_trade, self.dismissed_timestamp, self.scan_process is not None,
                       inputs=inputs, failure=self.link or ("" if inputs else "Checking shared files"))
        if analysis_unavailable():
            self.desk.block = "Analysis unavailable · Reload ascan"
        self.desk.sequence.poll(self.desk, link=self.link or ("" if inputs else "Checking shared files"))
        if self.editor and hasattr(self.editor, "sync"):
            self.editor.sync()
        self.update_actions()
        self.update_display()

    def request_quit(self, close):
        """Guard the shortcut adjacent to Scan without opening a focus-stealing dialog."""
        if self.scan_process is not None:
            print("Ignoring quit shortcut during capture.", flush=True)
            return
        now = time.monotonic()
        if now < self.quit_until:
            close()
            return
        self.quit_until = now + 3
        self.scan_status.config(text="Ctrl+Shift+F9 again to quit")
        def clear():
            if self.quit_until and time.monotonic() >= self.quit_until:
                self.quit_until = 0
                self.scan_status.config(text="Ctrl+Shift+F8 to scan")
        self.after(3100, clear)

    def pick_preview(self, snapshot, index, pressed):
        # The hook captured the old object. A repaint cannot redirect this choice.
        if self.scan_process is None or self.desk.queued or self.desk.cancelling:
            return
        preview_note(self, "key_pressed", snapshot, row=index, pressed=pressed)
        if self.desk.pause or self.desk.block or not preview_current(self, snapshot):
            preview_note(self, "key_rejected", snapshot, reason="revoked")
            return
        try:
            pick = early_check.choose(snapshot, index, pressed)
            if not early_check.queue(PROFILE, self.desk.capture_state, pick):
                preview_note(self, "key_rejected", snapshot, reason="closed")
                self.desk.warn("Discovery closed · Select a result to recheck")
            else:
                self.desk.queued = pick
                preview_note(self, "key_queued", snapshot, row=index)
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            preview_note(self, "key_rejected", snapshot, reason="queue")
            self.desk.warn("Check not queued · Select a result after discovery")
        self.update_display()

    def cancel_scan(self, event):
        # A queued key from an earlier child cannot stop a newer scan.
        if event is None or event is not self.cancel_event or self.scan_process is None:
            return
        win32event.SetEvent(event)
        self.desk.cancelling = True
        disarm_preview(self, "cancel")
        self.update_display()

    def release_cancel(self):
        if self.cancel_event is not None:
            self.cancel_event.Close()
            self.cancel_event = None
            self.desk.can_cancel = self.desk.cancelling = False

    def trigger_scan(self):
        self.quit_until = 0
        if self.scan_process is not None:
            if isinstance(self.desk, scan_desk.Desk) and self.desk.pause:
                from game_gui_navigator import game_is_focused
                if game_is_focused():
                    try:
                        scan_desk.scan_pause.request_resume(*self.desk.pause)
                    except (OSError, ValueError):
                        self.desk.warn("Could not resume. Check capture status.")
                return
            print("Capture already running. Ignoring repeat request.", flush=True)
            return
        if self.log_request or self.link or (
                self.received is not None and time.monotonic() - self.received >= desk_poll.STALE_SECONDS):
            self.scan_status.config(text=self.link or "Waiting for current scan state")
            return
        if isinstance(self.desk, scan_desk.Desk) and self.editor:
            return
        if isinstance(self.desk, scan_desk.Desk):
            from session import analysis_unavailable
            if analysis_unavailable():
                self.scan_status.config(text="Analysis unavailable · Reload ascan")
                return
        if SETTINGS.profile and not isinstance(self.desk, scan_desk.Desk):
            self.scan_status.config(text="Start the desk with ascan --live")
            return
        # Keep the old prompt for the standalone launcher, which sends Alt+Tab.
        if not SETTINGS.profile and not messagebox.askyesno(
                "Legacy scanner", "Run the standalone fixed checklist instead of the discovery desk?", parent=self):
            return
        try:
            options = {}
            if isinstance(self.desk, scan_desk.Desk):
                request = self.desk.start()
                if request is None:
                    self.scan_status.config(text="Finish selection" if self.desk.edit is not None
                                            else "Choose a search" if not self.desk.request and not self.desk.progress
                                            else "Waiting for readiness")
                    return
                name = "Local\\MercantileCancel-" + uuid4().hex
                self.cancel_event = win32event.CreateEvent(None, True, False, name)
                self.desk.can_cancel = True
                options["env"] = dict(os.environ, POM_SCAN_REQUEST=json.dumps(request), POM_SCAN_CANCEL=name)
                self.update_actions()
                self.update_display()
            self.scan_process = subprocess.Popen([sys.executable, str(GAME_SCANNER_SCRIPT)], **options)
            self.poller.invalidate()
        except (OSError, win32api.error) as error:
            self.release_cancel()
            self.scan_status.config(text="Launch failed. Check the log.")
            if self.desk:
                self.desk.warn("Launch failed. Check the desktop log.")
            print(f"Failed to launch scan: {error}", flush=True)
            return
        print("Capture requested. Keep Path of Exile 2 focused.", flush=True)
        update_views(self)
        self.poll_capture()

    def poll_capture(self):
        import scan_protocol as protocol
        code = self.scan_process.poll()
        if code is None:
            self.scan_status.config(text="Stopping at a safe point" if self.desk and self.desk.cancelling
                                    else "Paused · Resume or cancel" if self.desk and self.desk.pause
                                    else "Scan active. Keep PoE 2 focused.")
            self.after(250, self.poll_capture)
            return
        self.scan_process = None
        self.release_cancel()
        if code == 0 and self.desk and self.desk.active:
            # A successful child published at least one new scan. A slow
            # mapping cannot bring the previous quote back in the interim.
            self.cursor.minimum = self.desk.active["previous"] + 1
        self.poller.invalidate()
        disarm_preview(self, "capture ended")
        status = {0: "Capture ended. Check results.",
                  protocol.EXIT_CANCELLED: "Scan cancelled. Saved captures kept for history.",
                  protocol.Offline.exit_code: protocol.OFFLINE,
                  protocol.Pending.exit_code: protocol.PENDING,
                  protocol.EXIT_PREFLIGHT: "Check share and staged code. Run ascan --check."}
        message = status.get(code, "Capture stopped. Check focus and desktop log.")
        if self.desk and self.desk.queued:
            if code:
                message = ("Check cancelled · Captures retained" if code == protocol.EXIT_CANCELLED
                           else "Check interrupted · Close exchange and choose a fresh scan")
            self.desk.queued = None
        self.scan_status.config(text=message)
        if code and self.desk:
            self.desk.warn(message)
        print(f"Capture exited with code {code}.", flush=True)

    def progress_changed(self):
        if self.desk:
            d = self.desk
            d.journal_at = 0
            if d.journal_reader:
                d.journal_reader.invalidate()
            if d.shelf and d.shelf is d.catalog.pages.get("routes"):
                d.shelf.loading = True
                d.catalog.poll(d)

    def update_actions(self):
        """Only unsaved opportunities have manual logging and opt-out controls."""
        self.log_trade_button.pack_forget()
        self.dismiss_button.pack_forget()
        saved = self.saved_trade
        if self.desk:
            self.mode_button.pack_forget()
            editing = self.desk.edit is not None
            if self.editor and not editing:
                self.editor.destroy()
                self.editor = None
                if self.desk.sequence and self.desk.sequence.override is not None:
                    self.desk.sequence.change_base()
            if self.editor and hasattr(self.editor, "identity") and (
                self.editor.identity != self.desk.result or not desk_assessment.fresh(self.desk.record)
                or self.desk.plans.reference_only(self.desk.attempt_key)
            ):
                self.editor.destroy()
                self.editor=None
                self.desk.edit=None
                editing=False
            focused = desk_observer.showing_orders(self.desk)
            self.markets_button.pack_forget()
            if self.desk.shelf:
                self.plan_button.pack_forget()
                self.scan_status.config(text=self.desk.block or "Review only   ·   Stage a search before scanning")
                return
            if self.desk.view in ("shortlist", "options") and not (self.desk.progress or saved):
                if hasattr(self, "plan_button"):
                    self.plan_button.pack_forget()
                if self.scan_process is None and not self.quit_until:
                    self.scan_status.config(text=self.desk.block or (
                        "Ctrl+Shift+F8 to recheck" if self.desk.request else "Select a route"))
                return
            plans = self.desk.plans
            key = self.desk.attempt_key
            keys = plans.available()
            reviewing = self.desk.view in ("route", "prices")
            finished = focused and finished_quote(self.desk)
            if hasattr(self, "plan_button"):
                self.plan_button.pack_forget()
                if keys and not (editing or self.desk.progress or reviewing):
                    opened = key if focused and key in keys else plans.key if plans.key in keys else keys[0]
                    offer = (focused and not finished and opened == key and not plans.pinned(key) and not plans.problem
                             and not any(plans.pinned(k) for k in keys))
                    self.plan_target = ("choice", key, "select") if offer else ("route", opened)
                    self.plan_button.config(text="Keep plan" if offer else f"Plans ({len(keys)})")
                    self.plan_button.pack(side=tk.LEFT, before=self.scan_status, padx=(8,0))
            if reviewing and not self.desk.progress:
                if self.scan_process is None and not self.quit_until:
                    self.scan_status.config(text="Reference only   ·   Trading is manual")
                return
            if not focused:
                self.markets_button.pack(side=tk.LEFT, before=self.scan_status, padx=(8, 0))
            self.markets_button.config(state=tk.DISABLED if editing or self.desk.progress else tk.NORMAL)
            if self.scan_process is None and not self.quit_until:
                self.scan_status.config(text="Finish selection" if editing else
                                        "Waiting for result" if self.desk.progress else
                                        self.link or ("Scan unavailable" if self.desk.block else
                                        "Choose an alternative" if self.desk.awaiting_choice else
                                        "Choose a search" if not self.desk.request else
                                        "Ctrl+Shift+F8 to recheck" if focused or self.desk.request.get("selected")
                                        else "Manual scan"))
            if editing or self.desk.progress or self.desk.review_only:
                if not editing and not self.desk.progress:
                    self.scan_status.config(text="Review only   ·   Return to scan")
                return
            if self.desk.model:
                self.mode_button.config(text="Undo recheck")
                self.mode_button.pack(side=tk.LEFT,before=self.scan_status,padx=(8,0))
                return
            if self.desk.target or self.desk.source or self.desk.ideas:
                self.mode_button.config(text="Review quote" if self.desk.offer_refresh() and self.desk.record.get("profitable")
                                        else "Candidates" if self.desk.offer_refresh() else "Discovery")
                self.mode_button.pack(side=tk.LEFT, before=self.scan_status, padx=(8, 0))
            if finished:
                self.history_button.config(text="Trade history")
                self.dismiss_button.config(text="Close quote", bg=wallet_panel.GOLD, fg=BACKGROUND_COLOR)
                if key not in plans.rows or saved:
                    self.dismiss_button.pack(side=tk.RIGHT, before=self.scan_status)
                return
        if SETTINGS.profile:
            label = "Trade history"
            if saved and not self.dismissed_timestamp:
                label = "Review trade" if saved["Status"] == "Review" else "View trade"
                if finished_quote(self.desk) and saved["Status"] == "Review":
                    label = "Check amounts"
            self.history_button.config(text=label)
        if self.dismissed_timestamp:
            return
        if saved:
            self.dismiss_button.config(text="Close quote" if self.desk else "Done", bg=wallet_panel.GOLD, fg=BACKGROUND_COLOR)
        elif self.current_alert_data and (not self.desk or self.desk.choice is not None):
            if not self.desk or (desk_assessment.fresh(self.desk.record) and not plans.reference_only(key)):
                self.log_trade_button.pack(side=tk.LEFT, before=self.scan_status, padx=(8, 0))
            if self.desk and key in plans.rows:
                # A tracker-backed plan is closed only by the named route controls.
                return
            self.dismiss_button.config(text="Skip trade" if SETTINGS.profile else "Dismiss",
                                       bg=wallet_panel.RULE, fg=TEXT_COLOR)
        else:
            return
        self.dismiss_button.pack(side=tk.RIGHT, before=self.scan_status)

    def setup_poll(self):
        self.poller = desk_poll.Reader("Desk share", desk_poll.sample)
        self.cursor = desk_poll.Cursor()
        self.packet = self.received = self.log_request = None
        self.link = "Checking shared files"
        if self.desk:
            self.desk.block = self.link
            self.sizing_reader = desk_poll.Reader("Desk calculation", desk_poll.sizing_sample)
            self.desk.on_calculation = self.read_calculation
        self.restore_pending = bool(SETTINGS.profile)
        self.last_error = None

    def stop_poll(self, event):
        if event.widget is self:
            self.poller.close()
            if self.desk:
                self.sizing_reader.close()
                self.desk.journal_reader.close()
                self.desk.catalog.reader.close()

    def read_calculation(self, calc):
        # Only the two small desktop files need the fast cadence. A blocked
        # share cannot hold up progress, or gain authority from this reader.
        if self.desk.calculation is not calc or self.scan_process is not None or calc.waiting:
            return
        if self.sizing_reader.request(PROFILE, calc.path, calc.scan):
            self.after(30, self.deliver_calculation, calc)
        self.after(175, self.read_calculation, calc)

    def deliver_calculation(self, calc):
        reply = self.sizing_reader.take()
        if reply is None:
            if self.sizing_reader.started is not None:
                self.after(30, self.deliver_calculation, calc)
            return
        if self.desk.calculation is not calc or self.scan_process is not None:
            return
        delayed = calc.delayed
        if reply.error:
            calc.accept(None, (reply.phase, reply.error))
        else:
            calc.waiting, counts = reply.value
            if calc.waiting:
                # The watcher retired this scan. Read the *full* snapshot now.
                if self.poller.started is None:
                    self.begin_read()
                else:
                    # A snapshot begun before retirement can still have the
                    # prior alert. Reuse the post-click fresh-read path.
                    self.poller.invalidate()
            else:
                calc.accept(counts)
        if self.desk.progress != calc.label or delayed or (calc.waiting and self.desk.block):
            self.desk.progress = calc.label
            self.update_display()

    def begin_read(self):
        if self.poller.request(PROFILE, BASE_SHARED_DIR, ARBITRAGE_ALERT_FILE,
                               bool(SETTINGS.profile), bool(self.desk)):
            self.after(30, self.deliver_read)

    def update_loop(self):
        # Keep the normal cadence. Nothing queues behind a slow OS file open.
        try:
            self.begin_read()
            if self.poller.started is not None and (
                    time.monotonic() - (self.received or self.poller.started) >= desk_poll.STALE_SECONDS):
                self.unavailable("Shared files slow", self.poller.phase)
            if self.desk:
                update_views(self)
        finally:
            self.after(POLL_INTERVAL_MS, self.update_loop)

    def deliver_read(self):
        result = self.poller.take()
        if result is None:
            if self.poller.started is not None:
                self.after(90 if self.link else 30, self.deliver_read)
            elif self.log_request or (self.desk and self.desk.calculation and self.desk.calculation.waiting):
                self.begin_read()
            return
        started, packet, error, phase = result
        if error:
            reason = "Updating scan state" if phase == "run transition" else "Check shared files"
            self.unavailable(reason, phase, error)
            return
        try:
            record = self.cursor.accept(packet, SETTINGS.session) if SETTINGS.profile else packet.alert
        except (ValueError, TypeError, KeyError, AttributeError):
            if self.desk:
                self.desk.calculation = None
            self.unavailable("Waiting for coherent result", "identity")
            return
        if self.last_error:
            print("[DESK] Shared files responsive again.", flush=True)
        self.packet, self.received = packet, started
        self.link, self.last_error = "", None
        self.apply_alert(record, packet)
        if self.restore_pending:
            self.restore_pending = False
            self.restore_trade(packet)
        if self.desk:
            self.sync_desk()
        elif self.scan_process is None and not self.quit_until:
            self.scan_status.config(text="Ctrl+Shift+F8 to scan")
        if self.log_request:
            displayed, self.log_request = self.log_request, None
            self.finish_log(displayed)

    def unavailable(self, reason, phase, error=None):
        # Retain the last identity for skip/receipt decisions. Withhold its
        # orders and all hotkey authority until a new observation arrives.
        self.link = reason
        self.packet = self.received = self.log_request = self.current_alert_data = None
        disarm_preview(self, "desk unavailable")
        self.display_trace = None
        self.log_trade_button.config(state=tk.DISABLED)
        self.scan_status.config(text=reason)
        if self.last_error != (phase, error):
            print(f"[DESK] {reason} ({phase}, {error or 'waiting'})", flush=True)
            self.last_error = (phase, error)
        if self.desk:
            self.sync_desk()
        else:
            self.update_actions()
            self.update_display()

    def apply_alert(self, record, packet):
        state = packet.state
        if (not record and not self.alert_record and self.saved_trade and
                (self.saved_trade["ScanID"], self.saved_trade["Session"]) !=
                (str(state.get("last_scan_id")), state.get("session"))):
            self.saved_trade = None
            self.dismissed_timestamp = None
            self.update_actions()
            self.update_display()
        if record != self.alert_record or (
                record and not self.current_alert_data and not self.saved_trade
                and not self.dismissed_timestamp and record.get("best_loop")):
            self.display_trace = None
            if SETTINGS.profile and record and self.desk and state.get("capture_id"):
                self.display_trace = scan_protocol.Timing(state, "desk")
                self.display_trace.mark("alert_read", at=packet.at)
            self.alert_record = record
            self.last_alert_timestamp = record.get("timestamp")
            self.dismissed_timestamp = None
            self.saved_trade = None
            self.current_alert_data = record.get("best_loop") if desk_assessment.official(record) else None
            if self.current_alert_data and SETTINGS.profile:
                try:
                    self.saved_trade = saved_for_alert(record)
                except (OSError, ValueError, KeyError, csv.Error) as exc:
                    print(f"Trade history unavailable. {exc}", flush=True)
                if self.saved_trade:
                    self.current_alert_data = None
            if record and self.scan_process is None and not self.quit_until:
                self.scan_status.config(text="Ctrl+Shift+F8 to scan")
            self.log_trade_button.config(state=tk.NORMAL if self.current_alert_data else tk.DISABLED)
            self.update_actions()
            self.update_display()
        elif not self.desk and self.current_alert_data and record.get("oldest_utc"):
            self.update_display()

    def update_display(self):
        disarm_preview(self, "redraw")
        if self.desk and self.desk.editor_feed:
            self.desk.rendered_check = None
            self.desk.editor_feed.select(desk_observer.editor_key(self.desk))
        if self.editor:
            self.desk_hits = []
            return
        self.canvas.delete("all")
        if self.desk:
            panel, self.desk_hits = scan_desk.render(self.desk)
            if self.dock:
                self.dock.fit(panel.height)
            self.desk_scale = min(1, self.canvas.winfo_width()/panel.width, self.canvas.winfo_height()/panel.height)
            if 0 < self.desk_scale < 1:
                panel.thumbnail((self.canvas.winfo_width(), self.canvas.winfo_height()), Image.Resampling.LANCZOS)
            self.alert_photo = ImageTk.PhotoImage(panel, master=self.canvas)
            self.canvas.create_image(0, 0, image=self.alert_photo, anchor="nw")
            if self.scan_process and self.desk.submitted_preview and self.winfo_viewable():
                preview_note(self, "canvas_submitted", self.desk.submitted_preview,
                             held=not self.desk.rendered_preview)
            if self.scan_process and self.desk.rendered_preview and self.winfo_viewable():
                # Do not rebind a key while Tk is still replacing the rendered rows.
                displayed = self.desk.rendered_preview
                def ready():
                    if (self.desk.rendered_preview is displayed and self.scan_process and not self.editor
                            and not self.desk.cancelling and not self.desk.queued
                            and self.winfo_viewable() and preview_current(self, displayed)):
                        self.preview_keys = displayed
                        preview_note(self, "keys_armed", displayed, rows=len(displayed["items"]))
                self.after_idle(ready)
            if (self.display_trace and not self.desk.progress and self.desk.record == self.alert_record
                    and self.desk.view == "main" and self.winfo_viewable()):
                trace, self.display_trace = self.display_trace, None
                trace.mark("canvas_submitted")
                self.after_idle(trace.save, PROFILE / "live")
            return
        if self.link and not self.saved_trade:
            self.draw_text(self.link)
            return
        scan_id_text = f" (Scan {self.alert_record['scan_id']})" if "scan_id" in self.alert_record else ""

        if self.dismissed_timestamp and self.saved_trade:
            row = self.saved_trade
            display_text = f"Scan {row['ScanID']}  ·  {row['Status']}  ·  Saved in Trade history\n\nReady for another scan."
        elif self.saved_trade or (SETTINGS.profile and self.current_alert_data
                                  and self.current_alert_data.get("orders")):
            panel = alert_panel.render(self.alert_record, self.saved_trade)
            w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
            scale = min(1, w / panel.width, h / panel.height)
            if scale < 1:
                panel = panel.resize((max(1, int(panel.width*scale)), max(1, int(panel.height*scale))),
                                     Image.Resampling.LANCZOS)
            self.alert_photo = ImageTk.PhotoImage(panel, master=self.canvas)
            self.canvas.create_image(w//2, 0, image=self.alert_photo, anchor="n")
            return
        elif self.current_alert_data:
            # --- [ MODIFIED ] ---
            # Profit is now calculated in benchmark, need to show differently
            profit_div = self.current_alert_data.get('profit_benchmark', 0)
            invest_div = self.current_alert_data.get('investment_benchmark', 0)
            path = self.current_alert_data.get('path_string', 'N/A')
            steps = self.current_alert_data.get('steps', [])
            efficiency = self.current_alert_data.get('efficiency', 0)

            summary = f"Quote{scan_id_text} {profit_div:,.4f} DIV ({efficiency:,.2f} Div/1M gold)\n"
            surplus = self.current_alert_data.get("surplus")
            if surplus:
                units = ", ".join(f"+{n:,} {currency}" for currency, n in surplus.items())
                gold = self.current_alert_data["gold_cost"]
                summary += f"After recovering principal   {units}   ·   {gold:,.0f} gold\n"
            if self.alert_record.get("oldest_utc"):
                oldest = datetime.fromisoformat(self.alert_record["oldest_utc"])
                age = int((datetime.now(oldest.tzinfo) - oldest).total_seconds())
                summary += f"Oldest quote {age}s ago. Recheck all legs and fees before trading.\n"
            summary += f"Path: {path}\n"
            summary += "-" * 70
            # --- [ END MODIFIED ] ---
            
            display_text = summary + "\n" + "\n".join(steps)

        elif self.alert_record.get("problem"):
            display_text = f"Scan skipped{scan_id_text}  {self.alert_record['problem']}"
        elif self.dismissed_timestamp:
            display_text = f"Skipped{scan_id_text}." if SETTINGS.profile else f"Dismissed{scan_id_text}."
        elif self.alert_record.get("over_budget"):
            display_text = (f"No positive quote within {self.alert_record['gold_cap']:,} gold"
                            f"{scan_id_text}.")
        elif self.last_alert_timestamp:
            dt_utc = datetime.fromisoformat(self.last_alert_timestamp)
            central_tz = pytz.timezone("America/Chicago")
            dt_central = dt_utc.astimezone(central_tz)
            formatted__dt = dt_central.strftime("%m/%d %H:%M")
            display_text = f"[{formatted__dt}] No positive quote{scan_id_text}."

        else: # Default before any file is read
            display_text = f"Monitoring...{scan_id_text}"


        self.draw_text(display_text)

    def draw_text(self, text):
        """Wrap at the actual client width once Windows has mapped the alert."""
        self.canvas.create_text(10, 8, text=text.strip(), fill=TEXT_COLOR, anchor="nw",
                                font=self.display_font, width=max(1, self.canvas.winfo_width() - 20))

    # --- Button Commands (MODIFIED for new data structure) ---
    def on_dismiss(self):
        """Close quote only closes the receipt. Skip opts out of an unsaved opportunity."""
        self.log_request = None
        if self.saved_trade:
            print(f"Closed trade summary for Scan {self.saved_trade['ScanID']}.", flush=True)
            self.dismissed_timestamp = self.saved_trade["AlertUTC"]
        else:
            if self.desk and self.desk.attempt_key in self.desk.plans.rows:
                return
            print("Alert dismissed.", flush=True)
            if self.desk and not finished_quote(self.desk):
                try:
                    scan_planner.record_skip(PROFILE, self.alert_record)
                except OSError as error:
                    print(f"Could not save skip decision: {error}", flush=True)
            self.dismissed_timestamp = self.last_alert_timestamp
        self.current_alert_data = None
        if self.desk:
            self.sync_desk()
            return
        self.update_actions()
        self.update_display()

    def on_log_trade(self):
        """Freeze the displayed model. A click alone is never a fill."""
        if not self.current_alert_data:
            messagebox.showwarning("Log Error", "No active profitable loop data to log.")
            return

        if self.link or self.log_request or self.scan_process is not None:
            return
        self.log_request = self.alert_record
        self.scan_status.config(text="Checking displayed quote")
        self.log_trade_button.config(state=tk.DISABLED)
        self.poller.invalidate()  # The manual decision requires a read started after the click.
        self.begin_read()

    def finish_log(self, displayed):
        self.log_trade_button.config(state=tk.NORMAL if self.current_alert_data else tk.DISABLED)
        if (self.alert_record != displayed or not self.current_alert_data or not desk_assessment.fresh(displayed)
                or self.desk and (self.desk.view in ("route", "prices", "marks") or self.desk.plans.reference_only(self.desk.attempt_key))):
            self.scan_status.config(text="Scan changed · Review the result")
            return
        if SETTINGS.profile:
            saved = self.check_trade(requested=True)
            if saved:
                self.open_trades(saved)
            return
        scan_id = displayed.get("scan_id", "N/A")

        # --- [ MODIFIED ] ---
        # Log the benchmark profit and investment
        header = ["Timestamp", "ScanID", "Path", "StartCurrency", "InvestmentRaw", "InvestmentBenchmark", "ProfitBenchmark", "GoldCost", "Efficiency"]
        data_row = [
            datetime.now().isoformat(),
            scan_id,
            self.current_alert_data.get('path_string', 'N/A'),
            self.current_alert_data.get('start_currency', 'N/A'),
            self.current_alert_data.get('investment', 0),
            self.current_alert_data.get('investment_benchmark', 0),
            self.current_alert_data.get('profit_benchmark', 0),
            self.current_alert_data.get('gold_cost', 0),
            self.current_alert_data.get('efficiency', 0)
        ]
        # --- [ END MODIFIED ] ---

        if append_to_csv(EXECUTED_TRADES_FILE, header, data_row):
            print("Trade logged successfully.")
            messagebox.showinfo("Log Trade", "Trade logged successfully.")
            self.on_dismiss() # Dismiss after successful logging
        else:
            messagebox.showerror("Log Error", f"Failed to write to {EXECUTED_TRADES_FILE}.")

    def restore_trade(self, packet):
        """On launch show the most recent scan's receipt, never its expired quote."""
        if self.alert_record:
            return
        try:
            alert, state = packet.alert, packet.state
            if not matches_run(alert, state, state.get("session")):
                return
            row = saved_for_alert(alert)
            if row:
                self.saved_trade = row
                self.update_actions()
                self.update_display()
                if row["Status"] == "Pending":
                    self.check_trade()
        except (OSError, ValueError, KeyError, TypeError, csv.Error) as exc:
            print(f"Previous trade unavailable. {exc}", flush=True)

    def show_trade(self, row):
        """A review of another scan must never replace the current alert."""
        expected = (trade_log.key(self.saved_trade) if self.saved_trade
                    else alert_key(self.alert_record))
        if trade_log.key(row) != expected:
            return
        if (self.saved_trade and self.saved_trade["Status"] == "Pending"
                and row["Status"] != "Pending"):
            self.dismissed_timestamp = None
        self.saved_trade = row
        self.current_alert_data = None
        if self.desk:
            self.sync_desk()
            return
        self.update_actions()
        self.update_display()

    def check_trade(self, requested=False):
        # A dismissed alert cannot create an unsolicited entry. An explicitly
        # logged attempt can still receive its first inventory observation.
        alert = self.alert_record
        if not SETTINGS.profile or (self.saved_trade and self.saved_trade["Status"] != "Pending"):
            return
        try:
            if not requested and not alert:
                if not self.saved_trade:
                    return
                row = trade_log.resume_pending(PROFILE, self.saved_trade)
            elif not desk_assessment.official(alert):
                return
            else:
                if not requested and not self.current_alert_data and not self.saved_trade:
                    return
                row = trade_log.reconcile(PROFILE, alert, requested=requested)
            if row:
                print(f"Trade for Scan {row['ScanID']} · {row['Status']}", flush=True)
                self.show_trade(row)
                if self.trade_window and self.trade_window.winfo_exists():
                    self.trade_window.refresh(row)
                return row
        except (OSError, ValueError, KeyError, TypeError, csv.Error, sqlite3.Error) as exc:
            print(f"Trade reconciliation unavailable. {exc}", flush=True)
            if requested:
                messagebox.showerror("Check trade history", str(exc), parent=self)

    def open_trades(self, row=None):
        from trade_review import TradeWindow
        try:
            if not self.trade_window or not self.trade_window.winfo_exists():
                screens = [win32api.GetMonitorInfo(m) for m, _, _ in win32api.EnumDisplayMonitors()]
                self.trade_window = TradeWindow(self.master, PROFILE, overlay_work_area(screens),
                                                on_saved=self.show_trade, on_progress=self.progress_changed)
            self.trade_window.refresh(row)
            self.trade_window.lift()
        except (OSError, ValueError, KeyError, csv.Error) as exc:
            messagebox.showerror("Trade history unavailable", str(exc), parent=self)


# --- [ NEW ] ---
# --- Wealth Tracker Window Class ---
class WealthTrackerWindow(tk.Toplevel):
    def __init__(self, master, on_balance_change=None):
        super().__init__(master)
        self.master = master
        self.visible = True
        self.on_balance_change = on_balance_change
        
        self.title("Wallet estimate" if SETTINGS.profile else "Wealth Tracker")
        self.overrideredirect(False)
        self.attributes("-topmost", True)
        self.attributes("-alpha", WINDOW_OPACITY)
        self.configure(bg=BACKGROUND_COLOR)
        
        self.geometry(f"{WINDOW_WIDTH}x{wallet_panel.HEIGHT if SETTINGS.profile else 662}")
        self.canvas = tk.Canvas(self, bg=BACKGROUND_COLOR, highlightthickness=0)
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.display_font = tkFont.Font(family=FONT_FAMILY, size=FONT_SIZE)
        self.report = None
        self.unit = "Div"
        self.first = 0
        self.scale = 1
        self.started_at = time.time()
        self.source = self.sync = self.audit_window = None
        self.currency_feed = None
        self.reader_watch = None
        self.reader_status = self.reader_caption = "Reader starting"
        if SETTINGS.profile:
            self.valuations = WalletRefresh(PROFILE)
            self.valuation_failed = False
            self.valuation_timer = None
            self.bind("<Destroy>", self.stop_valuations, add="+")
            self.resizable(False, True)
            self.canvas.bind("<Configure>", self.resize_panel)
            self.canvas.bind("<MouseWheel>", self.scroll_history)
            self.canvas.bind("<Button-1>", self.pick_unit)
            self.canvas.bind("<Motion>", self.hover_unit)
            self.after(300, self.start_reader)
        self.protocol("WM_DELETE_WINDOW", self.toggle_visibility) # Hide on 'X'
        self.update_loop()

    def resize_panel(self, event):
        if self.report:
            self.redraw()

    def start_reader(self):
        try:
            self.currency_feed = CurrencyFeed(PROFILE.name)
        except OSError as exc:
            print(f"Currency status display unavailable. {exc}", flush=True)
        try:
            from currency_tab import BagTracker, BalanceSync
            from capture_evidence import Evidence
            self.bag_tracker = BagTracker()
            self.sync = BalanceSync(PROFILE)
            evidence = Evidence(PROFILE, "currency", shadow=True)
            try:
                from partial_runtime import create_source
                self.source = create_source(PROFILE, SETTINGS.session, self.sync, evidence)
            except Exception as exc:
                print(f"Partial wallet unavailable ({type(exc).__name__}).", flush=True)
                try:
                    from inventory_evidence import ScreenSource
                except ImportError:
                    from currency_tab import ScreenSource
                self.source = ScreenSource(evidence)
        except Exception as exc:
            if self.reader_watch:
                self.reader_watch.phase = "initialization failed"
                self.reader_watch.error = type(exc).__name__
            if self.currency_feed:
                end_reader(self.currency_feed, failed=True)
            self.reader_status = self.reader_caption = "Reader offline"
            if self.report:
                self.redraw()
            print(f"Currency reader unavailable. F5 manual entry remains available. {exc}", flush=True)
            return
        self.inventory_publisher = None
        try:
            from inventory_evidence import Publisher
            if evidence.enabled:
                self.inventory_publisher = Publisher(PROFILE.name)
        except Exception as exc:
            print(f"Inventory evidence unavailable ({type(exc).__name__}).", flush=True)
        print("Currency reader ready. Auto-save on after three matching views.", flush=True)
        self.poll_reader()

    def poll_reader(self):
        watch = getattr(self, "reader_watch", None)
        if watch:
            watch.poll = time.monotonic()
            watch.phase = "capture"
        delay = 750
        try:
            delay = WealthTrackerWindow._poll_reader(self, watch)
        except Exception as exc:
            if watch:
                watch.error = type(exc).__name__
            raise  # Tk reports the exception. Preserve the existing timer chain.
        finally:
            if watch:
                watch.phase = "waiting"
            self.after(delay, self.poll_reader)

    def _poll_reader(self, watch):
        previous_stamp = self.sync.last_read
        previous_audit = getattr(self.sync, "audit", None)
        interruption, saved = "", False
        bag = None
        sightings = cells = None
        delay = 750
        try:
            paused = self.audit_window is not None and self.audit_window.winfo_exists()
            if paused:
                interruption = "audit open"
            reading = None if paused else self.source.poll()
            if watch:
                watch.phase = "balance"
            saved = self.sync.observe(reading)
            # A held pair must never reach the passive bag feed as a split.
            held = reading is not None and self.sync.pending
            bag = self.bag_tracker.observe(None if paused or held else self.source.bag)
            if not paused and not held:
                sightings = self.source.sightings
                cells = self.source.cells
            if saved:
                print(f"Updated wallet from {reading.panel} and inventory.", flush=True)
                self.update_wealth_display()
                if self.on_balance_change:
                    self.after(400, self.on_balance_change)
            elif self.sync.matches == 3 and (not self.sync.pending or
                                             getattr(self.sync, "partial_saved", None) is not None):
                # Even a quantity-neutral partial writes a new dated receipt.
                # Reuse the clear-check refresh so the prior visit cannot stand in for it.
                self.update_wealth_display()
            elif bag is not None and not bag["stash"] and self.bag_tracker.matches == 3:
                # Publish first. The recorder attaches area and panel evidence on its next tick.
                self.after(750, lambda: self.update_wealth_display(changed=False))
            status = "Audit open" if paused else self.sync.display_status(self.source.status)
            if not paused and self.source.status == "Bag":
                status = self.bag_tracker.status
                delay = 350 if bag is not None else 110
            elif not paused and self.source.status in ("Watching", "Bag unclear"):
                delay = 250
            elif reading is not None and self.sync.matches < 3:
                # Confirm a brief tab visit, then return to the idle cadence.
                delay = 110
            if self.sync.matches == 3 and (self.sync.pending or not saved):
                print(f"{reading.panel.title()} tab {status} {datetime.now():%H:%M:%S}."
                      f" {', '.join(self.sync.audit['warnings'][:4])}", flush=True)
        except Exception as exc:
            interruption = "poll interrupted"
            self.sync.observe(None)
            self.bag_tracker.observe(None)
            reading = None
            bag = None
            sightings = cells = None
            status = "Reader retrying"
            if self.reader_status != status:
                print(f"Currency reader paused. {exc}", flush=True)
        note = None
        try:
            caption = wallet_panel.reader_caption(status, self.source.status, self.sync, reading, saved)
            note = checked_hold(self.sync, reading, caption)
        except (AttributeError, TypeError, ValueError):
            caption = status  # Optional detail must never interrupt publication.
        redraw = (getattr(self, "reader_caption", None) != caption or previous_stamp != self.sync.last_read
                  or previous_audit is not getattr(self.sync, "audit", None)
                  or note != getattr(self, "checked_note", None))
        self.checked_note = note
        self.reader_status, self.reader_caption = status, caption
        if watch:
            watch.phase = "publish"
        if self.currency_feed:
            try:
                coverage = self.sync.coverage
                tabs = {k: v["at"] for k,v in coverage.get("views", {}).items() if v.get("at")}
                if coverage.get("panel") and self.sync.last_read:
                    tabs[coverage["panel"]] = self.sync.last_read
                self.currency_feed.publish(self.report, caption, self.sync.last_read, bag=bag,
                                           sightings=sightings, tabs=tabs, cells=cells, checked_note=note)
            except Exception as exc:
                interruption = "feed unavailable"
                if not watch or watch.error != type(exc).__name__:
                    print(f"Currency status display paused. {type(exc).__name__}", flush=True)
                if watch:
                    watch.error = type(exc).__name__
            else:
                if watch:
                    watch.published()
        elif watch:
            watch.error = "No mapping"
        # Diagnostics run after publication and outside the recognition error
        # path. A missing or broken observer cannot reset the wallet or bag.
        if watch:
            watch.phase = "evidence"
        try:
            if evidence := getattr(self.source, "evidence", None):
                evidence.finish_poll(reading, self.sync, previous_stamp)
        except Exception as exc:
            print(f"Quantity diagnostics skipped: {exc}", flush=True)
        try:
            if handoff := getattr(self.source, "after_publication", None):
                handoff(reading, self.sync, previous_stamp, saved,
                        interruption or ("" if self.currency_feed else "feed unavailable"))
        except Exception as exc:
            print(f"Partial wallet diagnostics skipped ({type(exc).__name__})", flush=True)
        try:
            if publisher := getattr(self, "inventory_publisher", None):
                publisher.poll(self.source, reading, interruption, self.sync.pending)
        except Exception as exc:
            print(f"Inventory evidence skipped ({type(exc).__name__})", flush=True)
        if redraw and self.report:
            if watch:
                watch.phase = "redraw"
            self.redraw()
        return delay

    def open_audit(self):
        if not self.sync:
            return open_edit_investments_window(self.master)
        if self.audit_window is not None and self.audit_window.winfo_exists():
            self.audit_window.lift()
            return
        from balance_audit import AuditWindow
        try:
            screens = [win32api.GetMonitorInfo(m) for m, _, _ in win32api.EnumDisplayMonitors()]
            self.audit_window = AuditWindow(self.master, self.sync, self.update_wealth_display,
                                            overlay_work_area(screens),
                                            report=self.report, started=self.started_at,
                                            bag_at=getattr(self.currency_feed, "bag_at", None))
        except (OSError, ValueError) as exc:
            messagebox.showerror("Wallet unavailable", str(exc))

    def over_audit(self, event):
        if (self.report and self.report.mark["missing"] and
                510 <= event.x / self.scale <= 641 and 47 <= event.y / self.scale <= 73):
            return True
        return (18 <= event.x / self.scale <= 159 and
                4 <= (self.canvas.winfo_height() - event.y) / self.scale <= 34)

    def hover_unit(self, event):
        cursor = "hand2" if self.over_audit(event) or wallet_panel.unit_at(
            event.x / self.scale, event.y / self.scale) else ""
        if self.canvas["cursor"] != cursor:
            self.canvas.config(cursor=cursor)

    def pick_unit(self, event):
        if self.over_audit(event):
            return self.open_audit()
        selected = wallet_panel.unit_at(event.x / self.scale, event.y / self.scale)
        if self.report and selected and self.unit != selected:
            self.unit = selected
            self.redraw()

    def scroll_history(self, event):
        if self.report and event.delta:
            self.first += -1 if event.delta > 0 else 1
            self.redraw()

    def draw_wallet(self, report):
        if report != self.report:
            self.report = report
            self.redraw()

    def redraw(self):
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        if min(width, height) <= 1:
            return  # The initial Configure event will provide the mapped size.
        # Leave room for a complete history row even on a small work area.
        self.scale = min(1, width / WINDOW_WIDTH, height / wallet_panel.MIN_HEIGHT)
        height = max(wallet_panel.MIN_HEIGHT, round(height / self.scale))
        check = current_check(self.sync, self.report, self.started_at)
        available = height - wallet_panel.detail_height(check, height)
        self.first, _ = wallet_panel.history_range(len(self.report.history), self.first, available)
        image = wallet_panel.render(self.report, unit=self.unit, first=self.first, height=height, check=check,
                                    delayed=self.valuations.failed, full_stash=full_currency(self.sync),
                                    checked_note=getattr(self, "checked_note", None),
                                    status=self.reader_caption, last_read=self.sync.last_read if self.sync else None)
        if self.scale < 1:
            image = image.resize((round(WINDOW_WIDTH * self.scale), round(height * self.scale)),
                                 Image.Resampling.LANCZOS)
        self.photo = ImageTk.PhotoImage(image, master=self.canvas)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, image=self.photo, anchor="nw")

    def toggle_visibility(self):
        """Toggles the window's visibility."""
        if self.visible:
            self.withdraw()
            self.visible = False
        else:
            self.deiconify()
            self.visible = True

    def stop_valuations(self, event):
        if event.widget == self:
            self.valuations.close()
            if self.valuation_timer is not None:
                self.after_cancel(self.valuation_timer)

    def poll_valuations(self):
        self.valuation_timer = None
        view = self.valuations.poll()
        if self.valuations.busy:
            self.valuation_timer = self.after(120, self.poll_valuations)
        if view is not None:
            if self.report is view:
                if self.valuation_failed != self.valuations.failed:
                    self.redraw()
            else:
                self.draw_wallet(view)
            self.valuation_failed = self.valuations.failed
        elif self.valuations.failed:
            self.draw_text_list(["Waiting for saved balances"])

    def update_loop(self):
        """The main refresh loop for this window."""
        self.update_wealth_display(changed=False)
        self.after(WEALTH_POLL_INTERVAL_MS, self.update_loop)

    def draw_text_list(self, lines):
        """Fallback for legacy logs and read errors."""
        self.report = None
        self.canvas.delete("all")
        y_offset = 5
        self.canvas.create_text(
            5, y_offset, text="Wallet estimate" if SETTINGS.profile else "Scanned holdings (DIV)", fill=TEXT_COLOR,
            anchor="nw", font=tkFont.Font(family=FONT_FAMILY, size=FONT_SIZE, weight="bold")
        )
        y_offset += LINE_SPACING + 2
        
        for line in lines:
            self.canvas.create_text(
                5, y_offset, text=line, fill=TEXT_COLOR,
                anchor="nw", font=self.display_font
            )
            y_offset += LINE_SPACING

    def update_wealth_display(self, *, changed=True):
        """Reads logs, calculates wealth, and updates the canvas."""
        display_lines = ["Loading..."]
        
        try:
            if SETTINGS.profile:
                self.valuations.request(changed=changed)
                if self.valuation_timer is None:
                    self.poll_valuations()
                return
            # Older, unscoped 2025 logs have only quantities and scan rates.
            # 1. Read most recent robust rates
            if not ROBUST_RATES_LOG_FILE.exists():
                self.draw_text_list(["Rates log not found."])
                return
            
            rates_df = pd.read_csv(ROBUST_RATES_LOG_FILE)
            if rates_df.empty:
                self.draw_text_list(["Rates log is empty."])
                return
                
            # Find the most recent timestamp and filter for it
            most_recent_timestamp = rates_df['timestamp'].max()
            latest_rates_df = rates_df[rates_df['timestamp'] == most_recent_timestamp]
            
            # Create a currency:rate dictionary
            rates_map = pd.Series(
                latest_rates_df.value_in_benchmark.values, 
                index=latest_rates_df.currency
            ).to_dict()

            wallet = read_json(MY_CURRENCY_FILE)
            held = {name: n for name, n in wallet.items() if n > 0}
            valued = held.keys() & rates_map.keys()
            total = sum(held[name] * rates_map[name] for name in valued)
            scan = latest_rates_df.iloc[0]["scan_id"]
            stamp = dateParser.parse(most_recent_timestamp).astimezone().strftime("%m/%d %H:%M")
            display_lines = [f"Scan {scan} | {stamp}",
                             f"{len(valued)}/{len(held)} priced | {total:.3f} Div",
                             f"{len(held) - len(valued)} holdings excluded"]
            if WEALTH_LOG_FILE.exists():
                wealth_df = pd.read_csv(WEALTH_LOG_FILE)
                display_lines.append("Past balances at scan rates")
                for _, row in wealth_df.tail(30).iterrows():
                    value = sum(row.get(name, 0) * rate for name, rate in rates_map.items())
                    ts = dateParser.parse(row["Timestamp"]).strftime("%m/%d %H:%M")
                    display_lines.append(f"{ts} | {value:.3f}")

        except pd.errors.EmptyDataError:
            display_lines = ["Logs are empty."]
        except FileNotFoundError as e:
            display_lines = [f"Error: File not found.", f"{e.filename}"]
        except Exception as e:
            print(f"Error updating wealth: {e}")
            display_lines = ["Error updating.", f"{type(e).__name__}"]
            
        self.draw_text_list(display_lines)
# --- [ END NEW ] ---


# --- Functions for Hotkeys (Unchanged) ---

def open_edit_investments_window(root):
    """Opens a window to edit my_currency.json."""
    try:
        current_investments = read_json(MY_CURRENCY_FILE)
    except (OSError, ValueError) as error:
        if SETTINGS.profile:
            messagebox.showerror("Wallet unavailable", f"Could not read the league wallet. {error}")
            return
        current_investments = {"Divine Orb": 0, "Chaos Orb": 0, "Exalted Orb": 0} # Default structure
        messagebox.showwarning("File Error", f"{MY_CURRENCY_FILE} not found or invalid. Using defaults.")

    edit_win = tk.Toplevel(root)
    edit_win.title("Edit Currency Amounts")
    edit_win.attributes("-topmost", True)

    entries = {}
    for index, (currency, amount) in enumerate(current_investments.items()):
        col, row_num = divmod(index, 12)
        label = tk.Label(edit_win, text=f"{currency}:")
        label.grid(row=row_num, column=2*col, padx=5, pady=5, sticky="w")
        entry = tk.Entry(edit_win, width=15)
        entry.insert(0, str(amount))
        entry.grid(row=row_num, column=2*col+1, padx=5, pady=5)
        entries[currency] = entry

    def save_investments():
        new_investments = {}
        try:
            for currency, entry in entries.items():
                new_investments[currency] = int(entry.get())
                if new_investments[currency] < 0:
                    raise ValueError("Negative balance")
        except ValueError:
            messagebox.showerror("Input Error", "Please enter nonnegative integer amounts.")
            return
        try:
            if SETTINGS.profile:
                wealth.save_balances(PROFILE, current_investments, new_investments)
            else:
                temp = MY_CURRENCY_FILE.with_suffix(".json.tmp")
                with open(temp, 'w') as f:
                    json.dump(new_investments, f, indent=4)
                temp.replace(MY_CURRENCY_FILE)
            print(f"Saved new amounts to {MY_CURRENCY_FILE}")
        except (OSError, ValueError) as error:
            messagebox.showerror("Save Error", f"Could not save wallet. {error}")
            return

        edit_win.destroy()
        try:
            if not SETTINGS.profile:
                log_wealth(new_investments)
        except (OSError, ValueError, KeyError, csv.Error) as error:
            messagebox.showwarning("Wallet saved", f"The history entry failed. {error}")
            return
        messagebox.showinfo("Save Success", "Currency amounts updated.")

    save_button = tk.Button(edit_win, text="Save", command=save_investments)
    save_button.grid(row=12, column=0, columnspan=max(2, 2*((len(entries)+11)//12)), pady=10)

def log_wealth(currency_data):
    """Appends current currency amounts to the wealth log CSV."""
    print("Logging wealth...")
    # Ensure all expected currencies are present for consistent columns
    
    # --- [ MODIFIED ] ---
    # Try to read existing header to maintain column order
    try:
        if WEALTH_LOG_FILE.exists():
            with open(WEALTH_LOG_FILE, 'r', encoding='utf-8') as f:
                reader = csv.reader(f)
                header = next(reader)
                # Remove timestamp from header columns
                header.pop(0)
        else:
             # Fallback to keys if file doesn't exist
             header = sorted(currency_data.keys())
    except Exception:
         header = sorted(currency_data.keys()) # Fallback on any read error
    
    # --- [ END MODIFIED ] ---
    
    data_row = [datetime.now().isoformat()] + [currency_data.get(h, 0) for h in header] # Get values in header order
    full_header = ["Timestamp"] + header

    if append_to_csv(WEALTH_LOG_FILE, full_header, data_row):
        print("Wealth logged successfully.")
    else:
        print(f"Failed to log wealth to {WEALTH_LOG_FILE}.")


def open_config_in_notepad():
    """Opens the shared trade_config.json in Notepad."""
    try:
        print(f"Opening {TRADE_CONFIG_FILE} in Notepad...")
        subprocess.Popen(['notepad.exe', str(TRADE_CONFIG_FILE)])
    except FileNotFoundError:
         messagebox.showerror("Error", f"Could not find Notepad. Is it in your system's PATH?")
    except Exception as e:
        messagebox.showerror("Error", f"Could not open config file: {e}")

# --- [ MODIFIED ] ---
def watch_game(root, close):
    """After the game first appears, close on process exit even during an alt-tab."""
    from session import Game, desktop_stop, scan_stopping, signaled

    stop = desktop_stop()
    game = Game()

    def check():
        if watch := getattr(root, "reader_watch", None):
            watch.dispatch = time.monotonic()
        if scan_stopping() or (stop is not None and signaled(stop)) or game.ended():
            print("Play session ended. Closing ascan.", flush=True)
            close()
            return
        if game.pid:
            os.environ["POM_CAPTURE_PID"] = str(game.pid)
        root.after(250, check)

    check()


def end_reader(feed, *, failed=False):
    try:
        feed.end(failed=failed)
    except Exception as exc:
        print(f"Reader status unavailable ({type(exc).__name__}).", flush=True)


def shutdown(root, wealth_window, shortcuts):
    """One exit path after Tk stops dispatching. Unwind even if a flush fails."""
    print("Closing application...", flush=True)
    with ExitStack() as cleanup:
        cleanup.callback(root.destroy)  # Includes the overlay's editor stop binding.
        if wealth_window.currency_feed is not None:
            cleanup.callback(end_reader, wealth_window.currency_feed)
        if wealth_window.source is not None:
            cleanup.callback(wealth_window.source.close)
        if wealth_window.sync is not None:
            cleanup.callback(wealth_window.sync.observe, None)
        if wealth_window.reader_watch is not None:
            cleanup.callback(wealth_window.reader_watch.close)
        if shortcuts is not None:
            shortcuts.close()
    print("--- Overlay Shutdown Complete ---", flush=True)


def overlay_shortcut_active():
    """Limit shortcuts to the game and this overlay, leaving editors alone."""
    def down(key):
        return bool(win32api.GetAsyncKeyState(key) & 0x8000)

    if not down(win32con.VK_CONTROL) or not down(win32con.VK_SHIFT):
        return False
    if any(down(key) for key in (win32con.VK_MENU, win32con.VK_LWIN, win32con.VK_RWIN)):
        return False
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd:
        return False
    try:
        # Never synchronously ask our own Tk thread for a title while it may
        # be joining the shortcut thread.
        return (win32process.GetWindowThreadProcessId(hwnd)[1] == os.getpid()
                or win32gui.GetWindowText(hwnd) == "Path of Exile 2")
    except win32gui.error:
        return False


def shortcut_handler(action, pending):
    # Decide once per press. Suppress only the matched F-key, including repeats
    # and release, even when the modifiers or foreground change mid-press.
    captured = None

    def handle(released):
        nonlocal captured
        if released:
            allow = not captured
            captured = None
            return allow
        if captured is None:
            captured = overlay_shortcut_active()
            if captured:
                pending.put(action)
        return not captured

    return handle


def preview_note(overlay, event, snapshot, **fields):
    if snapshot and "permit" in snapshot:
        feed = overlay.desk.shortlist
        if feed and feed.service:
            feed.service.note(event, snapshot, **fields)


def disarm_preview(overlay, reason):
    prior, overlay.preview_keys = getattr(overlay, "preview_keys", None), None
    if prior:
        preview_note(overlay, "keys_disarmed", prior, reason=reason)


def preview_current(overlay, snapshot):
    if snapshot.get("waiting"):
        return False
    feed = getattr(getattr(overlay, "desk", None), "shortlist", None)
    if "permit" not in snapshot:
        return not feed  # detached replay
    return feed and feed.service and feed.service.current(snapshot)


def preview_foreground():
    hwnd = win32gui.GetForegroundWindow()
    pid = os.environ.get("POM_DESKTOP_GAME") or os.environ.get("POM_CAPTURE_PID")
    # The navigator itself may be holding Alt to expose depth. Do not require modifiers.
    return (bool(hwnd and pid) and win32process.GetWindowThreadProcessId(hwnd)[1] == int(pid)
            and win32gui.GetWindowText(hwnd) == "Path of Exile 2"
            and not any(win32api.GetAsyncKeyState(k) & 0x8000 for k in (
                win32con.VK_CONTROL, win32con.VK_SHIFT, win32con.VK_LWIN, win32con.VK_RWIN)))


def preview_handler(overlay, index, pending):
    """Plain keys avoid injecting modifiers into a picker search. No Tk or file I/O in the hook."""
    taken = None

    def handle(released):
        nonlocal taken
        if released:
            allow = not taken
            taken = None
            return allow
        if taken is None:
            taken = False
            snapshot = overlay.preview_keys
            if snapshot and index < len(snapshot["items"]):
                if preview_current(overlay, snapshot) and preview_foreground():
                    taken = True
                    pending.put((snapshot, index, early_check.now()))
        return not taken
    return handle


def cancel_handler(overlay, pending):
    """Plain Pause, only for the foreground game while a child owns capture."""
    taken = False

    def handle(released):
        nonlocal taken
        if released:
            allow = not taken
            taken = False
            return allow
        event = overlay.cancel_event
        if event is not None and preview_foreground():
            pending.put(("stop_capture", event))
            taken = True
        return not taken

    return handle


def install_shortcuts(root, actions, overlay=None):
    pending = SimpleQueue()
    for key, (label, action) in actions.items():
        print(f"  Ctrl+Shift+{key.upper()}: {label}")

    # Run Tk dialogs on the UI thread, never inside the Windows keyboard hook.
    def dispatch():
        root.after(60, dispatch)
        if not pending.empty():
            key = pending.get()
            if isinstance(key, tuple):
                if key[0] == "stop_capture":
                    overlay.cancel_scan(key[1])
                else:
                    overlay.pick_preview(*key)
                return
            label, action = actions[key]
            print(f"Ctrl+Shift+{key.upper()} received: {label}", flush=True)
            action()

    root.after(60, dispatch)
    handlers = {key: shortcut_handler(key, pending) for key in actions}
    if overlay and overlay.desk:
        handlers["pause"] = cancel_handler(overlay, pending)
        handlers.update({f"f{i+1}": preview_handler(overlay, i, pending) for i in range(3)})
    return Shortcuts(handlers)


# --- Main Execution & Hotkey Setup ---
if __name__ == "__main__":
    # Match the native frame and work-area coordinates, including on mixed-DPI displays.
    if hasattr(ctypes.windll.user32, "SetThreadDpiAwarenessContext"):
        ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    root = tk.Tk()
    root.withdraw()

    overlay = ArbitrageOverlay(root)
    # --- [ NEW ] ---
    wealth_window = WealthTrackerWindow(root, overlay.check_trade)
    if overlay.desk:
        overlay.desk.wallet_report = lambda: wealth_window.report
        try:
            from desktop_views import DeskViews
            overlay.views = DeskViews(PROFILE.name, wealth_window)
        except Exception as exc:
            print(f"Desktop window links unavailable. {exc}", flush=True)
    open_stack(root, overlay, wealth_window)
    
    def toggle_wealth_window():
        wealth_window.toggle_visibility()
    # --- [ END NEW ] ---


    print("--- Arbitrage Overlay GUI Started ---")
    print("Hotkeys while PoE 2 or the overlay is focused")
    overlay.protocol("WM_DELETE_WINDOW", root.quit)
    if SETTINGS.profile:
        root.after(0, watch_game, root, root.quit)

    shortcuts = None
    try:
        if SETTINGS.profile:
            try:
                from reader_watch import ReaderWatch
                root.reader_watch = wealth_window.reader_watch = ReaderWatch(PROFILE)
            except Exception as exc:
                print(f"Currency diagnostics unavailable ({type(exc).__name__}).", flush=True)
        shortcuts = install_shortcuts(root, {
            "f5": ("Audit and edit currency balances", wealth_window.open_audit),
            "f6": ("Edit Trade Config (Notepad)", open_config_in_notepad),
            "f7": ("Toggle Wealth Tracker", toggle_wealth_window),
            "f8": ("Start Game Scan" if SETTINGS.profile else "Confirm Game Scan", overlay.trigger_scan),
            "f9": ("Press twice within 3 seconds to quit", lambda: overlay.request_quit(root.quit)),
        }, overlay)
        print("------------------------------------")
        root.mainloop()
    except KeyboardInterrupt:
        pass
    finally:
        shutdown(root, wealth_window, shortcuts)
