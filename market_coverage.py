"""Rank exchange selector work independently of scanner capabilities.

The demand notes are qualitative, dated 2026-12-20. Sources and retirement
criteria are in MARKETS.md. No activation, selector registration or OCR here.
"""
import math
from collections import defaultdict

from market_signals import HUBS

# Specific crafting uses are evidence of a sink, not measurements of demand.
USES = {
    "Perfect Essence of Battle": "Attack skill levels on weapons",
    "Greater Essence of Opulence": "Item rarity on equipment and jewellery",
    "Essence of Hysteria": "Movement speed on boots and guaranteed equipment modifiers",
    "Concentrated Liquid Isolation": "Instilling and upper-tier reforge chain",
    "Concentrated Liquid Suffering": "Instilling and reforge into Isolation",
    "Concentrated Liquid Fear": "Jewel critical damage and reforge into Suffering",
    "Potent Liquid Ferocity": "Basic jewel crafting",
    "Omen of Abyssal Echoes": "Second reveal during desecration",
    "Ancient Jawbone": "Weapon desecration with a possible Echoes follow-up",
    "Reaver Catalyst": "Attack quality on rings and amulets",
    "Sanguine Iron": "Greater Forgemark on weapons and quivers",
    "Architect's Orb": "Additional modification of corrupted equipment or jewels",
    "Fracturing Orb": "Lock a modifier before continuing a craft",
    "Perfect Orb of Augmentation": "High-tier magic item preparation",
    "Greater Chaos Orb": "Rare item modifier replacement",
    "Vaal Catalysing Infuser": "Quality on corrupted jewellery",
}


def prioritize(board, catalog, wallet, selectors, fees, history=None, marks=None, capital=None):
    """Return all market and catalog names. Read selector status only after scoring."""
    groups = {name: group for group, names in catalog.items() for name in names}
    net = board["network"]
    ids = defaultdict(list)
    for code, name in net["names"].items():
        if code not in HUBS:
            ids[name or code].append(code)
    signals = defaultdict(list)
    for row in board["rows"]:
        if row["item"] not in HUBS:
            signals[row["item"]].append(row)
    leaders = defaultdict(list)
    for row in net["leaders"] + net["crosses"]:
        for code in row["route"]:
            if code not in HUBS and row["priority"] > 0:
                leaders[code].append(row)
    results = []
    anchors = {"Divine Orb", "Exalted Orb", "Chaos Orb"}
    for name in sorted((set(ids) | set(groups) | set(wallet) | set(fees) | selectors) - anchors):
        # Preserve inactive variants. Never merge two market IDs with the same label.
        for code in ids.get(name) or [None]:
            activity = net["activity"].get(code, {})
            legs = activity.get("anchors", {})
            flow = sum(v for count, v in legs.values())
            views = signals.get(code, [])
            best = max(views, key=lambda r: (r["hours"] * r["flow"], r["hours"]), default=None)
            hours = best["hours"] if best else 0
            weaker = best["flow"] if best else 0
            ratio = best.get("share_ratio") if best else None
            stable = max((r["priority"] for r in views), default=0.0)
            group = groups.get(name, "Currency" if name in fees else "Other")
            qty = wallet.get(name) if len(ids.get(name, ())) <= 1 else None
            price = (marks or {}).get(name)
            exposure = (qty or 0) * (price or 0)
            capital_share = price / capital if price and capital else None
            past = (history or {}).get(name, 0)
            components = dict(
                activity=min(1.0, math.log1p(flow) / math.log(100001)),
                liquidity=hours / 24 * min(1.0, math.log1p(weaker) / math.log(1001)),
                breadth=sum(n >= 18 for n, _ in legs.values()) / 6,
                gap=min(0.4, stable * 2),
                share=0.25 * max(-1, min(1, math.log2(ratio))) if ratio else 0.0,
                craft=0.45 if name in USES else 0.0,
                bridge=0.2 if leaders[code] else 0.0,
                history=min(0.3, past * 0.1),
                cost=-min(0.65, capital_share or 0) if not qty else 0.0,
                exposure=(0.3 + min(0.6, exposure * 3)) if qty else 0.0,
            )
            missing = []
            if name not in selectors:
                missing.append("selector")
            if name not in fees:
                missing.append("fee")
            if len(ids.get(name, ())) > 1 or code and not net["names"][code]:
                missing.append("identity")
            results.append(
                dict(
                    name=name,
                    code=code,
                    group=group,
                    missing=missing,
                    use=USES.get(name),
                    units=qty,
                    price=price,
                    fee=fees.get(name),
                    unit_share=capital_share,
                    median_hourly_div=net["prices"].get(code),
                    hours=activity.get("hours", 0),
                    traded=activity.get("units", 0),
                    anchors={"DEC"[HUBS.index(a)]: [n, round(v, 2)] for a, (n, v) in legs.items()},
                    turnover=round(flow, 2),
                    overlap=hours,
                    weaker_flow=weaker,
                    pair="".join("DEC"[HUBS.index(best[k])] for k in ("a", "b")) if best else None,
                    share_ratio=ratio,
                    history=past,
                    score=round(sum(components.values()), 5),
                    components=components,
                )
            )
    return sorted(results, key=lambda r: (-r["score"], r["name"], r["code"] or ""))


def report(rows):
    missing = [r for r in rows if r["missing"] == ["selector"]]
    print("Research only | missing selectors with known fees | weaker flow in Div/h")

    def show(row):
        exposure = "unknown" if row["units"] is None else str(row["units"])
        pair = row["pair"] or "—"
        print(f'{row["name"]:38} {pair:2} {row["overlap"]:2}/24 {row["weaker_flow"]:8,.1f} | held {exposure}')

    for row in missing[:12]:
        show(row)
    for group in ("Essences", "Delirium", "Abyss", "Ritual", "Breach", "Forgemarks", "Verisium"):
        cohort = [r for r in rows if r["group"] == group]
        subset = [r for r in missing if r["group"] == group]
        print(
            group,
            "|",
            len(subset),
            "missing of",
            len(cohort),
            "|",
            sum(r["hours"] > 0 for r in cohort),
            "traded in last day",
        )
        for row in subset[:4]:
            show(row)
    print("Portfolio exposure")
    for row in sorted((r for r in missing if r["units"]), key=lambda r: -r["units"] * (r["price"] or 0))[:6]:
        show(row)
