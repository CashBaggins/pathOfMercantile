"""Native views of the engine's supported-order assessment. Details are read-only."""
from desk_decision import equivalent, figure, fits, split_lines
from desk_pages import PINK, amounts
from scan_planner import EX, label
from wallet_panel import AMBER, BLUE, BOLD, GOLD, MUTED, SERIF, TEAL, TEXT


def div(value):
    return figure(value, 6) + " Div"


def terms(o):
    return f"{o['offered']:,} {label(o['give'])} → {o['requested']:,} {label(o['take'])}"


def split_for(d, a):
    # On a failed refresh the split describes the rejected selection, never a replacement.
    source = d.record["plan"].get("selected")
    if source is None and d.choice is not None:
        source = d.ideas[d.choice]
    for probe in a["splits"]:
        if (
            probe.get("comparison_only")
            and probe["split"].get("comparison_only")
            and (source == probe["source"] or source is None and not d.ideas)
        ):
            return probe


def exposure(detail):
    tags = []
    for key, desc in (("needs_best", "Needs best price"), ("rounding_sensitive", "Rounding risk")):
        steps = [str(i + 1) for i, point in enumerate(detail["depth"]) if point[key]]
        if steps:
            tags.append(f"{desc} on step{'s' if len(steps)>1 else ''} {', '.join(steps)}")
    return "    ·    ".join(tags) or "Visible stock covers each posting. Fills remain uncertain."


def posting_risk(item, assessment):
    prep = f"{item['funding_gold']:,} prep gold" if item["funding_orders"] else "No prep"
    message = f"{item['postings']} posts    ·    {prep}"
    stress = assessment["rounding_stress"]
    if stress:
        alternative = stress["alternative"]
        result = div(alternative["trading_div"]) if alternative else "no qualifying plan"
        message += "    ·    Adverse rounding    " + result
    return message + "    ·    Check each fill"


def net(detail):
    parts = []
    for currency, n in detail["delta"].items():
        if n:
            verb = "Spend" if n < 0 else "Retain" if currency in detail["retained"] else "Receive"
            parts.append(f"{verb} {abs(n):,} {label(currency)}")
    return "    ·    ".join(parts) or "No change"


def candidate_line(p, y, text, x, width, color):
    if fits(text, width):
        p.text(x, y, text, 16, color, BOLD, limit=width)
    else:
        one, *rest = split_lines(text, width)
        p.text(x, y - 8, one, 13, color, BOLD, limit=width)
        second = rest[0] if len(rest) == 1 else "Full route in Summary"
        p.text(x, y + 8, second, 13, color, BOLD, limit=width)


def candidates(p, d, a, age, expired, warning):
    lost = a["status"] == "selection_unavailable"
    title = "Supported estimates    ·    Focused recheck required"
    if lost:
        selected = d.record["plan"]["selected"]
        action = "Choose a replacement" if d.awaiting_choice else "Recheck staged"
        title = (f"Exact terms unavailable    ·    {action}" if d.record["plan"].get("option_change")
                 else f"Original {div(selected['profit'])} unavailable    ·    {action}")
    p.text(
        26, 90, f"Scan {d.record['scan_id']}    /    {title}", 16, AMBER if lost else TEAL, BOLD, limit=537
    )
    p.text(
        774,
        90,
        age or "Quote time unknown",
        14,
        AMBER if expired or not age else MUTED,
        BOLD,
        right=True,
        limit=202,
    )
    p.line(
        116,
        [
            (26, 268, "ALTERNATIVES" if lost else "CANDIDATE"),
            (-387, 87, "FUNDS"),
            (-446, 53, "POSTS"),
            (-561, 109, "QUOTE · DIV"),
            (-663, 96, "GOLD"),
            (-774, 105, "DIV / M GOLD"),
        ],
    )
    for i, (idea, item) in enumerate(zip(d.ideas, a["candidates"])):
        y = 145 + i * 37
        active = d.choice == i
        p.row(y, i, i, active and not d.awaiting_choice, 36)
        ink = (GOLD if d.awaiting_choice else TEAL) if active else TEXT
        route = idea["route"]
        path = " → ".join(map(label, route + route[:1]))
        if i == a["same_route_index"]:
            p.text(27, y - 8, "Same route   /   Revised plan", 12, AMBER, BOLD, limit=264)
            line = path if fits(path, 264) else "Full route in Summary"
            p.text(27, y + 8, line, 14, ink, BOLD, limit=264)
        else:
            candidate_line(p, y, path, 27, 264, ink)
        funds = [f"{n:,} {label(k)}" for k, n in item["required"].items() if n]
        if len(funds) > 2 or any(not fits(line, 89) for line in funds):
            funds = [f"{len(funds)} currencies" if len(funds) > 1 else "See summary"]
        for j, line in enumerate(funds):
            p.text(
                387, y + (j * 16 - 8 if len(funds) == 2 else 0), line, 14, TEXT, BOLD, right=True, limit=89
            )
        p.line(
            y,
            [
                (-446, 50, str(item["postings"]), ink),
                (-561, 107, figure(item["trading_div"], 6), BLUE, 16),
                (-663, 96, figure(item["gross_gold"], 0), GOLD, 16),
                (-774, 105, figure(item["div_per_million"], 3), TEXT, 16),
            ],
        )
    item = a["candidates"][d.choice]
    p.rule(240)
    ex = equivalent(item["trading_div"], (d.record.get("rates") or {}).get(EX))
    movement = net(item)
    if lost and a["inventory_comparison"] and not item["retained"]:
        movement += "    ·    No materials left over"
    p.line(
        256,
        [
            (26, 120, f"{ex} Ex equiv.", BLUE),
            (
                156,
                617,
                movement
                if fits(movement, 617)
                else "Multiple holdings    ·    See Summary for the full net change",
                TEXT,
                16,
            ),
        ],
    )
    path = "      /      ".join(map(terms, item["terms"]))
    if not fits(path, 650):
        path = f"{item['postings']} postings including {item['funding_orders']} prep    ·    Full amounts in Summary"
    p.line(279, [(26, 80, "PREVIEW"), (116, 655, path, TEXT)])
    note = d.record["plan"].get("option_change") or exposure(item)
    if expired or not age:
        note = "Older prices. Recheck required.    " + note
    p.text(26, 302, d.notice if warning else note, 14, AMBER if warning or expired else MUTED, BOLD)
    x = 26
    for key, name in (
        ("Summary", "Summary"),
        ("Risks", "Risks"),
        ("Split", "Original split" if lost else "Split model"),
        ("Inventory", "Original holdings" if lost else "Inventory model"),
    ):
        if key == "Split" and not split_for(d, a) or key == "Inventory" and not a["inventory_comparison"]:
            continue
        w = 139 if key == "Inventory" else 115 if key == "Split" else 96
        p.button(x, 322, w, name, "detail" if key == "Risks" else ("review", key))
        x += w + 8
    if d.awaiting_choice:
        p.button(584, 322, 190, "Stage first alternative", 0, True)
    else:
        p.text(774, 338, "Recheck required", 14, MUTED, BOLD, right=True, limit=187)


def empty(p, d, a, age):
    lost = a["status"] == "selection_unavailable"
    change = d.record.get("plan", {}).get("option_change")
    p.text(26, 110, "Terms unavailable" if change else "Selected route lost" if lost else "No supported profit",
           22, AMBER, SERIF)
    p.text(774, 110, age or "Quote time unknown", 15, MUTED, BOLD, right=True)
    p.text(
        26,
        153,
        change if change else "Nothing to post from this check. Recheck other routes in Shortlist."
        if lost and d.shortlist and d.shortlist.key
        else "No qualifying alternative. Nothing to post." if lost
        else "No funded, profitable plan in the verified books.",
        18,
        TEXT,
        BOLD,
    )
    hint = "No supported size cleared stock, wallet and profit checks together."
    if d.record.get("over_budget"):
        hint = "Some sizes exceeded available gold. The engine found no eligible plan."
    elif d.record.get("reserved"):
        reason = d.evidence.get("reservation") or "Some balances unavailable for sizing"
        hint = reason + ". Check free balances before rechecking."
    elif d.partial:
        hint = "Some markets are missing. Review gaps to stage a repair."
    elif split_for(d, a):
        hint = "The combined price needs multiple postings. See the split comparison."
    p.text(26, 188, hint, 16, MUTED, BOLD)
    p.button(26, 248, 161, "Discovery", "discover", True)
    if a["inventory_comparison"]:
        p.button(197, 248, 162, "Inventory model", ("review", "Inventory"))
    if split_for(d, a):
        p.button(370, 248, 150, "Split model", ("review", "Split"))
    if a["inventory_comparison"] or split_for(d, a):
        p.text(26, 319, "Comparisons cannot be posted or logged as a trade.", 15, MUTED)


def summary(item, change):
    yield (
        "Trading quote",
        f"{div(item['trading_div'])}    ·    {figure(item['div_per_million'],3)} Div / M gold",
        BLUE,
    )
    yield (
        "Fees if posted",
        f"{item['gross_gold']:,} gold for {item['postings']} posts    ·    Includes {item['funding_gold']:,} prep gold",
        GOLD,
    )
    if change:
        yield (
            "Change vs selection",
            f"{div(change['trading_div'])}    ·    {figure(change['gross_gold'],0)} gold    ·    {figure(change['div_per_million'],3)} Div / M gold",
            TEXT,
        )
    yield (
        "Starting funds",
        "    /    ".join(f"{n:,} {label(k)}" for k, n in item["required"].items())
        + "    ·    "
        + div(item["capital_div"]),
        TEXT,
    )
    yield "Net if filled", net(item), TEXT
    yield (
        "Wallet mark",
        f"{div(item['portfolio_div'])}    ·    Includes {div(item['composition_div'])} from composition",
        BLUE,
    )
    yield "Prep movement", f"{div(item['funding_div'])}    ·    Cycle alone {div(item['cycle_div'])}", MUTED
    yield (
        "Direct sale premium",
        f"{div(item['sale_premium_div'])}    ·    Figures overlap. Do not add them.",
        MUTED,
    )
    yield "Liquid change", f"{div(item['liquid_mark_div'])}    ·    Before any hypothetical sales", TEXT
    for i, o in enumerate(item["terms"], 1):
        yield f"Preview {i}", f"{terms(o)}    ·    {o['fee']:,} gold", TEXT


def scenario(name, case):
    alt = case["alternative"]
    if not alt:
        yield name, "No qualifying plan under this change", PINK
        return
    yield (
        name,
        f"{div(alt['trading_div'])}    ·    {alt['gross_gold']:,} gold    ·    {alt['postings']} posts",
        BLUE,
    )
    yield "Repriced route", "    /    ".join(map(terms, alt["terms"])), TEXT


def risks(item, a, index):
    if index == 0 and a["rounding_stress"]:
        yield from scenario("If rounding worsens", a["rounding_stress"])
    for case in a["best_price_removed"]:
        yield "Without best price", " → ".join(map(label, case["edge"])), AMBER
        yield from scenario("Revised quote", case)
    for i, (o, point) in enumerate(zip(item["terms"], item["depth"]), 1):
        yield (
            f"Step {i}",
            (
                f"{label(o['take'])}    ·    {point['stock']:,} at price for {o['requested']:,}    ·    "
                f"{point['without_top']:,} without best    ·    {point['low']:,}–{point['high']:,} with rounding"
            ),
            AMBER if point["needs_best"] else TEXT,
        )
        yield (
            "Whole ratio",
            f"{point['lot_in']:,} to {point['lot_out']:,}    ·    Full repost costs {point['repost_fee']:,} gold",
            MUTED,
        )


def split_rows(probe, base):
    item = probe["split"]
    yield (
        "Split estimate",
        f"{div(item['trading_div'])}    ·    {item['gross_gold']:,} gold    ·    {item['postings']} posts",
        BLUE,
    )
    if base:
        diff = item["trading_div"] - base["trading_div"]
        fee = item["gross_gold"] - base["gross_gold"]
        quote = f"{div(abs(diff))} {'higher' if diff>0 else 'lower'} quote" if diff else "Same quote"
        cost = f"{abs(fee):,} {'more' if fee>0 else 'less'} gold" if fee else "Same gold"
        yield (
            "Versus single plan",
            f"{quote}    ·    {cost}    ·    {base['postings']} → {item['postings']} posts",
            GOLD,
        )
    else:
        yield (
            "Original route",
            f"{len(probe['blended'])} → {item['postings']} posts    ·    No qualifying single plan",
            AMBER,
        )
    for i, (leg, o) in enumerate(zip(item["parent_indices"], item["terms"]), 1):
        yield f"Post {i}    /    Step {leg+1}", f"{terms(o)}    ·    {o['fee']:,} gold", TEXT
    yield "Net if filled", net(item), TEXT
    if item["retained"]:
        yield (
            "Liquid before sale",
            div(item["liquid_mark_div"]) + "    ·    Retained " + amounts(item["retained"]),
            GOLD,
        )
        yield (
            "Possible sale",
            f"{div(item['liquid_after_exit_div'])} liquid after sale    ·    {item['liquidation']['gross_gold']:,} extra gold",
            MUTED,
        )
    for o, q in zip(probe["blended"], probe["blended_depth"]):
        if q["margin"] < 0:
            yield "Blended shortfall", f"{terms(o)}    ·    Only {q['stock']:,} at that price", PINK


def inventory(item):
    yield "Retained", f"{amounts(item['retained'])}    ·    Marked at {div(item['retained_div'])}", GOLD
    yield "Trading estimate", div(item["trading_div"]) + "    ·    Unsold gains excluded", BLUE
    yield "Net if filled", net(item), TEXT
    yield (
        "Liquid change",
        f"{div(item['liquid_mark_div'])}    ·    Wallet mark {div(item['portfolio_div'])}",
        TEXT,
    )
    sale = item["liquidation"]
    yield (
        "Possible sale",
        f"{div(sale['proceeds_div'])} proceeds    ·    {sale['gross_gold']:,} extra gold",
        GOLD,
    )
    yield (
        "Liquid after sale",
        f"{div(item['liquid_after_exit_div'])}    ·    Unsold {amounts(sale['unsold'])}",
        TEXT,
    )
    for o in sale["orders"]:
        yield "Sale model", f"{terms(o)}    ·    {o['fee']:,} gold", MUTED
    for o in item["terms"]:
        yield "Underlying model", terms(o), MUTED


def details(p, d, a, age):
    index = d.choice if d.choice is not None else 0
    item = a["candidates"][index] if a["candidates"] else None
    lost = a["status"] == "selection_unavailable"
    probe = split_for(d, a)
    # Keep the rejected selection's models distinct from the selected replacement.
    tabs = {}
    if item:
        tabs["Summary"] = (
            "Quote breakdown",
            summary(item, a["change_from_selection"]),
            "Marks describe the same wallet change. Only settlement establishes earnings.",
        )
        tabs["Risks"] = (
            "Whole-route stress tests",
            risks(item, a, index),
            "Prices can move between collections. Each scenario stands alone.",
        )
    if probe:
        tabs["Split"] = (
            "Original route   /   Split model" if lost else "Split model",
            split_rows(probe, None if lost else item),
            "Comparison only. The next price may disappear before the previous fill is collected.",
        )
    if item and item["retained"]:
        tabs["Holdings"] = (
            "Retained materials",
            inventory(item),
            "Sale proceeds are hypothetical. They cannot fund this plan.",
        )
    if a["inventory_comparison"]:
        tabs["Inventory"] = (
            "Original route   /   Inventory model" if lost else "Excluded inventory model",
            inventory(a["inventory_comparison"]),
            "Comparison only. A hypothetical sale is separate from the trading quote.",
        )
    if d.section not in tabs:
        p.button(26, 18, 140, "Back", ("page", "main"))
        return
    title, lines, footer = tabs[d.section]
    p.text(26, 21, title, 20, GOLD, SERIF, limit=465)
    p.text(774, 21, age or "Quote time unknown", 14, MUTED, BOLD, right=True, limit=242)
    p.button(26, 43, 94, "Back", "detail" if not d.record.get("profitable") else ("page", "main"))
    for j, key in enumerate(tabs):
        p.button(131 + j * 127, 43, 119, key, ("review", key), key == d.section)
    if getattr(d, "extras", {}) and not d.saved and len(tabs) <= 4:
        import desk_choice_panel
        key = desk_choice_panel.target(d)
        if key:
            p.button(644, 43, 130, "Other choices", key)
    rows = [
        (name if n == 0 else "", part, color)
        for name, line, color in lines
        for n, part in enumerate(split_lines(line, 544))
    ]
    for i, (name, line, color) in enumerate(rows[d.offset : d.offset + 8]):
        y = 95 + i * 28
        p.row(y, i, h=28)
        p.line(y, [(27, 185, name, MUTED, 14), (223, 547, line, color, 16)])
    p.text(26, 336, footer, 14, AMBER, BOLD, limit=565 if len(rows) > 8 else 742)
    p.page(len(rows), d.offset, 8)
