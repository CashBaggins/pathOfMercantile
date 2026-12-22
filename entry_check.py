"""Manual comparison inside the desk. Does not read game input, journal or submit an order."""
import tkinter as tk
import re
from tkinter import ttk

from desk_quotes import check_entry
from wallet_panel import AMBER, BG, GOLD, HEADER, MUTED, RULE, TEAL, TEXT


def compare(expected, give, take, offered, requested, fee, price=""):
    values = [offered.strip(), requested.strip(), fee.strip()]
    values = [v.replace(",", "") if re.fullmatch(r"[0-9]{1,3}(,[0-9]{3})+", v) else v for v in values]
    if not all(v.isascii() and v.isdecimal() and len(v) <= 12 for v in values):
        if (
            values[1].isascii()
            and values[1].isdigit()
            and len(values[1]) <= 12
            and int(values[1]) != expected["requested"]
        ):
            return (
                f"Check amount requested    ·    {values[1]} entered    ·    {expected['requested']:,} planned",
                "",
                AMBER,
            )
        return "Enter both quantities and the displayed fee as whole numbers.", "", MUTED
    observed = dict(
        give=give, take=take, offered=int(values[0]), requested=int(values[1]), fee=int(values[2])
    )
    price = price.strip()
    try:
        if price and (not price.isascii() or not price.replace(".", "", 1).isdigit()):
            raise ValueError("Use a decimal price in requested units per unit offered.")
        diff = check_entry(expected, observed, price)
    except (ValueError, ZeroDivisionError, OverflowError) as e:
        return str(e), "", AMBER
    mismatches = [f"{k} {observed[k]} instead of {expected[k]}" for k in diff["changed"]]
    info = f"Output / input    {float(diff['ratio']):.6g} entered     ·     {float(diff['expected_ratio']):.6g} planned"
    if diff["above_display"]:
        info += "     ·     Above displayed bid"
    if mismatches:
        return "Check order    ·    " + "    ·    ".join(mismatches), info, AMBER
    if diff["above_display"]:
        return "Terms match. This order may rest.", info, AMBER
    return "Entered terms match the plan. Verify stock in game.", info, TEAL


class Entry(tk.Frame):
    def __init__(self, parent, alert, index, back):
        super().__init__(parent, bg=BG)
        self.identity = alert["scan_id"], alert["timestamp"]
        self.orders = alert["best_loop"]["orders"]
        self.index = index
        self.values = []
        self.back = back

        def label(x, y, w, text, color=MUTED, size=15):
            widget = tk.Label(self, text=text, bg=BG, fg=color, font=("Segoe UI", -size), anchor="w")
            widget.place(x=x, y=y, width=w, height=27)
            return widget

        def button(x, w, text, cmd):
            tk.Button(
                self,
                text=text,
                bg=RULE,
                fg=TEXT,
                relief="flat",
                borderwidth=0,
                font=("Segoe UI", -14, "bold"),
                command=cmd,
            ).place(x=x, y=14, width=w, height=31)

        label(26, 16, 449, "Check exchange entry    /    Manual comparison", GOLD, 19)
        button(500, 82, "Previous", lambda: self.step(-1))
        button(590, 82, "Next", lambda: self.step(1))
        button(680, 94, "Back", back)
        self.plan = label(26, 62, 750, "", TEXT, 17)
        label(
            26,
            98,
            750,
            "Copy the visible game fields here. Posted cards cannot verify the editor before you post.",
        )
        names = sorted({leg[k] for k in ("give", "take") for leg in self.orders})
        for i, (x, w, title) in enumerate(
            [
                (26, 186, "GIVE"),
                (222, 83, "OFFER"),
                (315, 186, "GET"),
                (511, 78, "ASK"),
                (599, 83, "FEE"),
                (692, 81, "BID  /  OPT."),
            ]
        ):
            label(x, 135, w, title, size=13)
            var = tk.StringVar(self)
            self.values.append(var)
            if i in (0, 2):
                widget = ttk.Combobox(self, textvariable=var, values=names, font=("Segoe UI", -14))
            else:
                widget = tk.Entry(
                    self,
                    textvariable=var,
                    bg=HEADER,
                    fg=TEXT,
                    font=("Segoe UI", -16),
                    insertbackground=TEXT,
                    relief="flat",
                )
            widget.place(x=x, y=166, width=w, height=33)
            var.trace_add("write", self.refresh)
        self.message = label(26, 212, 748, "", AMBER, 16)
        self.message.place_configure(height=65)
        self.message.config(wraplength=742, justify="left")
        self.note = label(26, 278, 748, "")
        label(
            26,
            322,
            748,
            "Bid = requested units per unit offered. This check never changes the plan or logs a trade.",
            MUTED,
            14,
        )
        self.step(0)

    def step(self, delta):
        self.index = (self.index + delta) % len(self.orders)
        o = self.orders[self.index]
        self.plan.config(
            text=f"Step {self.index+1}    ·    {o['offered']:,} {o['give']}    →    {o['requested']:,} {o['take']}    ·    {o['fee']:,} gold"
        )
        for var in self.values:
            var.set("")

    def refresh(self, *args):
        give, offered, take, requested, fee, price = (v.get().strip() for v in self.values)
        title, note, color = compare(self.orders[self.index], give, take, offered, requested, fee, price)
        self.message.config(text=title, fg=color)
        self.note.config(text=note)
