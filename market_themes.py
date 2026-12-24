"""Read-only themed discovery. Return editable searches, never scanner requests."""

import argparse
import json
import math
from collections import Counter, defaultdict
from itertools import combinations

import market_coverage
import market_discovery as discovery
import market_evidence as evidence
import market_search
import scan_planner as desk
from ascan_settings import PROFILE, ROOT, get_settings, read_json
from market_store import series, stamp

D, E, C = desk.ANCHORS
CORE = desk.normalize(combinations(desk.ANCHORS, 2))
PERFECT_EX, PERFECT_CHAOS = "Perfect Exalted Orb", "Perfect Chaos Orb"
ANNUL, LIGHT = "Orb of Annulment", "Omen of Light"
MIXED = {PERFECT_EX, PERFECT_CHAOS, ANNUL, LIGHT, "Omen of Whittling"}
RECIPES = {
    "rare": {PERFECT_EX, PERFECT_CHAOS, ANNUL},
    "mixed": MIXED,
    "craft": {
        PERFECT_EX,
        PERFECT_CHAOS,
        ANNUL,
        "Omen of Whittling",
        "Omen of Abyssal Echoes",
        "Perfect Orb of Augmentation",
    },
    "removal": {
        ANNUL,
        LIGHT,
        "Omen of Sinistral Annulment",
        "Omen of Dextral Annulment",
        "Omen of Whittling",
        PERFECT_CHAOS,
        "Greater Chaos Orb",
    },
    "desecration": {
        "Ancient Jawbone",
        "Ancient Rib",
        "Ancient Collarbone",
        "Omen of Abyssal Echoes",
        LIGHT,
        ANNUL,
    },
    "reforge": {
        "Auric Gold",
        "Sanguine Iron",
        "Sovereign Iron",
        "Eternal Gold",
        "Fracturing Orb",
        PERFECT_EX,
        PERFECT_CHAOS,
    },
    "finishing": {
        "Reaver Catalyst",
        "Sibilant Catalyst",
        "Auric Gold",
        "Vaal Orb",
        "Artificer's Orb",
        "Perfect Jeweller's Orb",
        "Gemcutter's Prism",
    },
}
THEMES = (
    *RECIPES,
    "omens",
    "perfect",
    "essences",
    "emotions",
    "greater",
    "explore",
    "forgemarks",
    "catalysts",
    "alloys",
)
STYLES = {"full": (E, C), "lean": (E, C), "ex": (E,), "chaos": (C,)}
STRATEGIES = ("balanced", "explore", "revisit")


def members(theme, rows):
    if theme in RECIPES:
        return RECIPES[theme].copy()
    if theme not in THEMES:
        raise ValueError(f"Unknown theme {theme}")
    result = set()
    for row in rows:
        name, group = row["name"], row["group"]
        if {
            "omens": name.startswith("Omen of "),
            "perfect": name.startswith("Perfect ") and "Orb" in name.split(),
            "greater": name.startswith("Greater ") and "Orb" in name.split(),
            "essences": group == "Essences",
            "emotions": group == "Delirium" and "Liquid " in name,
            "forgemarks": group == "Forgemarks",
            "catalysts": name.endswith(" Catalyst"),
            "alloys": name.endswith(" Alloy") or name.endswith("Verisium"),
            "explore": not row["missing"],
        }[theme]:
            result.add(name)
    return result


def marked(pairs):
    return pairs | {(D, name) for pair in pairs for name in pair if name != D}


def seconds(pairs, pins=()):
    return desk.estimate(desk.ordered_groups(pairs, pins)) if pairs else 0


def prefix(plan, count=None, *, crosses=()):
    """Copy a prefix into a regular search document. The input library is never touched."""
    if count is None:
        count = len(plan["steps"])
    if not 0 <= count <= len(plan["steps"]):
        raise ValueError("Unknown expansion")
    doc = plan["base"]
    pairs = desk.normalize(doc["pairs"])
    for step in plan["steps"][:count]:
        pairs.update(desk.normalize(step["add"]))
    requested = desk.normalize(crosses)
    offered = desk.normalize(row["pair"] for row in plan["optional_crosses"])
    if requested - offered or set().union(*requested) - set().union(*pairs):
        raise ValueError("Choose a suggested cross within this expansion")
    pairs.update(requested)
    return market_search.document(**{**doc, "pairs": pairs})


def _routes(board, allowed, samples):
    """One hypothesis per physical circuit. Retain only evidence known before planning."""
    routes = {}
    if board:
        for row in discovery.structures(board, allowed):
            path = row["route"]
            if set(path) <= set(desk.ANCHORS):
                continue
            key = evidence.key(path)
            routes[key] = dict(
                path=path,
                hours=row["hours"],
                flow=row["flow"],
                priority=row["priority"],
            )
    for sample in samples:
        captured = desk.normalize(sample["pairs"])
        for signal in sample["signals"]:
            path = signal["route"]
            if (
                signal["witness"]
                and set(path) <= allowed
                and set(path) - set(desk.ANCHORS)
                and marked(desk.normalize(evidence.edges(path))) <= captured
            ):
                routes.setdefault(
                    evidence.key(path),
                    dict(path=path, hours=None, flow=None, priority=None),
                )
    indexed = defaultdict(list)
    for key, row in routes.items():
        row["needs"] = marked(desk.normalize(key))
        for name in set(row["path"]) - set(desk.ANCHORS):
            indexed[name].append(row)
    return indexed


def _samples(samples):
    """Newest first. Collapse directions and rotations, never count an unobserved book as a loss."""
    result = []
    for sample in sorted(samples, key=lambda r: r["completed"], reverse=True):
        scope = desk.normalize(sample["pairs"])
        hits = {}
        for signal in sample["signals"]:
            witness = signal["witness"]
            if witness:
                need = frozenset(marked(desk.normalize(evidence.edges(signal["route"]))))
                if need <= scope:
                    hits[need] = min(hits.get(need, math.inf), witness["gold"])
        result.append((sample["scan"], scope, hits))
    return result


def _past(scope, added, samples):
    observed = []
    for scan, books, hits in samples:
        common = scope & books
        # Every non-Divine book with both marks closes a testable triangle.
        if any(D not in p and marked({p}) <= common for p in added):
            cost = min((v for p, v in hits.items() if p <= scope and p & added), default=None)
            observed.append((scan, cost))
    return dict(
        tested=len(observed),
        sized=sum(cost is not None for _, cost in observed),
        latest=observed[0][0] if observed else None,
        example_gold=observed[0][1] if observed else None,
    )


def _repeat_counts(history):
    """Count at most one standalone hit per material per scan, excluding the core itself."""
    seen, positive = Counter(), Counter()
    for _, books, hits in history:
        seen.update(set().union(*books) - set(desk.ANCHORS))
        singles = [set().union(*p) - set(desk.ANCHORS) for p in hits]
        positive.update({n for group in singles if len(group) == 1 for n in group})
    return seen, positive


def _strength(row):
    activity = row["hours"] / 24 * min(1, math.log1p(row["flow"]) / math.log(501))
    return activity + min(1, row["priority"] / 0.25)


def _increment(name, scope, add, seconds_before, pins, indexed, samples, info, gold, capital):
    """Reward new questions only. Condition replay on overlapping books."""
    after = scope | add
    related = [r for r in indexed[name] if r["needs"] <= after and r["needs"] & add]
    active = [r for r in related if r["hours"]]
    best = max(active, key=_strength, default=None)
    past = _past(after, add, samples)
    data = info[name]
    price = data["price"] or data["median_hourly_div"]
    costly = None if capital is None or not price else not data["units"] and price > capital
    fee = past["example_gold"]
    expensive = None if gold is None else max(fee or 0, data["fee"]) > gold
    # Dimensionless, experimental. Bound the network contribution so a dense hub
    # doesn't win just by producing many correlated variants of the same idea.
    components = dict(
        material=max(0, data["score"]),
        activity=_strength(best) if best else 0,
        breadth=1 - 1 / (1 + len(active)),
        prior=past["sized"] / (past["tested"] + 2),
        recent=0 if not past["tested"] else (1 if fee is not None else -0.25),
        exploration=0.3 / (1 + past["tested"]),
        capital=-2 if costly else 0,
        gold=-1 if expensive else 0,
    )
    total = seconds(after, pins)
    extra = total - seconds_before
    return dict(
        item=name,
        add=sorted(add),
        estimated_seconds=total,
        extra_seconds=extra,
        per_second=round(sum(components.values()) / max(1, extra), 6),
        factors=components,
        history=past,
        active_paths=len(active),
        paths_per_minute=round(60 * len(active) / max(1, extra), 2),
        strongest={k: best[k] for k in ("path", "hours", "flow", "priority")} if best else None,
        unit_div=price,
        fee_per_unit=data["fee"],
        turnover_share_ratio=data["share_ratio"],
        held=data["units"],
        check_capital=costly,
        check_gold=expensive,
    )


def _crosses(scope, blocked, pins, indexed, samples):
    """Optional single-book expansions relative to the full draft, never an automatic clique."""
    options = defaultdict(list)
    for name in sorted({n for p in scope for n in p} - set(desk.ANCHORS)):
        for row in indexed[name]:
            missing = row["needs"] - scope
            if len(missing) != 1:
                continue
            pair = next(iter(missing))
            if set(pair).intersection(desk.ANCHORS) or pair in blocked or name != pair[0]:
                continue
            options[pair].append(row)
    before = seconds(scope, pins)
    out = []
    for pair, paths in options.items():
        active = [p for p in paths if p["hours"]]
        best = max(active, key=_strength, default=None)
        extra = seconds(scope | {pair}, pins) - before
        past = _past(scope | {pair}, {pair}, samples)
        value = (_strength(best) if best else 0) + past["sized"] / (2 + past["tested"])
        out.append(
            dict(
                pair=pair,
                extra_seconds=extra,
                history=past,
                active_paths=len(active),
                strongest={k: best[k] for k in ("path", "hours", "flow")} if best else None,
                per_second=round(value / max(1, extra), 6),
            )
        )
    return sorted(out, key=lambda row: (-row["per_second"], row["pair"]))


def build(
    themes,
    *,
    catalog,
    selectors,
    fees,
    board=None,
    samples=(),
    wallet=None,
    marks=None,
    capital=None,
    gold=None,
    outcomes=None,
    base=None,
    pairs=(),
    prefer=(),
    extra=(),
    style="full",
    strategy="balanced",
):
    """Expand a copy of an editor document. Caller supplies one league and point in time."""
    if style not in STYLES:
        raise ValueError(f"Unknown anchor policy {style}")
    if strategy not in STRATEGIES:
        raise ValueError(f"Unknown strategy {strategy}")
    if isinstance(themes, str):
        themes = [themes]
    themes = list(dict.fromkeys(themes))
    names = set(extra)
    samples = list(samples)
    fees = {n: f for n, f in fees.items() if isinstance(f, int) and not isinstance(f, bool) and f > 0}
    supported = set(selectors) & fees.keys()
    empty = dict(network=dict(names={}, activity={}, prices={}, leaders=[], crosses=[]), rows=[])
    rows = market_coverage.prioritize(
        board or empty,
        catalog,
        wallet or {},
        set(selectors),
        fees,
        outcomes,
        marks,
        capital,
    )
    for theme in themes:
        names.update(members(theme, rows))
    names.difference_update(desk.ANCHORS)
    if set(prefer) - names:
        raise ValueError("Preferences must be in the selected themes or extra materials")
    title = ("Core + " + " + ".join(themes or ["custom"]))[:96]
    doc = market_search.document(**base) if base else market_search.document(title, [])
    if pairs:
        doc = market_search.document(**{**doc, "pairs": [*doc["pairs"], *pairs]})
    pins = desk.normalize(doc["pinned"])
    blocked = desk.normalize(doc.get("exclude_pairs", []))
    excluded = set(doc.get("excluded", [])) | {y for x, y in blocked if x == D}
    allowed = supported - excluded
    if D not in allowed:
        raise ValueError("Divine valuation is required")
    saved = marked(desk.normalize(doc["pairs"]))
    if any(set(p) - allowed for p in saved):
        raise ValueError("Saved market unavailable. Edit a copy before expanding it.")
    scope = saved | {p for p in CORE - blocked if set(p) <= allowed}
    info = {r["name"]: r for r in rows if not r["missing"]}
    if any(n not in info for p in saved for n in p if n not in desk.ANCHORS):
        raise ValueError("Saved material identity is ambiguous")
    missing = [r for r in rows if r["name"] in names and r["missing"]]
    missing.extend(dict(name=n, missing=["unknown"]) for n in sorted(names - {r["name"] for r in rows}))
    filters = dict(excluded=doc.get("excluded", []), exclude_pairs=sorted(blocked))
    core = market_search.document(
        title, scope, pins, reason="Discovery only. Verify separately.", **filters
    )
    remaining = (names & info.keys()) - excluded
    indexed = _routes(board, (remaining | set().union(*scope)) & allowed, samples)
    history = _samples(samples)
    seen, positive = _repeat_counts(history)
    order = {n: i for i, n in enumerate(prefer)}
    steps = []
    skipped = {n: "excluded" for n in sorted(names & excluded)}
    while remaining:
        options = []
        before = seconds(scope, pins)
        for name in sorted(remaining):
            sides = [
                desk.book(a, name)
                for a in STYLES[style]
                if a in allowed and desk.book(a, name) not in blocked
            ]
            if not sides:
                skipped[name] = "no permitted anchor"
                continue
            if style == "lean" and scope.intersection(sides):
                continue
            bundles = [{p} for p in sides] if style == "lean" else [set(sides)]
            for bundle in bundles:
                add = marked(bundle) - scope
                if add:
                    options.append(
                        _increment(
                            name,
                            scope,
                            add,
                            before,
                            pins,
                            indexed,
                            history,
                            info,
                            gold,
                            capital,
                        )
                    )
        if not options:
            break

        def priority(o):
            n = o["item"]
            first = order.get(n, len(order))
            if strategy == "revisit":
                return (first, -positive[n], -seen[n], -o["per_second"], n)
            return (
                first,
                o["history"]["tested"] if strategy == "explore" else 0,
                -o["per_second"],
                n,
            )

        step = min(options, key=priority)
        step.update(seen_scans=seen[step["item"]], standalone_scans=positive[step["item"]])
        steps.append(step)
        remaining.remove(step["item"])
        scope.update(step["add"])
    plan = dict(
        themes=themes,
        style=style,
        strategy=strategy,
        base=core,
        steps=steps,
        skipped=skipped,
        research_only=missing,
        estimated_seconds=seconds(scope, pins) if steps else None,
        optional_crosses=_crosses(scope, blocked, pins, indexed, history),
        data_through=stamp(board["slot"]) if board else None,
        capital_div=capital,
        gold=gold,
    )
    # Never offer a core-only scan in place of a completely unavailable theme.
    plan["draft"] = prefix(plan) if steps else None
    return plan


def context(profile, settings, *, full_history=False):
    """One read-only research snapshot shared by themes and next-search comparisons."""
    settings = settings or get_settings()
    config = read_json(profile / "league.json")
    notices = []

    def previous():
        return discovery.read(profile / "live" / "last_processed.json").get("last_processed_id", -1)

    def attempt(label, call, fallback):
        try:
            return call()
        except discovery.UNAVAILABLE as exc:
            notices.append(f"{label} unavailable · {exc}")
            return fallback

    through = previous()
    folder = series(settings.archive_share / "automation" / "markets", config)
    board = attempt("Research", lambda: discovery.research(folder, config, discovery.now(), notices=notices), None)
    wallet, marks, balances = attempt("Wallet", lambda: discovery.resources(profile), ({}, {}, {}))

    def accepted():
        count = len(evidence.plan_files(profile, through)) if full_history else 4
        return evidence.history(profile, settings.league_share, through, notices, count=count)

    history = attempt("Books", accepted, [])
    verified, outcomes = attempt("Trade history", lambda: discovery.outcomes(profile), ({}, {}))
    selectors, _ = desk.coverage()
    inputs = dict(
        catalog=read_json(ROOT / "currency_extras.json"),
        selectors=selectors,
        fees=read_json(ROOT / "currency_gold_lookup.json"),
        board=board,
        samples=history,
        wallet=wallet,
        marks=marks,
        capital=balances.get("capital"),
        gold=balances.get("gold"),
        outcomes=outcomes,
    )
    meta = dict(
        previous=through,
        notices=notices,
        resources=balances,
        observations=[s["scan"] for s in history],
        league=config["league"],
    )
    return inputs, meta, verified


def check_previous(profile, through):
    if discovery.read(profile / "live" / "last_processed.json").get("last_processed_id", -1) != through:
        raise ValueError("A new scan finished. Refresh the suggestions.")


def suggest(themes, *, profile=PROFILE, settings=None, **options):
    """Read current inputs once. No forecast, watch, library or live configuration writes."""
    inputs, meta, _ = context(profile, settings, full_history=options.get("strategy") == "revisit")
    result = build(themes, **inputs, **options)
    check_previous(profile, meta["previous"])
    return dict(result, **meta)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("themes", choices=THEMES, nargs="+")
    parser.add_argument("--style", default="full", choices=STYLES)
    parser.add_argument("--strategy", default="balanced", choices=STRATEGIES)
    parser.add_argument("--prefer", action="append", default=[])
    parser.add_argument("--extra", action="append", default=[])
    parser.add_argument("--pair", dest="pairs", nargs=2, action="append", default=[])
    parser.add_argument("--saved", help="Expand a copy of this saved search")
    args = vars(parser.parse_args())
    saved = args.pop("saved")
    try:
        if saved:
            args["base"] = market_search.Library(PROFILE).load()[saved]
        print(json.dumps(suggest(**args), indent=2))
    except (KeyError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
