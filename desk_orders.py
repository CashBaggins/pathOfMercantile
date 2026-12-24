"""At-a-glance quote evidence. Only the engine's focused orders are instructions."""
import desk_observer
from desk_pages import PINK, amounts, duration
from scan_planner import label
from wallet_panel import AMBER, BLUE, BOLD, GOLD, HEADER, MUTED, SERIF, TEAL, TEXT


def terms(order):
    return (
        f"{order['offered']:,} {label(order['give'])} → " f"{order['requested']:,} {label(order['take'])}"
    )


def changed(evidence, winner):
    before = evidence.get("change")
    if not before:
        return "Original estimate unavailable. Check all amounts."
    old, current = before["prior"], winner["orders"]
    if [(o["give"], o["take"]) for o in old] != [(o["give"], o["take"]) for o in current]:
        return "Order sequence changed. Review every step."
    updates = []
    for i, (a, b) in enumerate(zip(old, current), 1):
        if a == b:
            continue
        for k, field, verb in (("requested", "take", "request"), ("offered", "give", "give")):
            if a[k] != b[k]:
                updates.append(f"{i}  {verb} {b[k]:,} {label(b[field])} (was {a[k]:,})")
                break
        else:
            updates.append(f"{i}  fee {b['fee']:,} (was {a['fee']:,})")
    if not updates:
        return "Amounts and fees unchanged. Recheck available stock."
    return (
        "Changed    "
        + "    ·    ".join(updates[:3])
        + (f"    ·    {len(updates)-3} more" if len(updates) > 3 else "")
    )


def risk_line(evidence, index, now):
    reports = evidence.get("reports") or []
    if index is None or index >= len(reports):
        return "Stock unknown. Verify the route before posting.", AMBER
    report = reports[index]
    i = report["inspect_first"][0]
    leg, depth = report["legs"][i], report["depth"][i]
    unit = label(leg["take"])
    n, stock = leg["requested"], depth["stock"]
    age = now - report["at"][i]
    if age < 0 or report.get("failed") is None:
        return "Unverified stock or quote time. Recheck before posting.", AMBER
    spare = depth["margin"]
    coverage = f"{abs(spare):,} short" if spare < 0 else f"{spare:,} spare"
    return (
        f"Step {i+1}   ·   Need {n:,} {unit}, {stock:,} shown   ·   {coverage}"
        f"   ·   {depth['without_top']:,} left without best price   ·   {duration(age)} old",
        PINK if spare < 0 else AMBER,
    )


def alternative(evidence, winner):
    """Only describe a funded, same-stake single change already supplied for comparison."""
    reports = evidence.get("reports")
    if not reports:
        return
    i = reports[0]["inspect_first"][0]
    old = winner["orders"]
    for model in evidence.get("models", []):
        new = model["terms"]
        if (
            len(new) != len(old)
            or new[:i] != old[:i]
            or new[i + 1 :] != old[i + 1 :]
            or any(new[i][k] != old[i][k] for k in ("give", "take", "offered"))
            or model["depth"][i]["stock"] <= reports[0]["depth"][i]["stock"]
            or any(r["margin"] < 0 for r in model["depth"])
        ):
            continue
        difference = winner["profit_benchmark"] - model["profit_div"]
        if difference < 0:
            continue
        gap = f"{difference:.4f} Div"
        a, b = winner.get("surplus", {}), model.get("delta", {})
        if len(a) == 1 and a.keys() == b.keys() and not winner.get("funding_orders"):
            unit = next(iter(a))
            gap = f"{a[unit] - b[unit]:,} {label(unit)}"
        unit = label(new[i]["take"])
        extra = model["depth"][i]["stock"] - reports[0]["depth"][i]["stock"]
        delta = f"{gap} lower quote" if difference else "Same quote"
        return (
            f"Model only    ·    Step {i+1} ask {new[i]['requested']:,} {unit}"
            f"    ·    {delta}    ·    {extra:,} more {unit} in stock"
        )


def observed(view, orders):
    """Display the journal's interpretation, without making a settlement claim."""
    if not view:
        return None
    state = view["status"]
    if state == "review":
        return "Order evidence uncertain. Check the exchange and order activity.", AMBER
    if state == "route_observed":
        return "Exchange receipts seen across a recording gap. Review settlement in trade history.", AMBER
    if state == "awaiting_wallet":
        return "Open currency stash and inventory together to check settlement.", GOLD
    if state == "reconciled":
        total = view["totals"]
        return (
            f"Wallet matched    ·    {amounts(total['net'])}    ·    {total['net_gold']:,} gold spent    ·    Review trade history",
            TEAL,
        )
    last = view["orders"][-1]
    i = last["leg"]
    name = f"Step {i}"
    unit = label(last["give"])
    if state == "partial":
        part = last["last_observed_fill"]
        remaining = last["offered"] - part["spent"]
        return (
            f"{name} partially filled    ·    {part['received']:,} {label(last['take'])} seen"
            f"    ·    {remaining:,} {unit} still listed at last read. Check before reposting.",
            AMBER,
        )
    if state == "listed":
        return f"{name} listed   ·   {terms(last)}   ·   Check fill before using proceeds.", GOLD
    if state == "awaiting_collection":
        return f"{name} ended. Collect in game and check the amounts received.", GOLD
    if last.get("returned"):
        return (
            f"{name}    ·    {last['returned']:,} {unit} returned. Check free balances and reprice.",
            AMBER,
        )
    if state == "cancelled":
        return f"{name} cancelled. Check for returns before placing another order.", AMBER
    if state == "between_legs" and 0 < i < len(orders):
        return f"{name} collected. Verify funds and prices for step {i+1}.", TEAL
    return "Check order activity before continuing.", AMBER


def editor_lines(check, orders):
    if check.get("ambiguous"):
        return "Repeated currency pair. Check the intended step manually.", "", AMBER
    i, actual = check["step"], check["actual"]
    plan = orders[i]
    if check["changed"]:
        caption = f"STOP    ·    Step {i+1} differs    ·    Entered {terms(actual)}    ·    {actual['fee']:,} gold"
        return (
            caption,
            f"Planned {terms(plan)}    ·    {plan['fee']:,} gold    ·    Check before posting",
            PINK,
        )
    if check["above_display"]:
        return f"Step {i+1} matches the plan but asks above the displayed rate. It may not fill.", "", AMBER
    hint = "Market price unreadable" if check["above_display"] is None else "Verify stock in game"
    return f"Step {i+1} fields match    ·    {hint}    ·    Fill unconfirmed", "", MUTED


def draw(p, d, now, age, expired, warning):
    r = d.record
    winner = r["best_loop"]
    orders = winner["orders"]
    if d.offset >= len(orders):
        d.offset = 0
    evidence = d.evidence
    reports = evidence.get("reports")
    risk = reports[0] if reports else {}
    priority = risk.get("inspect_first", [None])[0]
    short = any(e["margin"] < 0 for e in risk.get("depth", []))
    stale = expired or not age
    activity = observed(desk_observer.activity(d, now), orders)
    check = d.rendered_check = desk_observer.compare(d, now)
    mismatch = check["step"] if check and check.get("changed") else None
    p.draw.rectangle((0, 0, 800, 64), fill=HEADER)
    p.text(26, 20, f"Scan {r['scan_id']}   /   Manual orders", 21, GOLD, SERIF, limit=254)
    surplus = amounts(winner["surplus"]) if winner.get("surplus") else ""
    quote = (surplus + "   /   " if surplus else "") + f"{winner['profit_benchmark']:.4f} Div"
    p.line(
        21,
        [
            (-467, 180, "Quote    " + quote, BLUE, 16),
            (-599, 145, f"{winner['gold_cost']:,} gold", GOLD, 16),
            (-774, 166, age.replace("Oldest quote", "Oldest") or "Unknown age", AMBER if stale else MUTED),
        ],
    )
    p.text(26, 48, changed(evidence, winner), 15, TEXT, BOLD)
    p.line(
        82,
        [
            (26, 50, "STEP"),
            (89, 202, "GIVE"),
            (301, 199, "REQUEST"),
            (-600, 94, "GOLD FEE"),
            (-703, 95, "IN STOCK"),
            (-772, 65, "AGE"),
        ],
    )
    for i, o in enumerate(orders[d.offset : d.offset + 4], d.offset):
        y = 108 + 28 * (i - d.offset)
        p.row(y, i, ("leg", i), mismatch is None and d.leg == i, 28)
        if i == mismatch:
            p.draw.rectangle((21, y - 14, 779, y + 13), fill="#392629")
            p.draw.rectangle((21, y - 14, 24, y + 13), fill=PINK)
        stock, clock = "—", "—"
        if risk.get("failed") is not None and risk["at"][i] <= now:
            stock = f"{risk['depth'][i]['stock']:,}"
            clock = duration(now - risk["at"][i])
        lead = f"{i+1}" + (" prep" if i < winner.get("funding_orders", 0) else "")
        p.line(
            y,
            [
                (
                    28,
                    57,
                    lead + " !" if i == mismatch else lead,
                    PINK if i == mismatch else GOLD if d.leg == i else MUTED,
                ),
                (89, 204, f"{o['offered']:,} {label(o['give'])}", TEXT, 17),
                (301, 199, f"{o['requested']:,} {label(o['take'])}", TEXT, 17),
                (-600, 94, f"{o['fee']:,}", GOLD, 16),
                (-703, 96, stock, AMBER if i == priority else TEXT, 16),
                (-772, 62, clock, MUTED),
            ],
        )
    message, color = risk_line(evidence, 0, now)
    p.text(26, 219, message, 15, color, BOLD)
    model = alternative(evidence, winner) if risk.get("failed") is not None else None
    p.text(
        26,
        242,
        "Old or undated quotes. Recheck before posting."
        if stale
        else d.tested or model or "Visible stock can change. A quote does not guarantee a fill.",
        15,
        AMBER if stale else BLUE,
        BOLD,
    )
    p.rule(257)
    note = d.notice if warning else d.block
    if d.model:
        note = "Comparison staged. Ctrl+Shift+F8 rechecks the original route."
    if short:
        note = "Insufficient stock at this price. Recheck."
    elif stale or risk.get("failed") is None:
        note = note or "Press Ctrl+Shift+F8 to check the route again."
    instruction = (
        note or f"Check step {d.leg+1} in game. Post manually only after verifying price and stock."
    )
    live, detail, ink = "", "", MUTED
    if check:
        live, detail, ink = editor_lines(check, orders)
    elif not activity:
        live = "No reliable editor reading    ·    Check amounts and fee by hand"
    if detail:
        # A fresh discrepancy always outranks a general action or journal update.
        first, second = (live, ink), (detail, TEXT)
    else:
        first = activity or (instruction, AMBER if note else TEAL)
        second = (
            (live, ink)
            if live
            else (
                instruction if note else "Observed only    ·    Review order activity for evidence",
                AMBER if note else MUTED,
            )
        )
    p.text(26, 272, first[0], 17, first[1], BOLD)
    p.text(26, 296, second[0], 15, second[1], BOLD)
    step = check.get("step", d.leg) if check else d.leg
    p.button(26, 319, 136, f"Check {step+1} by hand", ("check_entry", step))
    p.button(170, 319, 92, "Depth", ("page", "depth"))
    p.button(270, 319, 114, "Compare", ("page", "sizes"))
    p.button(392, 319, 166, "Order activity", ("page", "journal"))
    p.page(len(orders), d.offset, 4)
