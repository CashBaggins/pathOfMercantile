"""Presentation of saved quotes. No sizing, repricing, funding or trade decisions."""
from math import isfinite

from desk_pages import PINK, duration, quantity
from scan_planner import EX, label
from scan_protocol import QUOTE_TTL
from wallet_panel import BLUE, BOLD, GOLD, MUTED, TEAL, TEXT, font


def number(value):
    return type(value) in (float, int) and isfinite(value)


def figure(value, places):
    if not number(value):
        return "—"
    text = f"{abs(value):,.{places}f}"
    if value and abs(value) < 0.5 * 10**-places:
        text = f"<{10 ** -places:.{places}f}"
    return f"({text})" if value < 0 else text


def equivalent(profit, rate):
    if not (number(profit) and number(rate) and rate > 0):
        return "—"
    value = profit / rate
    return figure(value, 1 if abs(value) >= 100 else 2 if abs(value) >= 1 else 3)


def movement(old, new):
    if not (number(old) and old > 0 and number(new)):
        return "—"
    if old == new:
        return "Unchanged"
    pct = abs(new - old) / old * 100
    size = "<1" if pct < 1 else f"{pct:,.0f}"
    if 99.5 <= pct < 100 and old > new:
        size = ">99"
    return ("Down " if old > new else "Up ") + size + "%"


def ledger(p, record, before):
    w = record["best_loop"]
    profit = w.get("profit_benchmark")
    p.line(
        42,
        [
            (-299, 138, "QUOTED PROFIT · DIV"),
            (-411, 103, "EX EQUIV."),
            (-532, 114, "GOLD"),
            (-657, 116, "DIV / M GOLD"),
            (-774, 108, "VS PRIOR"),
        ],
    )
    title = "Discovery" if before.get("mode") == "discovery" else "Previous"
    if before:
        title += f"  {before.get('scan', '')}"
    else:
        title = "No prior match"
    delta = movement(before.get("profit"), profit)
    for y, name, div, rate, gold, efficiency in (
        (
            62,
            title,
            before.get("profit"),
            before.get("ex_rate"),
            before.get("gold"),
            before.get("efficiency"),
        ),
        (
            86,
            f"Recheck  {record['scan_id']}",
            profit,
            (record.get("rates") or {}).get(EX),
            w.get("gold_cost"),
            w.get("efficiency"),
        ),
    ):
        current = y == 86
        ink = TEXT if current else MUTED
        size = 20 if current else 15
        p.line(
            y,
            [
                (26, 132, name, ink, 17 if current else 15),
                (-299, 135, figure(div, 6), BLUE if current else ink, size),
                (-411, 103, equivalent(div, rate), ink, 16 if current else 15),
                (-532, 114, figure(gold, 0), GOLD if current else ink, size),
                (-657, 116, figure(efficiency, 3), ink, size),
            ],
        )
    color = PINK if delta.startswith("Down") else TEAL if delta.startswith("Up") else MUTED
    p.text(774, 86, delta, 18, color, BOLD, right=True, limit=108)


def status(report, orders, now, expired):
    """A displayed aggregate is never evidence of single-order coverage."""
    legs, rows, times = (report.get(k, []) for k in ("legs", "depth", "at"))
    if not orders or any(len(items) != len(orders) for items in (legs, rows, times)):
        return "unknown", None
    for leg, order, row, at in zip(legs, orders, rows, times):
        if (
            any(leg.get(k) != order.get(k) for k in ("give", "take", "offered", "requested"))
            or not number(at)
            or at > now
            or not number(row.get("margin"))
            or not number(row.get("stock"))
            or row["stock"] < 0
            or row["stock"] - order["requested"] != row["margin"]
        ):
            return "unknown", None
    if expired or any(now - at >= QUOTE_TTL for at in times):
        return "stale", None
    priority = report.get("inspect_first", [])
    if sorted(priority) != list(range(len(orders))):
        return "unknown", None
    for i in priority:
        if legs[i].get("assessment") == "sweep_short":
            return "short", i
        if legs[i].get("assessment") == "below_limit_needed":
            if rows[i]["margin"] >= 0 or legs[i].get("sweep", 0) < legs[i]["requested"]:
                return "unknown", None
            return "short", i
    if report.get("failed") is None or any(leg.get("unknown") for leg in legs):
        return "unknown", None
    for i, leg in enumerate(legs):
        if leg.get("assessment") == "rounding_sensitive":
            return "uncertain", i
        if leg.get("assessment") != "visible_cover":
            return "unknown", None
    if report["failed"] or any(row["margin"] < 0 for row in rows):
        return "unknown", None
    return "covered", priority[0]


def shortfall(report, i):
    leg, row = report["legs"][i], report["depth"][i]
    requested, stock = leg["requested"], row["stock"]
    if leg.get("assessment") == "sweep_short":
        return f"Step {i+1}    Only {leg['sweep']:,} of {requested:,} across all shown prices."
    line = (
        f"Step {i+1}    {label(leg['take'])}    ·    {requested:,} across price levels    ·    "
        f"Only {stock:,} at this price    ·    {requested - stock:,} short"
    )
    if not fits(line, 594):
        return f"Step {i+1}    {requested:,} across price levels    ·    Only {stock:,} at this price    ·    {requested-stock:,} short"
    return line


def reason(state, report, i, now):
    if state == "short":
        return shortfall(report, i)
    if state == "stale":
        return "Expired prices. Stock and amounts below are from the last capture."
    if state == "unknown":
        return "Market evidence is missing or shared between orders. Single-order coverage is unknown."
    if state == "uncertain":
        return f"Step {i+1}    Display rounding can change whether this order fills."
    row = report["depth"][i]
    return (
        f"Step {i+1}    {row['margin']:,} spare at this price   ·   "
        f"{row['without_top']:,} available without the best price   ·   "
        f"{duration(now - report['at'][i])} old"
    )


def fits(text, width, size=12):
    return font(BOLD, size).getlength(text) <= width


def split_lines(text, width):
    """Wrap on words using the same face as the native panel."""
    line = ""
    for word in text.split():
        if line and not fits(line + " " + word, width):
            yield line
            line = ""
        line = (line + " " + word).strip()
    if line:
        yield line


def net_lines(net, orders=()):
    """Describe the signed engine delta. A positive intermediate can remain unconverted."""
    if net is None:
        return ["Net holdings unavailable"]
    spent = [f"Spend   {quantity(-n)} {label(k)}" for k, n in net.items() if n < 0]
    gains = []
    for k, n in net.items():
        if n <= 0:
            continue
        first_in = next((i for i, o in enumerate(orders) if o["take"] == k), len(orders))
        remaining = any(o["give"] == k for o in orders[first_in + 1 :])
        gains.append(f"{'Retain' if remaining else 'Receive'}   {quantity(n)} {label(k)}")
    return spent + gains or ["No change"]
