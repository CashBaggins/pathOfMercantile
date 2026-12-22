"""Decision views within the existing 800 × 366 alert canvas."""
from collections import namedtuple
from datetime import datetime

import desk_journal
import market_search
import portfolio
import scan_planner as planner
from wallet_panel import TEXT, MUTED, HEADER, GOLD, TEAL, AMBER, BLUE, BOLD

PINK = "#f3aeb6"


def quantity(n):
    return "—" if n is None else f"({-n:,})" if n < 0 else f"{n:,}"


def amounts(changes):
    return "   ".join(f"{quantity(n)} {planner.label(c)}" for c, n in changes.items() if n) or "0"


def clock(utc):
    try:
        return datetime.fromisoformat(utc).astimezone().strftime("%H:%M:%S")
    except (ValueError, TypeError, OverflowError):
        return "—"


def duration(seconds):
    if seconds is None:
        return "—"
    mins, secs = divmod(max(0, int(seconds)), 60)
    return f"{mins}m {secs:02d}s" if mins else f"{secs}s"


class Paint(namedtuple("Paint", "text button rule draw hits")):
    __slots__ = ()

    def line(self, y, items):
        for x, w, value, *style in items:
            color, size = (style + [15])[:2] if style else (MUTED, 13)
            self.text(abs(x), y, value, size, color, BOLD, right=x < 0, limit=w)

    def row(self, y, i, action=None, selected=False, h=30):
        box = (21, y - h // 2, 779, y + h // 2 - 1)
        if selected or not i % 2:
            self.draw.rectangle(box, fill="#20312e" if selected else HEADER)
        if action is not None:
            self.hits.append((box, action))

    def page(self, total, at, limit):
        if total > limit:
            self.button(606, 320, 78, "Previous", ("offset", at - limit) if at else None)
            self.button(692, 320, 82, "More", ("offset", at + limit) if at + limit < total else None)


def journal_label(d):
    if not d.journal:
        return "Order journal"
    v = d.journal[d.journal_index()]
    return {
        "listed": "Listed",
        "partial": "Part filled",
        "awaiting_collection": "Collect",
        "recovery": "Recovery",
        "cancelled": "Cancelled",
        "review": "Review",
        "reconciled": "Journal",
    }.get(v["status"], "Journal") + f"  ·  {v['scan']}"


def idea(p, d):
    p.button(665, 84, 109, "Back", ("page", "main"))
    if not d.rotations:
        p.text(26, 102, "No complete rotation · Build a search in Markets", 17, AMBER)
        return
    i = d.suggested
    doc = d.rotations[i]
    adjusted = market_search.adapt(doc, market_search.preferences(d.draft or {}))
    pairs, marks, pins = planner.draft_pairs(adjusted) if adjusted["pairs"] else (set(), set(), set())
    groups = planner.ordered_groups(pairs | marks, pins)
    p.line(
        100,
        [
            (26, 365, ("Suggested   /   " if i == 0 else "Experiment   /   ") + doc["title"], TEAL, 19),
            (-642, 222, f"{len(pairs|marks)} books    ·    ~{planner.estimate(groups)}s", TEXT, 16),
        ],
    )
    p.text(26, 133, doc["reason"], 16, TEXT, limit=745)
    p.rule(156)
    for j, (key, left, right) in enumerate(
        (
            ("Core", "Div / Ex    ·    Div / Chaos    ·    Chaos / Ex", "3 books"),
            ("Control", "Vaal against Div, Ex and Chaos", "3 books"),
            ("Test", doc["title"].split(" + ", 1)[-1] + " against Div and Ex", "2 books"),
        )
    ):
        y = 179 + j * 37
        p.line(y, [(26, 104, key, GOLD, 16), (143, 505, left, TEXT, 16), (-771, 106, right, MUTED)])
    p.rule(274)
    edited = adjusted["pairs"] != doc["pairs"]
    p.text(
        26,
        296,
        "Base basket above · Count includes your pins and exclusions. Review the final list in Markets."
        if edited
        else "Markets › Ideas checks recent scans, trading history and hourly signals. Editing works offline.",
        15,
        MUTED,
    )
    p.button(26, 319, 109, "Previous", ("suggested", (i - 1) % len(d.rotations)))
    p.button(143, 319, 109, "Next", ("suggested", (i + 1) % len(d.rotations)))
    p.text(277, 335, f"{i+1} / {len(d.rotations)}", 15, MUTED)
    p.button(390, 319, 190, "Check market signals", "signal_idea")
    p.button(591, 319, 183, "Review and edit", "edit_idea" if pairs else None, bool(pairs))


def nav(p, d, age, expired):
    for x, w, key, label in (
        (26, 116, "main", "Orders"),
        (150, 131, "depth", "Depth"),
        (289, 138, "sizes", "Compare"),
    ):
        p.button(x, 80, w, label, ("page", key), d.view == key or (key == "sizes" and d.view == "model"))
    p.text(
        774,
        96,
        f"Scan {d.record['scan_id']}     {age or 'Quote time unknown'}",
        15,
        AMBER if expired or not age else MUTED,
        BOLD,
        right=True,
        limit=335,
    )


def forecast(p, d, now, age, expired):
    nav(p, d, age, expired)
    if d.view == "depth":
        return depth(p, d, now)
    if d.view == "sizes":
        return sizes(p, d)
    if d.view == "model":
        return model(p, d)
    r = d.record
    w = r["best_loop"]
    change = d.evidence.get("change", {})
    reports = d.evidence.get("reports")
    risk = reports[0] if reports else {}
    short = any(v["margin"] < 0 for v in risk.get("depth", []))
    label = change.get("label", "Focused quote · Original comparison unavailable")
    if change and change.get("failed") is not None and w["profit_benchmark"] < change["profit"] - 1e-9:
        label += f"    ·    Down from {change['profit']:.4f} Div"
    if expired or not age:
        label = "Older or undated quotes · Recheck before posting"
    elif short:
        label = "Insufficient stock at the posted limit · Recheck"
    elif not risk or risk["failed"] is None:
        label = "Depth needs verification"
    elif d.model:
        label = "Comparison staged · Ctrl+Shift+F8 rechecks the route"
    prev = change.get("failed")
    note = f"{prev} / {change['count']} prior legs short" if prev else "Check terms in game"
    p.line(
        134,
        [
            (26, 525, label, AMBER if short or expired or not risk or prev else TEAL, 17),
            (-773, 207, note, MUTED),
        ],
    )
    net = (
        amounts(w.get("surplus", {}))
        if not w.get("funding_orders")
        else f"Prep {w['funding_gold']:,} gold included"
    )
    p.line(
        161,
        [
            (26, 256, net, TEXT, 18),
            (-415, 145, f"{w['profit_benchmark']:.4f} Div", BLUE, 17),
            (-595, 166, f"{w['gold_cost']:,} gold", GOLD, 17),
            (-772, 164, f"{w['efficiency']:.2f} Div/M", TEAL, 17),
        ],
    )
    orders = w["orders"]
    if d.offset >= len(orders):
        d.offset = 0
    priority = risk.get("inspect_first", [None])[0]
    p.line(
        188,
        [
            (26, 68, "STEP"),
            (100, 184, "GIVE"),
            (301, 183, "REQUEST"),
            (-610, 102, "OUT / IN"),
            (-772, 138, "FEE"),
        ],
    )
    for i, o in enumerate(orders[d.offset : d.offset + 4], d.offset):
        y = 212 + 28 * (i - d.offset)
        chosen = d.leg == i
        p.row(y, i, ("leg", i), chosen, 28)
        lead = "Prep" if i < w.get("funding_orders", 0) else str(i + 1)
        p.line(
            y,
            [
                (28, 65, lead + ("   !" if i == priority else ""), AMBER if i == priority else MUTED),
                (100, 180, f"{o['offered']:,} {planner.label(o['give'])}", TEXT),
                (301, 188, f"{o['requested']:,} {planner.label(o['take'])}", TEXT),
                (-610, 102, f"{o['requested']/o['offered']:.5g}", TEXT),
                (-772, 137, quantity(o["fee"]), GOLD),
            ],
        )
    bottom = d.tested
    if not bottom and priority is not None and "at" in risk:
        o = orders[priority]
        depthrow = risk["depth"][priority]
        bottom = (
            f"Check {planner.label(o['give'])} → {planner.label(o['take'])}    ·    "
            f"{quantity(depthrow['stock'])} qualify    ·    {quantity(depthrow['margin'])} spare    ·    "
            + duration(now - risk["at"][priority])
            + " old"
        )
    p.button(26, 323, 147, f"Check step {d.leg+1}", "check_entry")
    p.text(
        190,
        339,
        bottom or "Select an order to check entry",
        15,
        AMBER if short else MUTED,
        limit=400 if len(orders) > 4 else 580,
    )
    p.page(len(orders), d.offset, 4)


def depth(p, d, now, discovery=False):
    i = d.choice if discovery else 0
    if discovery:
        p.text(26, 96, "Discovery estimate    /    Refresh before posting", 18, AMBER, BOLD)
        p.button(663, 80, 111, "Back", "detail")
    reports = d.evidence.get("reports", [])
    if i >= len(reports):
        p.text(26, 162, "No measured leg clocks or depth · Refresh the selected route.", 17, AMBER)
        return
    risk = reports[i]
    idx = risk["inspect_first"][0]
    p.line(
        139,
        [
            (26, 221, "GIVE → TAKE"),
            (-308, 87, "REQUEST"),
            (-411, 94, "QUALIFY"),
            (-496, 80, "SPARE"),
            (-614, 112, "W/O TOP"),
            (-699, 77, "CEILING"),
            (-773, 66, "AGE"),
        ],
    )
    for j, o in enumerate(risk["legs"][d.offset : d.offset + 4], d.offset):
        row = risk["depth"][j]
        y = 166 + 31 * (j - d.offset)
        p.row(y, j, ("leg", j), j == d.leg)
        marker = "!  " if j == idx else ""
        p.line(
            y,
            [
                (
                    27,
                    187,
                    marker + planner.label(o["give"]) + " → " + planner.label(o["take"]),
                    AMBER if marker else TEXT,
                ),
                (-308, 85, quantity(o["requested"]), TEXT),
                (-411, 92, quantity(row["stock"]), TEXT),
                (-496, 77, quantity(row["margin"]), PINK if row["margin"] < 0 else TEAL),
                (
                    -614,
                    106,
                    quantity(row["without_top"]),
                    AMBER if row["without_top"] < o["requested"] else TEXT,
                ),
                (-699, 77, quantity(row["request_without_top"]), BLUE),
                (-773, 65, duration(now - risk["at"][j]), MUTED),
            ],
        )
    j = d.leg if d.leg < len(risk["legs"]) else idx
    leg = risk["legs"][j]
    row = risk["depth"][j]
    unit = planner.label(leg["take"])
    txt = (
        f"Step {j+1}    ·    {leg['offered']:,} {planner.label(leg['give'])} for {leg['requested']:,} {unit}"
    )
    if leg.get("unknown"):
        txt += "    ·    " + leg["unknown"] + " · recheck"
    elif leg.get("assessment") == "rounding_sensitive":
        txt += "    ·    Display rounding can change coverage"
    elif row["margin"] < 0:
        txt += f"    ·    Single-limit ceiling {row['max_request']:,} {unit}"
    else:
        txt += f"    ·    {leg['best']:.5g} best    ·    {leg['top_stock']:,} at best"
    prior = d.evidence.get("change", {}).get("prior", [])
    if j < len(prior):
        original = prior[j]
        txt += f"    ·    Prior {original['offered']:,} → {original['requested']:,}"
    p.rule(282)
    p.text(26, 300, txt, 16, TEXT, BOLD, limit=746)
    shocks = d.evidence.get("shocks", [])
    note = "Without top price    ·    Stock at the same limit and revised ceiling, in requested units."
    if j < len(shocks):
        shock = shocks[j]
        impact = (
            "Cannot cover route"
            if not shock["covered"]
            else "Needs additional float"
            if not shock["available"]
            else f"Wallet mark {shock['portfolio_change']:.4f} Div    ·    {quantity(shock['gold'])} gold"
        )
        note = f"Without top price    ·    Ask {shock['requested']:,} {unit}    ·    {impact}"
        if shock.get("extra_units"):
            note += "   ·   Extra " + amounts(shock["extra_units"])
    p.text(26, 338, note, 15, AMBER, limit=561 if len(risk["legs"]) > 4 else 746)
    p.page(len(risk["legs"]), d.offset, 4)


def sizes(p, d):
    rows = d.evidence.get("models", [])
    if not rows:
        p.text(26, 153, "No funded comparisons for these books · Refresh before changing terms.", 17, AMBER)
        return
    leg = d.evidence["reports"][0]["inspect_first"][0]
    w = d.record["best_loop"]
    old = w["orders"][leg]
    p.text(
        26,
        137,
        f"Modeled only   /   {planner.label(old['give'])} → {planner.label(old['take'])}   ·   select a size for all steps",
        16,
        AMBER,
        BOLD,
    )
    p.line(
        163,
        [
            (27, 141, "OBJECTIVE"),
            (-273, 100, "GIVE → ASK"),
            (-360, 80, "QUALIFY"),
            (-459, 92, "NET"),
            (-555, 89, "DIV"),
            (-665, 103, "GOLD"),
            (-772, 100, "DIV / M"),
        ],
    )
    for i, m in enumerate(rows[:4]):
        y = 188 + 31 * i
        o = m["terms"][leg]
        p.row(y, i, ("model", i))
        label = " / ".join(x.capitalize() for x in m["objectives"])
        net = amounts(m["delta"]) if len(m["delta"]) <= 1 else "Mixed"
        p.line(
            y,
            [
                (27, 141, label, TEXT),
                (-273, 100, f"{o['offered']:,} → {o['requested']:,}", TEXT),
                (-360, 80, quantity(m["depth"][leg]["stock"]), TEAL),
                (-459, 92, net, TEXT),
                (-555, 89, f"{m['profit_div']:.4f}", BLUE),
                (-665, 103, quantity(m["gold"]), GOLD),
                (-772, 100, f"{m['div_per_million']:.2f}", TEXT),
            ],
        )
    p.rule(300)
    funding = (
        f"Prep {w['funding_gold']:,} gold · Mark {w['funding_change']:.4f} Div"
        if w.get("funding_orders")
        else "No prep"
    )
    p.text(
        26,
        320,
        f"Trade {w['profit_benchmark']:.4f} Div    ·    {funding}    ·    Inputs {amounts(portfolio.external(w['orders']))}",
        16,
        TEXT,
        limit=744,
    )
    p.text(
        26,
        345,
        "Net shows the wallet change. Div measures trade profit. Recheck any different terms.",
        15,
        MUTED,
    )


def model(p, d):
    m = d.evidence["models"][d.leg]
    terms = m["terms"]
    p.line(
        138,
        [
            (26, 410, "Modeled   /   " + " · ".join(m["objectives"]), AMBER, 17),
            (-772, 328, f"{m['capital_div']:.4f} Div funded   ·   {m['gold']:,} gold", GOLD, 16),
        ],
    )
    p.line(
        166,
        [
            (26, 480, "Inputs   ·   " + amounts(portfolio.external(terms)), TEXT),
            (-772, 253, "Net   " + amounts(m["delta"]), BLUE),
        ],
    )
    for i, o in enumerate(terms[d.offset : d.offset + 4], d.offset):
        y = 196 + 29 * (i - d.offset)
        p.row(y, i, h=29)
        p.line(
            y,
            [
                (27, 57, "Prep" if i < m["funding_orders"] else str(i + 1), MUTED),
                (97, 180, f"{o['offered']:,} {planner.label(o['give'])}", TEXT),
                (302, 180, f"{o['requested']:,} {planner.label(o['take'])}", TEXT),
                (-600, 103, f"{o['requested']/o['offered']:.5g}", TEXT),
                (-770, 144, f"{o['fee']:,} gold", GOLD),
            ],
        )
    p.button(26, 320, 155, "Stage recheck", "recheck", True)
    p.text(198, 336, "Ctrl+Shift+F8 checks the route. Sizing can differ.", 15, MUTED)
    p.page(len(terms), d.offset, 4)


def journal(p, d, now, age, expired):
    p.button(675, 80, 99, "Back", ("page", "journal" if d.view in ("exits", "posting") else "main"))
    if not d.journal:
        p.text(26, 105, "Order journal    /    Shadow only", 19, GOLD, BOLD)
        p.text(
            26,
            172,
            "Journal unavailable · Check the session recorder"
            if not desk_journal.current(d.health, now)
            else "No posting observed yet. This view updates during a normal tracked session.",
            16,
            MUTED,
        )
        return
    idx = d.journal_index()
    v = d.journal[idx]
    orders = v["orders"]
    if d.view == "exits":
        return exits(p, d, v, age, expired or not desk_journal.current(d.health, now))
    if d.view == "posting":
        return posting(p, d, v)
    if len(d.journal) > 1:
        for x, step, title in ((469, -1, "Previous"), (571, 1, "Next")):
            key = d.journal[(idx + step) % len(d.journal)]["attempt_id"]
            p.button(x, 80, 94, title, ("attempt", key))
    stale = not desk_journal.current(d.health, now)
    seen = d.health.get("at")
    last = orders[-1].get("last_seen") if orders else None
    msg = (
        ("Feed uncertain" if stale else "Card") + " " + clock(last or seen)
        if last or seen
        else "No feed clock"
    )
    p.text(
        26,
        97,
        f"Shadow    /    Scan {v['scan']}    ·    {msg}",
        17,
        AMBER if stale else BLUE,
        BOLD,
        limit=429,
    )
    status = v["status"]
    label = {
        "awaiting_collection": "Awaiting pickup",
        "between_legs": "Collected",
        "awaiting_wallet": "Check wallet",
        "route_observed": "Route · review",
        "reconciled": "Paired · review",
        "partial": "Partial fill",
        "recovery": "Returned",
        "review": "Needs review",
    }.get(status, status.capitalize())
    p.line(
        135,
        [
            (26, 184, label, TEXT, 17),
            (-400, 208, quantity(v.get("observed_charges")) + " charged", GOLD),
            (-579, 170, quantity(v.get("observed_credits")) + " credited", TEAL),
            (-771, 181, quantity((v.get("totals") or {}).get("net_gold")) + " net gold", GOLD),
        ],
    )
    p.line(
        164,
        [
            (26, 182, "ORDER"),
            (-347, 132, "GIVE → ASK"),
            (-499, 143, "SPENT → GOT"),
            (-609, 100, "BACK"),
            (-773, 158, "FEE / CREDIT"),
        ],
    )
    if d.offset >= len(orders):
        d.offset = 0
    for j, o in enumerate(orders[::-1][d.offset : d.offset + 4], d.offset):
        y = 189 + 30 * (j - d.offset)
        p.row(y, j, ("posting", o["order_id"]))
        partial = o.get("last_observed_fill", {}) if not o.get("first_terminal") else {}
        a, b = o.get("spent", partial.get("spent")), o.get("received", partial.get("received"))
        p.line(
            y,
            [
                (26, 175, f"{len(orders)-j}   {planner.label(o['give'])} → {planner.label(o['take'])}", TEXT),
                (-347, 134, f"{quantity(o['offered'])} → {quantity(o['requested'])}", TEXT),
                (-499, 140, f"{quantity(a)} → {quantity(b)}", BLUE),
                (-609, 100, quantity(o.get("returned")), TEAL),
                (-773, 154, f"{quantity(o['fee'])} / {quantity(o.get('credit'))}", GOLD),
            ],
        )
    p.rule(299)
    note = "Check Trade history. Shadow observations do not update official totals."
    if status == "review":
        note = (v.get("issues") or ["Review incomplete evidence"])[0]
    elif v.get("totals"):
        note = "Paired wallet   ·   " + amounts(v["totals"]["net"]) + "   ·   Review before booking"
    elif orders:
        last = orders[-1]
        unit = planner.label(last["give"])
        if status in ("listed", "partial"):
            part = last.get("last_observed_fill", {})
            residual = quantity(last["offered"] - part.get("spent", 0))
            note = f"Last seen {residual} {unit} open · Wait or cancel manually. Reserve until pickup."
        elif desk_journal.returned(v):
            note = f"{last['returned']} {unit} back · Confirm free balances before relisting."
        elif status in ("awaiting_collection", "cancelled"):
            first = last.get("first_display", {})
            note = f"Card showed {quantity(first.get('buy_badge'))} {planner.label(last['take'])} / {quantity(first.get('sell_badge'))} {unit} back · Collect and check wallet."
        elif status == "awaiting_wallet":
            note = "Check currency stash and bag together for settlement."
    if desk_journal.returned(v):
        p.button(26, 319, 130, "Compare exits", ("page", "exits"), True)
    left = 170 if desk_journal.returned(v) else 26
    p.text(
        left,
        336,
        note,
        15,
        AMBER if status != "reconciled" else TEAL,
        limit=(590 if len(orders) > 4 else 772) - left,
    )
    p.page(len(orders), d.offset, 4)


def posting(p, d, v):
    o = next((row for row in v["orders"] if row["order_id"] == d.posting), None)
    p.text(26, 96, f"Shadow    /    Scan {v['scan']}    ·    Posting detail", 18, BLUE, BOLD)
    if not o:
        p.text(26, 169, "Evidence changed · Check the journal", 16, AMBER)
        return
    x, y = planner.label(o["give"]), planner.label(o["take"])

    def bounds(key):
        span = o.get(key)
        if not span or None in span:
            return "—"
        return " – ".join(dict.fromkeys(duration(n) for n in span))

    part = o.get("last_observed_fill") or {}
    fields = [
        (
            "Posted",
            f"{quantity(o['offered'])} {x} → {quantity(o['requested'])} {y}",
            "Last seen",
            clock(o["last_seen"]) if o.get("last_seen") else "—",
        ),
        (
            "Last partial",
            f"{quantity(part.get('spent'))} {x} → {quantity(part.get('received'))} {y}",
            "Market wait",
            bounds("market_wait_s"),
        ),
        (
            "Collected",
            f"{quantity(o.get('received'))} {y}   ·   {quantity(o.get('returned'))} {x} back",
            "Pickup delay",
            bounds("collection_delay_s"),
        ),
        (
            "Gold",
            f"{quantity(o['fee'])} charged   ·   {quantity(o.get('credit'))} credited",
            "Net fee",
            quantity(o.get("net_fee")),
        ),
    ]
    for j, (label, a, second, b) in enumerate(fields):
        mid = 153 + j * 40
        p.row(mid, j, h=39)
        p.line(
            mid,
            [
                (26, 104, label, MUTED),
                (135, 296, a, GOLD if j == 3 else TEXT, 16),
                (446, 110, second, MUTED),
                (-772, 211, b, TEXT),
            ],
        )
    ratio = o.get("predicted_rate")
    p.text(
        26,
        316,
        f"Output / input    ·    Posted {o['requested']/o['offered']:.6g}"
        + (f"    ·    Planned {ratio:.6g}" if ratio else ""),
        16,
        AMBER if ratio and ratio != o.get("posted_rate") else MUTED,
    )
    p.text(
        26,
        343,
        "Partial and collected amounts overlap. Only collected evidence supports reusing funds.",
        15,
        MUTED,
    )


def exits(p, d, v, age, expired):
    p.text(26, 96, "Recovery   /   Modeled only", 18, AMBER, BOLD)
    p.text(651, 96, age or "No fresh quotes", 15, MUTED, right=True)
    if not desk_journal.returned(v):
        p.text(26, 155, "Order status changed · Return to the journal.", 17, AMBER)
        return
    try:
        note, rows = desk_journal.choices(v, d.evidence, d.paired, d.record, d.wallet)
    except (KeyError, TypeError, ValueError, ArithmeticError):
        note, rows = "Insufficient evidence for a funded comparison.", []
    if expired and rows:
        note, rows = "Check current journal and quote before comparing exits.", []
    if rows and any(
        other["attempt_id"] != v["attempt_id"]
        and other["status"]
        in ("listed", "partial", "awaiting_collection", "awaiting_wallet", "between_legs", "recovery")
        for other in d.journal
    ):
        note, rows = "Other capital may be committed. Resolve open attempts first.", []
    o = v["orders"][-1]
    x, y = o["give"], o["take"]
    if rows and d.free.get(x, 0) < o["returned"]:
        note, rows = "Check available units and pending trade reservations.", []
    p.text(
        26,
        134,
        f"{o['returned']:,} {planner.label(x)} returned    ·    {v['observed_charges']:,} charged    ·    {v['observed_credits']:,} credited",
        17,
        TEXT,
        limit=742,
    )
    p.line(
        164,
        [
            (26, 234, "EXIT"),
            (-347, 110, "RECEIVE"),
            (-476, 118, "NEW GOLD"),
            (-620, 128, "TOTAL GOLD"),
            (-773, 144, "CHANGE · DIV"),
        ],
    )
    for j, r in enumerate(rows[d.offset : d.offset + 4], d.offset):
        terms = r["terms"]
        route = (
            "Keep"
            if not terms
            else (
                " → ".join(
                    [f"{t['offered']:,} {planner.label(t['give'])}" for t in terms] + [planner.label(y)]
                )
            )
        )
        if not r["covered"]:
            route += " · resting"
        y0 = 189 + 29 * (j - d.offset)
        p.row(y0, j, h=29)
        delta = r["additional_div"]
        p.line(
            y0,
            [
                (26, 210, route, TEXT if r["covered"] else AMBER),
                (-347, 105, quantity(terms[-1]["requested"]) if terms else "—", TEXT),
                (-476, 117, quantity(r["additional_gold"]), GOLD),
                (-620, 119, quantity(r["total_gold"]), GOLD),
                (-773, 129, f"({-delta:.5f})" if delta < 0 else f"{delta:.5f}", PINK if delta < 0 else BLUE),
            ],
        )
    if not rows:
        p.text(26, 232, note, 16, AMBER, limit=742)
    if x in d.supported and y in d.supported:
        p.button(26, 319, 159, "Stage sale check", "exit_scan")
    p.text(
        200,
        335,
        "Change vs keeping · Gold includes sunk fees"
        if rows
        else "Recheck after collecting and confirming funds",
        15,
        MUTED,
        limit=380,
    )
    p.page(len(rows), d.offset, 4)
