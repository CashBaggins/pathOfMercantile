"""Optional goal comparison. Only an editable list of markets can leave this view."""
import re
import time
import tkinter as tk
from importlib.util import find_spec
from typing import NamedTuple

from PIL import ImageTk

import desk_poll
import market_search
import scan_planner as planner
from desk_holdings import age, amount, ranked, CYAN
from wallet_panel import AMBER, GOLD, HEADER, TEXT, MUTED, BOLD, SERIF, RULE

MODES = (("allow", "Allow"), ("if_needed", "If needed"), ("exclude", "Exclude"))
PER_PAGE = 5


def available():
    return all(find_spec(module) for module in ("target_balance", "target_snapshot"))


def compare(reader, profile, goal, previous=None):
    """Called only on explicit request, by the single bounded reader."""
    from target_snapshot import review
    reader.stage("saved books")
    try:
        result = review(profile, goal, previous=previous) if previous else review(profile, goal)
    except ValueError as exc:
        return None, str(exc)
    if (any(result.get(k) != goal[k] for k in ("currency", "amount", "spend"))
            or result.get("direct_only", False) is not goal["direct_only"]
            or result.get("gold_floor", 0) != goal["gold_floor"]
            or result.get("requires_check") is not True):
        return None, "Comparison did not match the goal. Check the target engine."
    return result, ""


def units(text):
    text = text.strip() or "0"
    if not text.isdecimal():
        raise ValueError("Use whole, nonnegative quantities.")
    return int(text)


class Goal:
    """In-memory draft. Names bind editable floors even across price/rank changes."""
    def __init__(self):
        self.reader = desk_poll.Reader("Target balance", compare)
        self.reset()

    def reset(self):
        self.currency = planner.DIV
        self.amount, self.spend = "", "0"
        self.direct_only, self.gold_floor = False, "0"
        self.modes, self.floors = {}, {}
        self.staged = None

    def inputs(self):
        target, spend = units(self.amount), units(self.spend)
        if not target or spend > target:
            raise ValueError("Enter a positive balance and spend up to that amount.")
        reserve = self.gold_floor.strip()
        if not re.fullmatch(r"[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+", reserve):
            raise ValueError("Minimum gold must be a whole number. Enter 0 to keep no minimum.")
        rules = {}
        for name in self.modes.keys() | self.floors.keys():
            mode = self.modes.get(name, "allow")
            floor = units(self.floors.get(name, ""))
            if mode != "allow" or floor:
                rules[name] = dict(mode=mode, floor=floor)
        return dict(currency=self.currency, amount=target, spend=spend, rules=rules,
                    direct_only=self.direct_only, gold_floor=int(reserve.replace(",", "")),
                    fallback=any(rule["mode"] == "if_needed" for rule in rules.values()))


def document(desk, result, plan):
    """Check the full set, including mark dependencies. Never invent a focused candidate."""
    if result.get("pending_collection") or result.get("status") == "met":
        raise ValueError("No additional funding search required.")
    pairs = (plan or result)["pairs"]
    if plan:
        required = planner.normalize([(order["give"], order["take"]) for order in plan["orders"]])
        if not required or not required <= planner.normalize(pairs):
            raise ValueError("Missing route markets. Compare again.")
    doc = market_search.document("Target markets · " + planner.label(result["currency"]), pairs)
    chosen, marks, _ = planner.draft_pairs(doc)
    missing = sorted({name for edge in chosen | marks for name in edge} - desk.supported)
    if missing:
        raise ValueError(f"Check selector and fee for {missing[0]}.")
    return doc, len(chosen | marks)


class Snapshot(NamedTuple):
    previous: int
    result: tuple | None
    wallet: dict
    revision: int
    goal: dict


def snapshot(desk):
    return Snapshot(desk.previous, desk.result, desk.wallet.copy(), desk.holdings_revision, desk.goal.inputs())


def changed(desk, result, before):
    import trade_log
    try:
        if snapshot(desk) != before:
            return True
    except ValueError:
        return True  # An incomplete edit cannot authorize staging earlier markets.
    if result.get("wallet_id") and result["wallet_id"] != trade_log.wallet_id(desk.wallet):
        return True
    if desk.funds_for == desk.wallet and "balances" in result:
        balances = result["balances"]
        return any(desk.available(k) != balances.get(k, 0) for k in desk.wallet if k not in result.get("held", []))
    return False


def quantity(value):
    return "—" if value is None else f"{value:,}"


def stack(name, n):
    return f"{quantity(n)} {planner.label(name)}"


def costs(plan):
    parts = plan.get("consumed", {})
    if not parts:
        return amount(plan.get("cost_div"), 3) + " Div est."
    return " + ".join(stack(k, v) for k, v in parts.items())


def risk(order):
    output = stack(order["take"], order["requested"])
    extra = order.get("extra_input_without_top")
    if extra is not None and extra > 0:
        tail = "next level needs " + stack(order["give"], extra + order["offered"])
    elif extra is not None:
        tail = "covered without the best level"
    else:
        tail = f"{quantity(order.get('without_top'))} available without top level"
    return f"{quantity(order.get('stock'))} shown for {output} needed   ·   {tail}"


def details(result, plan):
    lines = []
    if plan:
        for i, o in enumerate(plan["orders"], 1):
            pair = f"{stack(o['give'], o['offered'])} → {stack(o['take'], o['requested'])}"
            lines += [(f"Leg {i}", f"{pair}    ·    {o['fee']:,} gold"), ("Depth", risk(o))]
        lines += [("Plan", text) for text in plan["warnings"]]
    lines += [("Scope", text) for text in result["warnings"]]
    if result.get("gold_utc"):
        lines.append(("Gold", f"{quantity(result.get('gold'))}   ·   {age(result['gold_utc'], time.time())} old"))
    lines += [("Held", name) for name in result.get("held", [])]
    lines += [("Reserved", stack(k, v)) for k, v in result.get("reserved", {}).items()]
    lines += [("Unsupported", name) for name in result.get("unsupported", [])]
    lines += [("Missing", f"{a} / {b}") for a, b in result["missing"]]
    return lines


class Review:
    """The picker stays open behind this view. No change to its selected asset."""
    def __init__(self, desk, profile):
        self.desk, self.profile, self.goal = desk, profile, desk.goal
        self.result = self.before = None
        self.page = self.index = self.lines = 0
        self.error = self.change = ""
        self.busy = self.soft = self.show_details = False
        self.refresh_names()

    def refresh_names(self):
        rows, _, _ = ranked(self.desk, time.time())
        names = [r.name for r in rows]
        names.extend(sorted((self.goal.modes.keys() | self.goal.floors.keys()) - set(names)))
        self.names = names
        start = names.index(self.desk.picker) if self.desk.picker in names else 0
        self.page = start // PER_PAGE

    def close(self):
        self.goal.reader.invalidate()

    def sync(self):
        if self.busy:
            reply = self.goal.reader.take()
            if reply is None:
                return False
            self.busy = False
            if reply.error or not reply.value:
                self.error = "Comparison unavailable. Check local wallet and scan history."
            else:
                self.result, self.error = reply.value
                if self.result and self.result.get("changes") and self.goal.staged:
                    _, _, group, index = self.goal.staged
                    changes = self.result["changes"]
                    match = next((row["same_terms_index"] for row in changes["comparisons"]
                                  if (row["group"], row["index"]) == (group, index)), None)
                    if match is None:
                        self.change = "Prior terms unavailable. Review replacement routes."
                    else:
                        self.change = "Same books." if changes["same_capture"] else "Prior terms seen again."
            return True
        return self.result is not None

    def choices(self):
        return self.result["fallback" if self.soft else "plans"]

    def selected(self):
        return self.choices()[self.index] if self.choices() else None

    def for_scan(self):
        if self.desk.progress or self.desk.picker is None or self.desk.edit is None:
            raise ValueError("Finish the active scan first.")
        if changed(self.desk, self.result, self.before):
            raise ValueError("Inputs changed. Compare again.")
        return document(self.desk, self.result, self.selected())

    def action(self, key):
        """Return only an explicit manual staging choice. Never send input."""
        self.error = ""
        goal = self.goal
        try:
            if self.busy:
                return
            if key == "compare":
                inputs = goal.inputs()
                goal.reader.take()  # Retire a closed editor's completed reply.
                self.before = snapshot(self.desk)
                previous = goal.staged[1] if goal.staged and goal.staged[0] == inputs else None
                self.change = ""
                self.busy = goal.reader.request(self.profile, inputs, previous)
                if not self.busy:
                    self.error = "Previous comparison still finishing."
                self.result = None
                self.soft = self.show_details = False
                self.index = self.lines = 0
            elif key == "edit":
                self.result = None
                self.refresh_names()
            elif key == "direct_only":
                goal.direct_only = not goal.direct_only
            elif key == "reset":
                goal.reset()
                self.refresh_names()
            elif key == "stage" and self.result:
                doc, _ = self.for_scan()
                goal.staged = (goal.inputs(), self.result, "fallback" if self.soft else "plans", self.index)
                return doc
            elif key == "details":
                self.show_details = not self.show_details
                self.lines = 0
            elif key == "fallback":
                self.soft = not self.soft
                self.index = 0
            elif key[0] == "mode":
                goal.modes[key[1]] = key[2]
            elif key[0] == "currency":
                goal.currency = key[1]
            elif key[0] == "page":
                self.page = key[1]
            elif key[0] == "line":
                self.lines = key[1]
            elif key[0] == "plan":
                self.index = key[1]
        except ValueError as exc:
            self.error = str(exc)


def form(p, v):
    """Return native input locations, reused by the offline render test."""
    g = v.goal
    p.text(20, 23, "Target balance", 23, GOLD, SERIF)
    p.button(204, 6, 153, "Direct only   " + ("On" if g.direct_only else "Off"), "direct_only", g.direct_only)
    p.text(620, 22, "Minimum gold to keep after fees", 15, TEXT, BOLD, right=True, limit=251)
    p.rule(45)
    for i, name in enumerate(planner.ANCHORS):
        p.button(20+76*i, 54, 69, planner.label(name), ("currency", name), g.currency == name)
    p.text(279, 70, "Balance before purchase", 15, TEXT)
    p.text(559, 70, "Spend after", 15, TEXT)
    fields = [("gold_floor", 634, 8, 145, g.gold_floor), ("amount", 454, 55, 80, g.amount),
              ("spend", 660, 55, 95, g.spend)]
    p.line(107, [(20, 240, "HOLDING"), (-320, 72, "SAVED"), (-389, 60, "FREE"),
                 (418, 234, "USE FOR THIS GOAL"), (-779, 90, "KEEP AT LEAST")])
    p.rule(120)
    start = v.page*PER_PAGE
    for i, name in enumerate(v.names[start:start+PER_PAGE]):
        y = 140+i*35
        n = v.desk.available(name) if v.desk.wallet.get(name) else None
        p.line(y, [(20, 234, name, TEXT, 15), (-320, 61, quantity(v.desk.wallet.get(name)), TEXT, 15),
                   (-389, 61, "Held" if n == 0 else quantity(n), MUTED if n else AMBER, 15)])
        for j, (mode, title) in enumerate(MODES):
            p.button(413+90*j, y-16, 84, title, ("mode", name, mode), mode == g.modes.get(name, "allow"))
        fields.append((name, 702, y-14, 76, g.floors.get(name, "")))
    p.rule(300)
    p.text(20, 311, v.error or "Exclude protects owned units. Direct only blocks intermediate trades. If needed shows a separate fallback.",
           14, AMBER if v.error else MUTED, limit=760)
    p.button(20, 327, 78, "Back", "back")
    p.button(110, 327, 72, "Reset", "reset")
    if len(v.names) > PER_PAGE:
        p.button(250, 327, 65, "Prev", ("page", v.page-1) if start else None)
        p.text(365, 343, f"{v.page+1} / {(len(v.names)+PER_PAGE-1)//PER_PAGE}", 14, MUTED, right=True, limit=46)
        p.button(385, 327, 65, "Next", ("page", v.page+1) if start+PER_PAGE < len(v.names) else None)
    p.button(590, 327, 190, "Compare saved books", "compare", True)
    return fields


def benchmark(plans, plan):
    if plan["shortfall"]:
        return None
    return min((p for p in plans if p["posts"] == 1 and plan["acquired"] == p["acquired"]),
               key=lambda p: p["gold"], default=None)


def tradeoff(plan, base):
    if plan["shortfall"]:
        return "Partial route only. No post-purchase balance is assumed."
    if base is None or plan is base:
        return "Liquid estimate covers remaining Div, Ex and Chaos after purchase."
    a, b = plan.get("consumed", {}), base.get("consumed", {})
    if len(a) == 1 and a.keys() == b.keys():
        name = next(iter(a))
        delta = a[name] - b[name]
        cost = f"{stack(name, abs(delta))} {'more' if delta > 0 else 'less'}" if delta else "Same inputs"
    elif plan.get("cost_div") is None or base.get("cost_div") is None:
        cost = "Input value unknown"
    else:
        cost = f"{plan['cost_div'] - base['cost_div']:+.4f} Div estimated cost"
    posts = plan["posts"] - base["posts"]
    word = "post" if abs(posts) == 1 else "posts"
    return f"{cost}    ·    {plan['gold']-base['gold']:+,} gold    ·    {posts:+d} {word} vs direct"


def summary(p, v):
    r = v.result
    plans, selected = v.choices(), v.selected()
    if not selected:
        msg = {"met": "Already covered by saved free units", "unknown": "Cannot establish funding",
               "shortfall": "No funded route in the saved books"}.get(r["status"], "No comparable route")
        p.text(20, 103, msg, 19, GOLD, BOLD)
        if r["status"] == "met":
            body = f"After purchase   ·   {stack(r['currency'], r['free'] - r['spend'])} remaining"
        elif r.get("pending_collection"):
            body = "Check unsettled orders and collections before funding again."
        else:
            body = next((s for s in r["warnings"] if not s.startswith("Saved evidence")),
                        "Confirm your wallet, gold and order status first.")
        if r["status"] == "shortfall" and r.get("gold") is not None and r["gold"] <= v.before.goal["gold_floor"]:
            body = f"{r['gold']:,} gold available. No gold left for fees after protecting the minimum."
        p.text(20, 140, body, 16, TEXT)
        if r["pairs"]:
            p.text(20, 180, "Suggested markets   ·   " + "  /  ".join(map(planner.label, r["pairs"][0])), 15, CYAN)
        p.text(20, 250, "Check outstanding orders. Saved balances cannot establish a fill.", 15, MUTED)
        return
    start = v.index // 3 * 3
    p.line(78, [(20, 147, "ROUTE"), (-292, 120, "WALLET COST"), (-382, 86, "GOLD"),
                (-481, 95, "VS DIRECT"), (-585, 96, "GOLD LEFT"), (-647, 58, "POSTS"), (-779, 121, "LIQUID EST.")])
    p.rule(91)
    for i, plan in enumerate(plans[start:start+3]):
        y = 108 + i*29
        p.row(y, i, ("plan", start+i), plan is selected, h=29)
        direct = benchmark(plans, plan)
        increment = plan.get("gold_delta")
        if increment is None and direct:
            increment = plan["gold"] - direct["gold"]
        delta = f"{increment:+,}" if increment is not None and plan != direct else "—"
        label = "Direct" if plan["posts"] == 1 else plan["label"]
        if plan["shortfall"]:
            label = f"{plan['acquired']:,} only · {label}"
        color = CYAN if plan is selected else TEXT
        liquid = amount(plan.get("liquid_div"), 2)
        consumed = plan.get("consumed", {})
        cost = costs(plan) if len(consumed) <= 1 else f"{len(consumed)} inputs"
        p.line(y, [(25, 140, label, color, 16), (-292, 121, cost, color, 16),
                   (-382, 83, quantity(plan["gold"]), GOLD, 16), (-481, 91, delta, MUTED, 15),
                   (-585, 96, quantity(plan["after_gold"]), color, 16),
                   (-647, 50, quantity(plan["posts"]), color, 16),
                   (-779, 122, liquid + " Div" if liquid != "—" else liquid, CYAN, 16)])
    p.rule(185)
    orders = selected["orders"]
    after = selected.get("after")
    paid = costs(selected)
    if selected["shortfall"]:
        note = "Purchase not funded   ·   Still short " + stack(r["currency"], selected["shortfall"])
    elif after is not None:
        note = "After spend   ·   " + "    ".join(stack(k, after.get(k)) for k in planner.ANCHORS)
    else:
        note = "Remaining balances unavailable"
    p.text(20, 200, note, 14, AMBER if selected["shortfall"] else MUTED, limit=760)
    bridge = [o for o in orders if o["take"] != r["currency"]]
    if bridge:
        paid += "   ·   Buys " + " + ".join(stack(o["take"], o["requested"]) for o in bridge) + " for conversion"
    p.line(225, [(20, 116, "Wallet inputs", CYAN, 15), (148, 631, paid, TEXT, 15)])
    p.line(248, [(20, 116, "Trade-off", CYAN, 15), (148, 631, tradeoff(selected, benchmark(plans, selected)), TEXT, 15)])
    exit_leg = min((o for o in orders if o["take"] == r["currency"]),
                   key=lambda o: o.get("without_top", 0) - o["requested"])
    p.line(271, [(20, 116, "Exit depth", GOLD, 15), (148, 631, risk(exit_leg), TEXT, 15)])


def result_view(p, v, now):
    r, plan = v.result, v.selected()
    p.text(20, 20, "Target balance", 23, GOLD, SERIF)
    p.text(192, 20, stack(r["currency"], r["amount"]), 20, CYAN, BOLD, limit=176)
    scan = f"Scan {r['scan_id']}" if r.get("scan_id") is not None else "No scan"
    stamp = (plan or {}).get("oldest_utc") or r.get("oldest_utc")
    scope = "  ·  Partial" if r.get("coverage") == "partial" else ""
    p.text(780, 20, f"Saved   ·   {scan}{scope}   ·   Books {age(stamp, now)}   ·   Wallet {age(r.get('wallet_utc'), now)}",
           14, MUTED, right=True, limit=406)
    p.text(20, 48, f"{stack(r['currency'],r['free'])} free    ·    Need {quantity(r['need'])} more    ·    Spend {quantity(r['spend'])}",
           15, TEXT, BOLD, limit=410)
    original = v.before.goal
    protected = [planner.label(k) for k, rule in original["rules"].items() if rule["mode"] == "exclude"]
    info = "Excluded from wallet inputs   ·   " + ", ".join(protected) if protected else "Goal rules only"
    p.text(780, 48, "Fallback   ·   Uses conditional funds" if v.soft else info, 14, GOLD, BOLD, right=True, limit=338)
    p.rule(64)
    if not v.show_details:
        summary(p, v)
        if len(v.choices()) > 3:
            first = (v.index//3+1)*3
            p.button(399, 321, 74, "More" if first < len(v.choices()) else "First",
                     ("plan", first if first < len(v.choices()) else 0))
        if r["fallback"]:
            p.button(237, 321, 144, "Protected" if v.soft else "If needed", "fallback", v.soft)
    else:
        lines = details(r, plan)
        for i, (label, text) in enumerate(lines[v.lines:v.lines+8]):
            p.line(82+26*i, [(20, 97, label, CYAN, 14), (124, 656, text, TEXT, 15)])
        if v.lines:
            p.button(236, 321, 72, "Prev", ("line", v.lines-8))
        if v.lines+8 < len(lines):
            p.button(318, 321, 72, "Next", ("line", v.lines+8))
    p.rule(289)
    note = (v.change or "Saved only.") + " Recheck all legs."
    title = "Stage markets"
    action = None
    if changed(v.desk, r, v.before):
        note = "Goal, balances or scan changed. Compare again."
    elif r["status"] == "met":
        note = "Check outstanding orders before spending."
    elif (plan or r)["pairs"] and not r.get("pending_collection"):
        try:
            _, n = v.for_scan()
            title = f"Stage {n} market" + ("s" if n != 1 else "")
            action = "stage"
        except ValueError as exc:
            note = str(exc)
    if r.get("limited"):
        note = "Limited search   ·   " + note
    if r["missing"]:
        note += f"   ·   {len(r['missing'])} missing books"
    mode = "Direct only" if original["direct_only"] else "Bridges allowed"
    reserve = original["gold_floor"]
    p.text(20, 304, v.error or note, 14, AMBER, BOLD, limit=467)
    p.text(780, 304, f"{mode}   ·   Gold minimum {reserve:,}", 14, GOLD, BOLD, right=True, limit=284)
    p.button(20, 321, 92, "Edit goal", "edit")
    p.button(120, 321, 98, "Routes" if v.show_details else "Details", "details")
    p.button(486, 321, 112, "Compare", "compare")
    p.button(608, 321, 172, title, action, bool(action))


def render(v, now=None):
    from scan_desk import panel
    image, p = panel()
    p.draw.rectangle((0, 0, 799, 63 if v.result else 43), fill=HEADER)
    fields = []
    if v.busy:
        p.text(20, 21, "Target balance", 23, GOLD, SERIF)
        p.text(20, 93, "Comparing your saved wallet and the last scan…", 17, CYAN)
        p.button(20, 321, 100, "Back", "back")
    elif v.result:
        result_view(p, v, now if now is not None else time.time())
    else:
        fields = form(p, v)
    return image, p.hits, fields


class Editor(tk.Canvas):
    def __init__(self, parent, desk, profile, close):
        super().__init__(parent, highlightthickness=0, bg=HEADER)
        self.review = Review(desk, profile)
        self.close = close
        self.entries = {}
        self.bind("<Button-1>", self.click)
        self.bind("<Destroy>", self.closed, add="+")
        self.draw()

    def closed(self, event):
        if event.widget is self:
            self.review.close()

    def draw(self):
        for entry in self.entries.values():
            entry.destroy()
        self.entries.clear()
        self.delete("all")
        image, self.hits, fields = render(self.review)
        self.photo = ImageTk.PhotoImage(image, master=self)
        self.create_image(0, 0, image=self.photo, anchor="nw", tags="panel")
        self.funds = self.review.desk.wallet, self.review.desk.funds_for, self.review.desk.free
        for key, x, y, width, value in fields:
            entry = tk.Entry(self, bg=HEADER, fg=TEXT, insertbackground=TEXT, justify="right",
                             font=("Segoe UI", -15), relief="flat", highlightthickness=1,
                             highlightbackground=RULE, highlightcolor=GOLD)
            entry.insert(0, value)
            self.entries[key] = entry
            self.create_window(x, y, anchor="nw", window=entry, width=width, height=28)

    def sync(self):
        if self.review.sync():
            self.draw()
        elif self.entries:
            # A background reservation read may finish during typing. Keep
            # the entry widgets and their per-name positions intact.
            d = self.review.desk
            current = d.wallet, d.funds_for, d.free
            if self.funds != current:
                image, self.hits, _ = render(self.review)
                self.photo = ImageTk.PhotoImage(image, master=self)
                self.itemconfigure("panel", image=self.photo)
                self.funds = current

    def click(self, event):
        key = next((action for (l, t, r, b), action in self.hits if l <= event.x <= r and t <= event.y <= b), None)
        if key is None:
            return
        g = self.review.goal
        for name, entry in self.entries.items():
            if name in ("amount", "spend", "gold_floor"):
                setattr(g, name, entry.get())
            elif entry.get().strip():
                g.floors[name] = entry.get()
            else:
                g.floors.pop(name, None)
        if key == "back":
            return self.close(None)
        doc = self.review.action(key)
        if doc is not None:
            return self.close(doc)
        self.draw()
