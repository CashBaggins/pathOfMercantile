"""Sell holdings. Wallet marks describe saved stacks, never proceeds or orders."""
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from pathlib import Path
from zipfile import BadZipFile

from PIL import Image

import scan_planner as planner
import wealth
from wallet_panel import TEXT, MUTED, AMBER, GOLD, HEADER, SANS, BOLD, SERIF

CYAN = "#87d6e5"
PAGE = 8
ROOT = Path(__file__).parent
_icons = {}


def warm_icons(names):
    """On the journal worker only. Publish finished thumbnails, never raw samples."""
    missing = set(names) - _icons.keys()
    if not missing:
        return
    try:
        import numpy as np
        if wealth.DIV in missing:
            with Image.open(ROOT / "monitor_icons/divine.png") as src:
                art = src.convert("RGBA")
                art.thumbnail((23, 23), Image.Resampling.LANCZOS)
                _icons[wealth.DIV] = art
        for archive in ("currency_extra_samples.npz", "currency_stack_samples.npz"):
            with np.load(ROOT / archive, allow_pickle=False) as samples:
                for name in (missing - _icons.keys()) & set(samples.files):
                    _icons[name] = Image.fromarray(samples[name]).resize((23, 16), Image.Resampling.LANCZOS)
    except (ImportError, OSError, ValueError, TypeError, BadZipFile, KeyError):
        pass  # Optional artwork. The full name always identifies the row.
    for name in missing:
        _icons.setdefault(name, None)


def age(when, now):
    try:
        seconds = int(now - datetime.fromisoformat(when).timestamp())
    except (ValueError, TypeError, OverflowError, OSError):
        return "?"
    if seconds < 0:
        return "?"
    for unit, scale in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        if seconds >= scale:
            return f"{seconds // scale}{unit}"
    return "0s"


@dataclass(frozen=True)
class Holding:
    name: str
    saved: int
    free: int | None
    div: float | None
    ex: float | None
    price: str
    scan: str

    @property
    def gap(self):
        return self.scan != "Yes" or self.div is None or self.free == 0


def coverage(desk, name):
    if name not in desk.selectors:
        return "No selector" if name in desk.fees else "No fee / ID"
    return "Yes" if name in desk.fees else "No fee"


def ranked(desk, now):
    report = desk.wallet_report()
    wallet = {k: n for k, n in desk.wallet.items() if type(n) is int and n > 0}
    rates = report.mark["rates"] if report else {}
    # The report's items can include projected bag changes. Only reuse unit rates.
    rates = {k: r for k, r in rates.items() if type(r) in (int, float) and isfinite(r) and r > 0}
    mark = wealth.value_wallet(wallet or {wealth.DIV: 0}, rates, {})
    market = report.market if report else None
    saved = age(report.saved, now) if report and report.wallet == desk.wallet else "?"
    rows = []
    for name, n in wallet.items():
        div = mark["items"].get(name)
        ex = div / rates[wealth.EX] if div is not None and wealth.EX in rates else None
        if name == wealth.DIV:
            price = "Base unit"
        elif div is None:
            price = "Missing" if report else "Unavailable"
        elif market and name in market.rates:
            price = f"{market.source}  {age(market.stamp, now)}"
        else:
            price = f"poe.ninja  {age(report.reference_stamp, now)}"
        rows.append(Holding(name, n, desk.available(name), div, ex, price, coverage(desk, name)))
    rows.sort(key=lambda r: (r.div is None, -(r.div or 0), r.name.casefold(), r.name))
    return rows, mark, saved


def amount(value, places):
    if value is None:
        return "—"
    if 0 < value < 10 ** -places:
        return f"<{10 ** -places:.{places}f}"
    return f"{value:,.{places}f}"


def detail(row):
    if row.scan != "Yes":
        return {"No selector": "Missing exchange selector", "No fee": "Missing posting fee",
                "No fee / ID": "Missing selector and posting fee"}[row.scan] + f"   ·   {row.name}"
    if row.free == 0:
        return "Held or reserved   ·   Discovery only"
    if row.free is None:
        return "Free amount unverified   ·   Scan for prices only"
    if row.div is None:
        return "No wallet price   ·   Scan for a sale estimate"
    return f"{row.free:,} free   ·   Choose a destination to stage a scan"


def render(paint, desk, image, now):
    text, button, rule, draw, hits = paint
    rows, mark, saved = ranked(desk, now)
    gaps = [r for r in rows if r.gap]
    items = gaps if desk.gaps else rows
    selected = next((r for r in items if r.name == desk.picker), None)
    if selected:
        desk.page = items.index(selected) // PAGE
    else:
        desk.picker = ""
        desk.page = max(0, min(desk.page, (len(items) - 1) // PAGE))
    start = PAGE * desk.page
    draw.rectangle((0, 0, 799, 44), fill=HEADER)
    text(20, 22, "Sell holdings", 23, GOLD, SERIF)
    if gaps or desk.gaps:
        button(177, 6, 90, f"All  {len(rows)}" if desk.gaps else f"Gaps  {len(gaps)}", "gaps", desk.gaps)
    text(442, 23, "Saved " + (saved + " ago" if saved != "?" else "age unknown"), 14, MUTED, right=True, limit=161)
    text(600, 23, f"{mark['Priced']} of {len(rows)} priced", 15, TEXT, BOLD, right=True, limit=150)
    total = amount(mark["TotalDiv"] if rows else None, 2)
    text(780, 22, f"{total} Div est.", 21, CYAN, BOLD, right=True, limit=170)
    for x, heading, right in ((20, "CURRENCY", False), (326, "SAVED", True), (389, "FREE", True),
                              (486, "EST. DIV ↓", True), (553, "EX", True),
                              (582, "PRICE  /  AGE", False), (704, "SCAN", False)):
        text(x, 61, heading, 13, CYAN if x == 486 else MUTED, BOLD, right=right)
    rule(76)
    for i, row in enumerate(items[start:start+PAGE]):
        y = 91 + 25*i
        if row is selected:
            draw.rectangle((0, y-12, 799, y+12), fill="#1d3036")
            draw.rectangle((0, y-12, 3, y+12), fill=CYAN)
        icon = _icons.get(row.name)
        if icon:
            image.paste(icon, (31-icon.width//2, y-icon.height//2), icon if icon.mode == "RGBA" else None)
        else:
            text(24, y, row.name[:1], 14, GOLD, SERIF)
        text(51, y, row.name, 15, TEXT, BOLD if row is selected else SANS, limit=212)
        text(326, y, f"{row.saved:,}", 16, TEXT, BOLD, right=True, limit=57)
        free = "—" if row.free is None else "Held" if not row.free else f"{row.free:,}"
        text(389, y, free, 15, AMBER if row.free == 0 else MUTED, right=True, limit=56)
        text(486, y, amount(row.div, 3), 17, CYAN if row.div else MUTED, BOLD, right=True, limit=90)
        ex = amount(row.ex, 2 if row.ex and row.ex < 1 else 1)
        text(553, y, ex.removesuffix(".0"), 15, MUTED, right=True, limit=61)
        muted = row.div is not None and not row.price.endswith(("?", "h", "d"))
        text(582, y, row.price, 14, MUTED if muted else AMBER, limit=114)
        text(704, y, row.scan, 14, MUTED if row.scan == "Yes" else AMBER, limit=86)
        if not desk.gaps or row.scan == "Yes":
            hits.append(((16, y-12, 785, y+12), ("asset", row.name)))
    if not items:
        text(20, 119, "No remaining gaps" if desk.gaps else "No saved holdings available", 16, MUTED)
    rule(282)
    hint = detail(selected) if selected else "Choose a holding   ·   Estimates exclude sale costs and depth"
    text(20, 301, hint, 15, TEXT, BOLD, limit=493 if len(items) > PAGE else 755)
    if len(items) > PAGE:
        text(631, 301, f"{start+1}–{min(start+PAGE,len(items))} of {len(items)}", 14, MUTED, BOLD, right=True, limit=110)
        button(646, 285, 63, "Prev", "back" if start else None)
        button(716, 285, 64, "Next", "more" if start+PAGE < len(items) else None)
    text(20, 337, "Scan for", 15, GOLD, BOLD)
    ready = selected and selected.scan == "Yes"
    for i, target in enumerate(planner.ANCHORS):
        can_scan = ready and selected.free != 0 and selected.name != target and target in desk.supported
        button(88+91*i, 321, 82, planner.label(target), ("convert", target) if can_scan else None)
    discovery = bool(desk.draft or desk.crosses)
    button(388, 321, 197, "Include in discovery" if discovery else "Choose a search first",
           ("convert", None) if ready and discovery else None)
    if desk.goal is not None:
        button(593, 321, 79, "Target", "target_goal")
    button(680, 321, 100, "Cancel", "cancel")
