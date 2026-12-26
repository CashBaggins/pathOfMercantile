"""Session-local gold associations. A return links a batch, never the identity of gear.

Project over the final statement, outside the signed historical input. No amount
or timestamp is synthesized. A later replay can drop a link without undoing a sale.
"""
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from itertools import groupby
import json

import grind
import historical_analysis as history

# Same proximity as session_review.vendor_runs, applied to the entire gap.
BATCH_SECONDS = 6


def instance(s):
    if (s.get("kind") in ("map", "unique map") and s.get("code") and s.get("level")
            and isinstance(s.get("seed"), (int, str)) and s["seed"]):
        return s["code"], s["level"], s["seed"]


def broken(s):
    return (s["focus"] not in ("foreground", "background") or s.get("login") or s.get("unreliable")
            or (s["focus"] == "foreground" and s.get("wallet") in ("size", "obscured", "unknown", "waiting")))


def carried(states, starts, points=None):
    """Only known equipment interiors are a veto. Unknown cells never prove an empty bag."""
    observations = defaultdict(list)
    for s in states:
        for stream in ("inventory_v1", "inventory_probe_v1"):
            for p in s.get(stream, ()):
                if not isinstance(p, dict) or p.get("gap") or p.get("context_gap"):
                    continue
                mask = p.get("mask")
                valid = isinstance(mask, str) and len(mask) == 60
                if not valid and (points is None or not (p.get("panel") or "tab_v1" in p)):
                    continue
                try:
                    t = history.timestamp(p["utc"])
                except (KeyError, ValueError, TypeError, OverflowError, OSError):
                    continue
                i = bisect_right(starts, t) - 1
                if (i >= 0 and t < states[i]["b"] and p.get("area") == states[i]["code"]
                        and (not p.get("seed") or p["seed"] == states[i].get("seed"))):
                    observations[i].append((t, stream, p, mask if valid else ""))
    gear, seen = set(), set()
    for i in range(len(states)):
        # Silence or an unreadable cell does not dispose of older equipment.
        older = bool(gear)
        # One capture timeline for carried gear, custody and visit boundaries.
        # At equal times apply transfer access before considering a bag move.
        for row in sorted(observations.get(i, ()), key=lambda r: (r[0], not _transfer_access(r[2]))):
            _, _, point, mask = row
            key = point.get("id")
            if isinstance(key, str) and key:
                if key in seen:
                    continue
                seen.add(key)
            if points is not None:
                points[i].append(row)
            if mask:
                gear = {j for j in gear if mask[j] not in ".+"}
                gear.update(j for j, flag in enumerate(mask) if flag == "g")
        yield older


def returns(states, starts, changes, points=None):
    """Candidate returns only. Apply _custody before linking an NPC receipt.

    Use the existing routine-stop clock. A continuously tracked background
    span preserves the location but contributes no evidence of play.
    """
    result = {}
    current = origin = None
    played = competing = False
    unsorted = set()
    steps = iter(grind.classify(states, changes))
    previous = None
    for i, (s, older) in enumerate(zip(states, carried(states, starts, points))):
        if broken(s) or previous != s["a"]:
            current = origin = None
        previous = s["b"]
        # Consume every split of this state, including any unclassified tail.
        routine = True
        for part in steps:
            if part.activity not in ("route", "vendor", "away", "stash"):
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
        elif s["kind"] == "hideout" and not broken(s) and routine and s["panel"] in (None, "vendor", "stash"):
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


def _transfer_access(point):
    # Paired panels other than Currency may have no tab_v1 payload.
    return "tab_v1" in point or point.get("panel") not in (None, "bag", "vendor")


def _shape(cells):
    """Relative equipment interiors. A translation alone need not be a refill."""
    y, x = divmod(min(cells), 12)
    return {(j // 12 - y, j % 12 - x) for j in cells}


def _bag_views(views, stream, present, clear):
    """Keep compatible portions of actual frames. Never union sightings.

    A moving tooltip can expose a new set of positions without invalidating
    the old one. Only positive contrary evidence retires an individual cell.
    Within a stream a wider compatible view subsumes a narrower one.
    """
    if any(src == stream and present <= occupied and clear <= vacant
           for src, occupied, vacant in views):
        return views
    kept = set()
    for src, occupied, vacant in views:
        occupied, vacant = occupied - clear, vacant - present
        if occupied and vacant and not (src == stream and occupied <= present and vacant <= clear):
            kept.add((src, occupied, vacant))
    if present and clear:
        kept.add((stream, frozenset(present), frozenset(clear)))
    return kept


def _custody(states, trips, points):
    """Intervals with a competing source, on the capture clock of each return.

    One possible refill prevents interpolation. A stash-supported or repeated
    arrival also challenges a directly seen sale's map origin. Neither changes
    the signed receipt. No evidence at all retains the immediate-return rule.
    """
    holds = defaultdict(list)
    for trip, indices in groupby(trips, key=trips.get):
        gear, vacant, incoming = set(), {}, {}
        openings = {}
        # Keep the provenance of each vacancy separate from the most
        # recent opportunity to move gear into or out of the bag.
        stash_vacancies, views = set(), set()
        possible = changed = None
        last_access = after_stash = None
        for i in indices:
            s = states[i]
            if s["panel"] == "stash":
                # A real detour needs positive retention before we resume.
                # Stay within the existing routine clock even when it survives.
                last_access, after_stash = s["a"], s["b"]
                views.clear()
                if changed is None:
                    changed = s["a"]
            for t, stream, point, mask in points.get(i, ()):
                if s["focus"] != "foreground":
                    continue
                opening = point.get("opening")
                if opening:
                    if stream in openings and openings[stream] != opening:
                        views = {view for view in views if view[0] != stream}
                    openings[stream] = opening
                access = s["panel"] == "stash" or _transfer_access(point)
                if access:
                    last_access = t
                    views.clear()
                if not mask:
                    continue
                present = {j for j, v in enumerate(mask) if v == "g"}
                clear = {j for j, v in enumerate(mask) if v in ".+"}
                added = {j for j in present if j in vacant and vacant[j] < t}
                gone = gear & clear
                # A witnessed translation within the bag need not be a new
                # batch. Never use shape to explain away a possible exchange.
                if (added and gone and added == present - gear and not incoming
                        and _shape(added) == _shape(gone)
                        and any(gone <= old and added <= empty for _, old, empty in views)):
                    added.clear()
                if after_stash is not None:
                    added |= present - gear
                if added and possible is None:
                    possible = t
                # Only a vacancy witnessed at the stash can put an earlier
                # receipt in doubt. Advance its bound on clear cells alone.
                # Access with no view of the slot supports no backdating.
                for j in added & stash_vacancies:
                    if changed is None or vacant[j] < changed:
                        changed = vacant[j]
                if changed is None:
                    if last_access is not None and any(vacant[j] <= last_access for j in added):
                        changed = t
                    elif any(incoming[j] < t for j in present & incoming.keys()):
                        changed = t
                for j in added:
                    incoming[j] = t
                for j in clear:
                    incoming.pop(j, None)
                    vacant[j] = t
                if access:
                    stash_vacancies.update(clear)
                for j in present:
                    vacant.pop(j, None)
                stash_vacancies.difference_update(present)
                if ((possible is not None or changed is not None) and not incoming and present & gear
                        and (after_stash is None or t >= after_stash)):
                    # Mere disappearance does not restore origin. We need
                    # independently retained gear from before the uncertainty.
                    holds[trip].append((possible, changed, t))
                    possible = changed = after_stash = None
                if possible is None and changed is None:
                    gear.update(present)
                gear.difference_update(clear)
                if (present or clear) and (last_access is None or t > last_access):
                    views = _bag_views(views, stream, present, clear)
        if possible is not None or changed is not None:
            holds[trip].append((possible, changed, float("inf")))
    return holds


def _continuous_visit(states, trips, points, left, right, end):
    """Positive panel evidence at each end. Optional bag evidence can veto a join."""
    trip = trips.get(left)
    openings = {}
    for i in range(left, right):
        s = states[i]
        if (not trip or trips.get(i) != trip or s.get("entry") or s["focus"] != "foreground"
                or s.get("wallet") not in ("visible", "unreadable")
                or s["panel"] not in (None, "vendor")):
            return False
        # Inspect capture time, including results delivered in a later state.
        for t, stream, p, _ in points.get(i, ()):
            if t < trip[1] or t > end:
                continue
            if _transfer_access(p):
                return False
            opening = p.get("opening")
            if opening and openings.setdefault(stream, opening) != opening:
                return False
    return True


def _bracketed(states, starts, stops, changes, trips, points, eligible, prior, result):
    """Only join between independently linked sales. Never chain off a new estimate."""
    anchors = [i for i, c in enumerate(changes) if result.get(c["seq"], {}).get("source") == "vendor"]
    for lo, hi in zip(anchors, anchors[1:]):
        if hi == lo + 1:
            continue
        batch = changes[lo:hi + 1]
        first, last = batch[0], batch[-1]
        if (last["b"] - first["b"] > BATCH_SECONDS or any(c["seq"] not in eligible for c in batch)
                or any(c["panels"] for c in batch[1:-1])
                or any(c["a"] < p["b"] or prior.get(c["seq"]) != p["seq"]
                       or c["balance"] - c["net"] != p["balance"]
                       for p, c in zip(batch, batch[1:]))):
            continue
        left = bisect_right(stops, first["a"])
        right = bisect_left(starts, last["b"])
        if not _continuous_visit(states, trips, points, left, right, last["b"]):
            continue
        basis = f'NPC batch between #{first["seq"]} and #{last["seq"]} · gear origin unverified'
        for c in batch[1:-1]:
            yield c["seq"], dict(result[first["seq"]], amount=c["net"], basis=basis)


def links(states, changes, *, rows=None, cash=None):
    """One link at most per wallet seq. No replacement of a split, override or reversal."""
    if not changes or not states or not any(instance(s) for s in states):
        return {}
    starts = [s["a"] for s in states]
    stops = [s["b"] for s in states]
    wallet = None
    prior = {}
    if rows is not None:
        wallet = {}
        previous = last = None
        for row in rows:
            # differences() omits flat rows. Only cross a flat confirmation
            # in the same session and location, never a restart or missing row.
            if (previous is None or row["session"] != previous["session"]
                    or row["seq"] != previous["seq"] + 1 or row["area"] != previous["area"]):
                last = None
            if row["net"]:
                prior[row["seq"]] = last
                last = row["seq"]
            elif (row["net"] is None or row["context"] == "mixed" or row["visibility"] == "interrupted"
                  or row["crossed_areas"] not in (None, "", "[]")
                  or (previous is not None and row["balance"] != previous["balance"])):
                last = None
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
    points = defaultdict(list)
    trips = returns(states, starts, changes, points)
    holds = _custody(states, trips, points)
    eligible = set()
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
        # Only challenge map origin for affected intervals. The panel can
        # still establish an NPC sale from a different or unknown source.
        interrupted = False
        for possible, changed, end in holds.get(trip, ()):
            if a >= end:
                continue
            if changed is not None and changed < b:
                trip = None
                break
            interrupted |= possible is not None and possible <= b
        # Reuse the same wallet, trip and final statement gates as the visible sales.
        if (wallet is not None and trip and not interrupted and trip not in blocked and a >= trip[1]
                and c["code"] == trip[2] and not c["mixed"] and not c["away"]
                and spans[-1].get("wallet") == "visible" and category in ("Other gains", "Vendor receipts")
                and not any(p.get("reviewed") or p.get("trade_match") for p in items.get(seq, ()))
                and (not c["panels"] or any(s["panel"] == "vendor" and s.get("wallet") == "visible"
                                           and b - s["b"] < BATCH_SECONDS for s in spans))):
            eligible.add(seq)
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
    if eligible:
        extra = dict(_bracketed(states, starts, stops, changes, trips, points, eligible, prior, result))
        if extra:
            # The signed buyback check only considers visible vendor receipts.
            # Also veto possible reversals revealed by filling in missing panels.
            trial = [dict(c, panels=["vendor"]) if c["seq"] in extra else c for c in guarded]
            veto = history.buyback_matches(trial, reviewed)
            result.update(extra)
            # A returned lot can include an original endpoint as well as
            # one of the intervening items. Drop only implicated links.
            for k in veto:
                result.pop(k, None)
    return result
