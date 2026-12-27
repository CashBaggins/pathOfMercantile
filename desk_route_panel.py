"""Read-only original quote and independently observed order progress."""
from datetime import datetime

import desk_assessment
import desk_decision
import desk_feedback
import desk_journal
from desk_pages import amounts, duration, quantity
from desk_quotes import stamp
from scan_planner import label
from wallet_panel import AMBER, BLUE, BOLD, GOLD, HEADER, MUTED, SERIF, TEAL, TEXT


def age(record, now):
    try:
        oldest, issued = (stamp(record[k]) for k in ("oldest_utc", "timestamp"))
        if oldest <= issued <= now:
            delta = now - oldest
            value = duration(delta) if delta < 3600 else f"{delta/3600:.1f} h"
            return "Oldest price " + value + " old"
    except (TypeError, KeyError, ValueError, OverflowError, OSError):
        pass
    return "Price time unknown"


def progress(view, i, feedback=None):
    if not view:
        return "No linked evidence", MUTED
    review = view.get("status") == "review" or view.get("issues") or view.get("unassigned_cards")
    limited = feedback and feedback.withheld
    try:
        leg = view["route"]["legs"][i]
        orders = [o for o in view["orders"] if o["planned_post_id"] == leg["post_id"]]
        if not orders:
            shown = [(c, t) for c, t in feedback.cards if c["leg"] == i + 1] if feedback else []
            if len(shown) > 1:
                relist = any(t.get("possible_relist_of") for _, t in shown)
                return f"{len(shown)} cards" + (" · Possible relist" if relist else " shown"), AMBER
            if shown:
                c, _ = shown[0]
                give = quantity(c["offered"]) if c["give"] else "—"
                take = quantity(c["requested"]) if c["take"] else "—"
                return f"Shown   {give} → {take}", BLUE
            return "No matched post", MUTED
        if len(orders) != 1:
            return "Multiple orders · review", AMBER
        o = orders[0]
        if (
            not o["order_id"]
            or o["leg_id"] != leg["leg_id"]
            or any(o[k] != leg["terms"][k] for k in ("give", "take", "offered", "requested"))
        ):
            return "Terms differ · review", AMBER
        if view.get("confidence") in ("conflict", "uncertain") or (view.get("collection") or {}).get("disputed"):
            return "Order link disputed", AMBER
        if review or limited:
            if o["progress"] == "listed":
                return "Listed · Review orders" if review else "Listed at last read", AMBER
            if o["progress"] == "awaiting_collection":
                return "Pickup unverified", AMBER
            if o["progress"] == "partial":
                return "Partial at last read", AMBER
            if o["progress"] == "collected" and o.get("pickups"):
                return "Collected at last read", BLUE
            return "Collection unverified", AMBER
        unit = label(o["take"])
        if o["progress"] == "partial":
            received = o["partials"][-1]["received"]
            return f"Partial · {quantity(received)} / {quantity(o['requested'])} seen", GOLD
        if o["progress"] == "awaiting_collection":
            due = o.get("uncollected") or {}
            if due.get("returned"):
                return "Pickup · return due", GOLD
            if due.get("received"):
                return f"Pickup · {quantity(due['received'])} due", GOLD
            return "Check collection", GOLD
        if o["progress"] == "collected" and o["pickups"]:
            if o["withdrawn"].get("returned"):
                return "Return collected", BLUE
            n = o["withdrawn"].get("received")
            if n is not None:
                shown = f"Collected · {quantity(n)} {unit}"
                return shown if desk_decision.fits(shown, 194) else f"Collected · {quantity(n)}", TEAL
        if o["progress"] == "listed":
            return "Listed at last read", BLUE
    except (KeyError, IndexError, TypeError, AttributeError, ValueError):
        pass
    return "Check order evidence", AMBER


def rows(p, d, orders, view, feedback):
    cells = [
        (f"{o['offered']:,} {label(o['give'])}", f"{o['requested']:,} {label(o['take'])}") for o in orders
    ]
    wide = any(not desk_decision.fits(value, 195) for pair in cells for value in pair)
    size = 2 if wide else 4
    at = d.offset = (d.offset // size) * size if 0 <= d.offset < len(orders) else 0
    p.line(
        105,
        [
            (26, 30, "#"),
            (62, 180, "ORIGINAL GIVE"),
            (266, 200, "ORIGINAL ASK"),
            (-557, 83, "GOLD"),
            (580, 194, "LAST OBSERVED"),
        ],
    )
    for i in range(at, min(at + size, len(orders))):
        y = 137 + (i - at) * (66 if wide else 33) + (16 if wide else 0)
        p.row(y, i, h=66 if wide else 33)
        status, ink = progress(view, i, feedback)
        p.line(
            y,
            [
                (26, 30, str(i + 1), MUTED),
                (-557, 83, quantity(orders[i]["fee"]), GOLD),
                (580, 194, status, ink),
            ],
        )
        give, take = cells[i]
        if wide:
            p.line(y - 11, [(62, 400, give, TEXT, 16)])
            p.line(y + 11, [(62, 400, "→  " + take, BLUE, 16)])
        else:
            p.line(y, [(62, 195, give, TEXT, 16), (266, 200, take, BLUE, 16)])
    p.page(len(orders), at, size)


def draw(p, d, now, *, archive=False):
    """An aged forecast is still legible. No live depth, active checks or inventory claims."""
    plans = d.plans
    key = d.attempt_key if archive else plans.key
    saved = plans.rows.get(key)
    original, view = saved or (d.record, None)
    if archive and original != d.record:
        original, view = d.record, None
    route = view["route"] if view else {}
    disposition = route.get("disposition", "offered")
    title = {
        "selected": "Selected plan",
        "offered": "Original quote",
        "passed": "Passed",
        "abandoned": "Abandoned",
        "completed": "Route complete",
    }[disposition]
    if disposition == "completed" and view["status"] != "reconciled":
        title = "Route observed · review"
    p.draw.rectangle((0, 0, 799, 89), fill=HEADER)
    p.text(26, 22, f"{title}    /    Scan {original['scan_id']}", 22, GOLD, SERIF, limit=258)
    profit = original["plan"]["candidates"][0]["profit"]
    p.text(446, 22, f"{profit:.6f} Div", 16, BLUE, BOLD, right=True, limit=154)
    old = not desk_assessment.fresh(original, now)
    p.text(
        774,
        22,
        ("Past estimate   ·   " if old else "Recorded   ·   ") + age(original, now),
        15,
        AMBER if old else MUTED,
        BOLD,
        right=True,
        limit=303,
    )
    try:
        issued = datetime.fromtimestamp(stamp(original["timestamp"])).strftime("%b %d   %H:%M:%S")
    except (TypeError, ValueError, KeyError, OverflowError, OSError):
        issued = "Time unknown"
    winner = original["best_loop"]
    p.line(
        62,
        [
            (26, 136, issued, MUTED),
            (172, 107, "QUOTED NET"),
            (276, 360, amounts(winner["surplus"]), TEXT, 16),
            (-774, 128, f"{winner['gold_cost']:,} gold", GOLD),
        ],
    )
    feedback = desk_feedback.describe(d, view, now, original)
    rows(p, d, winner["orders"], view, feedback)
    keys = plans.available()
    pending = plans.queued.get(key)
    outstanding = len(route.get("outstanding", []))
    note = "Reference only. Use a separate focused scan for new prices."
    if route and not view["orders"]:
        note = "No matched posting evidence. Check in game before placing any order."
    if route and not desk_journal.current(d.health, now):
        note = "Journal snapshot only. Check the exchange for changes."
    if disposition == "selected" and not outstanding and (key != d.attempt_key or old):
        note = "Resume plan records renewed interest only. Check current prices and orders separately."
    if outstanding:
        note = f"{outstanding} outstanding at last read. Collection tracking continues even after a pass."
    if feedback:
        note = feedback.summary
        if d.view != "prices" and not pending:
            p.text(26, 303, feedback.reason, 15, MUTED, limit=742)
    if pending:
        note = f"{pending.capitalize()} saved   ·   Waiting for the order journal."
    p.text(
        26, 277, plans.problem or note, 15, AMBER if plans.problem or outstanding or feedback else MUTED, BOLD, limit=742
    )
    if d.view == "prices":
        hint = d.block or (
            f"{len(d.request['pairs'])} markets   ·   Ctrl+Shift+F8 for new prices"
            if d.request
            else "Recheck unavailable"
        )
        p.text(26, 304, hint, 15, GOLD, BOLD, limit=556)
        p.button(26, 322, 120, "Back to plan", ("route", key))
        return
    # Controls are bound to the full attempt that was painted, never a mutable row number.
    x = 26

    def button(title, target, width, active=False):
        nonlocal x
        p.button(x, 322, width, title, target, active)
        x += width + 7

    if archive:
        if key in keys and not plans.reference_only(key) and not plans.problem:
            button("New prices", ("prices", key), 105, True)
        button("Order activity", ("page", "journal"), 119)
        if not d.saved:
            button("Summary", ("review", "Summary"), 105)
        return
    button("Desk", ("page", "main"), 59)
    if len(keys) > 1 or keys and key not in keys:
        nxt = (keys.index(key) + 1) % len(keys) if key in keys else 0
        button(f"Next · {len(keys)}", ("route", keys[nxt]), 74)
    if route.get("open") and not pending and not plans.problem:
        if disposition == "offered":
            button("Keep plan", ("choice", key, "select"), 89, True)
        button("Pass", ("choice", key, "pass"), 55)
        if disposition == "selected":
            button("Abandon", ("choice", key, "abandon"), 84)
            if not outstanding and (key != d.attempt_key or old):
                button("Resume plan", ("choice", key, "resume"), 98)
    if route.get("open") and not plans.reference_only(key) and not plans.problem:
        button("New prices", ("prices", key), 97)
    if any(v["attempt_id"] == key for v in d.journal):
        button("Orders", ("orders", key), 64)
