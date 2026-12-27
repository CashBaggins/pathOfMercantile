"""Read-only projection of measured cash, supporting evidence and play context."""
from bisect import bisect_right
from collections import Counter
from datetime import datetime
import json

from gold_activities import activity, map_scene, stage


RECEIPTS = {"Vendor receipts", "Pickup sample", "Field residual", "Other gains", "Rewards"}
COSTS = {
    "Equipment fees",
    "Merchant fees",
    "Recruitment",
    "Other exchange fees",
    "Loop fees",
    "Strongbox",
    "Campaign map",
    "Passive respec",
    "Vendor purchases",
    "Unassigned costs",
}
POSITIVE = RECEIPTS | {"Exchange returns", "Reversed sales"}
NEGATIVE = COSTS | {"Buybacks"}
HUBS = {"town", "hideout"}
REVERSAL = {"Buybacks", "Reversed sales"}


def timestamp(utc):
    value = datetime.fromisoformat(utc)
    if value.tzinfo is None:
        raise ValueError("Undated evidence")
    return value.timestamp()


def visible_steps(note, balance, net):
    """Optional video anchors document visible movements within one ledger change."""
    if "balance_path" not in note:
        return None
    path = note["balance_path"]
    if (
        not isinstance(path, list)
        or len(path) < 2
        or any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in path)
        or path[0] != balance - net
        or path[-1] != balance
        or any(a == b for a, b in zip(path, path[1:]))
    ):
        raise ValueError("Invalid observed balance sequence")
    return len(path) - 1


def checked_annotations(review, rows):
    """All or nothing. A stale split or orphaned reversal invalidates the interpretation."""
    actual = {r["seq"]: r for r in rows}
    seen = {}
    for p in review.get("annotations", []):
        n = p["seq"]
        row = actual[n]
        parts = p["parts"]
        if (
            n in seen
            or not isinstance(p["basis"], str)
            or not p["basis"]
            or p["session_id"] != review["session_id"]
            or p["event_id"] != row["id"]
            or p["observed_utc"] != row["observed_utc"]
            or p["previous_utc"] != row["previous_utc"]
            or p["balance"] != row["balance"]
            or p["wallet_net"] != row["net"]
            or not row["net"]
            or sum(parts.values()) != row["net"]
        ):
            raise ValueError("Stale or duplicate evidence")
        visible_steps(p, row["balance"], row["net"])
        for label, amount in parts.items():
            if (
                isinstance(amount, bool)
                or not isinstance(amount, int)
                or not amount
                or label not in (POSITIVE if amount > 0 else NEGATIVE)
            ):
                raise ValueError("Invalid signed component")
        seen[n] = p
    for n, p in seen.items():
        links = p.get("link_seq", [])
        if (REVERSAL & p["parts"].keys()) or links:
            # Each undone sale belongs to one later buyback, possibly a batch.
            sale = "Reversed sales" in p["parts"]
            other = "Buybacks" if sale else "Reversed sales"
            if (
                len(REVERSAL & p["parts"].keys()) != 1
                or not links
                or len(set(links)) != len(links)
                or (sale and len(links) != 1)
                or any(
                    n not in seen[m]["link_seq"] or (m > n) != sale or other not in seen[m]["parts"]
                    for m in links
                )
                or (not sale and -p["parts"]["Buybacks"] != sum(seen[m]["parts"][other] for m in links))
            ):
                raise ValueError("Unbalanced reversal")
    return seen


def infer(c):
    """Keep unknown money in the statement. A screen can suggest a reason, never an item."""
    n = c["net"]
    if c["label"] == "Trade log match":
        return ("Loop fees" if n < 0 else "Exchange returns"), c["trade"]
    # An Act screen can change the scene or follow a portal. Require both endpoints
    # and every intervening step, even if the overall difference agrees.
    steps = c["movement"]
    if (
        steps
        and not c["trade"]
        and set(c["panels"]) <= {"map", "stash"}
        and steps[0][1] == c["balance"] - n
        and steps[-1][2] == c["balance"]
        and all(y < x for _, x, y in steps)
        and all(u[2] == v[1] for u, v in zip(steps, steps[1:]))
    ):
        return "Campaign map", "Map counter matches wallet · purpose unconfirmed"
    if not (c["mixed"] or c["away"] or c["trade"]):
        if c["panels"] == ["purchase"] and n < 0 and c["kind"] in HUBS:
            return "Unassigned costs", "Merchant purchase candidate"
        if c["panels"] == ["buyback"] and n < 0:
            return "Unassigned costs", "Possible buyback · check original sale"
        if c["panels"] == ["vendor"] and n > 0 and c["kind"] in HUBS:
            return "Vendor receipts", "Vendor screen · estimate"
        if not c["panels"] and c["kind"] not in HUBS | {"unknown", "other area"} and n > 0:
            return "Field residual", "Field only · source unknown"
    return ("Other gains" if n > 0 else "Unassigned costs"), c["trade"] or c["label"]


def buyback_matches(changes, annotations):
    """Match one unique contiguous lot inside a short, uninterrupted vendor visit.

    Require the active tab to remove both sides from estimates. Even without it,
    flag exact amount matches for review and avoid labeling them as earned sales.
    """
    result = {}
    visit = []
    for c in changes:
        if (
            c["seq"] in annotations
            or c["trade"]
            or c["kind"] not in HUBS
            or c["mixed"]
            or c["away"]
            or set(c["panels"]) - {"vendor", "buyback"}
        ):
            visit.clear()
            continue
        if visit and visit[-1]["code"] != c["code"]:
            visit.clear()
        visit = [p for p in visit if c["b"] - p["b"] <= 30]
        if c["net"] < 0:
            matches = []
            for i in range(len(visit)):
                amount = 0
                for j in range(i, len(visit)):
                    row = visit[j]
                    if row["net"] < 0 or row["panels"] != ["vendor"]:
                        break
                    amount += row["net"]
                    if amount >= -c["net"]:
                        if amount == -c["net"]:
                            matches.append(visit[i : j + 1])
                        break
            if len(matches) == 1 and all(p["seq"] not in result for p in matches[0]):
                lot = matches[0]
                supported = "buyback" in c["panels"]
                basis = (
                    "Buyback tab and matching lot · estimate"
                    if supported
                    else "Possible buyback · matching amount only"
                )
                for p in lot:
                    result[p["seq"]] = dict(
                        basis=basis,
                        link_seq=[c["seq"]],
                        parts={"Reversed sales" if supported else "Other gains": p["net"]},
                    )
                result[c["seq"]] = dict(
                    basis=basis,
                    link_seq=[p["seq"] for p in lot],
                    parts={"Buybacks" if supported else "Unassigned costs": c["net"]},
                )
            else:
                if matches:
                    basis = "Possible buyback · ambiguous amounts"
                    for lot in matches:
                        for sale in lot:
                            result.setdefault(
                                sale["seq"], dict(basis=basis, parts={"Other gains": sale["net"]})
                            )
                    result[c["seq"]] = dict(basis=basis, parts={"Unassigned costs": c["net"]})
                visit.clear()
        visit.append(c)
    return result


def statement(changes, annotations, states, exclusions):
    gaps = [s for s in states if s["focus"] == "unobserved" and s["b"] - s["a"] >= 1]
    output = []
    reversals = buyback_matches(changes, annotations)
    for c in changes:
        p = annotations.get(c["seq"]) or reversals.get(c["seq"])
        if p:
            basis, parts = p["basis"], p["parts"]
        else:
            label, basis = infer(c)
            parts, p = {label: c["net"]}, {}
        measured = not any(c["b"] >= g["a"] and c["a"] < g["b"] for g in gaps)
        comparable = measured and not any(c["b"] >= s["a"] and c["a"] < s["b"] for s in exclusions)
        for label, amount in parts.items():
            # Optional for campaign progression is separate from the cost of doing a trade.
            choice = p.get("campaign_choice", {}).get(label, "Unknown")
            if choice not in ("Optional", "Required", "Unknown"):
                raise ValueError("Invalid campaign choice")
            if label not in COSTS and label != "Exchange returns":
                choice = None
            output.append(
                dict(
                    seq=c["seq"],
                    a=c["a"],
                    t=c["b"],
                    amount=amount,
                    category=label,
                    basis=basis,
                    reviewed=c["seq"] in annotations and not p.get("inferred"),
                    trade_match=c.get("label") == "Trade log match",
                    campaign=choice,
                    place=c["place"],
                    links=p.get("link_seq", []),
                    item=p.get("item", ""),
                    price=p.get("price", ""),
                    note=p.get("note", ""),
                    recording=p.get("recording", ""),
                    seek=p.get("approx_seek", ""),
                    measured=measured,
                    comparable=comparable,
                )
            )
    return totals_for(output, changes)


def totals_for(output, changes):
    """Use identical clocks and reversal rules when a source is resolved later."""
    totals = Counter()
    timed = [0, 0]
    optional = 0
    for line in output:
        label, amount = line["category"], line["amount"]
        totals[label] += amount
        if label in RECEIPTS:
            timed[0] += amount if line["measured"] else 0
            timed[1] += amount if line["comparable"] else 0
        if line["campaign"] == "Optional":
            optional -= amount
    receipts = sum(totals[k] for k in RECEIPTS)
    costs = -sum(totals[k] for k in COSTS) - totals["Exchange returns"]
    if receipts - costs != sum(c["net"] for c in changes):
        raise ValueError("Statement does not balance")
    return dict(
        lines=output,
        totals=dict(totals),
        receipts=receipts,
        costs=costs,
        net=receipts - costs,
        optional=optional,
        timed=timed,
    )


def events(raw, review, start, end):
    """Keep initial state separate from the first actual entrance. Never infer a new visit at launch."""
    records = {}
    hints, passes = set(), set()
    for data in [review, *(json.loads(r["trace"]) for r in raw if r.get("trace"))]:
        if data.get("watch"):
            hints.add(data["watch"])
        if data.get("playthrough"):
            passes.add(data["playthrough"])
        for e in data.get("events", []):
            t = timestamp(e["utc"])
            if not start <= t <= end or e["kind"] not in {"entry", "level", "death", "login"}:
                continue
            if e["kind"] == "entry" and (
                not isinstance(e["area"], str)
                or not isinstance(e["seed"], str)
                or not e["seed"].isdigit()
                or not isinstance(e["level"], int)
            ):
                raise ValueError("Invalid instance")
            key = (t, e["pid"], int(e["tick"]), e["kind"], e.get("area"), e.get("seed"))
            records[key] = dict(e, t=t)
    return [records[k] for k in sorted(records)], sorted(hints), sorted(passes)


def instances(log, states, changes, start, end, lines):
    """Intersect the client log with the observed foreground. No credit across an entry."""
    entries = [e for e in log if e["kind"] in ("entry", "login")]
    times = [e["t"] for e in entries]
    groups = {}
    spans = []
    names = {}
    for s in states:
        scene = s.get("scene")
        if s["focus"] == "foreground" and scene and scene != "(unknown)" and not map_scene(scene):
            names.setdefault(s["code"], set()).add(scene)

    def group_for(key, when):
        area, level, seed = key
        return groups.setdefault(
            key,
            dict(
                t=when,
                area=area,
                name=next(iter(names[area])) if len(names.get(area, ())) == 1 else area,
                level=level,
                seed=seed,
                stage=stage(area, level),
                entries=[],
                focus=0,
                samples=[],
                net=None,
                receipts=None,
                rate=None,
            ),
        )

    for i, e in enumerate(entries):
        if e["kind"] == "login":
            continue
        area = e["area"]
        if activity(area) in HUBS:
            continue
        key = area, e["level"], e["seed"]
        group = group_for(key, e["t"])
        group["entries"].append(e["t"])
        spans.append((e["t"], times[i + 1] if i + 1 < len(entries) else end, key))
    # A pre-session seed can establish continuity without fabricating an entrance.
    if states and states[0].get("seed") and states[0]["code"] and states[0]["kind"] not in HUBS:
        s = states[0]
        key = s["code"], s["level"], s["seed"]
        group = group_for(key, start)
        group["t"] = start
        spans.insert(0, (start, times[0] if times else end, key))
    stops = [s["b"] for s in states]
    eligible = {}
    for a, b, key in spans:
        group = groups[key]
        j = bisect_right(stops, a)
        intervals = []
        while j < len(states) and states[j]["a"] < b:
            s = states[j]
            j += 1
            if (
                s["focus"] != "foreground"
                or s["code"] != key[0]
                or s.get("seed")
                and s["seed"] != key[2]
            ):
                continue
            left, right = max(a, s["a"]), min(b, s["b"])
            group["focus"] += right - left
            if not s["panel"]:
                if intervals and left == intervals[-1][1]:
                    intervals[-1][1] = right
                else:
                    intervals.append([left, right])
        eligible[a] = (group, intervals)
    receipts = Counter()
    for line in lines:
        if line["category"] in RECEIPTS:
            receipts[line["seq"]] += line["amount"]
    for c in changes:
        if c["mixed"] or c["away"] or c["panels"] or c["trade"]:
            continue
        i = bisect_right(times, c["a"]) - 1
        a = times[i] if i >= 0 else start
        if a not in eligible:
            continue
        group, intervals = eligible[a]
        # Client timestamps resolve only to seconds. Reject boundary seconds as well.
        if (
            group["area"] == c["code"]
            and (i < 0 or c["a"] >= a + 1)
            and any(left <= c["a"] and c["b"] < right for left, right in intervals)
        ):
            group["samples"].append(c["seq"])
            group["net"] = (group["net"] or 0) + c["net"]
            group["receipts"] = (group["receipts"] or 0) + receipts[c["seq"]]
    for g in groups.values():
        if g["samples"] and g["focus"] >= 60:
            g["rate"] = round(g["receipts"] * 3600 / g["focus"])
    return sorted(groups.values(), key=lambda g: g["t"])


def project(path, session, raw, states, rows, changes, *, supplement=()):
    sid, start, end = session["id"], session["start"], session["seen"]
    review = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"session_id": sid}
    if review["session_id"] != sid:
        raise ValueError("Wrong session")
    if supplement:
        review = dict(review, annotations=[*review.get("annotations", []), *supplement])
    annotations = checked_annotations(review, rows)
    notes = sorted(review.get("context", []), key=lambda r: r["a"])
    last = start
    for note in notes:
        if not last <= note["a"] < note["b"] <= end or not note["label"]:
            raise ValueError("Overlapping or invalid context")
        last = note["b"]
    exclusions = [n for n in notes if n.get("exclude") is True]
    focus = removed = 0
    context, excluded = Counter(), Counter()
    for s in states:
        if s["focus"] != "foreground":
            continue
        duration = s["b"] - s["a"]
        focus += duration
        overlap = sum(max(0, min(s["b"], n["b"]) - max(s["a"], n["a"])) for n in exclusions)
        removed += overlap
        key = (s["kind"], s["panel"])
        context[key] += duration
        excluded[key] += overlap
    log, hints, passes = events(raw, review, start, end)
    cash = statement(changes, annotations, states, exclusions)
    if rows and (
        any(
            r["net"] is None
            or r["balance"] - prev["balance"] != r["net"]
            or not timestamp(prev["observed_utc"])
            <= timestamp(r["previous_utc"])
            <= timestamp(r["observed_utc"])
            for prev, r in zip(rows, rows[1:])
        )
        or rows[0]["net"]
    ):
        raise ValueError("Broken wallet chain")
    clocks = [focus, max(0, focus - removed)]
    rates = receipt_rates(cash, clocks) if len(rows) > 1 else [None, None]
    return dict(
        cash=cash if len(rows) > 1 else None,
        focus=clocks,
        rates=rates,
        notes=notes,
        review_count=len(annotations),
        log=log,
        watch=hints,
        passes=passes,
        contexts=[[k, p, v, v - excluded[(k, p)]] for (k, p), v in context.most_common()],
        instances=instances(log, states, changes, start, end, cash["lines"]),
    )


def receipt_rates(cash, clocks):
    return [
        round(3600 * gold / secs) if secs > 0 and (gold or not cash["receipts"]) else None
        for gold, secs in zip(cash["timed"], clocks)
    ]
