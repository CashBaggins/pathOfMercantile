"""Advisory discovery sequencing. No scanner requests, persisted state or order instructions."""
import argparse
import json
import math
from collections import Counter

import market_coverage
import market_discovery as discovery
import market_evidence as evidence
import market_policy
import market_search as search
import market_themes as themes
import scan_planner as desk
from ascan_settings import PROFILE, get_settings
from market_store import HOUR, stamp

D, E, C = desk.ANCHORS
HUBS = set(desk.ANCHORS)


def _checked(prior, refresh):
    """Only a matched decision about the selected opportunity is a verification label."""
    selected = refresh.get("selected")
    return (
        prior
        and prior["mode"] == "discovery"
        and refresh["mode"] == "refresh"
        and refresh["session"] == prior["session"]
        and refresh["scan"] == prior["scan"] + 1
        and selected
        and selected in prior.get("candidates", [])
        and not {"discovery_ref", "recheck"}.intersection(refresh)
        and isinstance(refresh.get("survived"), bool)
        and prior["completed"] <= refresh.get("first", refresh["completed"])
    )


def _index(samples, now, session):
    """Keep book times separate from analysis time and link only exact refreshes."""
    by_scan, last, visits = {}, {}, Counter()
    candidates, tests, good, lost = Counter(), Counter(), Counter(), Counter()
    for sample in samples:
        key = (sample["session"], sample["scan"])
        if key in by_scan or not math.isfinite(sample["completed"]) or sample["completed"] > now:
            raise ValueError("Duplicate or future scan")
        by_scan[key] = sample
        pairs = desk.normalize(sample["pairs"])
        for capture in sample.get("captures", []):
            p = desk.book(*capture["pair"])
            t = capture["at"]
            if p not in pairs or not math.isfinite(t) or t > sample["completed"]:
                raise ValueError("Invalid market observation time")
            last[p] = max(t, last.get(p, t))
        if session and sample["session"] == session:
            visits.update(pairs)
        if sample["mode"] == "discovery":
            # Alternate sizes are the same evidence for material selection.
            found = set().union(*(set(c["route"]) for c in sample.get("candidates", [])))
            candidates.update(found - HUBS)
            tests.update(set().union(*pairs) - HUBS)
    for (sid, scan), sample in by_scan.items():
        prior = by_scan.get((sid, scan - 1))
        selected = sample.get("selected")
        if _checked(prior, sample):
            (good if sample["survived"] else lost).update(set(selected["route"]) - HUBS)
    return last, visits, candidates, tests, good, lost


def _age(pair, now, last, visits):
    return dict(
        pair=pair, age_s=round(now - last[pair], 1) if pair in last else None, session_reads=visits[pair]
    )


def _cards(inputs, rows, allowed, blocked, now, session, verified, prefer, interests, adaptive):
    board = inputs.get("board")
    samples = inputs["samples"]
    last, visits, candidates, tests, good, lost = _index(samples, now, session)
    # A focused follow-up is not a second independent discovery.
    prior = themes._samples([s for s in samples if s["mode"] == "discovery"])
    _, standalone = themes._repeat_counts(prior)
    realized = Counter()
    for route, signed in verified.items():
        for name in set(route) - HUBS:
            realized[name] += signed
    cards = {}
    for row in rows:
        n = row["name"]
        if row["missing"] or n not in allowed or n in HUBS:
            continue
        # A blocked mark removes the material. Otherwise ask for all allowed hub
        # comparisons, including old ones. Times guide selection only.
        bundle = {desk.book(a, n) for a in HUBS & allowed} - blocked
        if len(bundle) < 2:
            continue
        scope = bundle | {p for p in themes.CORE - blocked if set(p) <= allowed}
        hist = themes._past(scope, bundle, prior)
        reads = [_age(p, now, last, visits) for p in sorted(bundle)]
        gold, capital = inputs.get("gold"), inputs.get("capital")
        price = row["price"] or row["median_hourly_div"]
        if adaptive:
            # Only preferences, identities and raw evidence cross into the alternate policy.
            # The size of an old example is not the minimum fee for a new trade.
            costly = None if capital is None or not price else price > capital
            pressure = None if gold is None else row["fee"] > gold
            factors = dict(preference=n in prefer, saved=n in interests)
        else:
            recently = sum(1 / (1 + x["age_s"] / HOUR) for x in reads if x["age_s"] is not None) / len(
                reads
            )
            same_session = sum(min(x["session_reads"], 3) for x in reads) / len(reads)
            costly = None if capital is None or not price else not row["units"] and price > capital
            pressure = None if gold is None else max(hist["example_gold"] or 0, row["fee"]) > gold
            # One score per material. More cyclic permutations of the same books
            # should not dominate the value of a new question.
            repeat = (recently + same_session / 2) / (1 + int(bool(hist["example_gold"] or good[n])))
            factors = dict(
                activity=max(0, row["score"]),
                joint_flow=row["overlap"] / 24 * min(1, math.log1p(row["weaker_flow"]) / math.log(501)),
                sized=math.log1p(standalone[n]),
                candidates=candidates[n] / (1 + tests[n]),
                refresh=(good[n] - lost[n]) / (1 + good[n] + lost[n]),
                verified=0.2 * max(-2, min(2, realized[n])),
                novelty=0.6 / (1 + hist["tested"]),
                recent=0.5 if hist["example_gold"] else -0.35 if hist["tested"] else 0,
                repeat=-2 * repeat,
                resources=-(2 if costly else 0) - (2 if pressure else 0),
                preference=2 if n in prefer else 0,
                saved=0.25 if n in interests else 0,
            )
        cards[n] = dict(
            item=n,
            pairs=sorted(bundle),
            reads=reads,
            history=hist,
            candidates=candidates[n],
            survived=good[n],
            lost=lost[n],
            standalone=standalone[n],
            verified_sign_sum=realized[n],
            overlap=row["overlap"] if board else None,
            weaker_flow=row["weaker_flow"] if board else None,
            share_ratio=row["share_ratio"],
            held=row["units"],
            unit_div=price,
            check_capital=costly,
            check_gold=pressure,
            factors=factors,
            score=round(sum(factors.values()), 5),
        )
    return cards, last, visits


def _markets(board, original, allowed, blocked, pins, last, visits, now, samples, cards, adaptive=False):
    """One observed comparison per proposal, including the cost of all missing marks."""
    out = []
    before = themes.seconds(original, pins)
    indexed = themes._routes(board, set().union(*original), samples)
    prior = themes._samples([s for s in samples if s["mode"] == "discovery"])
    for row in themes._crosses(original, blocked, pins, indexed, prior):
        row.update(read=_age(row["pair"], now, last, visits), add=[row["pair"]], kind="cross")
        if adaptive:
            value = market_policy.cross_value(row["pair"], original, indexed, cards, board)
            row["per_second"] = round(value / max(1, row["extra_seconds"]), 6)
        out.append(row)
    questions = {}
    for r in board["rows"] if board else ():
        if r["name"] not in cards:
            continue
        hubs = [desk.ANCHORS[discovery.HUBS.index(r[k])] for k in ("a", "b")]
        scope = themes.marked(desk.normalize(evidence.edges([*hubs, r["name"]])))
        questions[frozenset(scope)] = r
    # Without an hourly signal, a previously sized question still has value.
    for _, _, hits in prior:
        for scope in hits:
            if len(set().union(*scope) - HUBS) == 1:
                questions.setdefault(scope, None)
    for scope, r in questions.items():
        if scope & blocked or set().union(*scope) - allowed:
            continue
        add = scope - original
        for pair in sorted(add):
            if D in pair or not any(n in cards for n in pair):
                continue
            extra = themes.seconds(original | scope, pins) - before
            past = themes._past(original | scope, {pair}, prior)
            if adaptive:
                material = next(n for n in pair if n in cards)
                value = market_policy.question(cards[material], r)
            else:
                value = (themes._strength(r) if r else 0) + past["sized"] / (2 + past["tested"])
            out.append(
                dict(
                    kind="anchor",
                    pair=pair,
                    add=sorted(add),
                    extra_seconds=extra,
                    hours=r["hours"] if r else None,
                    flow=r["flow"] if r else None,
                    read=_age(pair, now, last, visits),
                    history=past,
                    per_second=round(value / max(1, extra), 6),
                )
            )
    for row in out:
        names = sorted((set(row["pair"]) - HUBS) & cards.keys())
        age = row["read"]["age_s"]
        factor = 1 if age is None else 1 - 0.75 / (1 + age / HOUR)
        row["pressure"] = [n for n in names if cards[n]["check_gold"] or cards[n]["check_capital"]]
        row["preferred"] = any(cards[n]["factors"]["preference"] for n in names)
        if adaptive:
            # Direct material crosses do not have comparable three-anchor fee estimates.
            row["role"] = (
                "watch"
                if row["pressure"]
                else "exploration"
                if not board or row["kind"] == "cross" or not row["per_second"]
                else "regular"
            )
            continue
        row["per_second"] = round(row["per_second"] * factor * (0.25 if row["pressure"] else 1), 6)
    distinct = {}
    for row in sorted(
        out, key=lambda x: (not x["preferred"], market_policy.order(x), -x["per_second"], x["pair"])
    ):
        distinct.setdefault(row["pair"], row)
    return list(distinct.values())


def _continuation(previous, samples, cards, allowed, blocked, floor, core, now, session, priority):
    """Keep only productive dependencies, then rotate the next positive-value question."""
    if not previous or now - previous["completed"] >= HOUR or session and previous["session"] != session:
        return None
    captured = desk.normalize(previous["pairs"])
    hypotheses = set(themes._samples([previous])[0][2])
    for candidate in previous.get("candidates", []):
        if "legs" in candidate:
            hypotheses.add(frozenset(desk.dependencies(candidate)))
    for sample in samples:
        target = sample.get("selected")
        if _checked(previous, sample) and not sample["survived"]:
            if "legs" in target:
                hypotheses.discard(frozenset(desk.dependencies(target)))
            hypotheses.discard(frozenset(themes.marked(desk.normalize(evidence.edges(target["route"])))))
    kept = set()
    for scope in hypotheses:
        materials = set().union(*scope) - HUBS
        if (
            scope <= captured
            and not scope & blocked
            and set().union(*scope) <= allowed
            and materials
            and all(
                n in cards and not cards[n]["check_capital"] and not cards[n]["check_gold"]
                for n in materials
            )
        ):
            kept.update(scope)
    if not kept:
        return None
    scope = kept | floor | core
    for n in sorted(cards, key=priority):
        new = set(cards[n]["pairs"])
        if (
            cards[n]["score"] > 0
            and not cards[n]["check_capital"]
            and not cards[n]["check_gold"]
            and new - (captured | scope)
            and (cards[n]["overlap"] or cards[n]["standalone"] or cards[n]["held"])
        ):
            return scope | new, n
    return None


def sequence(
    *,
    inputs,
    now,
    session=None,
    base=None,
    saved=(),
    verified=None,
    prefer=(),
    include=(),
    mix=(),
    keep=False,
    policy="classic",
):
    """Rank fresh drafts from one point-in-time input. No stored prices become orders."""
    if policy not in ("classic", "adaptive"):
        raise ValueError("Unknown discovery policy")
    adaptive = policy == "adaptive"
    board, samples = inputs.get("board"), inputs["samples"]
    if board and (board["slot"] != int(now) // HOUR * HOUR or evidence.timestamp(board["seen"]) > now):
        raise ValueError("Market research is stale or future dated")
    selectors = inputs["selectors"]
    fees = {
        k: v
        for k, v in inputs["fees"].items()
        if isinstance(v, int) and not isinstance(v, bool) and v > 0
    }
    rows = market_coverage.prioritize(
        board or dict(rows=[], network=dict(names={}, activity={}, prices={}, leaders=[], crosses=[])),
        inputs["catalog"],
        inputs.get("wallet", {}),
        selectors,
        fees,
        inputs.get("outcomes"),
        inputs.get("marks"),
        inputs.get("capital"),
    )
    previous = max(
        (s for s in samples if s["mode"] == "discovery"), key=lambda s: s["completed"], default=None
    )
    if base is None and previous:
        unavailable = {r["name"] for r in rows if r["missing"]}
        if not unavailable.intersection(set().union(*previous["pairs"])):
            base = search.document(
                f"Discovery {previous['scan']}", previous["pairs"], previous.get("pinned", [])
            )
    doc = search.document(**base) if base else search.document("Current", [])
    blocked = desk.normalize(doc.get("exclude_pairs", []))
    excluded = set(doc.get("excluded", []))
    banned = excluded | {y for x, y in blocked if x == D}
    allowed = (selectors & fees.keys()) - banned - {r["name"] for r in rows if r["missing"]}
    pins = desk.normalize(doc["pinned"])
    original = themes.marked(desk.normalize(doc["pairs"]))
    if D not in allowed or set().union(*original) - allowed:
        raise ValueError("Resolve unavailable editor markets before sequencing")
    floor = original if keep else themes.marked(pins)
    core = {p for p in themes.CORE - blocked if set(p) <= allowed}
    saved = list(saved)
    interests = {n for doc in saved for p in doc["pairs"] for n in p} | set(inputs.get("watched", ()))
    cards, last, visits = _cards(
        inputs, rows, allowed, blocked, now, session, verified or {}, prefer, interests, adaptive
    )
    if adaptive:
        market_policy.assess(inputs, cards, allowed, blocked, now, _checked)
    requested = list(dict.fromkeys(prefer))
    unknown = sorted((set(requested) | set(mix)) - cards.keys())
    order = {n: i for i, n in enumerate(requested)}

    def priority(n):
        return (
            order.get(n, len(order)),
            market_policy.order(cards[n]),
            -cards[n]["score"],
            adaptive and n not in interests,
            n,
        )

    def document(title, scope, why, custom_pins=pins, omit=excluded, deny=blocked):
        return search.document(title[:96], scope, custom_pins, why, omit, deny)

    # Extensions retain *all* editor books. Complete alternatives may rotate
    # unpinned books, and always identify exactly what would leave the draft.
    additions = []
    original_time = themes.seconds(original, pins)
    for n in sorted(cards, key=priority):
        card = cards[n]
        scope = original | core | set(card["pairs"])
        add = scope - original
        if not add or set(card["pairs"]) <= original:
            continue
        extra = themes.seconds(scope, pins) - original_time
        additions.append(
            dict(
                item=n,
                add=sorted(add),
                extra_seconds=extra,
                per_second=round(card["score"] / max(1, extra), 6),
            )
        )
    if adaptive:
        for item in additions:
            item["role"] = cards[item["item"]]["role"]
    additions.sort(
        key=lambda x: (
            order.get(x["item"], len(order)),
            market_policy.order(x),
            -x["per_second"],
            x["item"],
        )
    )
    markets = _markets(
        board, original, allowed, blocked, pins, last, visits, now, samples, cards, adaptive
    )

    def choice(title, scope, names, kind, why):
        seconds = themes.seconds(scope, pins)
        utility = sum(cards[n]["score"] for n in names if n in cards)
        pressure = [
            n for n in names if n in cards and (cards[n]["check_capital"] or cards[n]["check_gold"])
        ]
        return dict(
            kind=kind,
            draft=document(title, scope, why),
            items=list(names),
            pressure=pressure,
            seconds=seconds,
            per_second=round(utility / max(1, seconds), 6),
            removed=sorted(original - scope),
            added=sorted(scope - original),
        )

    options, pooled = [], None
    labels = list(dict.fromkeys(include or themes.THEMES))
    pools = {k: themes.members(k, rows) for k in labels} if not mix or include else {}
    if mix:
        pools["custom"] = set(mix)
    # Compare every breadth, including the full search. Maximize average
    # research value per second with the full grouped setup cost included.
    for label, pool in pools.items():
        names = sorted((pool | set(requested)) & cards.keys(), key=priority)
        scope = floor | core
        picked, best = [], None
        for n in names:
            bundle = set(cards[n]["pairs"])
            if bundle <= scope:
                continue
            if n not in requested and n not in mix and not include:
                # Unsupported by any observed demand, prior or explicit hypothesis.
                if adaptive:
                    if cards[n]["role"] != ("regular" if board else "exploration"):
                        continue
                elif not (
                    cards[n]["held"]
                    or cards[n]["overlap"]
                    or cards[n]["standalone"]
                    or cards[n]["candidates"]
                    or cards[n]["factors"]["saved"]
                    or cards[n]["factors"]["activity"]
                ):
                    continue
                if cards[n]["score"] <= 0:
                    continue
            picked.append(n)
            scope |= bundle
            if any(item in cards and not set(cards[item]["pairs"]) <= scope for item in requested):
                continue
            leader = cards[picked[0]]
            why = (
                f"{picked[0]} · {leader['overlap']}/{board.get('observed_hours',24)} qualifying hours"
                if board
                else f"{picked[0]} · hourly activity unavailable"
            )
            why += (
                f" · Sized examples in {leader['standalone']} scans · Refreshes survived {leader['survived']}"
                f" · {sum(cards[x]['history']['tested']==0 for x in picked)} untested"
            )
            if adaptive:
                why = market_policy.explain(leader)
            title = "Open catalog" if adaptive and label == "explore" else label
            option = choice(f"Next · {title}", scope, picked, label, why)
            if best is None or option["per_second"] > best["per_second"]:
                best = option
        if label == "explore" and len(pools) > 1 and not adaptive:
            pooled = best
        elif best:
            options.append(best)
    choices, identities = [], set()
    for opt in sorted(options, key=lambda o: (-o["per_second"], o["seconds"], o["kind"])):
        key = frozenset(desk.normalize(opt["draft"]["pairs"]))
        if key not in identities:
            identities.add(key)
            choices.append(opt)
    if not choices and pooled:
        choices, pooled = [pooled], None
    latest = max(samples, key=lambda s: s["completed"], default=None)
    current = latest and latest["scan"] == inputs.get("through", latest["scan"])
    extra = {}
    if adaptive:
        extra, pooled = market_policy.alternatives(
            choices,
            choice,
            cards,
            base=core | floor,
            previous=previous,
            latest=latest if current else None,
            session=session,
            now=now,
            automatic=not (include or prefer or mix),
            blocked=blocked,
            allowed=allowed,
            rows=rows,
            inputs=inputs,
            checked=_checked,
        )
    elif (
        current and (latest is previous or _checked(previous, latest)) and not (include or prefer or mix)
    ):
        continuation = _continuation(
            previous, samples, cards, allowed, blocked, floor, core, now, session, priority
        )
        if continuation:
            scope, probe = continuation
            names = sorted(set().union(*scope) - HUBS)
            follow = choice(
                f"Continue · {probe}",
                scope,
                names,
                "continue",
                f"Recheck productive books from {previous['scan']} and test {probe}",
            )
            choices = [follow] + [o for o in choices if o["draft"]["pairs"] != follow["draft"]["pairs"]]
    repeat, skipped = None, []
    saved_choices = []

    def manual(source):
        copy = search.document(**source)
        scope = themes.marked(desk.normalize(copy["pairs"])) | floor
        if set().union(*scope) - allowed:
            raise ValueError("Unavailable or excluded material")
        pp = pins | desk.normalize(copy["pinned"])
        new = document(
            copy["title"],
            scope,
            copy["reason"],
            pp,
            excluded | set(copy.get("excluded", [])),
            blocked | desk.normalize(copy.get("exclude_pairs", [])),
        )
        return dict(
            draft=new,
            seconds=themes.seconds(scope, pp),
            added=sorted(scope - original),
            removed=sorted(original - scope),
        )

    if previous:
        try:
            repeat = manual(search.document(f"Repeat discovery {previous['scan']}", previous["pairs"]))
        except ValueError as error:
            skipped.append(f"Repeat · {error}")
    for source in saved:
        try:
            saved_choices.append(manual(source))
        except ValueError as error:
            skipped.append(f"{source['title']} · {error}")
    review = None
    if (
        current
        and session
        and latest["session"] == session
        and latest["mode"] == "discovery"
        and latest.get("candidates")
    ):
        review = dict(
            scan=latest["scan"],
            session=latest["session"],
            age_s=round(now - latest["completed"]),
            routes=[list(r) for r in dict.fromkeys(tuple(c["route"]) for c in latest["candidates"])],
        )
    return dict(
        schema="market-sequence/1",
        generated=stamp(now),
        session=session,
        data_through=stamp(board["slot"]) if board else None,
        missing_hours=[stamp(t) for t in board.get("missing_hours", [])] if board else [],
        editor=doc,
        review=review,
        recommendations=choices,
        additions=additions,
        book_history=[_age(p, now, last, visits) for p in sorted(last.keys() | visits.keys())],
        markets=markets,
        pooled=pooled,
        materials=cards,
        repeat=repeat,
        saved=saved_choices,
        unavailable=unknown,
        skipped=skipped,
        **extra,
    )


def extend(report, pairs):
    """Apply one or more offered additions to the original editor copy, including pins."""
    doc = report["editor"]
    added = desk.normalize(pairs)
    offers = [desk.normalize(a["add"]) for a in report["additions"] + report["markets"]]
    if not added or added != set().union(*(o for o in offers if o <= added)):
        raise ValueError("Select complete offered additions")
    return search.document(**{**doc, "pairs": desk.normalize(doc["pairs"]) | added})


def recommend(*, profile=PROFILE, settings=None, session=None, **preferences):
    settings = settings or get_settings()
    inputs, meta, verified = themes.context(profile, settings, full_history=True)
    inputs = dict(inputs, through=meta["previous"])
    if preferences.get("policy") == "adaptive":
        try:
            inputs["settlements"] = market_policy.journal(
                discovery.trade_log.history(profile), discovery.now().timestamp()
            )
        except discovery.UNAVAILABLE as exc:
            meta["notices"].append(f"Settlement evidence unavailable · {exc}")
    try:
        saved = search.Library(profile).load().values()
    except discovery.UNAVAILABLE as exc:
        meta["notices"].append(f"Saved searches unavailable · {exc}")
        saved = ()
    try:
        manual = (discovery.read(p) for p in (profile / "live" / "discovery" / "manual").glob("*.json"))
        inputs["watched"] = {name for row in manual if not row.get("hidden") for name in row["route"]}
    except discovery.UNAVAILABLE as exc:
        meta["notices"].append(f"Watch preferences unavailable · {exc}")
    result = sequence(
        inputs=inputs,
        now=discovery.now().timestamp(),
        session=session or settings.session,
        saved=saved,
        verified=verified,
        **preferences,
    )
    themes.check_previous(profile, meta["previous"])
    return dict(result, **meta)


def summary(result):
    """Short desktop preview. The JSON result includes every alternative and its evidence."""
    yield f"Discovery only | After scan {result['previous']} | Research through {result['data_through'] or 'unavailable'}"
    yield from result["notices"]
    yield from result["skipped"]
    for item in result["unavailable"]:
        yield f"Unavailable or excluded | {item}"
    if result["resources"].get("gold") is None:
        yield "Gold unknown. Check a fresh balance before verification."
    if result["review"]:
        yield f"Review scan {result['review']['scan']} for a separate focused refresh."
    if not result["recommendations"]:
        yield "No eligible new theme. Edit the search or choose a saved draft."
    for row in result["recommendations"][:3] + [
        result.get(k) for k in ("lean", "exploration", "related", "revisit", "pooled", "repeat")
    ]:
        if not row:
            continue
        doc = row["draft"]
        yield f"{doc['title']} | {len(doc['pairs'])} markets | {row['seconds']}s estimated"
        if row.get("items"):
            yield "  " + ", ".join(row["items"])
            yield "  " + doc["reason"]
        if row.get("omitted"):
            yield f"  Leaves out {len(row['omitted'])} secondary comparisons"
        if row.get("pressure"):
            yield "  Check resources for " + ", ".join(row["pressure"])
    for key in ("additions", "markets"):
        if result[key]:
            top = result[key][0]
            label = top.get("item") or " / ".join(top["pair"])
            yield f"Extend {result['editor']['title']} with {label} | {len(top['add'])} books including marks | {top['extra_seconds']}s extra"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--policy", choices=["adaptive", "classic"], default="classic")
    parser.add_argument("--prefer", action="append", default=[])
    parser.add_argument("--theme", dest="include", action="append", choices=themes.THEMES)
    options = vars(parser.parse_args())
    raw = options.pop("json")
    result = recommend(**options)
    print(json.dumps(result, indent=2) if raw else "\n".join(summary(result)))
