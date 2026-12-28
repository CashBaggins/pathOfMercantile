"""Desktop presentation for Market Intelligence's read-only sequence proposals."""
from datetime import datetime
import time
import tkinter as tk
from tkinter import ttk

import desk_sequence as seq
import desk_searches
from desk_pages import duration
import market_search as search
import scan_planner as planner
from wallet_panel import AMBER, BG, BOLD, GOLD, HEADER, MUTED, RULE, SERIF, TEAL, TEXT

selected_title = seq.selected_title


def local(stamp):
    if not stamp:
        return "unknown"
    return datetime.fromisoformat(stamp).astimezone().strftime("%b %d %H:%M")


def sources(report):
    cutoff = report["data_through"]
    if not cutoff:
        return "Hourly feed unavailable"
    missed = len(report["missing_hours"])
    return ("Partial hours" if missed else "Through") + " " + local(cutoff)


def counts(row):
    return f"{len(row['added'])} added  ·  {len(row['removed'])} removed"


def primary(feed):
    report = feed.report or {}
    pooled = report.get("pooled")
    if pooled and feed.automatic and pooled["draft"] == feed.automatic[1]:
        return pooled
    return next(iter(report.get("recommendations", ())), None)


def label(feed):
    row = primary(feed)
    if not row:
        return "Next search"
    title = "Next · " + seq.name(row)
    return title if len(title) <= 16 else title[:15] + "…"


def action(feed, key):
    return ("sequence", key, feed.revision, id(feed.report))


def library(p, d):
    shelf = d.shelf
    recent = shelf.tab == "Recent"
    p.text(26, 25, "Discovery searches", 23, GOLD, SERIF)
    p.button(349, 9, 128, "Recent", ("library", "Recent"), recent)
    p.button(485, 9, 138, "Favorites", ("library", "Favorites"), not recent)
    p.button(671, 9, 103, "Back", ("library", "back"))
    p.text(26, 63, "Reopen the full request, including any missed markets. Prices are never reused."
           if recent else "Saved in Edit search. Choosing a favorite restores its pins and exclusions.", 15, MUTED)
    p.rule(82)
    p.line(99, [(30, 82, "SCAN" if recent else ""), (115, 270, "SEARCH"), (-462, 77, "MARKETS"),
                (492, 194, "HISTORY" if recent else "PINS")])
    page = desk_searches.PAGE
    start = shelf.offset
    for i, row in enumerate(shelf.rows[start:start+page]):
        y = 134 + i * 38
        p.row(y, i, ("library", "stage", shelf, row), h=36)
        status = row.coverage if recent else str(len(row.doc["pinned"]))
        color = TEAL if status.endswith("verified") and not status.startswith("Partial") else AMBER if recent else TEXT
        p.line(y, [(30, 72, str(row.scan) if recent else "Saved", MUTED, 15),
                   (115, 259, row.doc["title"], TEXT, 16), (-462, 72, str(row.count), TEXT, 16),
                   (492, 190, status, color, 14), (-769, 78, "Select", GOLD, 15)])
    if not shelf.rows:
        p.text(26, 169, "No local discovery plans yet." if recent else "Save a search in Edit search to see it here.",
               17, TEXT)
    p.rule(309)
    p.text(26, 335, shelf.error or d.block or "Select a search to review it before scanning.", 15,
           AMBER if shelf.error or d.block else MUTED, BOLD, limit=487)
    if len(shelf.rows) > page:
        p.text(589, 335, f"{start+1}–{min(start+page,len(shelf.rows))}", 14, MUTED, right=True)
        p.button(604, 319, 85, "Previous", ("library", "page", shelf, start-page) if start else None)
        p.button(697, 319, 77, "Next", ("library", "page", shelf, start+page) if start+page < len(shelf.rows) else None)


def recall_label(d):
    row = d.recalled
    if not row or not d.discovery_selected:
        return ""
    if row.scan is None:
        return "Favorite   ·   " + row.doc["title"]
    return f"Scan {row.scan}   ·   {row.coverage}   ·   All {row.count} markets selected"


def unstaged(p, d):
    """A locally selected draft may predate the first coherent scan baseline."""
    feed = d.sequence
    if d.waiting_recheck:
        p.text(26, 102, "Waiting for the previous result", 21, GOLD, SERIF)
        p.text(26, 132, "You can choose a new discovery here. Trade history stays available.", 16, TEXT)
    elif d.draft and d.choice is None:
        pairs, marks, pins = planner.draft_pairs(d.draft)
        groups = planner.ordered_groups(pairs | marks, pins)
        caption = f"{len(pairs | marks)} markets   ·   ~{duration(planner.estimate(groups))}"
        p.text(26, 102, recall_label(d) or "SELECTED SEARCH", 14, TEAL, BOLD)
        p.text(26, 132, caption, 18, TEXT, BOLD)
    else:
        p.text(26, 102, "Choose a discovery search", 22, GOLD, SERIF)
        p.text(26, 132, "Recent opens local discovery plans. Favorites are your saved searches.", 16, TEXT)
    p.button(26, 166, 147, "Recent", ("library", "Recent"), True)
    p.button(181, 166, 147, "Favorites", ("library", "Favorites"))
    p.button(336, 166, 147, "Edit search", "markets")
    p.text(774, 182, "Startup   ·   " + feed.mode, 14, MUTED, right=True, limit=265)
    strip(p, d, local_buttons=False)


def coverage(p, pairs):
    """A complete hub search is easier to read by material than by repeating three lists."""
    books = planner.normalize(pairs)
    hubs = set(planner.ANCHORS)
    materials = sorted(set().union(*books) - hubs)
    if not materials or any(set(pair).isdisjoint(hubs) for pair in books):
        return False
    complete = all(planner.book(h, m) in books for h in hubs for m in materials)
    if not all(
        planner.book(a, b) in books
        for a, b in ((planner.DIV, planner.EX), (planner.DIV, planner.CHAOS), (planner.CHAOS, planner.EX))
    ):
        return False
    caption = ("DIV / EX / CHAOS   ·   CORE AND EACH MATERIAL AGAINST ALL THREE" if complete else
               "DIV / EX / CHAOS   ·   ALL THREE UNLESS MARKED")
    p.text(26, 113, caption, 12, MUTED, BOLD)
    p.text(774, 113, f"{len(materials)} MATERIALS", 12, MUTED, BOLD, right=True)
    p.rule(125)
    cells = (
        materials if len(materials) <= 12 else materials[:11] + [f"{len(materials)-11} more in Edit search"]
    )
    for i, item in enumerate(cells):
        if not complete and item in materials:
            sides = [label for h, label in ((planner.DIV, "Div"), (planner.EX, "Ex"), (planner.CHAOS, "Chaos"))
                     if planner.book(h, item) in books]
            if len(sides) < 3:
                item += "  ·  " + "/".join(sides)
        p.text(26 + 252 * (i % 3), 138 + 22 * (i // 3), item, 15, TEXT, BOLD, limit=240)
    return True


def research_status(feed):
    if feed.link:
        if feed.link == "Waiting for coherent result":
            return "Waiting for matching scan files"
        if feed.link == "Checking shared files":
            return "Checking the laptop connection"
        return "Suggestions paused   ·   Check the laptop share"
    if feed.error:
        return "Suggestions unavailable"
    if feed.running and feed.started is not None:
        if time.monotonic() - feed.started >= seq.SLOW_AFTER:
            return "Suggestions delayed"
        return "Preparing suggestions…"
    return "Waiting for current scan data"


def strip(p, d, *, local_buttons=True):
    """Leave the selected plan and manual shortcut in the header."""
    feed = d.sequence
    r = feed.report
    row = primary(feed)
    p.rule(220)
    same = bool(row and d.draft and d.draft == row["draft"] and not d.source)
    p.text(26, 239, "WHY THIS SEARCH" if same else "SUGGESTION" if row else "RESEARCH", 12, MUTED, BOLD)
    if row:
        try:
            _, n, t = seq.checked(row["draft"], d)
        except ValueError:
            row = r = None
    if row:
        p.text(150, 239, seq.name(row), 20, GOLD, SERIF, limit=200)
        p.text(362, 239, f"{n} markets   ·   ~{duration(t)}", 15, TEXT, BOLD, limit=178)
        p.text(
            774,
            239,
            sources(r),
            14,
            AMBER if not r["data_through"] or r["missing_hours"] else MUTED,
            right=True,
            limit=220,
        )
        p.text(26, 265, seq.brief(row), 16, TEXT, BOLD, limit=748)
        flags = row.get("pressure")
        why = "Adaptive   ·   " + counts(row) + " vs " + r["editor"]["title"]
        if flags:
            why += "    ·    Check budget for " + ", ".join(map(planner.label, flags))
        p.text(26, 289, why, 14, AMBER if flags else MUTED, limit=748)
    else:
        state = "No eligible new search" if r else research_status(feed)
        p.text(150, 239, state, 17, GOLD, BOLD, limit=585)
        help_text = ("Choose or edit locally. Scanning needs a current connection." if feed.link else
                     feed.note or "You can use a local search without waiting for suggestions.")
        p.text(26, 269, help_text, 15, TEXT)

    def button(x, w, title, key, available=True, active=False):
        p.button(x, 313, w, title, action(feed, key) if available else None, active)

    repeat = (r or {}).get("repeat")
    if local_buttons:
        p.button(26, 313, 90, "Recent", ("library", "Recent"))
        p.button(124, 313, 98, "Favorites", ("library", "Favorites"))
    if not r:
        if feed.last and (not d.request or planner.discovery(d.request)):
            button(230, 150, f"Load scan {feed.last['scan']}", "local")
        if not feed.running and not feed.link:
            button(420, 163, "Retry research", "retry")
        return
    x = 230 if local_buttons else 26
    if same and seq.broad(r) and seq.broad(r) is not row:
        button(x, 116, "View Broad", "broad")
    else:
        button(
            x, 116, "Selected" if same else "Use search", "use", row and not same, bool(row and not same)
        )
    button(x+124, 66, "Edit", "edit", row)
    button(428, 105, "Repeat last", "repeat", repeat)
    button(541, 110, "Add to last" if repeat else "Add markets", "add")
    button(659, 115, "Alternatives", "open")


def pair_list(pairs):
    return "\n".join("  /  ".join(map(planner.label, p)) for p in sorted(pairs))


def audit(report):
    r = report["resources"]
    gold = r.get("gold")
    capital = r.get("capital")
    yield f"Calculated {local(report['generated'])} local  ·  {sources(report)}"
    yield ("Gold unknown" if gold is None else f"Gold {gold:,}") + "  ·  Read " + local(r.get("gold_at"))
    yield (
        ("Capital unknown" if capital is None else f"Capital {capital:.3f} Div")
        + "  ·  Prices "
        + local(r.get("price_at"))
    )
    if r.get("scan") is not None:
        yield f"Wallet valuation includes scan {r['scan']}"
    if r.get("unpriced"):
        yield "Unpriced  ·  " + ", ".join(r["unpriced"])
    for item in report.get("missing_hours", ()):
        yield "Missing hour  ·  " + local(item)
    yield from report.get("notices", ())
    yield from report.get("skipped", ())
    for item in report.get("unavailable", ()):
        yield "Unavailable or excluded  ·  " + item


def options(report, group):
    if group == "Searches":
        return seq.choices(report)
    return report["additions" if group == "Materials" else "markets"]


def diagnostics(card):
    """Keep the provider's evidence below the draft, changes and warnings."""
    def display(value):
        if value is None:
            return "—"
        if isinstance(value, bool):
            return "yes" if value else "no"
        if isinstance(value, (list, tuple)):
            return ", ".join(map(display, value)) or "—"
        if isinstance(value, dict):
            return "  ·  ".join(f"{k} {display(v)}" for k, v in value.items())
        return str(value)

    def fields(record):
        for key, value in record.items():
            if key != "anchors":
                yield key.replace("_", " ").capitalize() + "   " + display(value)

    best = card["comparison"]
    for comparison in ([best] if best else []) + [c for c in card["comparisons"] if c != best]:
        title = "Leading" if comparison == best else "Other"
        yield title + " comparison  ·  " + " / ".join(comparison["anchors"])
        yield from fields(comparison)
    yield "Prior outcomes"
    yield from fields(card["policy_history"])


def detail(report, rows, doc):
    if rows and "draft" in rows[0]:
        row = rows[0]
        if row is seq.broad(report):
            yield "Broad combines the leading searches and any exploration with shared books counted once."
        if row.get("role") == "exploration":
            yield "Exploratory search  ·  Check fresh books before considering a route."
        if row.get("omitted"):
            yield "Omitted comparisons  ·  " + pair_list(row["omitted"])
        yield doc["reason"] or "Repeat the accepted discovery using fresh books."
        pressure = row.get("pressure", [])
    else:
        pressure = []
        for row in rows:
            pressure.extend(row.get("pressure", []))
            if "item" in row:
                card = report["materials"][row["item"]]
                if card["check_capital"] or card["check_gold"]:
                    pressure.append(row["item"])
            label = row.get("item") or pair_list([row["pair"]])
            yield f"{label}   ·   +{row['extra_seconds']}s alone"
            if "item" in row:
                hours = card["overlap"]
                if hours is not None:
                    yield f"Qualifying hours {hours}   ·   Prior scans {card['history']['tested']}"
            elif row.get("read"):
                age = row["read"]["age_s"]
                yield (
                    "No previous observation"
                    if age is None
                    else f"Last read {duration(age)} before calculation"
                )
    if pressure:
        yield "Check gold or capital  ·  " + ", ".join(dict.fromkeys(pressure))
    old = set()
    if report["editor"]["pairs"]:
        original, required, _ = planner.draft_pairs(report["editor"])
        old = original | required
    chosen, marks, _ = planner.draft_pairs(doc)
    new = chosen | marks
    for title, delta in (("Added", new - old), ("Removed", old - new), ("Retained", old & new)):
        if delta:
            yield f"\n{title} ({len(delta)})\n" + pair_list(delta)
    yield "\nResearch evidence"
    yield from audit(report)
    for name in sorted(set().union(*new) & report.get("materials", {}).keys()):
        card = report["materials"][name]
        if "policy_history" in card:
            yield f"\n{name}  ·  Adaptive evidence"
            yield from diagnostics(card)


class Review(tk.Frame):
    """The same comparison and startup controls from the desk and the draft editor."""

    def __init__(self, parent, d, finish, *, add=False, editing=False):
        super().__init__(parent, bg=BG)
        self.d, self.feed, self.finish = d, d.sequence, finish
        self.report = None
        self.group = "Materials" if add else "Searches"
        self.doc = None
        self.editing = editing
        font = ("Segoe UI", -14)

        def label(x, y, width, text, color=MUTED):
            w = tk.Label(self, text=text, anchor="w", bg=BG, fg=color, font=font)
            w.place(x=x, y=y, width=width, height=25)
            return w

        def button(x, y, width, text, call, active=False):
            w = tk.Button(
                self,
                text=text,
                bg=TEAL if active else RULE,
                fg=BG if active else TEXT,
                command=call,
                cursor="hand2",
                relief="flat",
                font=("Segoe UI", -14, "bold"),
                bd=0,
            )
            w.place(x=x, y=y, width=width, height=29)
            return w

        label(16, 8, 220, "Discovery choices", GOLD).config(font=("Georgia", -19))
        label(272, 9, 60, "Startup")
        try:
            saved = ["Saved / " + k for k in search.Library(self.feed.profile).load()]
        except (ValueError, OSError):
            saved = []
        self.mode = ttk.Combobox(self, state="readonly", font=font, values=[*seq.MODES, *saved])
        self.mode.set(self.feed.mode)
        self.mode.place(x=340, y=8, width=305, height=29)
        button(654, 8, 130, "Save startup", self.save)
        self.tabs = {}
        for i, title in enumerate(("Searches", "Materials", "Markets")):
            self.tabs[title] = button(16 + i * 117, 48, 111, title, lambda t=title: self.tab(t))
        self.totals = label(378, 50, 406, "", TEAL)
        self.list = tk.Listbox(
            self,
            bg=HEADER,
            fg=TEXT,
            relief="flat",
            font=font,
            exportselection=False,
            selectbackground="#235047",
            highlightthickness=0,
            activestyle="none",
        )
        self.description = tk.Text(
            self,
            bg=HEADER,
            fg=TEXT,
            relief="flat",
            font=font,
            wrap="word",
            padx=8,
            pady=4,
            highlightthickness=0,
            state="disabled",
        )
        for obj, x, w in [(self.list, 16, 345), (self.description, 378, 406)]:
            bar = ttk.Scrollbar(self, command=obj.yview)
            obj.config(yscrollcommand=bar.set)
            obj.place(x=x, y=85, width=w - 16, height=178)
            bar.place(x=x + w - 16, y=85, width=16, height=178)
        self.list.bind("<<ListboxSelect>>", self.select)
        self.status = label(16, 269, 768, "")
        self.status.config(wraplength=764, justify="left")
        self.status.place_configure(height=44)
        button(16, 320, 85, "Back", lambda: self.finish(None, False))
        button(110, 320, 108, "Refresh", self.refresh)
        if not editing:
            self.edit = button(523, 320, 110, "Edit copy", lambda: self.accept(True))
        self.apply = button(
            642, 320, 142, "Load draft" if editing else "Use search", lambda: self.accept(False), True
        )
        self.place(x=0, y=0, relwidth=1, relheight=1)
        self.follow = True
        self.sync()

    def save(self):
        try:
            self.feed.save_mode(self.mode.get())
            self.status.config(text="Saved for next startup  ·  " + self.feed.mode, fg=TEAL)
        except (ValueError, OSError, KeyError) as e:
            self.status.config(text=str(e), fg=AMBER)

    def refresh(self):
        if (self.follow or not self.feed.report) and not self.feed.running:
            self.feed.invalidate()
        self.report = None
        self.follow = True
        self.sync()

    def sync(self):
        if self.report is not None and self.report is not self.feed.report:
            # Preserve the user's rows and selection as a read-only snapshot.
            # Never retarget an old action to a newer recommendation.
            self.follow = False
        if not self.follow:
            self.apply.config(state="disabled")
            if not self.editing:
                self.edit.config(state="disabled")
            self.status.config(text="Previous suggestions · Review only. Refresh for current choices.", fg=AMBER)
            return
        if self.report is None:
            self.report = self.feed.report
            self.tab(self.group)

    def tab(self, group):
        self.group = group
        for key, button in self.tabs.items():
            button.config(fg=GOLD if key == group else TEXT)
        self.list.delete(0, "end")
        self.list.config(selectmode="browse" if group == "Searches" else "multiple")
        self.rows = options(self.report, group) if self.report else []
        for row in self.rows:
            if group == "Searches":
                _, count, t = seq.checked(row["draft"], self.d)
                title = seq.name(row)
                if row is self.report.get("related"):
                    title = "Follow-up  ·  " + title
                elif row is self.report.get("exploration"):
                    title = "Explore  ·  " + ", ".join(row["items"])
                summary = f"{count}  ·  {duration(t)}"
            else:
                title = row.get("item") or pair_list([row["pair"]])
                if row.get("role") in ("watch", "exploration"):
                    title += "  ·  " + ("Watch" if row["role"] == "watch" else "Explore")
                summary = f"+{row['extra_seconds']}s"
            self.list.insert("end", f"{summary}    {title}")
        if self.rows:
            self.list.selection_set(0)
        self.select()

    def show_broad(self):
        if self.report and (row := seq.broad(self.report)):
            index = self.rows.index(row)
            self.list.selection_clear(0, "end")
            self.list.selection_set(index)
            self.list.see(index)
            self.select()

    def select(self, _=None):
        self.apply.config(state="disabled")
        if not self.editing:
            self.edit.config(state="disabled")
        self.totals.config(text="")
        lines = []
        note = ""
        if not self.report:
            note = research_status(self.feed) + ". Back returns to local searches."
        else:
            rows = [self.rows[i] for i in self.list.curselection()]
            if not rows:
                note = "Choose one or more additions." if self.rows else "No eligible suggestions here."
                lines = list(audit(self.report))
            else:
                try:
                    draft = rows[0]["draft"] if self.group == "Searches" else seq.extend(self.report, rows)
                    self.doc, n, t = seq.checked(draft, self.d)
                    self.totals.config(
                        text=f"{n} markets   ·   ~{duration(t)}   ·   vs {self.report['editor']['title']}"
                    )
                    lines = list(detail(self.report, rows, self.doc))
                    note = (
                        sources(self.report)
                        + "   ·   "
                        + (
                            "Combine additions. The total includes required markets."
                            if self.group != "Searches"
                            else "Scroll for market changes and research details."
                        )
                    )
                    if self.report.get("notices") or self.report["missing_hours"]:
                        note += "  ·  Check gaps below the list of markets."
                    review = self.report.get("review")
                    if review and review["scan"] == self.d.previous and self.d.ideas:
                        note += f"  ·  Back to scan {self.d.previous} candidates."
                    if self.follow:
                        self.apply.config(state="normal")
                    else:
                        note = "Previous suggestions · Review only. Refresh for current choices."
                    if self.follow and not self.editing:
                        self.edit.config(state="normal")
                except (KeyError, ValueError, TypeError, ImportError) as exc:
                    note = str(exc)
        self.description.config(state="normal")
        self.description.delete("1.0", "end")
        self.description.insert("end", "\n".join(lines))
        self.description.config(state="disabled")
        self.status.config(text=note, fg=AMBER if self.feed.error else MUTED)

    def accept(self, edit):
        if not self.follow:
            return
        try:
            self.feed.require(self.d, self.report)
            self.d.refresh_coverage()
            doc = seq.checked(self.doc, self.d)[0]
            self.finish(doc, edit)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.status.config(text=str(exc), fg=AMBER)
