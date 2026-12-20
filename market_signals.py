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
    return {x: {a: (q, v * rates[a]) for a, (q, v) in sides.items() if a in rates}
            for x, sides in links.items()}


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
    if (len(values) >= 18 and len(latest) >= 4 and window[-1] and window[-1][1] >= MIN_FLOW
            and recent * typical > 0):
        priority = max(0, min(abs(recent), abs(typical)) - noise)
    return dict(hours=len(values), recent_hours=len(latest),
                flow=round(statistics.median(v for _, v in active), 3),
                gap24=round(typical, 7), gap6=round(recent, 7) if recent is not None else None,
                dispersion=round(noise, 7), priority=round(priority, 7))


def forecast(folder, config, end, labels, clock):
    """Freeze one dated screen per completed window. Do not invent earlier predictions."""
    history = []
    shares = defaultdict(lambda: [0.0] * 7)
    totals = [0.0] * 7
    full_week = True
    for i in range(168):
        path = folder / "hours" / f"{end - (168 - i) * HOUR}.json.gz"
        if i < 144 and not path.exists():
            full_week = False
            continue
        obj = load(path)
        if obj["league"] != config["league"] or obj["start_utc"] != config["start_utc"]:
            raise ValueError("Wrong exchange history")
        links = project(obj["pairs"])
        if i >= 144:
            history.append(dict(gaps(links)))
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
    return dict(kind="forecasts", version=1, realm=REALM, league=config["league"],
                start_utc=config["start_utc"], slot=end, seen=clock().isoformat(),
                method="persistent-gap-v1", rows=rows)
