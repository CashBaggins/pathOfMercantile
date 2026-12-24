"""Optional discovery draft review inside Edit search. No scan, save or research writes."""
from datetime import datetime
import tkinter as tk
from tkinter import ttk

import market_search as library
import scan_planner as planner
import scan_protocol as protocol
from wallet_panel import BG, HEADER, RULE, MUTED, GOLD, TEXT, TEAL, AMBER


def check_origin(profile, report):
    if "league" in report and protocol.read(profile / "league.json").get("league") != report["league"]:
        raise ValueError("League changed. Request the theme again.")
    if "previous" in report:
        latest = protocol.read(profile / "live" / "last_processed.json", {}).get("last_processed_id", -1)
        if latest != report["previous"]:
            raise ValueError("Another scan finished. Request the theme again.")


def expanded_theme(theme, base, draft):
    if not draft:
        raise ValueError("No new supported markets for this theme.")
    result = library.document(**draft)
    existing = planner.normalize(base["pairs"])
    new = planner.normalize(result["pairs"])
    if not existing <= new or library.preferences(base) != library.preferences(result):
        raise ValueError("Theme changed existing markets or filters. Original search retained.")
    if new == existing:
        raise ValueError("No new markets to add.")
    suffix = " + " + theme.title()
    result["title"] = base["title"][: 96 - len(suffix)] + suffix
    result["reason"] = f"Added {theme} to a copy. Edit any market before using this search."
    return result


def stamp(value):
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%b %d %H:%M")
    except (ValueError, TypeError, OverflowError):
        return "unknown"


def summary(report):
    for notice in report.get("notices", []):
        yield notice
    for name, reason in report.get("skipped", {}).items():
        yield f"{name} · {reason}"
    for row in report.get("research_only", []):
        yield f"{row['name']} · missing {', '.join(row['missing'])}"


class Review(tk.Frame):
    """Preview a prefix, optional crosses and local time estimate before copying it."""

    def __init__(self, parent, provider, theme, base, report, finish):
        super().__init__(parent, bg=BG)
        self.finish = finish
        self.provider, self.theme, self.base, self.report = provider, theme, base, report
        self.steps = report.get("steps", [])
        self.options = []
        font = ("Segoe UI", -14)

        def label(x, y, width, text, color=MUTED):
            w = tk.Label(self, anchor="w", text=text, font=font, bg=BG, fg=color)
            w.place(x=x, y=y, width=width, height=24)
            return w

        def listing(x, width, height, multiple=False):
            w = tk.Listbox(
                self,
                bg=HEADER,
                fg=TEXT,
                selectbackground="#245047",
                font=font,
                exportselection=False,
                selectmode="multiple" if multiple else "browse",
                relief="flat",
                highlightthickness=0,
                activestyle="none",
            )
            bar = ttk.Scrollbar(self, command=w.yview)
            w.config(yscrollcommand=bar.set)
            w.place(x=x, y=96, width=width - 16, height=height)
            bar.place(x=x + width - 16, y=96, width=16, height=height)
            return w

        label(18, 9, 355, theme.title() + "   /   Add to a copy", GOLD)
        self.time = label(380, 9, 403, "", TEAL)
        r = report.get("resources") or {}
        label(
            18,
            36,
            765,
            f"Research through {stamp(report.get('data_through'))}     ·     Prices {stamp(r.get('price_at'))}     ·     Gold {stamp(r.get('gold_at'))}     ·     Local time",
        )
        label(18, 68, 385, "Include through this row     /     Added and total time", TEXT)
        self.materials = listing(18, 385, 158)
        for step in self.steps:
            self.materials.insert(
                "end", f"+{step['extra_seconds']}s    ~{step['estimated_seconds']}s    {step['item']}"
            )
        label(416, 68, 366, "Optional crosses   /   Select any", TEXT)
        self.crosses = listing(416, 366, 158, True)
        self.materials.bind("<<ListboxSelect>>", self.resize)
        self.crosses.bind("<<ListboxSelect>>", self.price)
        notes = list(summary(report))
        self.notes = ttk.Combobox(self, state="readonly", font=font, values=notes)
        self.notes.set(
            f"Coverage and source notes ({len(notes)})" if notes else "No omitted markets reported"
        )
        self.notes.place(x=18, y=267, width=764, height=28)
        self.status = label(18, 313, 481, "Adds the core and required marks. Edit the copy before use.")
        for x, title, call in [(510, "Back", lambda: self.finish(None)), (648, "Edit copy", self.apply)]:
            b = tk.Button(
                self,
                text=title,
                command=call,
                bg=TEAL if x == 648 else RULE,
                fg=BG if x == 648 else TEXT,
                font=font,
                relief="flat",
                cursor="hand2",
            )
            b.place(x=x, y=310, width=134, height=32)
        self.confirm = b
        if self.steps and report.get("draft"):
            self.materials.selection_set("end")
            self.materials.see("end")
            self.resize()
        else:
            self.confirm.config(state="disabled")
            self.status.config(text="No new markets available. Check notes and exclusions.", fg=AMBER)
        self.place(x=0, y=0, relwidth=1, relheight=1)
        self.materials.focus_set()

    def resize(self, _=None):
        if not self.materials.curselection():
            return
        self.count = self.materials.curselection()[0] + 1
        picked = {tuple(self.options[i]) for i in self.crosses.curselection()}
        self.options.clear()
        self.crosses.delete(0, "end")
        scope = self.provider.prefix(self.report, self.count)
        names = {name for pair in scope["pairs"] for name in pair}
        for row in self.report.get("optional_crosses", []):
            pair = row["pair"]
            if set(pair) <= names:
                self.options.append(pair)
                self.crosses.insert("end", " / ".join(map(planner.label, pair)))
                if tuple(pair) in picked:
                    self.crosses.selection_set("end")
        self.price()

    def draft(self):
        extra = [self.options[i] for i in self.crosses.curselection()]
        doc = self.provider.prefix(self.report, self.count, crosses=extra)
        return expanded_theme(self.theme, self.base, doc)

    def price(self, _=None):
        try:
            chosen, marks, pins = planner.draft_pairs(self.draft())
            pairs = chosen | marks
            seconds = planner.estimate(planner.ordered_groups(pairs, pins))
            self.time.config(
                text=f"{len(pairs)} markets   ·   ~{seconds}s total   ·   {len(self.crosses.curselection())} extra crosses"
            )
            self.confirm.config(state="normal")
        except ValueError as exc:
            self.time.config(text=str(exc))
            self.confirm.config(state="disabled")

    def apply(self):
        self.finish(self.draft())
