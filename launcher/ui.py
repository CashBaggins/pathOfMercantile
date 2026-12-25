"""Compact navigation on the trading display. No hooks, capture or scan commands."""
import ctypes
from datetime import datetime
from functools import partial
from threading import Thread
import time
import tkinter as tk
from tkinter import font, messagebox

import win32api
import win32gui

import desktop_views
import desktop_workers
import session
from ascan_settings import PROFILE, get_settings
from . import health, links, windows
from . import lifecycle as life

BG, BAR, RULE = "#060b0e", "#22363d", "#405159"
TEXT, DIM, GOLD, CYAN = "#e6edf1", "#a5b6bf", "#e0c38a", "#87d6e5"
COLOR = {"quiet": DIM, "ok": "#93d7b4", "warn": "#efc482", "bad": "#f2aeb9"}
DISPLAY = r"Local\PathOfMercantileGoldMonitor"
VIEW = {"Arbitrage Alert": "desk", "Wallet estimate": "wallet", "Trade history": "trades"}


def dark(window):
    window.iconbitmap(windows.ICON)
    window.configure(bg=BAR)
    window.update_idletasks()
    value = ctypes.c_int(1)
    hwnd = ctypes.c_void_p(int(window.wm_frame(), 0))
    ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), 4)


def action(parent, text, callback, face, color=TEXT, **options):
    button = tk.Button(parent, text=text, command=callback, font=face, fg=color,
                       activeforeground="white", bg=BG, activebackground="#172831",
                       bd=0, highlightthickness=1, highlightbackground=BG, highlightcolor=CYAN,
                       cursor="hand2", anchor="w", padx=5, pady=0, **options)
    button.bind("<Return>", lambda _: button.invoke())
    button.bind("<Enter>", lambda _: button.configure(bg="#172831"))
    button.bind("<Leave>", lambda _: button.configure(bg=button.normal))
    button.normal = BG
    return button


class App:
    def __init__(self, root, tray_factory=windows.Tray):
        self.root = root
        root.withdraw()
        self.folder = PROFILE / "live/launcher"
        self.settings_path = links.CONFIG / "launcher.json"
        self.settings = {k: v for k, v in life.load(self.settings_path).items()
                         if k in ("pilot", "hide") and type(v) is bool}
        self.league = life.load(PROFILE / "league.json").get("league", PROFILE.name)
        self.collectors = links.Collectors(self.folder)
        self.child = self.hide_start = self.quitting = self.dialog = None
        self.supervisor_error = None
        self.state = life.State("Idle")
        self.view = {}
        self.jobs = set()
        self.pulse = health.Signal("Checking")
        self.pulse_time = 0
        self.signals = {}
        self.components = {}
        self.noticed = {}
        self.rows, self.hints, self.footer = {}, {}, []
        families = set(font.families(root))
        self.face = next((f for f in ("Source Sans 3", "Segoe UI") if f in families), "Arial")
        self.bold = "Source Sans 3 Semibold" if "Source Sans 3 Semibold" in families else "Segoe UI Semibold"
        guide = links.guide_root()
        context = f"{guide.name}    ·    {self.league}" if guide else self.league
        root.title(f"{windows.TITLE}     |     {context}")
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", self.hide)
        dark(root)
        self.main_menu()
        self.tray = tray_factory(root, self.tray_menu, self.restore)
        self.refresh()
        root.update_idletasks()
        screens = [win32api.GetMonitorInfo(m) for m, _, _ in win32api.EnumDisplayMonitors()]
        x, y = windows.position(screens, root.winfo_reqwidth(), root.winfo_reqheight() + 36)
        root.geometry(f"+{x}+{y}")
        root.deiconify()
        root.after(1000, self.tick)

    def main_menu(self):
        for index, (title, labels) in enumerate(links.MENU):
            group = tk.Frame(self.root, bg=BG, width=247, height=157)
            group.grid(row=index // 3, column=index % 3, padx=(4, 4 if index % 3 == 2 else 0), pady=(4, 0))
            tk.Label(group, bg=BG, fg=TEXT, font=(self.bold, -14), text=title.upper()).place(x=10, y=6)
            hint = tk.Label(group, bg=BG, fg=COLOR["warn"], font=(self.face, -14))
            hint.place(x=236, y=6, anchor="ne")
            self.hints[title] = hint
            tk.Frame(group, bg=RULE).place(x=12, y=29, width=223, height=1)
            for i, label in enumerate(labels):
                b = action(group, label, partial(self.open, label), (self.face, -16))
                b.place(x=6, y=33+i*29, width=235, height=29)
                self.rows[label] = b
        buttons = list(self.rows.values())
        for i, button in enumerate(buttons):
            for key, offset in (("Up", -1 if i % 4 else -9), ("Down", 1 if i % 4 != 3 else 9),
                                ("Left", -4), ("Right", 4)):
                dest = i + offset
                if 0 <= dest < len(buttons) and (abs(offset) != 4 or i // 12 == dest // 12):
                    button.bind("<" + key + ">", lambda _, target=buttons[dest]: target.focus_set())
        strip = tk.Frame(self.root, bg=BG, width=749, height=34)
        strip.grid(row=2, column=0, columnspan=3, padx=4, pady=4)
        for i, (title, x, width) in enumerate(zip(("PoE 2", "Desktop", "Laptop OCR", "Archive"),
                                                   (0, 160, 357, 570), (160, 197, 213, 179))):
            if i:
                tk.Frame(strip, bg=RULE).place(x=x, y=6, width=1, height=22)
            action(strip, title, self.status, (self.face, -15)).place(x=x+5, y=2, width=width-10, height=30)
            b = action(strip, "", self.status, (self.bold, -14))
            b.configure(anchor="e")
            b.place(x=x+width-104, y=2, width=99, height=30)
            self.footer.append(b)

    def guard(self, callback, *args):
        try:
            return callback(*args)
        except Exception as exc:
            self.note("Could not open", str(exc))

    def background(self, name, job, finished):
        if name in self.jobs:
            return
        self.jobs.add(name)
        out = self.tray.pending

        def run():
            try:
                result = job()
            except Exception as exc:
                result = exc
            out.put(partial(self.deliver, name, result, finished))

        Thread(target=run, daemon=True, name="Navigation-" + name).start()

    def deliver(self, key, result, done):
        self.jobs.discard(key)
        if key == "ocr":
            if isinstance(result, Exception):
                result = health.Signal("Unknown", str(result), "warn")
            self.checked(result)
        elif self.root.state() == "normal" and self.dialog and self.dialog.title() == key:
            if isinstance(result, Exception):
                self.note("Unavailable", str(result))
            else:
                self.guard(done, result)

    def tick(self):
        # A hidden, settled launcher does no share, feed or database work.
        visible = self.root.state() == "normal"
        self.root.after(1500 if visible or self.quitting else 5000, self.tick)
        if visible or self.quitting or self.hide_start:
            self.refresh()
        else:
            self.component_updates()

    def component_updates(self):
        if self.child is not None:
            code = self.child.poll()
            if code is not None:
                self.child = self.hide_start = None
                if code:
                    self.supervisor_error = f"Session supervisor exited ({code}). Check the launcher log."
                    self.tray.warn(self.supervisor_error)
        self.components = desktop_workers.report()
        failed = {k: v["id"] for k, v in self.components.items() if v.get("failed")}
        names = ", ".join(desktop_workers.LABELS[k] for k in failed)
        hint = "Failed: " + names if names else self.supervisor_error
        self.tray.update(windows.TITLE + ("   ·   " + hint if hint else ""))
        if failed and any(self.noticed.get(k) != v for k, v in failed.items()):
            self.tray.warn(names + " failed. Open Session status when paused to review recovery.")
        self.noticed = failed

    def refresh(self):
        self.component_updates()
        try:
            self.state = life.inspect(self.folder)
        except win32api.error:
            self.state = life.State("Unknown")
        if self.child is not None and self.state.phase == "Idle":
            self.state = life.State("Starting")
        state = self.state
        if self.quitting:
            if state.token == self.quitting:
                self.rows["Start Playing"].configure(text="Finishing session…")
                return
            self.root.quit()
            return
        if self.hide_start and state.phase == "Playing":
            self.hide_start = None
            if self.settings.get("hide", True) and not self.dialog:
                self.hide()
                return
        if state.phase == "Separate":
            self.hide_start = None
        try:
            self.view = desktop_views.read(PROFILE.name) if state.scanner else {}
        except OSError:
            self.view = {}
        self.health(state)
        title = {"Idle": "▶  Start Playing", "Waiting": "Cancel wait", "Playing": "End session",
                 "Finishing": "Finishing session…", "Starting": "Starting…",
                 "Separate": "Tracking separately", "Unknown": "Check session"}[state.phase]
        primary = self.rows["Start Playing"]
        primary.normal = "#272319" if state.phase == "Idle" else BG
        primary.configure(text=title, font=(self.bold, -16), fg=GOLD, bg=primary.normal,
                          highlightbackground="#655638" if state.phase == "Idle" else BG)
        hint = {"Waiting": "Waiting for PoE 2", "Playing": "Live"}.get(state.phase, "")
        if self.supervisor_error:
            hint = "Supervisor exited"
        elif self.noticed:
            hint = "Component failed"
        elif state.phase == "Playing" and self.signals["Desktop"].level in ("warn", "bad"):
            hint = "Check status"
        self.hints["Session"].configure(text=hint)
        self.hints["Trading"].configure(text="Scanning" if self.view.get("capture") else
                                        "Review wallet" if self.signals["Wallet"].label in ("Review", "Prices")
                                        else "OCR offline" if self.signals["Laptop OCR"].level == "bad" else "")
        timing = self.current_timing() if state.phase != "Idle" else life.pilot_status(life.environment(self.settings))
        hint = "Passive only" if timing == "Off" else "Check inventory" if timing.startswith(("Blocked", "Unknown")) else ""
        self.hints["Resources"].configure(text=hint, fg=CYAN)
        for button, key in zip(self.footer, ("Game", "Desktop", "Laptop OCR", "Archive")):
            signal = self.signals[key]
            button.configure(text="●  " + signal.label, fg=COLOR[signal.level])
        if self.dialog and self.dialog.title() == "Session status":
            self.update_status()
        elif self.dialog and self.dialog.title() == "Settings":
            self.timing_label.configure(text=self.timing_summary())

    def health(self, state):
        game = bool(win32gui.FindWindow(None, "Path of Exile 2"))
        gold, key = health.recorder(PROFILE) if state.recorder else (health.Signal("Stopped"), "")
        wallet = health.wallet(PROFILE.name, key, self.view) if state.scanner else health.Signal("Stopped")
        try:
            display = session.running(DISPLAY)
        except win32api.error:
            display = None
        analysis_down = self.view.get("block", "").startswith("Analysis unavailable")
        if self.view and not analysis_down:
            laptop = health.desk_ocr(self.view)
        else:
            if time.monotonic() - self.pulse_time >= 10 or not self.pulse_time:
                self.pulse = health.Signal("Checking", "Checking laptop share")
                self.background("ocr", lambda: health.laptop(get_settings().league_share, self.league), None)
            laptop = self.pulse
        if analysis_down:
            desk = health.Signal("Degraded", "Analysis unavailable. Reload ascan when paused.", "bad")
        elif self.view:
            detail = self.view["progress"] or self.view["block"]
            if detail == laptop.detail:
                detail = "Scan active" if self.view["capture"] else ""
            desk = health.Signal("Open", detail, "ok")
        elif state.scanner:
            desk = health.Signal("No signal", "No recent update from Arbitrage Alert", "warn")
        else:
            desk = health.Signal("Closed")
        trades = (health.trade_tracking(PROFILE, key) if state.recorder or state.phase in ("Playing", "Separate")
                  else health.Signal("Stopped"))
        self.signals = {
            "Game": health.Signal("Open", level="ok") if game else health.Signal("Closed"),
            "Desktop": health.desktop(state, gold, wallet, display, self.view),
            "Recorder": gold, "Wallet": wallet,
            "Gameplay display": health.Signal("Unknown" if display is None else "Running" if display else "Closed"),
            "Trading desk": desk,
            "Trade tracking": trades,
            "Laptop OCR": laptop, "Archive": health.archive(),
        }
        if trades.level in ("bad", "warn") and self.signals["Desktop"].level == "ok":
            self.signals["Desktop"] = health.Signal("Check", level=trades.level)
        if analysis_down and state.phase != "Finishing":
            self.signals["Desktop"] = health.Signal("Degraded", level="bad")
        for key, signal in (("gold", "Recorder"), ("display", "Gameplay display"), ("ascan", "Trading desk")):
            row = self.components.get(key)
            if row and not row.get("separate"):
                self.signals[signal] = health.departed(row)
                if key == "ascan":
                    self.signals["Wallet"] = self.signals[signal]
                if state.phase != "Finishing":
                    self.signals["Desktop"] = health.Signal("Degraded", level="bad" if self.noticed else "warn")

    def checked(self, signal):
        self.pulse_time = time.monotonic()
        self.pulse = signal
        if self.root.state() == "normal":
            self.refresh()

    def hide(self):
        if not self.tray.installed:
            self.tray.update(windows.TITLE)
        if self.tray.installed:
            self.root.withdraw()
        else:
            self.root.iconify()

    def restore(self):
        self.hide_start = None
        self.root.deiconify()
        self.root.lift()
        self.refresh()
        if self.dialog:
            self.dialog.lift()

    def tray_menu(self):
        self.refresh()
        run = self.rows["Start Playing"].cget("text")
        summary = windows.TITLE + "   ·   " + self.state.phase
        if any(s.level in ("warn", "bad") for s in self.signals.values()):
            summary += "   ·   Check status"
        return [(summary, None),
                ("Open launcher", self.restore), (run, partial(self.guard, self.start_or_end, self.state)),
                ("Arbitrage Alert", partial(self.open, "Arbitrage Alert")),
                ("Wallet estimate", partial(self.open, "Wallet estimate")),
                ("Session status", self.status), ("", None), ("Quit", self.quit)]

    def start_or_end(self, shown=None):
        shown = shown or self.state
        self.refresh()
        # A tray command can sit open across game exit or another launch.
        # Never turn a stale End / Cancel into a new Start (or the reverse).
        if (shown.phase, shown.token) != (self.state.phase, self.state.token):
            return
        if self.state.phase == "Idle":
            self.child = life.launch(self.folder, self.settings)
            self.supervisor_error = None
            self.hide_start = True
            self.refresh()
        elif self.state.token:
            self.end(False)
        else:
            self.status()

    def quit(self):
        self.refresh()
        if "Collected sources" in self.jobs:
            return self.note("Reading map batch", "Let the local batch reader finish, then quit.")
        active = self.collectors.active()
        if active:
            self.note("Save before quitting", "Finish and close " + ", ".join(active) +
                      " first. Each collector owns its save prompt.")
        elif self.state.phase in ("Starting", "Finishing"):
            self.status()
        elif self.state.token:
            self.end(True)
        elif self.state.phase not in ("Separate", "Unknown") or messagebox.askyesno(
                windows.TITLE, "Quit the launcher only? Separately started trackers will continue.",
                default="no", parent=self.root):
            self.root.quit()

    def end(self, quit_after):
        if self.root.state() != "normal":
            self.restore()
        state = self.state
        if state.phase == "Finishing" or self.view.get("capture") or self.view.get("progress"):
            return self.note("Work in progress", "Finish the scan and analysis in Arbitrage Alert first.")
        if state.phase == "Waiting":
            prompt = "Cancel the wait for PoE 2?"
        else:
            prompt = ("End this session and save the review?\n\nGold, currency and order tracking will stop. "
                      "Unsaved desk edits will be lost. Posted orders stay live. "
                      "PoE 2, OBS and laptop OCR stay open.")
            if any(v.get("separate") for v in getattr(self, "components", {}).values()):
                prompt = ("End the supervised components? Separately started tools will keep running. "
                          "Save edits and check any outstanding orders first.")
            if not self.view:
                prompt += "\n\nDesk status unavailable. Check for unfinished work before ending."
            if self.view.get("pending") or self.view.get("editing"):
                prompt += "\n\nReview the open plan or edits in Arbitrage Alert first."
        if quit_after:
            prompt += "\n\nThe launcher will quit when shutdown finishes."
        if not messagebox.askyesno(windows.TITLE, prompt, parent=self.root, default="no"):
            return
        self.refresh()
        if (self.state.phase != state.phase or self.view.get("capture") or self.view.get("progress")
                or not life.stop_owned(state.token)):
            return self.note("Status changed", "No shutdown requested. Check Session status.")
        self.hide_start = None
        if quit_after:
            self.quitting = state.token
        self.refresh()


    def sheet(self, name):
        if self.dialog:
            self.dismiss()
        if self.root.state() != "normal":
            self.restore()
        top = self.dialog = tk.Toplevel(self.root)
        top.withdraw()
        top.title(name)
        top.transient(self.root)
        top.protocol("WM_DELETE_WINDOW", self.dismiss)
        top.bind("<Escape>", lambda _: self.dismiss())
        dark(top)
        height = 406 if name == "Session status" else 380
        top.geometry(f"715x{height}+{self.root.winfo_rootx()+20}+{self.root.winfo_rooty()+16}")
        body = tk.Frame(top, bg=BG, padx=15, pady=12)
        body.pack(fill="both", expand=True, padx=3, pady=3)
        top.deiconify()
        return body

    def dismiss(self):
        self.dialog.destroy()
        self.dialog = None

    def label(self, parent, text, color=TEXT, bold=False):
        row = tk.Label(parent, text=text, bg=BG, fg=color, justify="left", anchor="w",
                       wraplength=654, font=(self.bold if bold else self.face, -16))
        row.pack(fill="x", pady=3)
        return row

    def link(self, parent, label, fn):
        action(parent, label, partial(self.guard, fn), (self.bold, -16), CYAN).pack(fill="x", pady=2)

    def note(self, name, text):
        body = self.sheet(name)
        self.label(body, text)
        self.link(body, "Back", self.dismiss)

    def text(self, name, report):
        body = self.sheet(name)
        scrollbar = tk.Scrollbar(body)
        scrollbar.pack(side="right", fill="y")
        box = tk.Text(body, bg=BG, fg=TEXT, selectbackground=BAR, relief="flat",
                      font=("Consolas", -14), wrap="word", yscrollcommand=scrollbar.set)
        box.pack(fill="both", expand=True)
        box.insert("1.0", report)
        box.configure(state="disabled")
        scrollbar.configure(command=box.yview)

    def files(self, name, items):
        if not items:
            return self.note(name, "No available reports in this location.")
        body = self.sheet(name)
        self.label(body, "Choose a report and press Enter or double-click to open.", DIM)
        scrollbar = tk.Scrollbar(body)
        scrollbar.pack(side="right", fill="y")
        box = tk.Listbox(body, font=(self.face, -16), bg=BG, fg=TEXT, selectbackground=BAR,
                         selectforeground=CYAN, relief="flat", yscrollcommand=scrollbar.set)
        box.pack(fill="both", expand=True)
        scrollbar.configure(command=box.yview)
        box.insert("end", *(label for label, _ in items))
        box.focus_set()

        def visit(_):
            if box.curselection():
                self.guard(links.open_file, items[box.curselection()[0]][1])

        box.bind("<Return>", visit)
        box.bind("<Double-Button-1>", visit)

    def status(self):
        self.refresh()
        body = self.sheet("Session status")
        self.status_rows = {}
        for name in self.signals:
            row = tk.Frame(body, bg=BG)
            row.pack(fill="x")
            columns = []
            for left, width in ((0, 145), (145, 124), (269, 408)):
                cell = tk.Label(row, text=name, bg=BG, fg=TEXT, anchor="w", font=(self.face, -15))
                cell.place(x=left, y=0, width=width, height=26)
                columns.append(cell)
            row.configure(height=26)
            self.status_rows[name] = columns[1:]
        self.ownership = self.label(body, "", DIM)
        recovery = tk.Frame(body, bg=BG)
        recovery.pack(fill="x")
        self.recover_buttons = {}
        for key, title in (("gold", "Resume recorder"), ("ascan", "Restore ascan"), ("display", "Reopen display")):
            self.recover_buttons[key] = action(recovery, title, partial(self.guard, self.recover, key),
                                               (self.bold, -16), CYAN)
        self.link(body, "Check staged files and OCR", self.preflight)
        self.link(body, "Open session logs", lambda: links.open_file(PROFILE / "live"))
        self.update_status()

    def update_status(self):
        for name, signal in self.signals.items():
            if name == "Recorder" and signal.label == "Stopped" and not self.state.recorder:
                signal = health.last_save(PROFILE) or signal
            label, detail = self.status_rows[name]
            label.configure(text=signal.label, fg=COLOR[signal.level])
            detail.configure(text=signal.detail, fg=DIM)
        self.ownership.configure(text={
            "Separate": "Managed separately. This launcher cannot stop those trackers.",
            "Unknown": "Session ownership unavailable. Check permissions or run python session.py status.",
            "Idle": "Start Playing before or after opening PoE 2.",
            "Waiting": "Waiting for PoE 2. You can cancel this from Session.",
            "Finishing": "Waiting for the recorder and desktop tools to finish saving.",
        }.get(self.state.phase, "Combined session   ·   Faster inventory checks   " + self.current_timing()))
        if self.supervisor_error:
            self.ownership.configure(text=self.supervisor_error)
        separate = [desktop_workers.LABELS[k] for k, row in self.components.items() if row.get("separate")]
        if separate:
            self.ownership.configure(text="Managed separately   ·   " + ", ".join(separate))
        if self.state.phase == "Separate":
            role = next((k for k, v in self.components.items() if v.get("ticket")), None)
            if role:
                self.ownership.configure(text=f"CLI session   ·   When paused, run python session.py recover {role}")
        if self.components.get("gold", {}).get("failed") and not self.components["gold"].get("ticket"):
            self.ownership.configure(text="Recorder recovery not verified. Check the supervisor log first.")
        for key, button in self.recover_buttons.items():
            row = self.components.get(key, {})
            if key == "gold":
                button.configure(text="Start recorder" if row.get("initial") else "Resume recorder")
            if self.state.token and self.state.phase == "Playing" and row.get("ticket"):
                button.pack(side="left", padx=(0, 10))
            else:
                button.pack_forget()

    def recover(self, key):
        state = self.state
        ticket = self.components.get(key, {}).get("ticket")
        if not ticket or not state.token or state.phase != "Playing":
            return
        prompt = {
            "gold": "Resume the original recorder? Missing time will remain unobserved. "
                    "The original session and startup settings will be reused.",
            "display": "Reopen just the gameplay display? Tracking will continue.",
            "ascan": "Restore ascan? Check the OCR queue and any open orders first. "
                     "Missed observations and unsaved edits cannot be restored.",
        }[key]
        if self.components[key].get("initial"):
            prompt = "The recorder could not start. Start tracking now? Earlier play was not observed."
        if not messagebox.askyesno("Restore component", prompt + "\n\nAre you paused and ready now?",
                                   parent=self.dialog, default="no"):
            return
        self.refresh()
        if (self.state.token != state.token or self.state.phase != "Playing"
                or not desktop_workers.request(key, ticket)):
            self.note("Status changed", "No recovery requested. Recheck Session status.")
        else:
            self.recover_buttons[key].pack_forget()
            self.ownership.configure(text="Recovery requested. Verify fresh readings before resuming.")

    def preflight(self):
        self.note("Desktop preflight", "Checking files and OCR. Navigation remains available.")
        def check():
            from ascan import check_live
            shared = get_settings().league_share
            check_live(PROFILE, shared)
            return "Staged files match. " + health.laptop(shared, self.league).detail
        self.background("Desktop preflight", check, partial(self.note, "Desktop preflight"))

    def current_timing(self):
        if self.state.phase == "Idle":
            return "No session"
        if self.state.phase == "Separate" or self.components.get("gold", {}).get("separate"):
            return "Managed separately"
        if self.state.phase == "Playing" and not self.state.recorder:
            return "Recorder unavailable"
        return self.state.pilot or ("Unknown" if self.state.phase == "Playing" else self.state.phase)

    def timing_summary(self):
        value = life.pilot_status(life.environment(self.settings))
        return f"This session    {self.current_timing()}       ·       Next start    {value}"

    def settings_sheet(self):
        body = self.sheet("Settings")
        self.label(body, "During play", GOLD, True)
        self.label(body, "Close hides to the tray. Use Quit there to exit. Separate sessions stay independent.", DIM)
        self.link(body, "After tracking starts     ·     " +
                  ("Hide to tray" if self.settings.get("hide", True) else "Stay open"),
                  lambda: self.change("hide", not self.settings.get("hide", True)))
        self.label(body, "Faster inventory checks", GOLD, True)
        self.label(body, "When PoE has focus, pressing I can prompt an earlier check. The reader still "
                   "verifies the panel. Ordinary passive checks continue if the hint is unavailable.", DIM)
        self.timing_label = self.label(body, self.timing_summary(), TEXT)
        options = tk.Frame(body, bg=BG)
        options.pack(fill="x")
        for option, label in ((None, "Automatic"), (True, "On"), (False, "Off")):
            selected = self.settings.get("pilot") is option
            action(options, ("●   " if selected else "○   ") + label,
                   partial(self.guard, self.change, "pilot", option), (self.bold, -16),
                   GOLD if selected else CYAN).pack(side="left", padx=(0, 16))
        self.label(body, "Automatic follows the environment and defaults to on. Changes apply next session. "
                   "Eligible means the recorder can use hints when conditions permit.", DIM)
        self.link(body, "Keyboard shortcuts", partial(self.open, "Keyboard shortcuts"))
        if self.folder.is_dir():
            self.link(body, "Launcher logs", lambda: links.open_file(self.folder))
        if not self.tray.installed:
            self.link(body, "Quit launcher", self.quit)

    def change(self, key, value):
        updated = dict(self.settings, **{key: value})
        life.save(self.settings_path, updated)
        self.settings = updated
        self.settings_sheet()

    def open(self, label):
        self.guard(self.navigate, label)

    def navigate(self, label):
        if label in links.COLLECTORS:
            return self.collectors.open(label)
        if label in links.GUIDES or label == "Earnings":
            return links.guide(label, PROFILE.name)
        if label in VIEW:
            self.refresh()
            if self.view.get("capture"):
                return self.note(label, "Capture in progress. Leave the exchange in focus.")
            if desktop_views.show(self.view, VIEW[label]):
                return
            if label != "Arbitrage Alert":
                self.note(label, "Opening saved records…")
                return self.background(label, lambda: links.report(label, PROFILE),
                                       partial(self.text, label + "   ·   Saved records"))
            return self.status()
        if label == "Latest review":
            items = links.reviews(PROFILE)
            if items:
                return links.open_file(items[0][1])
            return self.note(label, "No finished session review available in this checkout.")
        if label == "Session history":
            body = self.sheet(label)
            for dest in ("Performance", "Chronicle", "Earnings"):
                self.link(body, dest, partial(self.open, dest))
            items = [(datetime.fromtimestamp(ts).strftime("%b %d, %Y     %H:%M") + "      " + path.stem[:8], path)
                     for ts, path in links.reviews(PROFILE)]
            self.link(body, f"Completed session reviews    ·    {len(items)}",
                      partial(self.files, "Reviews", items))
            return
        if label == "Guides":
            body = self.sheet(label)
            for dest in ("First Maps", "Campaign", "Endgame", "Passive tree", "Atlas progression",
                         "Loot guide", "Pricing", "Upgrade benchmarks"):
                self.link(body, dest, partial(self.open, dest))
            return
        if label == "Run order":
            body = self.sheet(label)
            self.label(body, "Map preparation", GOLD, True)
            self.label(body, "Check your saved plan and the current batch separately. Copy order alone "
                       "doesn’t establish play order.", DIM)
            self.link(body, "First Maps", partial(self.open, "First Maps"))
            self.link(body, "Restock instructions", lambda: self.text(label, links.report(label, PROFILE)))
            self.link(body, "Latest source batch", self.sources)
            self.link(body, "Open map batches", lambda: links.open_file(links.TOOLS / "MapBatch"))
            return
        if label in ("Recordings", "Transcripts"):
            transcripts = label == "Transcripts"
            self.note(label, "Opening the private recording library…")
            def ready(result):
                if transcripts:
                    self.files(label, result)
                else:
                    self.dismiss()
                    links.open_file(result)
            return self.background(label, partial(links.studio, transcripts), ready)
        if label == "Scan settings":
            body = self.sheet(label)
            self.label(body, "Search preferences", GOLD, True)
            self.label(body, "Arbitrage Alert owns startup mode, saved searches, pins and exclusions. "
                       "Choose Edit search there. Ctrl + Shift + F8 is the manual scan shortcut.", DIM)
            self.link(body, "Arbitrage Alert", lambda: (self.dismiss(), self.open("Arbitrage Alert")))
            self.link(body, "Desktop preflight", self.preflight)
            self.link(body, "Scan guide", lambda: self.text("Scan guide",
                      (life.ROOT / "ASCAN.md").read_text(encoding="utf-8")))
            return
        if label == "Gameplay display":
            self.refresh()
            body = self.sheet(label)
            self.label(body, "Teleprompter    ·    " + self.signals[label].label, GOLD, True)
            self.label(body, "Start Playing opens the gameplay panels with the recorder. "
                       "Right-click a panel to change periods, interval length or the time basis.", DIM)
            self.label(body, "Ctrl + Shift + F10      Short or long periods")
            self.label(body, "Ctrl + Shift + F11      Areas or intervals")
            self.label(body, "Click the currency panel to review its source readings.", DIM)
            self.link(body, "Display layout", partial(self.open, "Display layout"))
            self.link(body, "Session status", self.status)
            return
        if label == "Display layout":
            body = self.sheet(label)
            self.label(body, "Your displays", GOLD, True)
            for monitor, _, _ in win32api.EnumDisplayMonitors():
                info = win32api.GetMonitorInfo(monitor)
                x, y, r, b = info["Monitor"]
                self.label(body, f"{info['Device'].split(chr(92))[-1]}      {r-x} × {b-y}     "
                           f"{'Primary' if info['Flags'] & 1 else f'({x}, {y})'}")
            self.label(body, "The game stays on the primary screen. Arbitrage Alert and Wallet estimate "
                       "share the right display. Tracking opens the gameplay panels on the teleprompter.", DIM)
            self.label(body, "Right-click a gameplay panel for its controls. Double-click to reset the layout.", DIM)
            self.link(body, "Session status", self.status)
            self.link(body, "Keyboard shortcuts", partial(self.open, "Keyboard shortcuts"))
            return
        if label == "Keyboard shortcuts":
            return self.text(label,
                "Ctrl + Shift\n\nF5    Balance audit\nF6    Trade configuration file\nF7    Wallet visibility\n"
                "F8    Manual scan or resume\nF9    Twice to close the desk\n"
                "F10   Performance periods\nF11   Area or interval view")
        return {"Start Playing": self.start_or_end, "Session status": self.status, "Settings": self.settings_sheet}[label]()

    def sources(self):
        self.note("Collected sources", "Reading the latest indexed batch…")
        self.background("Collected sources", links.batch_summary, partial(self.text, "Collected sources"))
