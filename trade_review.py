"""On-demand execution review. No game input, network access or wallet writes."""
import csv
import json
import tkinter as tk
from tkinter import messagebox, ttk

import trade_log as log
import wealth
from wallet_panel import BG, HEADER, RULE, GOLD, TEXT, MUTED, TEAL, AMBER, WIDTH

FONT, BOLD = ("Segoe UI", -15), ("Segoe UI", -15, "bold")
NUMBERS = ("offered", "requested", "spent", "received", "fee", "refund")


def draft(plan):
    return [dict(o, leg=i, spent=o["offered"], received=o["requested"], refund=0, status="Filled")
            for i, o in enumerate(plan, 1)]


def line(parent, text, color=MUTED, font=FONT):
    tk.Label(parent, text=text, bg=BG, fg=color, font=font, justify="left",
             anchor="w", wraplength=735).pack(fill="x", pady=3)


def button(parent, title, command):
    return tk.Button(parent, text=title, command=command, bg=RULE, fg=TEXT, relief="flat",
                     padx=10, pady=4, font=BOLD, activebackground=GOLD)


def table(parent, headers, rows, highlight):
    grid = tk.Frame(parent, bg=BG)
    grid.pack(fill="x", pady=5)
    for j in range(len(headers)):
        grid.columnconfigure(j, weight=1)
    for i, values in enumerate([headers, *rows]):
        for j, text in enumerate(values):
            tk.Label(grid, text=text, font=BOLD if j == highlight or i == 0 else FONT,
                     bg=RULE if not i else HEADER if i % 2 else BG, anchor="e" if j else "w",
                     padx=8, pady=3, fg=GOLD if not i else TEAL if j == highlight else TEXT
                     ).grid(row=i, column=j, sticky="ew")


class TradeWindow(tk.Toplevel):
    def __init__(self, root, folder, work, *, on_saved=None):
        super().__init__(root)
        self.folder = folder
        self.on_saved = on_saved
        self.title("Trade history")
        self.configure(bg=BG, padx=15, pady=12)
        self.attributes("-topmost", True)
        left, top, right, bottom = work
        x = left + WIDTH + 16 if right - left >= WIDTH * 2 + 50 else left
        pos = f"+{x}+{top}" if x >= 0 and top >= 0 else ""
        self.geometry(f"810x{min(885, bottom-top-60)}{pos}")
        self.minsize(810, 400)
        self.editing = False
        topbar = tk.Frame(self, bg=BG)
        topbar.pack(fill="x", pady=(0, 10))
        tk.Label(topbar, text="Trade history", font=("Georgia", -24),
                 fg=GOLD, bg=BG).pack(side="left")
        self.selector = ttk.Combobox(topbar, width=30, state="readonly", font=FONT)
        self.selector.pack(side="right", padx=4)
        tk.Label(topbar, text="View trade", font=FONT, fg=MUTED, bg=BG).pack(side="right", padx=6)
        self.selector.bind("<<ComboboxSelected>>", lambda e: self.show())
        self.view = tk.Canvas(self, bg=BG, highlightthickness=0)
        scroll = ttk.Scrollbar(self, orient="vertical", command=self.view.yview)
        scroll.pack(side="right", fill="y")
        self.view.configure(yscrollcommand=scroll.set)
        self.view.pack(fill="both", expand=True)
        self.body = tk.Frame(self.view, bg=BG)
        self.view.create_window(0, 0, window=self.body, anchor="nw", width=753)
        self.body.bind("<Configure>", lambda e: self.view.configure(scrollregion=self.view.bbox("all")))
        self.bind("<MouseWheel>", lambda e: self.view.yview_scroll(-int(e.delta/120), "units"))

    def refresh(self, selected=None):
        if self.editing:
            return
        self.rows = log.history(self.folder)[::-1]
        self.selector.configure(values=[
            f"Scan {r['ScanID']}     {wealth.local_time(r.get('AlertUTC') or r['Timestamp'])}"
            for r in self.rows])
        if self.rows:
            self.selector.current(next((i for i, r in enumerate(self.rows)
                                        if selected and log.key(r) == log.key(selected)), 0))
        self.show()

    def show(self):
        self.editing = False
        self.selector.configure(state="readonly")
        self.view.yview_moveto(0)
        for widget in self.body.winfo_children():
            widget.destroy()
        if not self.rows:
            line(self.body, "No saved trades. See Order activity for unverified postings and pickups.")
            return
        self.row = row = self.rows[self.selector.current()]
        status = row.get("Status") or "Legacy estimate"
        title = "Matched automatically" if status == "Matched" else status
        line(self.body, f"Scan {row['ScanID']}    ·    {title}",
             AMBER if status in ("Review", "Pending") else GOLD, BOLD)
        line(self.body, row["Path"], TEXT, BOLD)
        if not row.get("Prediction"):
            line(self.body, "Legacy estimate only. There is no order breakdown for this alert.")
            return
        self.plan = json.loads(row["Prediction"])["best_loop"]["orders"]
        table(self.body, ["Change", "Predicted", "Actual", "Difference"], log.comparison(row), 2)
        if status == "Pending":
            line(self.body, "Settlement unverified. Enter actual orders only if you know the fills and fees.", MUTED)
        else:
            for text in log.details(row):
                line(self.body, text, AMBER if "shortfall" in text else MUTED)
        if log.evidence_text(row):
            line(self.body, log.evidence_text(row), GOLD)
        table(self.body, ["Leg", "Predicted exchange", "Gold cost"],
              [(i, log.describe(o), f"{o['fee']:,}") for i, o in enumerate(self.plan, 1)], 1)
        self.lower = tk.Frame(self.body, bg=BG)
        self.lower.pack(fill="x")
        if row["ActualOrders"]:
            orders = json.loads(row["ActualOrders"])
            table(self.lower, ["Leg", "Outcome", "Posted", "Filled", "Charged", "Refund"],
                  [(o["leg"], o["status"], log.describe(o), log.describe(o, True),
                    f"{o['fee']:,}", f"{o['refund']:,}") for o in orders], 3)
        if row["Notes"]:
            line(self.lower, row["Notes"], TEXT)
        evidence = json.loads(row["Evidence"] or "{}")
        if evidence.get("source"):
            line(self.lower, evidence["source"] + "    " + "   ".join(evidence.get("offsets", [])))
        if row["Status"] == "Review" and evidence.get("clean"):
            button(self.lower, "Confirm observed totals", self.confirm).pack(side="left", pady=8)
        label = "Edit verified orders" if row["ActualOrders"] else "Enter actual orders"
        button(self.lower, label, self.edit).pack(anchor="e", pady=8)

    def confirm(self):
        if not messagebox.askyesno("Confirm totals", log.evidence_text(self.row)
                                   + "\n\nAre all these changes from this trade alone?", parent=self):
            return
        try:
            self.stop_edit(log.confirm_totals(self.folder, self.row))
        except (ValueError, KeyError, OSError, csv.Error) as exc:
            messagebox.showerror("Check trade history", str(exc), parent=self)

    def edit(self):
        self.editing = True
        self.selector.configure(state="disabled")
        for widget in self.lower.winfo_children():
            widget.destroy()
        if not self.row["ActualOrders"]:
            line(self.lower, "Draft copied from the forecast. Check each amount before confirming.", AMBER, BOLD)
        line(self.lower, "Use + for another attempt and − to remove an unplaced order. For an unfilled"
             " cancellation set spent and got to zero. Keep the posting fee and any refund separate.")
        self.grid_box = tk.Frame(self.lower, bg=BG)
        self.grid_box.pack(fill="x", pady=6)
        self.notes = tk.Entry(self.lower, bg=HEADER, fg=TEXT, font=FONT, insertbackground=TEXT)
        self.notes.insert(0, self.row["Notes"])
        line(self.lower, "Notes")
        self.notes.pack(fill="x", ipady=4)
        button(self.lower, "Confirm actual orders", self.save).pack(side="right", pady=10)
        button(self.lower, "Discard edits", lambda: self.stop_edit(self.row)).pack(side="left", pady=10)
        self.render_orders(json.loads(self.row["ActualOrders"]) if self.row["ActualOrders"] else draft(self.plan))
        self.after_idle(lambda: self.view.yview_moveto(1))

    def render_orders(self, orders):
        for widget in self.grid_box.winfo_children():
            widget.destroy()
        self.inputs = []
        for j, title in enumerate(("Leg", "Outcome", "Offer", "Ask", "Spent", "Got", "Fee", "Refund")):
            tk.Label(self.grid_box, text=title, font=BOLD, bg=RULE, fg=GOLD, pady=4
                     ).grid(row=0, column=j, sticky="ew")
        for i, order in enumerate(orders):
            fields = {}
            self.inputs.append((order, fields))
            tk.Label(self.grid_box, text=str(order["leg"]), bg=BG, fg=TEXT, font=BOLD, width=4
                     ).grid(row=i+1, column=0)
            status = ttk.Combobox(self.grid_box, width=9, state="readonly", font=FONT,
                                  values=("Filled", "Partial", "Cancelled"))
            status.set(order["status"])
            status.grid(row=i+1, column=1, padx=4)
            fields["status"] = status
            for j, k in enumerate(NUMBERS, 2):
                e = tk.Entry(self.grid_box, width=7, font=FONT, justify="right", bg=HEADER,
                             insertbackground=TEXT, fg=TEAL if k in ("spent", "received") else TEXT)
                e.insert(0, str(order[k]))
                e.grid(row=i+1, column=j, padx=3, pady=3, ipady=3)
                fields[k] = e
            for j, sign in enumerate(("+", "−"), 8):
                button(self.grid_box, sign, lambda i=i, s=sign: self.adjust(i, s)).grid(row=i+1, column=j, padx=2)

    def values(self):
        return [dict(order, **{k: field.get() for k, field in fields.items()})
                for order, fields in self.inputs]

    def adjust(self, i, sign):
        orders = self.values()
        if sign == "+":
            orders.insert(i+1, draft(self.plan)[orders[i]["leg"]-1])
        elif len(orders) > 1:
            orders.pop(i)
        self.render_orders(orders)

    def stop_edit(self, row):
        self.editing = False
        self.refresh(row)
        if self.on_saved:
            self.on_saved(row)

    def save(self):
        try:
            orders = self.values()
            for o in orders:
                for k in NUMBERS:
                    o[k] = int(o[k].strip())
            evidence = json.loads(self.row["Evidence"] or "{}")
            net, charged, returned = log.totals(orders, actual=True)
            if evidence.get("net") and (evidence["net"] != net or
                    (evidence["fees"] and sum(evidence["fees"]) != returned - charged)):
                if not messagebox.askyesno("Check actual orders",
                        "Your entries differ from the observed changes. Save your entries anyway?",
                        parent=self):
                    return
            new = log.verify(self.folder, self.row, orders, self.notes.get())
        except (ValueError, KeyError, OSError, csv.Error) as exc:
            messagebox.showerror("Orders unchanged", str(exc), parent=self)
            return
        self.stop_edit(new)
