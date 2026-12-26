"""Session-local gold associations. A return links a batch, never the identity of gear.

Project over the final statement, outside the signed historical input. No amount
or timestamp is synthesized. A later replay can drop a link without undoing a sale.
"""
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
import json

import grind
import historical_analysis as history


def instance(s):
    if (s.get("kind") in ("map", "unique map") and s.get("code") and s.get("level")
            and isinstance(s.get("seed"), (int, str)) and s["seed"]):
        return s["code"], s["level"], s["seed"]


def broken(s):
    return (s["focus"] not in ("foreground", "background") or s.get("login") or s.get("unreliable")
            or (s["focus"] == "foreground" and s.get("wallet") in ("size", "obscured", "unknown", "waiting")))


def carried(states, starts):
    """Only known equipment interiors are a veto. Unknown cells never prove an empty bag."""
    masks = defaultdict(list)
    for s in states:
        for stream in ("inventory_v1", "inventory_probe_v1"):
            for p in s.get(stream, ()):
                if not isinstance(p, dict) or p.get("gap") or p.get("context_gap"):
                    continue
                mask = p.get("mask")
                if not isinstance(mask, str) or len(mask) != 60:
                    continue
                try:
                    t = history.timestamp(p["utc"])
                except (KeyError, ValueError, TypeError, OverflowError, OSError):
                    continue
                i = bisect_right(starts, t) - 1
                if (i >= 0 and t < states[i]["b"] and p.get("area") == states[i]["code"]
                        and (not p.get("seed") or p["seed"] == states[i].get("seed"))):
                    masks[i].append((t, mask))
    gear = set()
    for i in range(len(states)):
        # Silence or an unreadable cell does not dispose of older equipment.
        yield bool(gear)
        for _, mask in sorted(masks.get(i, ())):
            gear = {j for j in gear if mask[j] not in ".+"}
            gear.update(j for j, flag in enumerate(mask) if flag == "g")


def returns(states, starts, changes):
    """Follow an immediate vendor visit until the first competing action.

    Use the existing routine-stop clock. A continuously tracked background
    span preserves the location but contributes no evidence of play.
    """
    result = {}
    current = origin = None
    played = competing = False
    unsorted = set()
    steps = iter(grind.classify(states, changes))
    previous = None
    for i, (s, older) in enumerate(zip(states, carried(states, starts))):
        if broken(s) or previous != s["a"]:
            current = origin = None
        previous = s["b"]
        # Consume every split of this state, including any unclassified tail.
        routine = True
        for part in steps:
            if part.activity not in ("route", "vendor", "away"):
                routine = False
            if part.end >= s["b"]:
                break
        key = instance(s)
        # Several runs with no intervening inventory stop can share a sale.
        # Visiting the stash ends this grouping, but cannot clear known gear.
        if s["kind"] in ("hideout", "town") and s["panel"] in ("vendor", "stash"):
            unsorted.clear()
        if key and not broken(s):
            if key != current:
                current, competing = key, older or bool(unsorted - {key})
                played = False
            if s["focus"] == "foreground":
                played = True
                unsorted.add(key)
            competing |= bool(s["panel"])
            origin = None
        elif s["kind"] == "hideout" and not broken(s) and routine and s["panel"] in (None, "vendor"):
            if current:
                if played and not competing:
                    origin = current, s["a"], s["code"]
            current = None
            if origin and s["code"] == origin[2]:
                result[i] = origin
            else:
                origin = None
        else:
            current = origin = None
    return result


def field(spans, change):
    """One observed map, optionally bracketed by the hideout. Stashing is gold-neutral."""
    keys = set()
    played = False
    for s in spans:
        if broken(s):
            return None
        if s["kind"] == "hideout" and s["panel"] in (None, "stash"):
            # A visible but unreadable hub balance can hide the first sale
            # before its panel is recognized. Ordinary hidden HUD is expected.
            if s["focus"] == "foreground" and s.get("wallet") == "unreadable":
                return None
            continue
        key = instance(s)
        if not key or s["panel"]:
            return None
        keys.add(key)
        played |= s["focus"] == "foreground"
    if played and len(keys) == 1 and change["code"] == spans[-1]["code"]:
        return next(iter(keys))


def covered(c, spans, wallet):
    if (not spans or spans[0]["a"] > c["a"] or spans[-1]["b"] < c["b"]
            or any(s["b"] != t["a"] for s, t in zip(spans, spans[1:]))):
        return False
    codes = {s["code"] for s in spans}
    if not codes or "" in codes or not set(c.get("zones", ())) <= codes:
        return False
    # The area log can see a whole portal trip between two recorder ticks.
    if wallet is not None:
        row = wallet.get(c["seq"])
        if (row is None or row["balance"] != c["balance"] or row["net"] != c["net"]
                or row["area"] != c["code"] or history.timestamp(row["observed_utc"]) != c["b"]
                or history.timestamp(row["previous_utc"]) != c["a"]):
            return False
        visited = {(s["code"], s.get("level")) for s in spans}
        try:
            if any((code, level) not in visited for code, level in json.loads(row["crossed_areas"] or "[]")):
                return False
        except (ValueError, TypeError):
            return False
    return True


def resumed_sale(c, spans):
    """A focus interruption inside a vendor visit is not itself a new activity."""
    if not (c["away"] and not c["mixed"] and c["panels"] == ["vendor"]):
        return False
    away = [i for i, s in enumerate(spans) if s["focus"] == "background"]
    return (bool(away) and any(s["panel"] == "vendor" for s in spans[:away[0]])
            and any(s["panel"] == "vendor" for s in spans[away[-1]+1:]))


def links(states, changes, *, rows=None, cash=None):
    """One link at most per wallet seq. No replacement of a split, override or reversal."""
    if not changes or not states or not any(instance(s) for s in states):
        return {}
    starts = [s["a"] for s in states]
    stops = [s["b"] for s in states]
    wallet = None
    if rows is not None:
        wallet = {}
        previous = None
        for row in rows:
            # A missing predecessor invalidates this delta, not the entire session.
            if (previous is not None and row["net"] and row["seq"] not in wallet
                    and previous["balance"] + row["net"] == row["balance"]
                    and previous["session"] == row["session"]
                    and history.timestamp(previous["observed_utc"]) <= history.timestamp(row["previous_utc"])):
                wallet[row["seq"]] = row
            else:
                wallet[row["seq"]] = None
            previous = row
    counts = Counter(c.get("seq") for c in changes)
    items = defaultdict(list)
    if cash is not None:
        for line in cash["lines"]:
            items[line["seq"]].append(line)
    # Give the existing buyback guard the same continuity as the return.
    # The original away flag still governs clocks and the signed statement.
    resumed = {c["seq"] for c in changes if c["away"] and resumed_sale(
        c, states[bisect_right(stops, c["a"]):bisect_left(starts, c["b"])]
    )}
    guarded = [dict(c, away=False) if c["seq"] in resumed else c for c in changes]
    reviewed = {seq for seq, parts in items.items() if any(p.get("reviewed") for p in parts)}
    reversals = history.buyback_matches(guarded, reviewed)
    trips = returns(states, starts, changes)
    result = {}
    blocked = set()
    for c in changes:
        seq, a, b = c["seq"], c["a"], c["b"]
        left, right = bisect_right(stops, a), bisect_left(starts, b)
        spans = states[left:right]
        trip = trips.get(right - 1)
        if trip and len({instance(s) for s in spans if instance(s)}) > 1:
            blocked.add(trip)
        if seq in reversals or (cash is not None and any(line.get("links") for line in items[seq])):
            continue
        if c["net"] <= 0 or c.get("trade") or c["movement"]:
            if trip:
                blocked.add(trip)
            continue
        if counts[seq] != 1 or b <= a or not covered(c, spans, wallet):
            continue
        if cash is None:
            category, _ = history.infer(c)
        else:
            parts = items[seq]
            if (len(parts) != 1 or parts[0]["amount"] != c["net"]
                    or parts[0]["t"] != b):
                continue
            category = parts[0]["category"]
            # Never relabel a reviewed/supplemental line. Reviewed map or NPC
            # amounts can still acquire an independent, inferred location.
            if category == "Other gains" and (parts[0].get("reviewed")
                                               or parts[0]["basis"] != c["label"]):
                continue
        vendor = category == "Vendor receipts" or (seq in resumed and category == "Other gains")
        if vendor and trip and trip not in blocked and a >= trip[1]:
            if c["code"] != trip[2] or c["panels"] != ["vendor"] or c["mixed"]:
                continue
            key = trip[0]
            source = "vendor"
            basis = "NPC batch on immediate return · gear origin unverified"
        elif (category in ("Other gains", "Pickup sample", "Field residual") and (c["mixed"] or c["away"])
              and set(c["panels"]) <= {"stash"}):
            key = field(spans, c)
            if not key:
                continue
            source = "map"
            basis = ("Likely map play · ground pickup unverified"
                     if category == "Other gains" else "One map instance before wallet read")
        else:
            continue
        code, level, seed = key
        result[seq] = dict(code=code, level=level, seed=seed, source=source,
                           amount=c["net"], confidence="inferred", basis=basis)
    return result
