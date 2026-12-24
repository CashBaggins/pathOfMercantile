"""In-place Markets view for the desktop alert. All edits remain drafts until Use."""
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import ttk

import theme_review
import market_search as library
import scan_planner as planner
import scan_protocol as protocol
from wallet_panel import BG, HEADER, RULE, MUTED, GOLD, TEXT, TEAL, AMBER, BLUE


class Editor(tk.Frame):
    def __init__(self, parent, desk, profile, shared, close):
        super().__init__(parent, bg=BG)
        self.desk, self.profile, self.close = desk, profile, close
        self.library = library.Library(profile)
        self.docs, self.saved, self.items = {}, {}, []
        self.answers = Queue()
        self.busy = set()
        desk.refresh_coverage()
        self.catalog = desk.selectors | desk.fees | set(desk.wallet)
        try:
            for entries in protocol.read(planner.ROOT / "currency_extras.json").values():
                if isinstance(entries, dict):
                    self.catalog.update(entries)
        except (OSError, ValueError):
            pass  # Local selectors and fee names are sufficient to edit.
        self.first = self.second = None
        self.opened = None

        def button(x, y, w, text, command, accent=False):
            b = tk.Button(
                self,
                text=text,
                command=command,
                bg=TEAL if accent else RULE,
                fg=BG if accent else TEXT,
                activebackground=GOLD,
                activeforeground=BG,
                cursor="hand2",
                relief="flat",
                borderwidth=0,
                font=("Segoe UI", -14, "bold"),
            )
            b.place(x=x, y=y, width=w, height=28)
            return b

        def label(x, y, width, text="", color=MUTED):
            widget = tk.Label(self, anchor="w", bg=BG, fg=color, text=text, font=("Segoe UI", -14))
            widget.place(x=x, y=y, width=width, height=22)
            return widget

        def entry(x, y, width):
            e = tk.Entry(
                self,
                bg=HEADER,
                fg=TEXT,
                insertbackground=TEXT,
                relief="flat",
                font=("Segoe UI", -15),
                highlightthickness=1,
                highlightbackground=RULE,
            )
            e.place(x=x, y=y, width=width, height=28)
            return e

        def listing(x, y, width, h):
            box = tk.Listbox(
                self,
                relief="flat",
                bg=HEADER,
                fg=TEXT,
                exportselection=False,
                activestyle="none",
                selectbackground="#245047",
                selectforeground=TEXT,
                font=("Segoe UI", -14),
                highlightthickness=0,
            )
            scroll = ttk.Scrollbar(self, orient="vertical", command=box.yview)
            box.configure(yscrollcommand=scroll.set)
            box.place(x=x, y=y, width=width - 16, height=h)
            scroll.place(x=x + width - 16, y=y, width=16, height=h)
            return box

        self.menu = ttk.Combobox(self, state="readonly", font=("Segoe UI", -14), height=14)
        self.menu.place(x=14, y=9, width=322, height=28)
        self.menu.bind("<<ComboboxSelected>>", self.open_doc)
        button(343, 9, 65, "New", lambda: self.load(library.document("Untitled", [])))
        button(415, 9, 66, "Clone", self.clone)
        button(488, 9, 161, "Refresh suggestions", self.ideas)
        self.themes = ttk.Combobox(self, state="disabled", font=("Segoe UI", -14))
        self.themes.set("Add theme")
        self.themes.place(x=656, y=9, width=129, height=28)
        self.themes.bind("<<ComboboxSelected>>", self.expand)
        self.name = entry(14, 45, 322)
        button(343, 45, 138, "Save / rename", self.save)
        self.time = label(488, 48, 301, color=TEAL)
        self.query = entry(14, 84, 268)
        self.query.bind("<KeyRelease>", lambda _: self.currencies())
        self.query.bind("<Return>", lambda _: self.pick())
        self.names = listing(14, 116, 268, 133)
        self.names.bind("<Double-Button-1>", lambda _: self.pick())
        self.names.bind("<Return>", lambda _: self.pick())
        self.names.bind("<<ListboxSelect>>", self.explain)
        button(14, 254, 83, "Set A", lambda: self.pick("a"))
        button(103, 254, 83, "Set B", lambda: self.pick("b"))
        button(192, 254, 90, "Clear", self.clear)
        self.pair = label(295, 84, 492, color=BLUE)
        self.books = listing(295, 110, 490, 139)
        self.books.bind("<<ListboxSelect>>", self.select)
        for x,w,title,op in ((295,63,"Add","add"),(364,85,"Remove","remove"),(455,115,"Swap A ↔ B","swap"),
                             (576,96,"Pin pair","pin"),(678,107,"Exclude pair","exclude")):
            button(x,254,w,title,lambda op=op:self.change(op))
        button(14,287,77,"Pin A",lambda:self.asset("pin"))
        button(97,287,89,"Exclude A",lambda:self.asset("exclude"))
        self.restore = button(192,287,90,"Restore",lambda:self.asset("reset"))
        self.note = label(295, 290, 490)
        self.info = label(14, 316, 537, color=GOLD)
        self.info.place_configure(height=48)
        self.info.config(wraplength=530, justify="left")
        button(561, 318, 87, "Cancel", lambda: close(None))
        self.apply = button(655, 318, 130, "Use search", self.use, True)
        for value, n in planner.OPTIONS.items():
            self.docs[value] = library.document(value, planner.CROSSES[:n])
        if desk.baseline:
            self.docs["Shared checklist"] = library.document("Shared", protocol.pairs(desk.baseline))
        self.reload_saved()
        self.previous = library.history(profile)
        self.append("History", self.previous)
        self.append("Rotate", library.rotations(desk.supported, self.previous))
        self.load(desk.draft or library.document("Discovery", desk.crosses))
        self.background("Themes", self.provider)
        self.background("History", lambda: library.history(profile, shared))
        self.after(140, self.check)
        self.query.focus_set()

    def reload_saved(self):
        try:
            self.saved = self.library.load()
            self.append("Saved", list(self.saved.values()))
        except (OSError, ValueError) as exc:
            self.info.config(text=str(exc))

    @staticmethod
    def provider():
        import market_themes
        return market_themes

    def expand(self, _):
        theme = self.themes.get()
        self.themes.set("Loading…")
        self.themes.config(state="disabled")
        profile = self.profile
        try:
            base = self.document()
        except ValueError as exc:
            self.theme_done(str(exc))
            return
        self.info.config(text="Checking theme coverage and timing…")
        provider = self.theme_provider
        self.background("Expansion", lambda: (theme, base, provider.suggest([theme], profile=profile, base=base)))

    def check_theme(self, base, report):
        if self.document() != base:
            raise ValueError("Draft changed. Add the theme again to keep these edits.")
        theme_review.check_origin(self.profile, report)

    def accept_theme(self, base, report, doc):
        self.review.destroy()
        self.theme_done(None)
        self.info.config(text="Original search retained")
        if doc is not None:
            try:
                self.check_theme(base, report)
                self.desk.refresh_coverage()
                self.catalog.update(self.desk.selectors | self.desk.fees)
                self.load(doc)
            except (OSError, ValueError) as exc:
                self.info.config(text=str(exc))

    def theme_done(self, error):
        self.themes.config(state="readonly")
        self.themes.set("Add theme")
        if error:
            self.info.config(text=error)

    def append(self, group, docs):
        prefix = group + "  /  "
        self.docs = {k: v for k, v in self.docs.items() if not k.startswith(prefix)}
        for d in docs:
            self.docs[prefix + d["title"]] = d
        self.menu.config(values=sorted(self.docs,key=lambda k: not k.startswith("Ideas  /")))
        self.menu.set("Search list · Suggestions, presets and history")

    def background(self, group, fn):
        if group in self.busy:
            return
        self.busy.add(group)

        def run():
            try:
                self.answers.put((group, fn(), None))
            except Exception as exc:
                self.answers.put((group, [], str(exc)))

        Thread(target=run, daemon=True).start()

    def check(self):
        try:
            group, docs, error = self.answers.get_nowait()
        except Empty:
            pass
        else:
            self.busy.discard(group)
            if group in ("Themes", "Expansion"):
                if group == "Themes":
                    if error or not getattr(docs, "THEMES", ()):
                        self.themes.set("Themes offline")
                    else:
                        self.theme_provider = docs
                        self.themes.config(values=list(docs.THEMES), state="readonly")
                else:
                    if not error:
                        theme, base, report = docs
                        try:
                            self.check_theme(base, report)
                            self.review = theme_review.Review(
                                self, self.theme_provider, theme, base, report,
                                lambda doc: self.accept_theme(base, report, doc),
                            )
                        except (OSError, TypeError, KeyError, ValueError) as exc:
                            error = str(exc)
                    if error:
                        self.theme_done(error)
                self.after(180, self.check)
                return
            notice = ""
            if group == "Ideas" and not error:
                docs, notice, prefs, rotations = docs
                if prefs != self.preferences():
                    self.info.config(text="Filters changed · Refresh suggestions")
                    self.after(180, self.check)
                    return
                if rotations:
                    self.append("Rotate", rotations)
            if not error:
                self.append(group, docs)
            if group == "Ideas":
                msg = ("Research offline · Rotations and manual editing available" if error else
                       "Choose a suggestion from the search list above" if docs else "No new suggestions")
                self.info.config(text=msg + (" · " + notice if notice else ""))
        self.after(180, self.check)

    def ideas(self):
        self.append("Ideas", [])
        profile = self.profile
        prefs = self.preferences()
        supported, previous = self.desk.supported, self.previous

        def research():
            import market_discovery

            report = market_discovery.suggest(profile=profile, include_rotation=True, **prefs)
            notice = " · ".join(report.get("notices", []))
            from datetime import datetime

            observed = report.get("data_through")
            stamp = (
                datetime.fromisoformat(observed).astimezone().strftime("%b %d %H:%M")
                if observed
                else "No hourly feed"
            )
            docs = [library.from_suggestion(s) for s in report["suggestions"]]
            for doc in docs:
                doc["reason"] = stamp + " · " + doc["reason"]
            return docs, notice, prefs, library.rotations(supported, previous, report.get("rotation", ()))

        self.info.config(text="Checking market research…")
        self.background("Ideas", research)

    def open_doc(self, _):
        key = self.menu.get()
        if key in self.docs:
            doc = self.docs[key]
            if key.startswith(("Ideas  /", "Rotate  /")):
                return self.offer(doc)
            self.load(doc, doc if key.startswith("Saved  /  ") else None)

    def preferences(self):
        return dict(
            pin_pairs=sorted(self.pins), excluded=sorted(self.excluded), exclude_pairs=sorted(self.blocked)
        )

    def offer(self, doc):
        try:
            adjusted = library.adapt(doc, self.preferences())
            if not adjusted["pairs"] or not (
                planner.normalize(doc["pairs"]) & planner.normalize(adjusted["pairs"])
            ):
                raise ValueError("Filters exclude this idea.")
            self.load(adjusted)
        except ValueError as exc:
            self.info.config(text=str(exc))

    def asset(self, op):
        if op == "reset":
            self.excluded.clear()
            self.blocked.clear()
        elif not self.first:
            self.info.config(text="Set A first")
            return
        elif op == "pin":
            pairs = {p for p in self.chosen if self.first in p} or {
                planner.book(a, self.first) for a in planner.ANCHORS[:2] if a != self.first
            }
            if pairs <= self.pins:
                self.pins -= pairs
            else:
                try:
                    library.document(
                        "Draft", self.chosen | pairs, excluded=self.excluded, exclude_pairs=self.blocked
                    )
                except ValueError as exc:
                    self.info.config(text=str(exc))
                    return
                self.chosen.update(pairs)
                self.pins.update(pairs)
        else:
            self.excluded.add(self.first)
            self.chosen = {p for p in self.chosen if self.first not in p and self.first != planner.DIV}
            self.pins &= self.chosen
        self.redraw()
        self.filters()

    def filters(self):
        values = sorted(self.excluded) + [" / ".join(map(planner.label, p)) for p in sorted(self.blocked)]
        self.info.config(
            text=("Excluded · " + ", ".join(values))
            if values
            else "Pins carry into Ideas and rotations. Restore clears exclusions."
        )

    def load(self, doc, opened=None):
        self.opened = opened
        self.reason = doc.get("reason", "")
        self.name.delete(0, tk.END)
        self.name.insert(0, doc["title"])
        self.chosen, self.pins = planner.normalize(doc["pairs"]), planner.normalize(doc["pinned"])
        self.excluded = set(doc.get("excluded", ()))
        self.blocked = planner.normalize(doc.get("exclude_pairs", ()))
        self.catalog.update(c for p in self.chosen for c in p)
        self.clear()
        self.redraw()
        self.info.config(text=self.reason or "Search any currency · Double-click two names or set A and B")
        if (self.excluded or self.blocked) and not self.reason:
            self.filters()

    def document(self):
        return library.document(self.name.get(), self.chosen, self.pins, self.reason,self.excluded,self.blocked)

    def clone(self):
        self.opened = None
        self.name.insert(tk.END, " copy")
        self.name.selection_range(0, tk.END)
        self.name.focus_set()
        self.info.config(text="Independent copy · Save under a new name")

    def save(self):
        try:
            self.opened = self.library.save(self.document(), self.opened)
            self.reload_saved()
            self.info.config(text="Saved locally · Use search to prepare discovery")
        except (OSError, ValueError) as exc:
            self.info.config(text=str(exc))

    def clear(self):
        self.first = self.second = None
        self.query.delete(0, tk.END)
        self.currencies()
        self.show_pair()

    def currencies(self):
        words = self.query.get().casefold().split()
        self.choices = sorted(
            (n for n in self.catalog if all(w in n.casefold() for w in words)),
            key=lambda n: (n not in self.desk.supported, n),
        )
        self.names.delete(0, tk.END)
        for i, name in enumerate(self.choices):
            self.names.insert(tk.END, name)
            if name not in self.desk.supported:
                self.names.itemconfig(i, foreground=AMBER)

    def explain(self, _):
        if self.names.curselection():
            name = self.choices[self.names.curselection()[0]]
            msg = next(library.issues([(name,)], self.desk.selectors, self.desk.fees), None)
            self.info.config(text=msg or f"{name}   ·   Owned {self.desk.wallet.get(name,0):,}")

    def pick(self, side=None):
        if not self.choices:
            return
        name = self.choices[(self.names.curselection() or [0])[0]]
        if side == "a" or (side is None and (not self.first or self.second)):
            self.first = name
            if not side:
                self.second = None
        else:
            self.second = name
        self.show_pair()
        self.query.selection_range(0, tk.END)
        self.query.focus_set()

    def show_pair(self):
        self.pair.config(
            text=f"A   {self.first or 'Choose currency'}      /      B   {self.second or 'Choose currency'}"
        )

    def select(self, _):
        if self.books.curselection():
            self.first, self.second = self.items[self.books.curselection()[0]]
            self.show_pair()
            self.info.config(text="Swap replaces A throughout the search, including pinned markets")

    def change(self, op):
        try:
            if not self.first or not self.second:
                raise ValueError("Select a market or set A and B first.")
            p = planner.book(self.first, self.second)
            if op == "swap":
                d = library.swap(self.document(), self.first, self.second)
                self.chosen, self.pins = planner.normalize(d["pairs"]), planner.normalize(d["pinned"])
            elif op == "add":
                library.document("Draft",self.chosen|{p},excluded=self.excluded,exclude_pairs=self.blocked)
                self.chosen.add(p)
            elif op == "exclude":
                self.blocked.add(p)
                self.chosen.discard(p)
                if planner.DIV in p:
                    self.chosen = {pair for pair in self.chosen if p[1] not in pair}
                self.pins &= self.chosen
                self.redraw()
                self.filters()
                return
            elif p not in self.chosen:
                raise ValueError("Required valuation book · Remove its dependent crosses first.")
            elif op == "pin":
                self.pins.symmetric_difference_update([p])
            else:
                self.pins.discard(p)
                self.chosen.remove(p)
            self.redraw()
            self.info.config(text="Pinned crosses go first after any required valuation books.")
        except ValueError as exc:
            self.info.config(text=str(exc))

    def redraw(self):
        count = len(self.excluded)+len(self.blocked)
        self.restore.config(text=f"Restore {count}" if count else "Restore",state="normal" if count else "disabled")
        self.books.delete(0, tk.END)
        self.items = []
        self.apply.config(state="disabled")
        self.time.config(text="No markets")
        try:
            draft = library.document("Draft", self.chosen, self.pins)
            chosen, marks, _ = planner.draft_pairs(draft)
            groups = planner.ordered_groups(chosen | marks, self.pins)
            for a, b in protocol.pairs({"trade_sessions": groups}):
                p = planner.book(a, b)
                self.items.append(p)
                prefix = "Mark" if p in marks else "Pin" if p in self.pins else "Pair"
                self.books.insert(tk.END, f"{prefix:5}   {planner.label(a)}  /  {planner.label(b)}")
                color = TEAL if p in self.pins else MUTED if p in marks else TEXT
                if set(p) - self.desk.supported:
                    color = AMBER
                self.books.itemconfig(tk.END, foreground=color)
            duration = planner.estimate(groups)
            self.time.config(
                text=f"{len(self.items)} markets   ·   {len(marks)} required   ·   ~{duration}s"
            )
            missing = list(library.issues(self.items, self.desk.selectors, self.desk.fees))
            if missing:
                raise ValueError(
                    missing[0] + (f"  ·  {len(missing)-1} more" if len(missing) > 1 else "")
                )
            if len({c for p in self.items for c in p}) > 6:
                self.note.config(
                    text="All 3–4 leg cycles checked · Longer cycles have partial coverage", fg=MUTED
                )
            else:
                self.note.config(
                    text="Mark = required Divine valuation   ·   Pinned markets take priority", fg=MUTED
                )
            self.apply.config(state="normal")
        except ValueError as exc:
            self.note.config(text=str(exc), fg=AMBER)

    def use(self):
        if self.apply["state"] == "normal":
            try:
                self.desk.refresh_coverage()
                self.redraw()
                if self.apply["state"] != "normal":
                    return
                self.close(self.document())
            except (OSError, ValueError) as exc:
                self.info.config(text=str(exc))
