"""On-demand review and correction of the single ascan wallet."""
import csv
from datetime import datetime
import tkinter as tk
from tkinter import messagebox

import wealth
import wallet_review
from stash_coverage import funding_counts
from wallet_feedback import current_check, quote_source, quoted_labels
from ascan_settings import read_json
from wallet_panel import BG, HEADER, RULE, GOLD, TEXT, MUTED, TEAL, AMBER, WIDTH


def audit_rows(saved, audit):
    """Untracked entries have no inferred quantities, even if the wallet contains them."""
    audit = audit or {}
    stash, bag = audit.get("stash", {}), audit.get("bag", {})
    for name in dict.fromkeys([*saved, *(k for k in stash if stash[k] or bag[k])]):
        total = stash[name] + bag[name] if name in stash else None
        old = audit.get("before", {}).get(name, 0) if total is not None else None
        yield name, stash.get(name), bag.get(name), total, old, saved.get(name, 0)


def observation_clocks(coverage, last_read, bag_at, feed_at, scan_at, source="Scan"):
    """Local clocks for independently refreshed sources. A hold advances none of them."""
    def clock(t):
        if t is None:
            return "—"
        try:
            when = datetime.fromtimestamp(t) if type(t) in (float, int) else datetime.fromisoformat(t)
            return when.astimezone().strftime("%m/%d %H:%M:%S")
        except (TypeError, ValueError, OverflowError, OSError):
            return "—"

    def panel(name):
        t = coverage.get("views", {}).get(name, {}).get("at")
        return clock(last_read if last_read and coverage.get("panel") == name else t)

    return (f"Bag  {clock(bag_at)}    ·    Full Currency  {panel('currency')}    ·    Last clear pair  {clock(last_read)}",
            f"Price feed  {clock(feed_at)}     ·     {source} logged  {clock(scan_at)}",
            "    ·    ".join(f"{n.title()}  {panel(n)}" for n in ("essence", "ritual", "runes")))


class AuditWindow(tk.Toplevel):
    def __init__(self, root, sync, refresh, work, *, report=None, started=None, bag_at=None):
        saved = read_json(sync.folder / "my_currency.json")
        super().__init__(root)
        self.title("Wallet audit")
        self.configure(background=BG, padx=18, pady=14)
        self.attributes("-topmost", True)
        self.resizable(False, False)
        left, top, right, bottom = work
        x = left + WIDTH + 16 if right - left >= WIDTH * 2 + 50 else left
        self.geometry(f"+{x}+{top}" if x >= 0 and top >= 0 else "")
        audit = sync.audit
        matched = report is not None and saved == report.wallet
        check = current_check(sync, report, started, pages=True) if matched else None
        outdated = audit and audit.get("source") == "currency_partial" and not check
        coverage = sync.coverage
        visit = coverage.get("views", {}).get(coverage.get("panel"), {}).get("at")
        if not sync.pending and visit and audit and visit != audit.get("at"):
            audit = None  # A newer checkpoint superseded the older detailed split.
        missing = report.mark.get("missing", ()) if matched else ()
        warnings = audit["warnings"] if audit else []
        pending = sync.pending and not warnings
        review = wallet_review.current(audit, saved) if sync.pending else None
        proposed = wallet_review.fields(saved, audit) if review else {}
        verified = tk.BooleanVar(value=False)
        entries = {}
        regular = ("Segoe UI", -15)
        strong = ("Segoe UI", -15, "bold")

        def line(text, color=MUTED, font=regular):
            tk.Label(self, text=text, anchor="w", justify="left", bg=BG, fg=color,
                     font=font, wraplength=704).pack(fill="x", pady=(0, 6))

        line("Wallet audit", GOLD, ("Georgia", -22))
        if check:
            label = "Partial Currency   " if check.blocked is not None else ""
            line(f"{label}{check.stamp}   ·   {check.reason}   ·   {check.summary}", AMBER, strong)
        if missing:
            extra = "  ·  All names in python ascan.py --wealth" if len(missing) > 4 else ""
            line("No price   " + ", ".join(missing[:4]) + extra, AMBER)
        eligible = funding_counts(saved, coverage) if matched and coverage and not outdated else None
        market = report.market if report else None
        for detail in observation_clocks(coverage, sync.last_read, bag_at,
                                        report.reference_stamp if report else None,
                                        market.stamp if market else None, market.source if market else "Scan"):
            line(detail)
        counts = quoted_labels(report)
        if counts:
            line("Quotes     " + "   ".join(f"{k} {n}/{total}" for k, (n, total) in counts.items()))
        line("Page reads     Mapped Essences · visible Ritual stacks and first-page Augments runes")
        line("No page read     Liquids · Idols · Soul cores · Expedition · Custom upgrade tabs")
        if eligible:
            line("Eligible applies to saved stock before open orders and final checks.")
        elif eligible is not None and any(saved.values()):
            line("No saved holdings qualify for funding on this check.", AMBER)
        if audit or check:
            if check:
                line("Paired    ≥ minimum this visit   ·   — unknown   ·   Plain numbers are confirmed totals.")
            elif outdated:
                line("Previous partial check. Open Currency and inventory together for a fresh reading.", AMBER)
            else:
                stamp = datetime.fromisoformat(audit["at"]).astimezone().strftime("%m/%d %H:%M:%S")
                panel = audit.get("source", "currency").title()
                line(f"{panel} and bag   {stamp}    ·    — unobserved. Saved retains hidden amounts.")
            if coverage:
                uncertain = coverage.get("held", [])
                if uncertain and eligible is None:
                    line("Recheck before funding   " + ", ".join(uncertain[:4]), AMBER)
                if coverage.get("overlap"):
                    line("Seen on two tabs. Verify the total for " +
                         ", ".join(coverage["overlap"][:3]), AMBER)
        elif visit:
            line("The last check has no matching detailed receipt. Saved balances are shown below.")
        else:
            line("Open a supported stash tab and inventory together for a few seconds.")
        stacks = getattr(sync, "stacks", None)
        if stacks and (stacks.view or stacks.labels or stacks.error):
            from stack_review_ui import StackPanel
            StackPanel(self, stacks)
        if review:
            line("To edit saved totals separately, enter missing amounts in the table. "
                 "Held rows keep their saved amounts. A clear read is still required for funding.", AMBER)
            if review["verify"]:
                tk.Checkbutton(self, variable=verified, bg=BG, fg=TEXT, font=strong,
                               selectcolor=HEADER, activebackground=BG, activeforeground=GOLD,
                               text="I checked these bag cells for extra currency and found none",
                               anchor="w").pack(fill="x")
                line(", ".join(review["verify"]), AMBER)
        elif audit and audit.get("partial_edit"):
            line("Partial review saved. Waiting for a clear Currency and bag check.", AMBER)
        elif check:
            if len(warnings) > 1 and check.blocked is not None:
                line("Also check   " + ", ".join(warnings[1:4]), AMBER)
        elif warnings:
            line("Incomplete reading. Saved balances kept. Check " + ", ".join(warnings[:3]) +
                 (" and other slots." if len(warnings) > 3 else "."), AMBER)
        elif pending:
            line("Review the proposed totals in the last column before saving.", TEAL)
        else:
            line("Edit the last column to correct any balance. Reading pauses while this window is open.")

        rows = list(audit_rows(saved, None if outdated and not review else audit))
        if review:
            details = {row[0]: row for row in rows}
            names = sorted(proposed, key=lambda n: (proposed[n] is not None, proposed[n] == saved.get(n), n))
            rows = [details.get(n, (n, None, None, None, None, saved.get(n, 0))) for n in names]
            rows.extend(details[n] for n in details if n not in proposed)
        # Extra evidence is display-only. Never add a new editable balance or
        # copy a surface minimum into a total, proposal or manual correction.
        editable_end = len(rows)
        if check:
            shown = {row[0] for row in rows}
            more = check.visible.keys()
            if check.blocked is not None:
                more = more | check.confirmed.keys()
            rows.extend((name, None, None, None, None, None)
                        for name in sorted(more - shown))
        colors = (BG, HEADER)
        widths = (227, 60, 56, 68, 62, 62, 72, 74, 78)

        def cells(parent, row, values, color, bg, title=False):
            if not title:
                name = values[0]
                state = None
                if eligible is not None and saved.get(name):
                    state = "Eligible" if name in eligible else "Held"
                values = (*values[:6], state, quote_source(report, name), *values[6:])
            for i, (value, width) in enumerate(zip(values, widths)):
                label = tk.Label(parent, text="—" if value is None else value,
                                 font=strong if title or i == 3 else regular,
                                 bg=bg, fg=(color if title or i in (0, 3) else
                                            AMBER if value in ("Missing", "Held") else MUTED),
                                 padx=8, anchor="w" if i == 0 else "e")
                label.place(x=sum(widths[:i]), y=row*28, width=width, height=28)

        body = tk.Frame(self, bg=BG)
        body.pack(fill="x", pady=6)
        header = tk.Frame(body, bg=RULE, width=sum(widths), height=28)
        header.pack(anchor="w")
        cells(header, 0, ("Currency", "Stash", "Bag", "Paired", "Before", "Saved",
                          "Scope", "Price", "Review" if review else "Set to"), GOLD, RULE, True)
        self.update_idletasks()
        height = min(len(rows)*28, max(120, bottom-top-self.winfo_reqheight()-135))
        view = tk.Canvas(body, width=sum(widths), height=height, bg=BG, highlightthickness=0)
        view.pack(side="left")
        grid = tk.Frame(view, bg=BG, width=sum(widths), height=28*len(rows))
        view.create_window(0, 0, anchor="nw", window=grid)
        if height < len(rows)*28:
            scrollbar = tk.Scrollbar(body, command=view.yview)
            scrollbar.pack(side="right", fill="y")
            view.configure(yscrollcommand=scrollbar.set, scrollregion=(0, 0, sum(widths), len(rows)*28))
            self.bind("<MouseWheel>", lambda e: view.yview_scroll(-1 if e.delta > 0 else 1, "units"))
        for i, (name, stash, bag, total, before, current) in enumerate(rows):
            default = total if pending and total is not None else current
            if check:
                stash, bag, total = check.cells(name)
                before = check.before.get(name) if name in check.confirmed else None
                if i >= editable_end:
                    cells(grid, i, (name, stash, bag, total, before, None, "—"),
                          AMBER if name not in check.confirmed else TEXT, colors[i % 2])
                    continue
            held = name in check.visible if check else bool(warnings)
            color = AMBER if held else TEAL if total != before else TEXT
            if review and name not in review["enter"]:
                active = name in proposed
                color = (TEAL if total != current else TEXT) if active else MUTED
                cells(grid, i, (name, stash, bag, total, before, current,
                                proposed[name] if active else "Held"), color, colors[i % 2])
                continue
            cells(grid, i, (name, stash, bag, total, before, current), color, colors[i % 2])
            entry = tk.Entry(grid, font=strong, justify="right", bg="#242e32", fg=TEXT,
                             insertbackground=TEXT, relief="flat")
            if not review:
                entry.insert(0, str(default))
            entry.place(x=sum(widths[:-1])+6, y=i*28+2, width=widths[-1]-12, height=24)
            entries[name] = entry

        def save():
            try:
                if review and any(not e.get().strip() for e in entries.values()):
                    raise ValueError("Enter the missing counts before saving.")
                values = {k: int(e.get()) for k, e in entries.items()}
                if review:
                    sync.save_partial_review(saved, audit, {**proposed, **values}, verified.get())
                else:
                    evidence = sync.reviewed_audit(values) if pending else None
                    wealth.save_balances(sync.folder, saved, values, audit=evidence)
            except (ValueError, OSError, csv.Error, KeyError) as exc:
                messagebox.showerror("Balances unchanged", str(exc), parent=self)
                return
            if not review:
                sync.accept_review(values)
            refresh()
            self.destroy()

        auto = tk.BooleanVar(value=sync.automatic)

        def set_mode():
            sync.automatic = auto.get()
            if not sync.pending:
                sync.status = "Auto-save on" if sync.automatic else "Review mode"

        footer = tk.Frame(self, bg=BG)
        footer.pack(fill="x", pady=(8, 0))
        tk.Checkbutton(footer, text="Auto-save clear reads this session", variable=auto, command=set_mode,
                       font=regular, bg=BG, fg=TEXT, selectcolor=HEADER, activebackground=BG,
                       activeforeground=GOLD).pack(side="left")
        save_label = "Approve totals" if review else "Save balances"
        for title, action, bg, fg in ((save_label, save, GOLD, BG), ("Close", self.destroy, RULE, TEXT)):
            tk.Button(footer, text=title, command=action, font=strong, bg=bg, fg=fg,
                      relief="flat", padx=16, pady=5).pack(side="right", padx=4)
