"""Render the desktop trade alert using the wallet's fonts and colours."""
from datetime import datetime
import json

from scan_protocol import QUOTE_TTL
from PIL import Image, ImageDraw

import trade_log
from wallet_panel import WIDTH, BG, HEADER, RULE, TEXT, MUTED, GOLD, TEAL, AMBER, SANS, BOLD, SERIF, font


HEIGHT = 244
TITLES = {
    "Matched": "Trade logged automatically",
    "Review": "Trade saved  ·  Needs review",
    "Confirmed": "Trade totals confirmed",
    "Verified": "Order details verified",
    "Pending": "Forecast saved  ·  Settlement pending",
}


def currency(name):
    return name.removeprefix("Orb of ").removesuffix(" Orb")


def amounts(net):
    return "   ".join(f"{n:+,} {currency(k)}" for k, n in net.items() if n) or "No change"


def receipt(row):
    """Keep observed changes separate from accepted results and forecasts."""
    status = row["Status"]
    if status == "Review":
        data = json.loads(row["Evidence"])
        fees = data.get("fees", [])
        gold = f"{-sum(fees):,}" if fees and data.get("clean") else "Unclear"
        return (("Observed change", amounts(data["net"])), ("Net gold spent", gold),
                ("Forecast", amounts(json.loads(row["PredictedNet"])))), trade_log.details(row)[0]
    net = json.loads(row["ActualNet"])
    value = f"{float(row['MarkDiv']):+.4f} Div" if row["MarkDiv"] else "—"
    note = {
        "Matched": "Wallet changes and posting fees matched the forecast. No action needed.",
        "Confirmed": "You confirmed the wallet changes and fees. Individual fills are unverified.",
        "Verified": "Your order details and actual totals are saved in Trade history.",
    }[status]
    return (("Net change", amounts(net)), ("Gold spent", f"{int(row['ActualGold']):,}"),
            ("Value at scan prices", value)), note


def render(alert, row=None, *, now=None, feedback=None, finished=False):
    """A saved trade replaces the quote. Only a pending attempt retains the order plan."""
    image = Image.new("RGB", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(image)

    def text(x, y, value, size=16, fill=TEXT, face=SANS, *, right=False, limit=744):
        while size > 11 and draw.textlength(value, font=font(face, size)) > limit:
            size -= 1
        draw.text((x, y), value, fill=fill, font=font(face, size), anchor="rm" if right else "lm")

    status = row["Status"] if row else None
    color = AMBER if status in ("Pending", "Review") else TEAL if row else GOLD
    draw.rectangle((0, 0, WIDTH, 54), fill=HEADER)
    draw.line((0, 0, WIDTH, 0), fill=color)
    draw.ellipse((28, 17, 48, 37), outline=color, width=2)
    if status in ("Matched", "Confirmed", "Verified"):
        draw.line((33, 27, 37, 31, 44, 23), fill=color, width=2)
    elif status == "Review":
        text(36, 26, "!", 15, color, BOLD)
    else:
        draw.line((38, 21, 38, 27, 42, 29), fill=color, width=2)
    title = TITLES.get(status, "Focused quote" if alert.get("plan") else "Trade quote")
    if finished:
        title = "Trade finished  ·  " + {"Review": "Check amounts", "Pending": "Settlement pending",
                                      "Verified": "Orders verified", "Matched": "Wallet matched",
                                      "Confirmed": "Totals confirmed"}.get(status, "Your report")
    if row:
        clock = datetime.fromisoformat(row["UpdatedUTC"]).astimezone().strftime("%H:%M:%S")
        label = f"Scan {row['ScanID']}    ·    Saved {clock}"
    else:
        label = f"Scan {alert['scan_id']}"
        if alert.get("oldest_utc"):
            oldest = datetime.fromisoformat(alert["oldest_utc"])
            age = max(0, int(((now or datetime.now(oldest.tzinfo)) - oldest).total_seconds()))
            label += f"    ·    Oldest quote {age:,}s ago"
            if age >= QUOTE_TTL:
                title, color = "Older quotes · Check prices", AMBER
    text(60, 26, title, 22, color, SERIF, limit=432)
    text(772, 27, label, 15, MUTED, BOLD, right=True, limit=270)

    if row and status != "Pending":
        metrics, note = receipt(row)
        for x, w, (title, value) in zip((28, 357, 545), (291, 150, 227), metrics):
            if x > 28:
                draw.line((x-20, 78, x-20, 139), fill=RULE)
            text(x, 86, title.upper(), 13, MUTED, BOLD)
            text(x, 121, value, 31, color if x == 28 else TEXT, BOLD, limit=w)
        draw.line((28, 161, 772, 161), fill=RULE)
        route = "  →  ".join(currency(c) for c in row["Path"].split(" → "))
        text(28, 185, route, 17, GOLD, BOLD)
        text(28, 218, note, 16, MUTED)
        return image

    if row:
        # A pending trade can outlive the session. Never offer its old prices as a new trade.
        summary = feedback.summary if feedback else "No confirmed settlement"
        reason = feedback.reason if feedback else "Check open orders and collections in game. A quote cannot confirm a fill."
        text(28, 96, summary, 18, TEXT, BOLD, limit=744)
        text(28, 137, reason, 16, MUTED, limit=744)
        text(28, 178, "You confirmed completion. Amounts and fees are tracked separately." if finished else
             "Trade history keeps this plan. Closing the quote leaves settlement pending.", 16, MUTED)
        return image

    loop = alert["best_loop"]
    projected = amounts(loop["surplus"]) if loop.get("surplus") else f"{loop['profit_benchmark']:+.4f} Div"
    text(28, 75, "Quoted net    " + projected, 19, TEXT, BOLD, limit=325)
    text(772, 75, f"{loop['gold_cost']:,.0f} gold    ·    {loop['profit_benchmark']:+.4f} Div"
         f"    ·    {loop['efficiency']:.2f} Div/M gold", 16, GOLD, BOLD, right=True, limit=399)
    orders = loop["orders"]
    step = 123 / len(orders)
    for i, order in enumerate(orders):
        y = 94 + step*(i+.5)
        if i % 2 == 0:
            draw.rectangle((20, y-step/2, 780, y+step/2-1), fill=HEADER)
        size = min(17, int(step*.74))
        funding = i < loop.get("funding_orders", 0)
        text(30, y, "Prep" if funding else str(i+1), min(size,14), AMBER if funding else GOLD, BOLD)
        text(65, y, f"Give   {order['offered']:,} {currency(order['give'])}", size, TEXT, BOLD, limit=234)
        text(307, y, "→", size, MUTED)
        text(355, y, f"Get   {order['requested']:,} {currency(order['take'])}", size, TEXT, BOLD, limit=258)
        text(772, y, f"{order['fee']:,} gold", size, MUTED, right=True, limit=144)
    note = ("Check the remaining prices after funding. Collect and show the wallet for matching."
            if loop.get("funding_orders") else
            "Recheck prices. After collecting, open your currency tab and inventory for automatic logging.")
    text(28, 231, note, 15, MUTED)
    return image
