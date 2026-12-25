"""Optional discovery policy. Research priorities have no units of profit or fill probability."""
import json
import math
from collections import Counter, defaultdict
from statistics import median

import market_discovery as discovery
import market_evidence as evidence
import market_signals as signals
import market_themes as themes
import scan_planner as desk
from market_store import HOUR

HUBS = set(desk.ANCHORS)
# Advisory budget for one comparison. Historical misses never compound.
MAX_MISS_DISCOUNT = 0.01
NAMES = dict(zip(signals.HUBS, desk.ANCHORS))


def _positive(value):
    return isinstance(value, (int, float)) and math.isfinite(value) and value > 0


def _relative(x, reference):
    """Bound outliers. Equal evidence and reference have equal weight."""
    return x / (x + reference) if x else 0.0


def _retain(quote, actual):
    """Keep the lower retention of surplus and gold efficiency. Never reward a windfall twice."""
    if not quote or not actual:
        return None
    expected, paid = quote.get("gold"), actual.get("gold")
    value, realized = quote.get("profit"), actual.get("profit")
    if not _positive(value) or realized is None or not math.isfinite(realized):
        return None
    fraction = max(0.0, realized / value)
    efficiency = fraction * expected / paid if _positive(expected) and _positive(paid) else fraction
    return min(1.0, fraction, efficiency)


def journal(rows, now):
    """One verified attempt per identity. No inference from elapsed time or a missing receipt."""
    unique = {}
    for row in rows:
        if row.get("Status") != "Verified" or row.get("MarkDiv") in (None, ""):
            continue
        reviewed = evidence.timestamp(row["UpdatedUTC"])
        if reviewed > now:
            continue
        key = (row["Session"], row["ScanID"], row["AlertUTC"])
        loop = json.loads(row["Prediction"])["best_loop"]
        orders = json.loads(row.get("ActualOrders") or "[]")
        gold = float(row["ActualGold"]) if row.get("ActualGold") else None
        value = float(row["MarkDiv"])
        if not math.isfinite(value) or gold is not None and (gold < 0 or not math.isfinite(gold)):
            raise ValueError("Invalid settlement")
        route = [leg["have"] for leg in loop["path"]]
        quote = dict(profit=float(row.get("ProfitBenchmark") or 0), gold=float(row.get("GoldCost") or 0))
        retention = _retain(quote, dict(profit=value, gold=gold))
        planned = len(loop.get("orders", []))
        partial = sum(o.get("status") == "Partial" for o in orders) if orders else None
        cancelled = sum(o.get("status") == "Cancelled" for o in orders) if orders else None
        # A post count is an effort proxy. It cannot tell us how long a player was active.
        effort = min(1, planned / len(orders)) if orders and planned else None
        entry = dict(
            names=sorted(set(route) - HUBS),
            route=route,
            at=evidence.timestamp(row["AlertUTC"]),
            reviewed=reviewed,
            value=value,
            gold=gold,
            retention=retention,
            effort=effort,
            partial=partial,
            cancelled=cancelled,
            extra_posts=max(0, len(orders) - planned) if planned and orders else None,
        )
        if entry["at"] > reviewed or unique.setdefault(key, entry) != entry:
            raise ValueError("Inconsistent verified trade records")
    return list(unique.values())


def _miss_context(first, later):
    """Only transfer a measured, unambiguous market miss to an hourly triangle."""
    target = later["selected"]
    route, units = target["route"], target.get("investment")
    if (
        len(route) != 3 or len(set(route)) != 3 or len(set(route) & HUBS) != 2
        or target.get("funding") or not _positive(units)
        or later.get("over_budget") or later.get("candidates") != []
        or first["candidates"].count(target) != 1 or not target.get("legs")
    ):
        return None
    required = desk.dependencies(target)
    times = []
    for sample in (first, later):
        readings = sample.get("captures", [])
        clock = {desk.book(*r["pair"]): r["at"] for r in readings}
        if (
            len(clock) != len(readings) or not required <= clock.keys()
            or not required <= desk.normalize(sample["pairs"])
        ):
            return None
        times.append(clock)
    before, after = times
    delays = [after[p] - before[p] for p in required]
    if min(delays) < 0:
        return None
    return route[0], units, max(delays), themes.seconds(required)


def _miss_factor(row, pair, misses, marks, capacity, now):
    """Bound transfer across size and time. No inferred probability or trade cutoff."""
    gap = row.get("gap6")
    if not gap or not _positive(capacity):
        return 1.0
    # Positive aggregate gap means B -> material -> A beats B -> A.
    a, b = pair
    route = [b, row["name"], a] if gap > 0 else [a, row["name"], b]
    at, context = misses.get(discovery.rotation(route), (None, None))
    if not context:
        return 1.0
    start, units, delay, pass_seconds = context
    if not _positive(marks.get(start)):
        return 1.0
    # Suggestions have no proposed stake. Large historical sizes relative to
    # today's resources are less transferable. A slow recheck is weaker evidence.
    size = _relative(capacity, units * marks[start])
    timeliness = _relative(pass_seconds, delay)
    return 1 - MAX_MISS_DISCOUNT * size * timeliness / (1 + (now - at) / (24 * HOUR))


def _learning(samples, settlements, checked):
    """Independent trials by accepted discovery, with exposure denominators and dated follow-ups."""
    index = {(s["session"], s["scan"]): s for s in samples}
    prior = defaultdict(list)
    refresh = defaultdict(list)
    misses = {}
    actual = defaultdict(list)
    for key, s in index.items():
        if s["mode"] != "discovery":
            continue
        scope = desk.normalize(s["pairs"])
        # A tested standalone circuit must have every comparison and mark.
        trials = defaultdict(bool)
        for signal in s["signals"]:
            route = signal["route"]
            names = set(route) - HUBS
            if len(names) != 1 or not themes.marked(desk.normalize(evidence.edges(route))) <= scope:
                continue
            name = next(iter(names))
            trials[name] |= bool(signal["witness"])
        for name, hit in trials.items():
            prior[name].append((s["completed"], hit))
        later = index.get((key[0], key[1] + 1))
        if later and checked(s, later):
            selected = later["selected"]
            retained = None
            route = discovery.rotation(selected["route"])
            at = later["completed"]
            failed = later["survived"] is False
            context = _miss_context(s, later) if failed else None
            # An incomplete observation cannot erase earlier usable evidence.
            if (not failed or context) and (route not in misses or at > misses[route][0]):
                misses[route] = (at, context)
            if failed:
                retained = 0.0
            elif len(later.get("candidates", [])) == 1:
                revised = later["candidates"][0]
                if revised["route"] == selected["route"]:
                    retained = _retain(selected, revised)
            if retained is not None:
                for n in set(selected["route"]) - HUBS:
                    refresh[n].append((at, retained, failed))
    for row in settlements:
        for n in row["names"]:
            actual[n].append(row)
    return (prior, refresh, actual), misses


def _discount(observations, now):
    # One neutral observation regularizes small samples. Over the research horizon
    # stale evidence fades. Increasing the number of successes cannot add unbounded points.
    numerator = denominator = 1.0
    for at, value in observations:
        weight = 1 / (1 + (now - at) / (24 * HOUR))
        numerator += weight * value
        denominator += weight
    return numerator / denominator


def _history(name, card, learning, now):
    prior, refresh, actual = learning
    receipts = actual[name]
    settled = []
    for r in receipts:
        retention = r["retention"]
        if retention is not None or r["value"] <= 0 or r["effort"] is not None:
            settled.append(
                (
                    r["at"],
                    (retention if retention is not None else float(r["value"] > 0))
                    * (r["effort"] if r["effort"] is not None else 1),
                )
            )
    tested = len(prior[name])
    rate = sum(hit for _, hit in prior[name]) / tested if tested else None
    # Standalone examples can discount consistently empty searches. Only actual
    # decisions and settlements speak to the later stages.
    factors = dict(
        tests=_discount(prior[name], now),
        verification=_discount([(t, v) for t, v, failed in refresh[name] if not failed], now),
        settlement=_discount(settled, now),
    )
    ages = [read["age_s"] for read in card["reads"] if read["age_s"] is not None]
    # Decay continuously on the hourly update clock. Refreshes are reads, not tests.
    recent = sum(HOUR / (HOUR + a) for a in ages) / len(card["reads"])
    factors["freshness"] = 1 / (1 + recent)

    def total(key):
        if receipts and all(r[key] is not None for r in receipts):
            return sum(r[key] for r in receipts)

    paid = total("gold")
    net = sum(r["value"] for r in receipts) if receipts else None
    return dict(
        trials=tested,
        sized_rate=rate,
        refresh_retention=[v for _, v, _ in refresh[name]],
        settlements=len(receipts),
        net_div=net,
        net_gold=paid,
        div_per_million=net * 1e6 / paid if paid else None,
        partial=total("partial"),
        cancelled=total("cancelled"),
        extra_posts=total("extra_posts"),
        factors=factors,
    )


def _comparisons(inputs, cards, allowed, blocked, misses, now):
    """Keep discrepancy, persistence, traffic and unit costs on the SAME anchor path."""
    board = inputs.get("board")
    if not board:
        return {}
    marks = dict(inputs.get("marks") or {})
    for code, price in board["network"]["prices"].items():
        if code in NAMES:
            marks.setdefault(NAMES[code], price)
    marks[desk.DIV] = 1
    marks.update({n: c["unit_div"] for n, c in cards.items() if c["unit_div"]})
    fees = inputs["fees"]
    gold, capital = inputs.get("gold"), inputs.get("capital")

    def intensity(path):
        if all(_positive(marks.get(x)) and _positive(fees.get(x)) for x in path):
            return sum(fees[x] / marks[x] for x in path)

    core_cost = intensity(desk.ANCHORS)
    # Use the entire identity-resolved hourly market, independent of installed selectors.
    ambiguous = {n for n, count in Counter(board["network"]["names"].values()).items() if count > 1}
    active = [
        r
        for r in board["rows"]
        if r["name"] and r["name"] not in ambiguous and r["item"] not in NAMES and r["priority"] > 0
    ]
    typical = {}
    for a, b in {(r["a"], r["b"]) for r in active}:
        peers = [r for r in active if (r["a"], r["b"]) == (a, b)]
        typical[a, b] = median(r["flow"] for r in peers), median(r["priority"] for r in peers)
    result = defaultdict(list)
    for row in board["rows"]:
        name = row["name"]
        if name not in cards or not row["hours"]:
            continue
        pair = (NAMES[row["a"]], NAMES[row["b"]])
        path = (*pair, name)
        scope = themes.marked(desk.normalize(evidence.edges(path)))
        if set(path) - allowed or scope & blocked:
            continue
        cost = intensity(path)
        unit = marks.get(name)
        scale = None
        if cost and gold is not None:
            scale = gold / cost
        headroom = min(1.0, scale / capital) if scale is not None and _positive(capital) else 1.0
        share = row.get("share_ratio")
        typical_flow, typical_gap = typical.get((row["a"], row["b"]), (None, None))
        factors = dict(
            coverage=row["hours"] / board.get("observed_hours", 24),
            flow=_relative(row["flow"], typical_flow) if typical_flow else 1.0,
            persistence=_relative(row["priority"], typical_gap) if typical_gap else 0.0,
            trend=_relative(share, 1) if share is not None else 0.5,
            fee=_relative(core_cost, cost) if cost and core_cost else 0.5,
            gold=headroom,
        )
        # Unit indivisibility and capital concentration matter even for very active inputs.
        concentration = unit / capital if unit and _positive(capital) else None
        # The share of marked capital left outside a single unit is a buffer
        # for other orders and recovery. No fixed investment cutoff.
        factors["capital"] = max(0.0, 1 - concentration) if concentration else 1.0
        capacity = min(capital, scale) if scale is not None and _positive(capital) else capital
        factors["miss"] = _miss_factor(row, pair, misses, marks, capacity, now)
        score = math.prod(factors.values())
        # Below-peer flow and a flat or declining share warrant a probe, not a
        # recurring slot. Growth or strong current participation can qualify any item.
        regular = bool(score and cost and (row["flow"] >= typical_flow or share and share > 1))
        result[name].append(
            dict(
                anchors=pair,
                hours=row["hours"],
                flow=row["flow"],
                regular=regular,
                priority=row["priority"],
                share_ratio=share,
                fee_per_div=cost,
                gold_scale_div=scale,
                typical_flow=typical_flow,
                typical_gap=typical_gap,
                unit_share=concentration,
                factors=factors,
                score=score,
            )
        )
    return result


def assess(inputs, cards, allowed, blocked, now, checked):
    if any(
        not _positive(r["at"]) or not r["at"] <= r["reviewed"] <= now
        for r in inputs.get("settlements", ())
    ):
        raise ValueError("Future settlement")
    learning, misses = _learning(inputs["samples"], inputs.get("settlements", ()), checked)
    comparisons = _comparisons(inputs, cards, allowed, blocked, misses, now)
    for name, card in cards.items():
        history = _history(name, card, learning, now)
        paths = comparisons.get(name, [])
        best = max(paths, key=lambda p: (p["regular"], p["score"], p["hours"], p["flow"]), default=None)
        value = best["score"] if best else 0.0
        factor = math.prod(history["factors"].values())
        pressure = bool(card["check_capital"] or card["check_gold"])
        # A missing board never becomes synthetic volume. Show prior-only ideas
        # as an exploratory alternative rather than comparing them to current paths.
        if not inputs.get("board") and history["sized_rate"] is not None:
            value = history["sized_rate"]
        card.update(
            policy_history=history,
            comparison=best,
            comparisons=paths,
            role="watch" if pressure else "regular" if best and best["regular"] else "exploration",
            score=value * factor,
            factors=dict(
                comparison=value,
                **history["factors"],
                preference=bool(card["factors"]["preference"]),
                saved=bool(card["factors"]["saved"]),
            ),
        )
        if best:
            card.update(overlap=best["hours"], weaker_flow=best["flow"], share_ratio=best["share_ratio"])


def explain(card):
    best = card["comparison"]
    history = card["policy_history"]
    text = [card["item"]]
    if best:
        text.append(" / ".join(best["anchors"]))
        text.append(f"{best['hours']} qualifying hours")
        text.append(f"{best['flow']:,.0f} Div/h weaker flow")
        if best["fee_per_div"]:
            text.append(f"{best['fee_per_div']:,.0f} gold/Div turnover")
    else:
        text.append("No current hourly comparison")
    if not history["trials"]:
        text.append("Untested")
    if card["lost"]:
        text.append(f"Failed checks {card['lost']}")
    return " · ".join(text)


def order(entry):
    return {"regular": 0, "exploration": 1, "watch": 2}.get(entry.get("role"), 0)


def question(card, row):
    if not row:
        return card["score"] if not card["comparisons"] else 0
    anchors = (NAMES[row["a"]], NAMES[row["b"]])
    value = next(
        (c["score"] for c in card["comparisons"] if c["anchors"] == anchors and c["regular"]), 0
    )
    return value * math.prod(card["policy_history"]["factors"].values())


def cross_value(pair, original, indexed, cards, board):
    """Exploration only. No ranking bonus for many possible loops or old examples."""
    if not board or not set(pair) <= cards.keys():
        return 0.0
    activity = max(
        (r["hours"] for r in indexed[pair[0]] if r["needs"] - original == {pair} and r["priority"]),
        default=0,
    )

    # A material cross has a different route than the failed hourly triangle.
    def unadjusted(card):
        regular = [c for c in card["comparisons"] if c["regular"]]
        paths = regular or card["comparisons"]
        if not paths:
            return card["score"]
        return max(c["score"] / c["factors"]["miss"] for c in paths) * math.prod(
            card["policy_history"]["factors"].values()
        )

    return min(unadjusted(cards[n]) for n in pair) * activity / board.get("observed_hours", 24)


def _background(board, rows, cards):
    """Hourly watchlist. A shift in share or sign may precede a persistent signal."""
    missing = {r["name"] for r in rows if r["missing"] and r["overlap"]}
    rising = []
    for r in board["rows"] if board else ():
        if (
            not r["name"]
            or r["item"] in NAMES
            or r["priority"]
            or (r.get("share_ratio") or 0) <= 1
            or r.get("recent_hours", 0) < 4
            or abs(r.get("gap6") or 0) <= r.get("dispersion", 0)
        ):
            continue
        rising.append(
            dict(
                item=r["name"],
                anchors=[NAMES[r["a"]], NAMES[r["b"]]],
                share_ratio=r["share_ratio"],
                recent_hours=r["recent_hours"],
                flow=r["flow"],
                eligible=r["name"] in cards,
            )
        )
    return dict(
        identities=len(rows),
        materials=len(cards),
        unsupported=sorted(missing),
        rising=sorted(rising, key=lambda r: (-r["flow"], r["item"])),
    )


def previous_scope(previous, latest, session, base, cards, blocked, allowed):
    """No fresh board. Stay near the last productive manual search, or abstain."""
    if not previous or not latest or session and previous["session"] != session:
        return None
    if latest is not previous and (
        latest["session"] != previous["session"]
        or latest["scan"] != previous["scan"] + 1
        or not latest.get("survived")
    ):
        return None
    captured = desk.normalize(previous["pairs"])
    hypotheses = set(themes._samples([previous])[0][2])
    for candidate in previous.get("candidates", []):
        if "legs" in candidate:
            hypotheses.add(frozenset(desk.dependencies(candidate)))
    useful = set()
    for scope in hypotheses:
        names = set().union(*scope) - HUBS
        if (
            scope <= captured
            and not scope & blocked
            and set().union(*scope) <= allowed
            and names <= cards.keys()
            and not any(cards[n]["role"] == "watch" for n in names)
        ):
            useful.update(names)
    if useful:
        # Preserve tested crosses between the remaining materials. Never synthesize
        # a new cross from two independent hits.
        pairs = {p for n in useful for p in cards[n]["pairs"]} | base
        pairs.update(p for p in captured if set(p) <= useful)
        return themes.marked((pairs & captured) - blocked) | base, sorted(useful)


def _revisit(inputs, choice, base, main, cards, allowed, blocked, now, checked):
    """One alternative for an observed route outside the lead. Never reuse terms."""
    scans = {(s["session"], s["scan"]): s for s in inputs["samples"]}
    last = {}

    def remember(at, route, need, source):
        key = discovery.rotation(route)
        if key not in last or last[key][0] < at:
            last[key] = (at, need, source)

    for (sid, i), s in scans.items():
        if s["mode"] == "discovery":
            captured = desk.normalize(s["pairs"])
            for signal in s["signals"]:
                if (
                    not signal["witness"]
                    and themes.marked(desk.normalize(evidence.edges(signal["route"]))) <= captured
                ):
                    remember(s["completed"], signal["route"], set(), None)
        if checked(scans.get((sid, i - 1)), s):
            c = s["selected"]
            if "legs" in c:
                remember(
                    s["completed"],
                    c["route"],
                    desk.dependencies(c),
                    f"Survived focused scan {i}" if s["survived"] else None,
                )
    for r in inputs.get("settlements", ()):
        route = r["route"]
        remember(
            r["at"],
            route,
            themes.marked(desk.normalize(evidence.edges(route))),
            "Positive verified settlement" if r["value"] > 0 else None,
        )
    options = []
    for at, need, source in last.values():
        names = set().union(*need)
        items = sorted(names - HUBS)
        if (
            not source
            or not items
            or need <= main
            or need & blocked
            or names - allowed
            or any(n not in cards or cards[n]["role"] == "watch" for n in items)
        ):
            continue
        draft = choice(
            "Recheck earlier route",
            base | need,
            items,
            "revisit",
            f"{source} · {round((now-at)/HOUR,1)} hours ago · reprice all legs",
        )
        draft.update(role="exploration", age_s=round(now - at))
        options.append(draft)
    return min(options, key=lambda x: (x["age_s"], x["seconds"]), default=None)


def _lean(primary, main, base, cards, choice):
    if primary:
        lean = base.copy()
        for n in primary["items"]:
            pair = cards[n]["comparison"]["anchors"]
            lean.update(themes.marked(desk.normalize(evidence.edges([*pair, n]))))
        if lean < main:
            return dict(
                choice(
                    "Leading comparisons",
                    lean,
                    primary["items"],
                    "lean",
                    "Only the strongest comparison per material, with core and required marks",
                ),
                role="regular",
                omitted=sorted(main - lean),
            )


def _probe(cards, base, main, add, choice):
    # Never re-label an unobserved market as unproductive. Untested and newly growing
    # comparisons outside the regular scope compete for a separate opt-in experiment.
    probes = []
    for n, c in cards.items():
        if c["role"] == "watch" or not set(c["pairs"]) - main:
            continue
        item = c["comparison"]
        if not item or c["policy_history"]["trials"] and (item["share_ratio"] or 0) <= 1:
            continue
        if not item["priority"] or not c["score"]:
            continue
        question_scope = add(base, [n])
        value = c["score"]
        probes.append((value / themes.seconds(question_scope), c["factors"]["saved"], n))
    if probes:
        _, _, probe = max(probes)
        return dict(
            choice(
                "Investigate · " + probe, add(base, [probe]), [probe], "probe", explain(cards[probe])
            ),
            role="exploration",
        )


def _related(previous, latest, session, cards, base, blocked, allowed, now, add, choice, checked):
    # Only actual desktop candidates provide grounds for a follow-up. Keep every
    # dependency, never assume previous marks carry over, never force it into first place.
    if previous and latest and (not session or previous["session"] == session):
        captured = desk.normalize(previous["pairs"])
        for c in previous.get("candidates", []):
            if "legs" not in c:
                continue
            if latest is not previous:
                if not checked(previous, latest):
                    continue
                if (
                    discovery.rotation(latest["selected"]["route"]) == discovery.rotation(c["route"])
                    and not latest["survived"]
                ):
                    continue
            need = desk.dependencies(c)
            names = set().union(*need) - HUBS
            if (
                not names
                or not need <= captured
                or need & blocked
                or not set().union(*need) <= allowed
                or not names <= cards.keys()
                or any(cards[n]["role"] == "watch" for n in names)
            ):
                continue
            # Prefer a new comparison while retaining the original hypothesis.
            options = []
            for name, card in cards.items():
                if (
                    name in names
                    or card["role"] != "regular"
                    or not set(card["pairs"]) - (captured | base)
                ):
                    continue
                scope = add(base | need, [name])
                options.append(
                    choice(
                        f"Extend discovery {previous['scan']}",
                        scope,
                        sorted(names) + [name],
                        "continue",
                        f"Prior candidate from {round((now-previous['completed'])/60)} min ago · recheck and investigate {name}",
                    )
                )
            if options:
                return dict(
                    max(options, key=lambda x: x["per_second"]),
                    role="exploration",
                    age_s=round(now - previous["completed"]),
                )


def alternatives(
    choices,
    choice,
    cards,
    *,
    base,
    previous,
    latest,
    session,
    now,
    automatic,
    blocked,
    allowed,
    rows,
    inputs,
    checked,
):
    """Give the editor a new question and an optional expansion. Neither overrides the ranked result."""
    for row in choices:
        row["role"] = (
            "regular" if all(cards[n]["role"] == "regular" for n in row["items"]) else "exploration"
        )
    board = inputs.get("board")
    extra = dict(
        policy="adaptive",
        exploration=None,
        related=None,
        lean=None,
        revisit=None,
        background=_background(board, rows, cards),
    )
    if not automatic:
        return extra, None
    if board is None:
        fallback = previous_scope(previous, latest, session, base, cards, blocked, allowed)
        if fallback:
            scope, names = fallback
            alt = dict(
                choice(
                    "Recheck previous markets",
                    scope,
                    names,
                    "continue",
                    f"No current hourly research · scope from discovery {previous['scan']} · verify again",
                ),
                role="exploration",
                age_s=round(now - previous["completed"]),
            )
            choices[:] = [alt] + [o for o in choices if o["draft"]["pairs"] != alt["draft"]["pairs"]]
        return extra, None
    primary = choices[0] if choices else None
    main = desk.normalize(primary["draft"]["pairs"]) if primary else base
    extra["revisit"] = _revisit(inputs, choice, base, main, cards, allowed, blocked, now, checked)

    def add(scope, names):
        return scope.union(*(cards[n]["pairs"] for n in names))

    extra["lean"] = _lean(primary, main, base, cards, choice)
    extra["exploration"] = _probe(cards, base, main, add, choice)
    extra["related"] = _related(
        previous, latest, session, cards, base, blocked, allowed, now, add, choice, checked
    )
    # Research breadth is a user decision. Offer the union of the top two distinct
    # searches and the probe with shared books counted only once.
    items = list(
        dict.fromkeys(n for row in choices[:2] + [extra["exploration"]] if row for n in row["items"])
    )
    wide = add(base, items)
    pooled = None
    if items and wide - main:
        pooled = dict(
            choice(
                "Broader research",
                wide,
                items,
                "expand",
                "Compare the leading alternatives in one capture",
            ),
            role="exploration",
        )
    return extra, pooled
