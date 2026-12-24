"""Advisory next-scan drafts. No scanner, hotkeys, order instructions or configuration writes."""
import argparse
import json
import math
import sqlite3
from collections import Counter, defaultdict
from functools import lru_cache
from itertools import combinations

import portfolio
import market_coverage
import stash_coverage
import trade_gold
import trade_log
import wealth
from archive_wire import digest, encode, now, read, save
from ascan_settings import PROFILE, ROOT, get_settings, read_json
from market_evidence import ANCHORS, DIV, books, edges, history, key, timestamp
from market_signals import HUBS, bridges, relationships
from market_store import HOUR, interval, load, series, stamp

ALCH, VAAL = "Orb of Alchemy", "Vaal Orb"
CORE = books(combinations(ANCHORS, 2))
VERSION = "discovery-1"
UNAVAILABLE = (OSError, KeyError, ValueError, TypeError, EOFError, sqlite3.Error)


def marked(pairs):
    names = {c for pair in pairs for c in pair}
    return books(pairs) | books((DIV, x) for x in names - {DIV})


def basket(items):
    return CORE | books((anchor, x) for x in items for anchor in ANCHORS if x not in ANCHORS)


def seconds(pairs):
    """Scan Lab grouped-Have estimate. Actual ordering belongs to the desk."""
    from scan_planner import estimate

    if not pairs:
        return 0
    left = set(pairs)
    groups = []
    for base in ANCHORS:
        if any(base in p for p in left):
            group = {p for p in left if base in p}
            left -= group
            groups.append(dict(target_currencies=group))
    while left:
        count = Counter(x for p in left for x in p)
        base = max(count, key=lambda x: (count[x], x))
        group = {p for p in left if base in p}
        left -= group
        groups.append(dict(target_currencies=group))
    return estimate(groups)


@lru_cache(maxsize=2)
def _board(folder, slot, league, start, kind="forecasts"):
    def checked(kind, t):
        obj = load(folder / kind / f"{t}.json.gz")
        if obj["league"] != league or obj["start_utc"] != start:
            raise ValueError("Wrong market archive")
        return obj

    board = checked(kind, slot)
    if "network" not in board:
        # Upgrade path for already-frozen v1 vintages. Never rewrite or backdate them.
        hours = [checked("hours", t)["pairs"] for t in range(slot - 24 * HOUR, slot, HOUR)]
        board["network"] = relationships(hours, read_json(folder / "catalog.json"))
        board["derived"] = True
    return board


def research(folder, config, at, *, notices=None):
    """Strict by default. Only callers displaying notices may use the partial screen."""
    status = read(folder / "status.json")
    if not status or not 0 <= at.timestamp() - timestamp(status["heartbeat"]) <= 900:
        raise ValueError("Market worker offline or stale")
    slot = interval(config, at).stop
    if status.get("league") != config["league"]:
        raise ValueError("Wrong market league")
    partial = status.get("partial") or {}
    kind = "forecasts"
    if status.get("forecast") != slot:
        if notices is None or partial.get("slot") != slot:
            raise ValueError("Waiting for the current completed exchange hour")
        kind = "partial"
    board = _board(folder, slot, config["league"], config["start_utc"], kind)
    if timestamp(board["seen"]) > at.timestamp():
        raise ValueError("Forecast is dated in the future")
    gaps = board.get("missing_hours", [])
    if kind == "partial":
        if (len(gaps) != 1 or gaps != partial.get("missing_hours") or board.get("observed_hours") != 23
                or gaps[0] not in range(slot - 24 * HOUR, slot - HOUR, HOUR)
                or status.get("latest") != stamp(slot)):
            raise ValueError("Invalid partial window")
        notices.append(f"Partial research · 23/24 hours · missing {stamp(gaps[0])} · turnover trend unavailable")
    elif gaps:
        raise ValueError("Waiting for the current completed exchange hour")
    return board


def structures(board, supported):
    net = board["network"]
    names = dict(net["names"])
    names.update(zip(HUBS, ANCHORS))
    names.update({r["item"]: r["name"] for r in board["rows"] if r.get("name")})
    duplicates = {x for x, n in Counter(names.values()).items() if n > 1}
    allowed = {i for i, x in names.items() if x in supported and x not in duplicates}
    for row in board["rows"]:
        # B -> X -> A -> B
        if all(i in allowed for i in (row["b"], row["item"], row["a"])):
            yield dict(row, kind="triangle", route=[names[i] for i in (row["b"], row["item"], row["a"])])
    for kind, rows in [("bridge", bridges(net, allowed)), ("cross", net["crosses"])]:
        for row in rows:
            if all(i in allowed for i in row["route"]):
                yield dict(row, kind=kind, route=[names[i] for i in row["route"]])


def observations(samples):
    """Index by directed economic cycle. Missing books never count as misses."""
    seen = defaultdict(list)
    usage = Counter()
    for sample in samples:
        usage.update({c for pair in sample["pairs"] for c in pair})
        for signal in sample["signals"]:
            seen[rotation(signal["route"])].append(
                dict(signal, scan=sample["scan"], completed=sample["completed"])
            )
    return seen, usage


def rotation(route):
    return min(tuple(route[i:] + route[:i]) for i in range(len(route)))


def rank(board, supported, wallet, fees, capital, samples, outcomes=None, marks=None):
    """Exploration utilities only. Components are dimensionless and inspectable."""
    recent, usage = observations(samples)
    net = board["network"]
    prices = marks if marks is not None else {net["names"].get(k): v for k, v in net["prices"].items()}
    shares = {r["name"]: r["share_ratio"] for r in board["rows"] if r.get("share_ratio")}
    for row in structures(board, supported):
        route = row["route"] if row["gap24"] >= 0 else row["route"][::-1]
        items = sorted(set(route) - set(ANCHORS))
        if not items:
            continue
        history_rows = recent[rotation(route)]
        latest = history_rows[0] if history_rows else None
        # Penalize a lost or thin exit and reward sized evidence more than the sign alone.
        observed = 0
        if latest:
            age = max(0, board["slot"] - latest["completed"])
            observed = (1 if latest["witness"] else (-0.4 if latest["gap"] > 0 else -0.8)) / (
                1 + age / (6 * HOUR)
            )
        outcomes_for_route = (outcomes or {}).get(rotation(route), 0)
        owned = [x for x in items if wallet.get(x, 0)]
        costly = [
            x for x in items if not wallet.get(x) and capital is not None and prices.get(x, 0) > capital
        ]
        unit = max((prices.get(x, 0) for x in items if x not in owned), default=0)
        fraction = unit / capital if capital and unit else None
        intensity = sum(fees[x] / prices[x] for x in route if prices.get(x))
        factors = dict(
            persistence=2 * min(1, row["priority"] / 0.25),
            activity=min(1, math.log1p(row["flow"]) / math.log(501)) * row["hours"] / 24,
            emerging=0.25 * max(-1, min(1, math.log2(max(shares.get(x, 1) for x in items)))),
            owned=0.5 * len(owned),
            recent=observed,
            verified=0.1 * max(-3, min(3, outcomes_for_route)),
            fees=-min(0.75, intensity / 100000),
            capital=-2 * len(costly) - min(1, fraction or 0),
        )
        scope = basket(items)
        if row["kind"] == "cross":
            scope |= books(edges(route))
        yield dict(
            kind=row["kind"],
            items=items,
            route=route,
            scope=scope,
            hours=row["hours"],
            flow=row["flow"],
            priority=row["priority"],
            gap24=row["gap24"],
            gap6=row["gap6"],
            factors=factors,
            utility=sum(factors.values()),
            owned=owned,
            costly=costly,
            largest_unit_share=fraction,
            visits=sum(usage[x] for x in items),
            last=latest,
        )


def watch_id(route):
    return digest(encode(sorted(key(route)) if len(route) > 1 else route))[:16]


def track(profile, route, note=""):
    """Save a private hypothesis, including unsupported items and unowned currencies."""
    if (
        not route
        or any(not isinstance(x, str) or not x.strip() for x in route)
        or len(set(route)) != len(route)
    ):
        raise ValueError("List each currency once, in route order")
    name = watch_id(route)
    save(
        profile / "live" / "discovery" / "manual" / f"{name}.json",
        dict(route=list(route), note=note, saved=now().isoformat()),
    )
    return name


def forget(profile, name):
    if len(name) != 16 or any(x not in "0123456789abcdef" for x in name):
        raise ValueError("Invalid watch identifier")
    save(profile / "live" / "discovery" / "manual" / f"{name}.json", dict(hidden=True))


def watchlist(folder, samples, wallet, gold, supported, ranked, record):
    """Keep a size witness even after its markets rotate out of recent scans."""
    folder = folder / "discovery"
    auto = {p.stem: read(p) for p in (folder / "observed").glob("*.json")}
    for r in ranked:
        if r["costly"] and r["priority"] > 0 and r["kind"] == "triangle":
            name = watch_id(r["route"])
            if name not in auto:
                auto[name] = dict(
                    route=r["route"],
                    research_only=True,
                    saved=now().isoformat(),
                    initial_share=r["largest_unit_share"],
                )
                if record:
                    save(folder / "observed" / f"{name}.json", auto[name])
    for sample in reversed(samples):
        for signal in sample["signals"]:
            example = signal["witness"]
            if not example:
                continue
            name = watch_id(example["route"])
            old = auto.get(name)
            if old and old.get("scan", -1) >= sample["scan"]:
                continue
            auto[name] = dict(
                example,
                scan=sample["scan"],
                session=sample["session"],
                first_scan=(old or {}).get("first_scan", sample["scan"]),
            )
            if record:
                save(folder / "observed" / f"{name}.json", auto[name])
    manual = {p.stem: read(p) for p in (folder / "manual").glob("*.json")}
    current = {watch_id(r["route"]): r for r in ranked}
    recent, _ = observations(samples)
    results = []
    for name in sorted(set(auto) | set(manual)):
        if manual.get(name, {}).get("hidden"):
            continue
        row = dict(auto.get(name, {}))
        route = manual[name]["route"] if name in manual else row["route"]
        # A physical book set can support either direction. A historical
        # stake belongs to its original start even when the user reverses it.
        observed = row.get("route", route)
        facts = recent[rotation(observed)]
        signal = current.get(name)
        change = facts[0] if facts else None
        issues = []
        missing = sorted(set(route) - supported)
        if missing:
            issues.append("Missing selector or fee · " + ", ".join(missing))
        if "units" in row:
            # Retain the last contrary observation when it ages out of the
            # small rolling history. A new sized example replaces the record.
            if change and change["scan"] > row.get("unconfirmed", row["scan"]) and not change["witness"]:
                row["unconfirmed"] = change["scan"]
                if record:
                    save(folder / "observed" / f"{name}.json", row)
            row["observed_route"] = observed
            deficit = max(0, row["units"] - wallet.get(observed[0], 0))
            if deficit:
                issues.append(f"Check funding for {deficit} {observed[0]}")
            if gold is None:
                issues.append("Gold unknown")
            elif gold < row["gold"]:
                issues.append(f"Short {row['gold'] - gold:,} gold at the recorded size")
            if row.get("unconfirmed"):
                issues.append(f"Size unconfirmed in scan {row['unconfirmed']}")
        if row.get("research_only") and (
            not signal or signal["largest_unit_share"] is None and set(route) - set(ANCHORS) - set(wallet)
        ):
            issues.append("Recheck current marks")
        if signal and signal["costly"]:
            issues.append("One unit exceeds marked capital")
        results.append(
            dict(
                row,
                id=name,
                route=route,
                manual=name in manual,
                issues=issues,
                current_share=signal["largest_unit_share"] if signal else None,
                note=manual.get(name, {}).get("note", ""),
                current_priority=signal["priority"] if signal else None,
                current_direction=signal["route"] if signal else None,
            )
        )
    return sorted(results, key=lambda v: (not v["manual"], bool(v["issues"]), -v.get("scan", 0)))


def changes(samples):
    """Directional changes on common books only. A missing book is not a lost quote."""
    if len(samples) < 2:
        return []
    current, previous = samples[:2]
    prior = {tuple(q["pair"]): q for q in previous.get("quotes", [])}
    result = []
    for q in current.get("quotes", []):
        old = prior.get(tuple(q["pair"]))
        if old:
            result.append(
                dict(
                    pair=list(q["pair"]),
                    before=previous["scan"],
                    after=current["scan"],
                    rate_change=q["rate"] / old["rate"] - 1,
                    previous_stock=old["stock"],
                    stock=q["stock"],
                )
            )
    return sorted(result, key=lambda m: (m["rate_change"], m["stock"] / m["previous_stock"]))


def drafts(ranked, supported, samples, watches, *, pinned=(), excluded=(), pin_pairs=(), exclude_pairs=()):
    """Compare marginal research value over the same required core. No hidden budget."""
    allowed = supported - set(excluded)
    anchors = set(ANCHORS) & allowed
    blocked = books(exclude_pairs)
    base = marked(
        (CORE - blocked) & books(combinations(anchors, 2))
        | books((a, x) for a in anchors for x in pinned if a != x)
        | books(pin_pairs)
    )

    def feasible(scope):
        return bool(scope) and not scope & blocked and set().union(*scope) <= allowed

    if not feasible(base) or DIV not in anchors or not set(pinned) <= allowed:
        raise ValueError("Check pinned currencies, excluded markets and required Divine marks")
    alternatives = {}
    movements = changes(samples)
    watched = {w["id"] for w in watches if w["manual"]}
    for row in ranked:
        scope = base | marked(books(edges(row["route"])))
        # Fill optional comparison books within the requested anchor set.
        scope |= {p for p in row["scope"] if p not in blocked and set(p) <= allowed}
        if not feasible(scope):
            continue
        # A deteriorating direct conversion makes an indirect path worth probing.
        route = row["route"]
        indirect = {
            (route[i - 1], route[(i + 1) % len(route)]) for i, x in enumerate(route) if x not in ANCHORS
        }
        weak = next((m for m in movements if m["rate_change"] < -0.01 and tuple(m["pair"]) in indirect), None)
        extra = seconds(scope) - seconds(base)
        score = row["utility"] + (0.4 if weak else 0) + (0.5 if watch_id(row["route"]) in watched else 0)
        score /= max(1, extra)
        identity = tuple(sorted(scope))
        candidate = dict(row, scope=scope, score=score, extra=extra, weak=weak)
        if identity not in alternatives or score > alternatives[identity]["score"]:
            alternatives[identity] = candidate
    ordered = sorted(alternatives.values(), key=lambda r: (-r["score"], r["route"]))
    out = []
    seen = set()

    def add(kind, title, why, scope, row=None):
        scope = base | scope
        identity = tuple(sorted(scope))
        if identity in seen or not feasible(scope):
            return False
        seen.add(identity)
        draft = dict(
            kind=kind,
            title=title[:96],
            reason=why,
            pairs=[list(p) for p in identity],
            estimated_seconds=seconds(scope),
            extra_seconds=seconds(scope) - seconds(base),
        )
        if row:
            draft["evidence"] = {
                k: row[k]
                for k in (
                    "route",
                    "kind",
                    "hours",
                    "flow",
                    "gap24",
                    "gap6",
                    "priority",
                    "factors",
                    "score",
                    "last",
                    "weak",
                    "costly",
                    "largest_unit_share",
                )
            }
        out.append(draft)
        return True

    def proposal(kind, row):
        title = " + ".join(row["items"])
        why = [f'{row["hours"]}/24 active hours', f'{row["flow"]:,.0f} Div/h weaker flow']
        if row["owned"]:
            why.append("held " + ", ".join(row["owned"]))
        if row["largest_unit_share"]:
            why.append(f'one unit {row["largest_unit_share"]:.1%} of marked wallet')
        if row["last"]:
            last = row["last"]
            why.append(
                f'Scan {last["scan"]} · ' + ("sized example" if last["witness"] else "size unconfirmed")
            )
        if row["weak"]:
            m = row["weak"]
            why.append(f'Scan {m["after"]} · {" → ".join(m["pair"])} {m["rate_change"]:.1%}')
        if row["costly"]:
            why.append("check capital")
        return add(kind, title, " · ".join(why), row["scope"], row)

    if ordered:
        best = ordered[0]
        # Buy another three books when they test a strong matched bridge as
        # well as retaining the preferred single-material question.
        extensions = [
            r
            for r in ordered
            if r["kind"] == "bridge"
            and r["priority"] > 0
            and set(best["items"]) < set(r["items"])
            and not r["costly"]
            and r["utility"] >= 0.75 * best["utility"]
        ]
        lead = extensions[0] if extensions else best
        proposal("recommended", lead)
        for row in ordered:
            if row["extra"] < lead["extra"] and proposal("short", row):
                break
        for row in sorted(ordered, key=lambda r: (r["visits"], -r["score"])):
            if row["priority"] and not row["costly"] and proposal("explore", row):
                break
        for row in ordered:
            if row["kind"] == "cross" and proposal("cross", row):
                break
    for watch in watches:
        if watch["issues"] and not watch["manual"]:
            continue
        route = watch["route"]
        if not set(route) <= allowed:
            continue
        if set(route) <= set(ANCHORS) and not watch["manual"]:
            continue
        scope = basket(route) if len(route) == 1 else marked(books(edges(route)))
        explanation = watch["note"] or (
            "Manual hypothesis" if watch["manual"] else "Recheck with fresh books"
        )
        if add("watch", " / ".join(route), " · ".join([explanation, *watch["issues"]]), scope):
            break
    add("control", "Vaal control", "Repeat the nine-market comparison", basket([ALCH, VAAL]))
    add("core", "Core", "Required markets and pins only", base)
    return out


def outcomes(profile):
    """Weak prior from verified marked results in this league. Exclude pending and inferred fills."""
    circuits, items = Counter(), Counter()
    for row in trade_log.history(profile):
        if row.get("Status") != "Verified" or not row.get("MarkDiv"):
            continue
        value = float(row["MarkDiv"])
        route = [leg["have"] for leg in json.loads(row["Prediction"])["best_loop"]["path"]]
        if route and math.isfinite(value):
            circuits[rotation(route)] += (value > 0) - (value < 0)
            items.update(set(route))
    return circuits, items


def resources(profile):
    wallet = read_json(profile / "my_currency.json")
    usable = stash_coverage.funding_counts(wallet, stash_coverage.latest(profile))
    pending = [
        json.loads(r["Prediction"])["best_loop"]["orders"]
        for r in trade_log.history(profile)
        if r.get("Status") == "Pending"
    ]
    available = portfolio.available(usable, pending)
    prices, price_at = wealth.latest_reference(profile, now())
    _, market = wealth.recent(profile)
    valuation = wealth.value_wallet(available or {DIV: 0}, prices, market.rates if market else {})
    try:
        reading = trade_gold.confirmed(profile, now().timestamp(), manual_age=True)
    except ValueError:
        reading = {}
    return (
        available,
        valuation["rates"],
        dict(
            capital=valuation["TotalDiv"] if not valuation["missing"] else None,
            price_at=price_at,
            scan=market.scan_id if market else None,
            unpriced=valuation["missing"],
            gold=reading.get("balance"),
            gold_at=reading.get("confirmed_utc"),
            gold_age_seconds=reading.get("age_seconds"),
        ),
    )


def selector_report(*, profile=PROFILE, settings=None):
    """Independent catalog pass. Missing templates never filter the research universe."""
    import scan_planner

    config = read_json(profile / "league.json")
    folder = series((settings or get_settings()).archive_share / "automation" / "markets", config)
    board = research(folder, config, now())
    selectors, known = scan_planner.coverage()
    fees = read_json(ROOT / "currency_gold_lookup.json")
    catalog = read_json(ROOT / "currency_extras.json")
    notices = []
    try:
        wallet, marks, balances = resources(profile)
        _, items = outcomes(profile)
    except UNAVAILABLE as exc:
        notices.append(f"Portfolio or trade history unavailable · {exc}")
        wallet, marks, balances, items = {}, {}, {}, {}
    rows = market_coverage.prioritize(
        board, catalog, wallet, selectors, {k: fees[k] for k in known}, items, marks, balances.get("capital")
    )
    return dict(
        league=config["league"],
        data_through=stamp(board["slot"]),
        published=board["seen"],
        generated=now().isoformat(),
        resources=balances,
        notices=notices,
        candidates=rows,
    )


def suggest(*, profile=PROFILE, settings=None, record=True, include_rotation=False, **preferences):
    """One explicit research refresh. Run off the UI thread. Returned pairs are drafts only."""
    import scan_planner

    settings = settings or get_settings()
    config = read_json(profile / "league.json")
    through = read(profile / "live" / "last_processed.json").get("last_processed_id", -1)
    folder = series(settings.archive_share / "automation" / "markets", config)
    supported = scan_planner.supported()
    fees = read_json(ROOT / "currency_gold_lookup.json")
    notices = []
    board, recent, candidates = None, [], []
    try:
        board = research(folder, config, now(), notices=notices)
    except UNAVAILABLE as exc:
        notices.append(f"Research unavailable · {exc}")
    try:
        wallet, marks, balances = resources(profile)
    except UNAVAILABLE as exc:
        notices.append(f"Wallet unavailable · {exc}")
        wallet, marks, balances = {}, {}, dict(capital=None, gold=None)
    try:
        recent = history(profile, settings.league_share, through, notices)
    except UNAVAILABLE as exc:
        notices.append(f"Books unavailable · {exc}")
    verified = {}
    try:
        verified, _ = outcomes(profile)
    except UNAVAILABLE as exc:
        notices.append(f"Trade history unavailable · {exc}")
    if board:
        candidates = list(rank(board, supported, wallet, fees, balances["capital"], recent, verified, marks))
    watches = watchlist(profile / "live", recent, wallet, balances["gold"], supported, candidates, record)
    proposals = drafts(candidates, supported, recent, watches, **preferences)
    report = dict(
        version=VERSION,
        league=config["league"],
        start_utc=config["start_utc"],
        previous=through,
        generated=now().isoformat(),
        resources=balances,
        forecast=board["seen"] if board and board["kind"] == "forecasts" else None,
        partial=board["seen"] if board and board["kind"] == "partial" else None,
        derived=bool(board and board.get("derived")),
        data_through=stamp(board["slot"]) if board else None,
        observations=[s["scan"] for s in recent],
        changes=changes(recent),
        suggestions=proposals,
        watchlist=watches,
        notices=notices,
    )
    if read(profile / "live" / "last_processed.json").get("last_processed_id", -1) != through:
        raise ValueError("A new scan finished. Refresh the suggestions.")
    if record:
        # No trade IDs are reserved. An unrelated scan can supersede this draft.
        out = profile / "live" / "discovery" / "forecasts"
        name = digest(encode(report))[:16]
        save(out / f"{through}-{name}.json", report)
    if include_rotation and board and VAAL in supported and set(ANCHORS) <= supported:
        from market_validation import rotations
        # Optional display context stays out of the immutable forecast and its digest.
        report["rotation"] = rotations(board, recent, supported, VAAL)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--selectors", action="store_true", help="Audit all exchange selector gaps")
    parser.add_argument("--dry-run", action="store_true", help="Do not record research or watch changes")
    parser.add_argument("--pin", dest="pinned", action="append", default=[])
    parser.add_argument("--exclude", dest="excluded", action="append", default=[])
    parser.add_argument("--pin-pair", dest="pin_pairs", nargs=2, action="append", default=[])
    parser.add_argument("--exclude-pair", dest="exclude_pairs", nargs=2, action="append", default=[])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--watch", nargs="+")
    group.add_argument("--forget")
    parser.add_argument("--note", default="")
    args = parser.parse_args(argv)
    if args.selectors:
        if args.watch or args.forget or args.pinned or args.excluded or args.pin_pairs or args.exclude_pairs:
            parser.error("Selector audit is independent of scan preferences")
        report = selector_report()
        if args.json:
            print(json.dumps(report, ensure_ascii=True, indent=2))
        else:
            print(report["league"], "|", report["data_through"])
            for warning in report["notices"]:
                print(warning)
            market_coverage.report(report["candidates"])
        return
    if args.dry_run and (args.watch or args.forget):
        parser.error("Watch changes require recording")
    if args.watch:
        track(PROFILE, args.watch, args.note)
    if args.forget:
        forget(PROFILE, args.forget)
    report = suggest(
        record=not args.dry_run,
        pinned=args.pinned,
        excluded=args.excluded,
        pin_pairs=args.pin_pairs,
        exclude_pairs=args.exclude_pairs,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=True, indent=2))
        return
    print(
        "Research only | through", report["data_through"] or "offline", "| following scan", report["previous"]
    )
    for warning in report["notices"]:
        print(warning)
    for item in report["suggestions"]:
        print(
            f'{item["kind"]:12} {item["title"]} | {len(item["pairs"])} books | ~{item["estimated_seconds"]}s'
        )
        print("  ", item["reason"])
    for watch in report["watchlist"]:
        print(watch["id"], " / ".join(watch["route"]), "|", ", ".join(watch["issues"]) or "Recheck")


if __name__ == "__main__":
    main()
