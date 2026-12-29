"""Render the F7 wallet from the same report as ascan --wealth. No desktop access."""
from datetime import datetime
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

from wealth import WalletReport


WIDTH, HEIGHT = 800, 330
BG, HEADER, RULE = "#101417", "#181d20", "#30393d"
TEXT, MUTED, GOLD = "#f6f1e5", "#aebcc3", "#f2cf89"
TEAL, BLUE, AMBER = "#79dbbd", "#99bbef", "#ffb477"
SANS, BOLD, SERIF = "segoeui.ttf", "seguisb.ttf", "georgia.ttf"
FIRST, STEP = 124, 34
MIN_HEIGHT = FIRST + STEP + 36
SWITCH_X, SWITCH_Y = 664, 27


@lru_cache(maxsize=64)
def font(face, size):
    return ImageFont.truetype(face, size)


def clock(stamp):
    return datetime.fromisoformat(stamp).astimezone().strftime("%b %d   %H:%M")


def history_range(count, first, height):
    capacity = max(1, (height - FIRST - 36) // STEP)
    first = min(max(0, first), max(0, count - capacity))
    return first, min(count, first + capacity)


def unit_at(x, y):
    if SWITCH_Y <= y < SWITCH_Y + 30 and SWITCH_X <= x < SWITCH_X + 108:
        return "Div" if x < SWITCH_X + 54 else "Ex"


def reader_caption(status, source, sync, reading, saved):
    """Describe only confirmed writes. A previous hold can outlive an open panel."""
    if status.startswith("Partial · "):
        # Before the matching receipt arrives, don't name a tentative icon as a known holding.
        warnings = (getattr(sync, "audit", None) or {}).get("warnings", ())
        if any("unverified unit" in w or "unit calibration" in w for w in warnings):
            return "Partial · " + warnings[0].partition(" (")[0] + " held"
        return status
    if status in ("Reader retrying", "Audit open") or status.startswith("Reading "):
        return status
    if saved or (reading is not None and sync.matches >= 3 and not sync.pending):
        held = set(getattr(reading, "bag_aliases", ())) | set(getattr(reading, "unknown", ()))
        if held:
            return f"{'Saved' if saved or sync.status.startswith('Saved') else 'Checked'} · {len(held)} held"
    if sync.pending and not saved:
        if source in ("Watching", "Away"):
            return f"{source} · hold"
        if source == "Reading" and status.startswith("Check "):
            return "Held · " + status[6:].split(" · ")[0]
    return status


def detail_height(check, height):
    return STEP if check and check.examples and height >= MIN_HEIGHT + STEP else 0


def render(view: WalletReport, *, unit="Div", first=0, height=HEIGHT, status="Auto-save on", delayed=False,
           last_read=None, check=None, full_stash=None, checked_note=None):
    """Use explicit pixel columns so changing numbers never shuffle the table."""
    im = Image.new("RGB", (WIDTH, height), BG)
    draw = ImageDraw.Draw(im)

    def text(x, y, value, size=16, color=TEXT, face=SANS, anchor="lm", limit=0):
        value = str(value)
        while limit and size > 11 and draw.textlength(value, font=font(face, size)) > limit:
            size -= 1
        while limit and size == 11 and len(value) > 1 and draw.textlength(value, font=font(face, size)) > limit:
            value = value[:-2] + "…"
        draw.text((x, y), value, fill=color, font=font(face, size), anchor=anchor)
        if anchor == "lm":
            return x + draw.textlength(value, font=font(face, size))

    def rule(y, color=RULE):
        draw.line((28, y, 772, y), fill=color)

    def diamond(x, y, r, color):
        draw.polygon([(x-r, y), (x, y-r), (x+r, y), (x, y+r)], fill=color)

    def columns(y, labels):
        for x, label in zip((28, 259, 548, 772), labels):
            text(x, y, label, 13, MUTED, BOLD, "lm" if x < 500 else "rm")

    mark = view.mark
    draw.rectangle((0, 0, WIDTH, 83), fill=HEADER)
    draw.line((0, 0, WIDTH, 0), fill="#997c4e")
    diamond(37, 28, 9, GOLD)
    diamond(37, 28, 6, HEADER)
    diamond(37, 28, 3, GOLD)
    label = "Net worth"
    if check:
        label = "Estimate" if mark.get("BagEstimate") else "Saved value"
    if delayed:
        label = "Last value"
        if mark.get("DisplayAt"):
            label = "As of " + datetime.fromtimestamp(mark["DisplayAt"]).strftime("%H:%M")
    text(57, 28, label, 21, GOLD, SERIF, limit=124)
    total = mark["TotalDiv" if unit == "Div" else "TotalEx"]
    amount = "Awaiting prices" if total is None else (
        f"{total:,.4f} Div" if unit == "Div" else f"{total:,.2f} Ex")
    text(190, 26, amount, 30, TEXT, BOLD, limit=342)
    update = mark.get("CurrencyPartial")
    if update and update["at"] > (full_stash or 0):
        full = datetime.fromtimestamp(full_stash).strftime("%H:%M:%S") if full_stash else "—"
        stamp = datetime.fromtimestamp(update["at"]).strftime("%H:%M:%S")
        text(649, 19, "Partial " + stamp, 15, TEXT, SANS, "rm", 111)
        text(649, 40, "Full " + full, 15, MUTED, SANS, "rm", 111)
    else:
        update = None
    offset = detail_height(check, height)
    excluded = checked_note and checked_note["excluded"]
    detail = check.reason if check else (update or {}).get("detail")
    accepted = detail and update and (not check or check.confirmed)
    if checked_note:
        checked = datetime.fromisoformat(last_read).astimezone().strftime("%H:%M:%S") if last_read else "—"
        text(28, 60, checked_note["text"], 15, TEXT if excluded else AMBER, limit=470)
        if excluded:
            status = status.replace(" held", " excluded")
        status += " · " + checked
    elif accepted:
        text(28, 60, detail, 15, AMBER, limit=384)
        text(509, 60, f"{update['checked']} confirmed", 15, TEAL, SANS, "rm", 88)
        text(567, 60, f"{update['held']} held", 15, AMBER, SANS, "rm", 52)
        if status.startswith("Partial · "):
            status = "Held · prior balance kept"
    elif check:
        text(28, 60, f"{check.stamp}   {check.reason}", 15, AMBER, limit=322)
        text(505, 60, check.summary, 15, MUTED, SANS, "rm", 148)
    else:
        checked = datetime.fromisoformat(last_read).astimezone().strftime("%b %d   %H:%M:%S") if last_read else "—"
        if update:
            text(28, 60, f"Stash   ·   {update['checked']} confirmed", 15, TEAL, limit=215)
        else:
            text(28, 60, "Last read   " + checked, 15, TEAL if last_read else MUTED)
        if mark.get("BagEstimate"):
            text(260, 60, "Includes bag estimate", 15, AMBER)
        else:
            text(260, 60, "Balances saved   " + clock(view.saved), 15, MUTED)
    if offset:
        for i, (name, side, seen, saved) in enumerate(check.examples):
            x = 28 + i * 385
            text(x, 101, name, 15, TEXT, BOLD, limit=154)
            text(x+260, 101, f"{side} ≥{seen:,}", 15, AMBER, SANS, "rm", 100)
            text(x+359, 101, f"Saved {saved:,}", 15, MUTED, SANS, "rm", 93)
        rule(117)
    if mark["missing"]:
        right, room = (649, 74) if accepted and not checked_note else (633, 121)
        text(right, 60, f"{len(mark['missing'])} unpriced", 15, AMBER, BOLD, "rm", room)
    for i, name in enumerate(("Div", "Ex")):
        x = SWITCH_X + i * 54
        active = unit == name
        draw.rounded_rectangle((x, SWITCH_Y, x+53, SWITCH_Y+29), 5,
                               fill="#3e3526" if active else "#1c2428",
                               outline="#9d8051" if active else RULE)
        text(x+27, SWITCH_Y+14, name, 15, GOLD if active else MUTED, BOLD, "mm")
    columns(104 + offset, ("EVENT", "LOCAL TIME", "RECORDED", "AT LATEST PRICES"))
    start, end = history_range(len(view.history), first, height - offset)
    partial = False
    for i, entry in enumerate(view.history[start:end]):
        y = FIRST + offset + i * STEP
        if i % 2 == 0:
            draw.rectangle((16, y, 783, y + STEP - 1), fill="#192024")
        recorded, latest = entry.amounts(unit)
        partial |= entry.recorded_partial or entry.latest_partial
        text(28, y+16, entry.label, 16, TEXT, BOLD, limit=213)
        text(259, y+16, clock(entry.stamp), 16, MUTED)
        text(548, y+16, recorded, 17, AMBER if entry.recorded_partial else TEXT, SANS, "rm", 149)
        text(772, y+16, latest, 17, AMBER if entry.latest_partial else TEXT, BOLD, "rm", 196)
    if not view.history:
        text(28, FIRST+offset+16, "Your first scan or saved balance will appear here.", 16, MUTED)
    rule(height-36)
    text(28, height-19, "Audit balances", 15, GOLD, BOLD)
    draw.line((141, height-15, 149, height-23), fill=GOLD, width=2)
    draw.line((142, height-23, 149, height-23, 149, height-16), fill=GOLD, width=2)
    color = (TEAL if status in ("Checked", "Saved") or excluded else AMBER if status.endswith((" held", "· hold"))
             or status.startswith(
        ("Check", "Held", "Partial ·", "Review", "Reader", "Covered", "Move", "Open")) else MUTED)
    while len(status) > 1 and draw.textlength(status, font=font(SANS, 11)) > 199:
        status = status[:-2] + "…"
    text(175, height-19, status, 14, color, limit=200)
    if partial:
        text(390, height-19, "* Partial", 14, AMBER)
    if end - start < len(view.history):
        text(772, height-19, f"{start+1}–{end} of {len(view.history)}   ·   Scroll for more",
             14, MUTED, SANS, "rm")
    elif not view.market:
        text(772, height-19, "Waiting for a complete exchange scan", 14, MUTED, SANS, "rm")
    return im
