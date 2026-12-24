"""Research-only hourly cross-rate discrepancies. Never imports the live scanner."""
import math
import statistics
from collections import defaultdict
from itertools import combinations

from market_store import HOUR, REALM, load

BASE = "Metadata/Items/Currency/"
DIV, EX, CHAOS = (BASE + name for name in ("CurrencyModValues", "CurrencyAddModToRare", "CurrencyRerollRare"))
HUBS = (DIV, EX, CHAOS)
MIN_FLOW = 5  # D equivalent on each of the three markets in the same hour


def project(pairs):
    """For each X, retain anchor units per X and anchor-side volume in Divines."""
    links = defaultdict(dict)
    for x, y, vx, vy, *_ in pairs:
        if not vx or not vy:
            continue
        if y in HUBS:
            links[x][y] = vy / vx, vy
        if x in HUBS:
            links[y][x] = vx / vy, vx
    rates = {DIV: 1.0}
    for hub in (EX, CHAOS):
        if DIV in links.get(hub, {}):
            rates[hub] = links[hub][DIV][0]
    return {
        x: {a: (q, v * rates[a]) for a, (q, v) in sides.items() if a in rates} for x, sides in links.items()
    }


def gaps(links):
    """Positive log gap means B -> X -> A beat B -> A at hourly aggregate ratios."""
    for x, sides in links.items():
        for a, b in combinations(HUBS, 2):
            if x in HUBS and x != DIV:  # only one representation of the hub triangle
                continue
            if a not in sides or b not in sides or a not in links.get(b, {}):
                continue
            ax, vol_a = sides[a]
            bx, vol_b = sides[b]
            ab, direct = links[b][a]
            yield (x, a, b), (math.log(ax / bx / ab), min(vol_a, vol_b, direct))


def metrics(points):
    """Oldest to newest. Gaps keep their place in the observation window."""
    window = points[-24:]
    active = [p for p in window if p and p[1] >= MIN_FLOW]
    latest = [p[0] for p in window[-6:] if p and p[1] >= MIN_FLOW]
    if not active:
        return None
    values = [p[0] for p in active]
    typical = statistics.median(values)
    recent = statistics.median(latest) if latest else None
    noise = statistics.median(abs(x - typical) for x in values)
    # Require persistence on two horizons and discount dispersion. A screening
    # priority in log points, never an estimated return, probability or price.
    priority = 0
    if (
        len(values) >= 18
        and len(latest) >= 4
        and window[-1]
        and window[-1][1] >= MIN_FLOW
        and recent * typical > 0
    ):
        priority = max(0, min(abs(recent), abs(typical)) - noise)
    return dict(
        hours=len(values),
        recent_hours=len(latest),
        flow=round(statistics.median(v for _, v in active), 3),
        gap24=round(typical, 7),
        gap6=round(recent, 7) if recent is not None else None,
        dispersion=round(noise, 7),
        priority=round(priority, 7),
    )


def bridges(network, allowed=None):
    """B -> X -> A -> Y -> B. Compare only simultaneous hourly observations."""
    for a, b, paths in network["via"]:
        items = sorted(x for x in paths if allowed is None or x in allowed)
        for x, y in combinations(items, 2):
            points = [(p[0] - q[0], min(p[1], q[1])) if p and q else None for p, q in zip(paths[x], paths[y])]
            stats = metrics(points)
            if stats:
                yield dict(route=[b, x, a, y], **stats)


def relationships(hours, labels):
    """Compact paths for the desktop, plus leading four-leg and direct material crosses."""
    if len(hours) != 24:
        raise ValueError("Expected 24 completed exchange hours")
    via = {(a, b): {} for a, b in combinations(HUBS, 2)}
    direct = defaultdict(lambda: [None] * 24)
    marks = defaultdict(list)
    activity = defaultdict(lambda: dict(hours=0, units=0, anchors={}))
    for i, pairs in enumerate(hours):
        if pairs is None:
            continue  # An unpublished hour retains its position in every path vector.
        links = project(pairs)
        traded = set()
        for x, y, vx, vy, *_ in pairs:
            if vx and vy:
                traded.update((x, y))
                activity[x]["units"] += vx
                activity[y]["units"] += vy
        for x in traded:
            activity[x]["hours"] += 1
        for x, prices in links.items():
            if DIV in prices:
                marks[x].append(prices[DIV][0])
            if x in HUBS:
                continue
            for a, (_, volume) in prices.items():
                leg = activity[x]["anchors"].setdefault(a, [0, 0.0])
                leg[0] += 1
                leg[1] += volume
            for (a, b), paths in via.items():
                if a in prices and b in prices:
                    ax, v = prices[a]
                    bx, w = prices[b]
                    if min(v, w) >= MIN_FLOW:
                        paths.setdefault(x, [None] * 24)[i] = [
                            round(math.log(ax / bx), 9),
                            round(min(v, w), 3),
                        ]
        for x, y, vx, vy, *_ in pairs:
            if x in HUBS or y in HUBS or not vx or not vy:
                continue
            if x > y:
                x, y, vx, vy = y, x, vy, vx
            for a in HUBS:
                if a not in links.get(x, {}) or a not in links.get(y, {}):
                    continue
                ax, v = links[x][a]
                ay, w = links[y][a]
                rate = 1 if a == DIV else links[a][DIV][0]
                # A -> X -> Y -> A. Count the smaller mark of the cross once.
                flow = min(v, w, vx * ax * rate, vy * ay * rate)
                direct[a, x, y][i] = math.log(vy / vx * ay / ax), flow
    network = dict(
        names={x: labels.get(x) for x in sorted(activity)},
        activity=dict(activity),
        prices={x: statistics.median(values) for x, values in marks.items()},
        via=[[a, b, paths] for (a, b), paths in via.items()],
        crosses=[],
    )
    for route, points in sorted(direct.items()):
        stats = metrics(points)
        if stats:
            network["crosses"].append(dict(route=list(route), **stats))
    # One partner per item for catalog research. The full vectors support any
    # selector set or custom pair without storing the quadratic expansion.
    leaders = {}
    for row in bridges(network):
        if row["priority"] <= 0:
            continue
        for x in row["route"][1::2]:
            if x not in leaders or (row["priority"], row["flow"]) > (
                leaders[x]["priority"],
                leaders[x]["flow"],
            ):
                leaders[x] = row
    network["leaders"] = list({tuple(r["route"]): r for r in leaders.values()}.values())
    return network


def forecast(folder, config, end, labels, clock, *, gap=None):
    """Freeze one dated screen per completed window. Do not invent earlier predictions."""
    if gap is not None and gap not in range(end - 24 * HOUR, end - HOUR, HOUR):
        raise ValueError("Partial research needs the most recent completed hour")
    history, recent = [], []
    shares = defaultdict(lambda: [0.0] * 7)
    totals = [0.0] * 7
    full_week = True
    for i in range(168):
        slot = end - (168 - i) * HOUR
        path = folder / "hours" / f"{slot}.json.gz"
        if slot == gap:
            if path.exists():
                raise ValueError("Gap already filled. Recheck the complete window")
            history.append({})
            recent.append(None)
            full_week = False
            continue
        if i < 144 and not path.exists():
            full_week = False
            continue
        obj = load(path)
        if obj["league"] != config["league"] or obj["start_utc"] != config["start_utc"]:
            raise ValueError("Wrong exchange history")
        links = project(obj["pairs"])
        if i >= 144:
            history.append(dict(gaps(links)))
            recent.append(obj["pairs"])
        for x, sides in links.items():
            if x not in HUBS:
                value = sum(v for q, v in sides.values())
                shares[x][i // 24] += value
                totals[i // 24] += value
    rows = []
    for key in sorted(set().union(*history)):
        stats = metrics([obs.get(key) for obs in history])
        if not stats:
            continue
        x, a, b = key
        if full_week and all(totals) and x not in HUBS:
            relative = [n / d for n, d in zip(shares[x], totals)]
            baseline = statistics.median(relative[:5])
            stats["share_ratio"] = round(relative[-1] / baseline, 4) if baseline else None
        rows.append(dict(item=x, name=labels.get(x), a=a, b=b, **stats))
    if not rows or not history[-1]:
        raise ValueError("Insufficient current anchor coverage")
    rows.sort(key=lambda row: (-row["priority"], -row["flow"], row["item"]))
    network = relationships(recent, labels)
    result = dict(
        kind="forecasts" if gap is None else "partial",
        version=1,
        realm=REALM,
        league=config["league"],
        start_utc=config["start_utc"],
        slot=end,
        seen=clock().isoformat(),
        method="persistent-gap-v2",
        rows=rows,
        network=network,
    )
    if gap is not None:
        result.update(method="persistent-gap-v2-partial", missing_hours=[gap], observed_hours=23)
    return result
