"""Reconcile locations only, after the wallet has settled an item.

Rebuild the bounded item history on each projection. A full view supplies
a comparison boundary. Partial views can only raise a lower bound inside
it. Neither a slot change nor another return to the same instance adds units.
"""
from bisect import bisect_right
from collections import defaultdict
import json

from area_evidence import _wallet_at, opening_for, reopened_at_home
from area_probe import ProbeRun, compatible
from inventory_value import covered

FIELD = {"map", "unique map", "trial area"}
HOME = {"town", "hideout"}


def _view(s):
    if s.get("bag") and s["focus"] == "foreground" and s["wallet"] == "visible":
        return json.loads(s["bag"])


def _observations(span, item, points, returns, runs, native, end):
    """Use one independent source of repeat support per visit and count.

    A probe and a wallet poll can see the same stack milliseconds apart.
    Keep the better supported series, never pool their votes. A different
    quantity remains visible to the conservation and reversal checks.
    """
    by_time = {}
    segments = {}
    probe = defaultdict(lambda: defaultdict(set))
    primary = defaultdict(set)
    visit = 0
    previous = None
    # A guard break cannot turn two singleton grabs into a repeat.
    # Preserve independently supported legacy frames and distinct visits.
    legacy = set()
    for s in span:
        place = s["code"], s.get("seed")
        if place != previous or s.get("entry"):
            visit += 1
        previous = place
        key = s["a"], item
        if (
            key not in points
            and key not in returns
            and key not in runs
            and s["a"] not in native
        ):
            continue
        hits = list(returns.get(key, ()))
        hits.extend(native.get(s["a"], ()))
        if key in points:
            n, at = points[key]
            hits.append((at, n, False))
        legacy.update(at for at, _, _ in hits)
        for at, n, vendor in hits:
            if not vendor:
                primary[visit, n].add(at)
        for at, seq, n in runs.get(key, ()):
            if at > end:
                continue
            if isinstance(seq, ProbeRun):
                probe[visit, n][seq].add(at)
            else:
                segments.setdefault(place, {}).setdefault(seq, set()).add(at)
                primary[visit, n].add(at)
            hits.append((at, n, False))
        for at, n, vendor in hits:
            if not n or at in by_time and by_time[at][1:] != (n, vendor):
                return None
            by_time[at] = s, n, vendor
    if probe:
        # Test every pre-transfer clue before selecting repeat support.
        transfer = next((s["a"] for s in span if s.get("panel") == "stash"), float("inf"))
        if not compatible((t, n) for t, (_, n, _) in by_time.items() if t < transfer):
            return None
    for key, series in probe.items():
        ordinary = primary[key]
        # Prefer the earliest series on a tie. A gap or reopening must
        # not turn two isolated points into two independent confirmations.
        options = [*series.values(), ordinary]
        best = max(options, key=lambda times: (len(times), -min(times, default=0)))
        for t in set().union(*options) - best:
            del by_time[t]
    for visits in segments.values():
        if len(visits) > 1 and any(not times <= legacy for times in visits.values()):
            return None
    return [(at, *by_time[at]) for at in sorted(by_time)]


def _carry(span, hits, peak, left):
    """Without an intervening full read, require a positive bridge.

    Only growth in the next instance after seeing the carried amount
    again is attributable there. No split from two increasing peaks alone.
    """
    current = None
    at_home = True
    visits = []
    index = {}
    for s in span:
        if s.get("panel") == "stash":
            break
        if s.get("panel") or s["focus"] != "foreground":
            return
        if s["kind"] in HOME:
            at_home = True
        elif s["kind"] in FIELD:
            key = s["code"], s.get("seed")
            if at_home:
                current = key
                visits.append((key, [], []))
            elif key != current:
                return
            at_home = False
        else:
            return
        if current:
            index[s["a"]] = visits[-1][2 if at_home else 1]
    if len(visits) < 2 or not at_home:
        return
    for at, s, n, vendor in hits:
        if vendor or s["a"] not in index:
            return
        index[s["a"]].append((at, n, s["scene"]))
    pieces = []
    prior = left
    for j, ((code, seed), field, home) in enumerate(visits):
        if not field or not home or ((j or prior) and field[0][1] != prior):
            return
        high = field[-1][1]
        if (
            high <= prior
            or not field[-1][2]
            or any(n != high for _, n, _ in home)
            or any(a[1] > b[1] for a, b in zip(field, field[1:]))
            or sum(n == high for _, n, _ in field) < 2
        ):
            return
        pieces.append(
            dict(
                area=code,
                seed=seed,
                scene=field[-1][2],
                units=high - prior,
                observed_at=next(at for at, n, _ in field if n == high),
                estimate=True,
                basis="carried stack and field increase",
            )
        )
        prior = high
    if prior == peak:
        return pieces


def _part(span, hits, peak, timed, full, left, right, corroborated):
    # Start *after* the comparison reading. Visits require a known instance.
    places = {}
    vendor = stash = None
    preceding_stash = False
    away = False
    last = None
    for s in span:
        key = s["code"], s.get("seed")
        if not all(key) or s["kind"] not in FIELD | HOME:
            return "unknown instance"
        if s["focus"] == "background":
            if s.get("entry") or s.get("panel") or s.get("bag") or (last and key != last):
                return "interrupted boundary"
            away = True
        if s["kind"] in FIELD:
            if s.get("entry") and last == key:
                return "ambiguous re-entry"
            places[key] = s["scene"] or places.get(key)
        last = key
        panel = s.get("panel")
        if panel == "vendor" and s["kind"] in HOME:
            if vendor is None:
                vendor = s["a"]
        elif panel == "stash" or (full.get(s["a"]) or {}).get("stash"):
            # Conserved net growth can still include an earlier withdrawal
            # followed by replacement. Flag even opening stash tails.
            if not places:
                preceding_stash = True
            if places and stash is None:
                stash = s["a"]
        elif panel:
            return "economic interaction"
    if len(places) != 1 or not next(iter(places.values())):
        return "multiple instances" if places else "no field visit"
    (code, seed), scene = next(iter(places.items()))
    # An earlier portal return can include a stash visit. A later
    # pre-interaction stack is usable as an estimate only with a full
    # end count and an independently conserved native tab sequence.
    repeat = False
    if corroborated and hits and stash is not None and hits[0][0] > stash and right == peak:
        entries = [
            s["a"] for s in span if s.get("entry") and s["kind"] in HOME and stash < s["a"] <= hits[0][0]
        ]
        if entries and any(s["kind"] in FIELD and stash < s["a"] < entries[-1] for s in span):
            visit = [s for s in span if s["a"] >= entries[-1]]
            vendor = next((s["a"] for s in visit if s.get("panel") == "vendor"), None)
            stash = next((s["a"] for s in visit if s.get("panel") == "stash"), None)
            repeat = True
    if stash is not None:
        # A late sighting of the same carried amount during a transfer
        # cannot supply independent support, or increase the earlier peak.
        hits = [hit for hit in hits if hit[0] < stash]
        if not hits or max(hit[2] for hit in hits) < peak:
            return "possible withdrawal"
    # A lower positive before any deposit might be a split, spending,
    # or an independent replacement. A return to the peak cannot settle it.
    amounts = [left, *(n for _, _, n, _ in hits)]
    if any(a > b for a, b in zip(amounts, amounts[1:])):
        return "stack reversal before transfer"
    field = [(t, n) for t, s, n, v in hits if s["kind"] in FIELD and not v]
    home = [(t, n) for t, s, n, v in hits if s["kind"] in HOME and not v]
    exact = [(t, s, v) for t, s, n, v in hits if n == peak]
    first_field = next(s["a"] for s in span if s["kind"] in FIELD)
    if any(t < first_field for t, *_ in hits) or (home and field and home[0][0] < field[0][0]):
        return "carried before field sighting"
    if not exact:
        return "no matching point"
    if not field and not any(
        s.get("entry") and s["kind"] in HOME and first_field < s["a"] <= exact[0][0] for s in span
    ):
        return "missing return boundary"
    if exact[0][1]["kind"] in HOME and reopened_at_home(span, exact[0][0]):
        return "later inventory opening at home"
    if vendor is not None and exact[0][0] >= vendor:
        # Even a field stack might originate at an earlier vendor.
        return "insufficient pre-interaction evidence"
    if timed:
        if (
            right != peak
            or timed["seen"] != scene
            or span[-1]["code"] != code
            or not any(t <= timed["t"] and n == peak for t, n in field)
            or not field
            or vendor is not None
            or stash is not None
        ):
            return "unmatched timed increase"
        basis = "full bag increase with field stack"
    elif field:
        if any(n < peak for t, n in home if t > exact[0][0]):
            return "lower return stack"
        if len(field) == 1 and len(exact) < 3 and not full.get(span[-1]["a"]):
            return "single field frame"
        if not any(n == peak for t, n in field):
            # A stack can grow after the last field grab. Require the final
            # amount before the first interaction and independent confirmation.
            if not home or home[0][1] != peak or (vendor and home[0][0] >= vendor) or len(exact) < 2:
                return "growth after return"
        if not any(s["kind"] in HOME for _, s, _ in exact):
            if not (span[-1]["kind"] == "trial area" and stash is not None and len(exact) >= 2):
                return "no independent return"
        basis = "field and return stacks" if home or vendor else "trial stacks before stash"
    else:
        # A vendor could itself pay currency. Only estimate a source if
        # already present before any such interaction, independently seen
        # again, and bracketed by exact counts. A vendor-only read is unsafe.
        if (
            left
            or not home
            or vendor is None
            or home[0][0] >= vendor
            or home[0][1] != peak
            or (len(exact) < 2 and not corroborated)
            or (away and len(exact) < 3 and not corroborated)
        ):
            return "insufficient pre-interaction evidence"
        basis = "pre-vendor return"
        if repeat:
            basis += " after portal re-entry"
        if corroborated:
            basis += " and matched tab sequence"
    if preceding_stash:
        basis += " after stash access"
    return dict(
        area=code,
        seed=seed,
        scene=scene,
        units=peak - left,
        observed_at=exact[0][0],
        basis=basis,
        estimate=preceding_stash or not field or not any(n == peak for t, n in field),
    )


def _explain(span, item, group, before, after, points, returns, runs, full, chain=None):
    """Disjoint full-to-full comparisons, with an independent residual at sync."""
    timed = {r["t"]: r for r in group if r["seen"] != "Wallet check"}
    receipt = next((r for r in group if r["seen"] == "Wallet check"), None)
    if len(timed) + bool(receipt) != len(group):
        return {}, "duplicate timing"
    left = before
    start = 0
    out = {}
    residual = []
    unexplained = None
    rises = 0
    unresolved_loss = False
    dirty = False
    exposed = False
    steps, native = chain or ([], {})
    by_total = {}
    cumulative = 0
    for at, n in steps:
        cumulative += n
        by_total[cumulative, n] = at
    for i, s in enumerate(span):
        view = full.get(s["a"])
        last = i == len(span) - 1
        right = view["counts"].get(item, 0) if view else None
        if right is None and not last:
            continue
        if right is None:
            right = after
        elif last and right != after:
            return {}, "closing contradiction"
        part = span[start : i + 1]
        seen = _observations(part, item, points, returns, runs, native, group[0]["confirmed"])
        if seen is None:
            return {}, "conflicting point"
        amounts = [n for _, _, n, _ in seen]
        peak = max([left, right, *amounts])
        if any("bag_items" in u and u["bag_items"].get(item, 0) > peak for u in part):
            return {}, "conflicting lower bound"
        last_peak = max((x["a"] for _, x, n, _ in seen if n == peak), default=part[0]["a"])
        if peak > right and not any(
            u["a"] >= last_peak and (u.get("panel") == "stash" or (full.get(u["a"]) or {}).get("stash"))
            for u in part
        ):
            unresolved_loss = True
        row = timed.get(s["a"])
        if peak > left:
            rises += peak - left
            # A full inventory on the previous floor may be followed
            # by a floor transition. A timed increase and positive points
            # must both be from the new floor.
            if row and start and span[start - 1]["kind"] == "trial area":
                first = next((j for j, u in enumerate(part) if u.get("entry")), None)
                if (
                    first is not None
                    and seen
                    and seen[0][0] >= part[first]["a"]
                    and all(
                        u["code"] == span[start - 1]["code"] and not u.get("panel") for u in part[:first]
                    )
                ):
                    part = part[first:]
            # A step can corroborate only the units above the already
            # explained balance. Its tab timestamp must follow the stack.
            step = by_total.get((rises, peak - left))
            if step and not any(at < step and n == peak for at, _, n, _ in seen):
                step = None
            match = _part(part, seen, peak, row, full, left, right, step is not None)
            if step and isinstance(match, dict):
                match["tab_at"] = step
            if dirty:
                match = "economic opening"
            if isinstance(match, str):
                split = (
                    _carry(part, seen, peak, left) if match == "multiple instances" and not row else None
                )
                if split:
                    residual.extend(split)
                else:
                    unexplained = match
            elif row:
                if row["delta"] == peak - left and view and not view["stash"]:
                    out[row["t"]] = [match]
            else:
                residual.append(match)
        if view:
            dirty = s.get("panel") not in (None, "stash")
        if residual and any(u.get("panel") not in (None, "stash", "vendor") for u in part):
            # A competing source after a local clear is only separable
            # with another exact comparison after the interaction. Keep
            # even such a location explicitly estimated.
            if not steps or any(
                u["a"] <= steps[-1][0] for u in part if u.get("panel") not in (None, "stash", "vendor")
            ):
                exposed = True
            for p in residual:
                p["estimate"] = True
        if exposed and view and not right and s.get("panel") is None and not view["stash"]:
            exposed = False
        left = right
        start = i + 1
    total = sum(r["delta"] for r in group)
    if rises > total:
        return {}, "excess or reused units"
    if unresolved_loss:
        return out, "loss without transfer boundary"
    if exposed:
        return out, "competing settlement"
    if steps and not all(part.get("tab_at") for part in residual):
        return out, "unmatched tab step"
    if (
        receipt
        and rises == total
        and len(out) == len(timed)
        and sum(q["units"] for q in residual) == receipt["delta"]
    ):
        out[receipt["t"]] = residual
    return out, unexplained or ("incomplete quantity" if rises else "missing positive")


def _group(states, starts, full, item, end, group, anchors, checks, points, returns, runs, native):
    opening = opening_for(anchors, end, item)
    check = checks.get(end)
    if (
        not opening
        or not check
        or opening[2] is None
        or check[2] is None
        or not check[1]
        or not covered({item}, check[3] if len(check) > 3 else None)
    ):
        return {}, "missing comparison"
    a = opening[0]
    wallet = _wallet_at(anchors, starts[0], a)
    if (
        not wallet
        or a < starts[0]
        or end <= a
        or end > states[-1]["b"]
        or len({r["t"] for r in group}) != len(group)
        or any(
            r["area"]
            or r.get("allocation")
            or r.get("non_field")
            or r["delta"] <= 0
            or (r["seen"] == "Wallet check" and r["t"] != end)
            or not a < r["t"] <= end
            or r["seen"] == "Edit"
            for r in group
        )
        or check[1].get(item, 0) - wallet.get(item, 0) != sum(r["delta"] for r in group)
    ):
        return {}, "mixed or nonconserving settlement"
    before, after = opening[2].get(item, 0), check[2].get(item, 0)
    lo = bisect_right(starts, a)
    origin = states[lo - 1]
    first = full.get(origin["a"])
    if (
        origin["b"] <= a
        or (first and first["counts"].get(item, 0) != before)
        or origin.get("login")
        or origin.get("unreliable")
        or any(a < at <= end and (qty is None or qty > before)
               for at, _, qty in runs.get((origin["a"], item), ()))
        or any(
            c.get("item") == item
            for frame in origin.get("bag_cells", ())
            if isinstance(frame, dict) and isinstance(frame.get("items"), list)
            for c in frame["items"]
            if isinstance(c, dict)
        )
    ):
        return {}, "opening contradiction"
    span = states[lo : bisect_right(starts, end)]
    if origin.get("panel") not in (None, "stash"):
        prior = next((u for u in span if full.get(u["a"]) or u["kind"] in FIELD), None)
        if (
            not prior
            or prior["kind"] in FIELD
            or prior.get("panel")
            or full[prior["a"]]["counts"].get(item, 0)
        ):
            return {}, "economic opening"
    if (
        not span
        or origin["b"] != span[0]["a"]
        or before > wallet.get(item, 0)
        or after > check[1].get(item, 0)
        or span[-1]["b"] < end
        or any(
            s.get("login") or s.get("unreliable") or s["focus"] not in {"foreground", "background"}
            for s in span
        )
        or any(s["b"] != u["a"] for s, u in zip(span, span[1:]))
    ):
        return {}, "continuity gap"
    args = span, item, group, before, after, points, returns, runs, full
    located, why = _explain(*args)
    if (
        native
        and not before
        and not after
        and len(located) < len(group)
        and why
        in {
            "missing positive",
            "possible withdrawal",
            "competing settlement",
            "insufficient pre-interaction evidence",
            "incomplete quantity",
        }
    ):
        chain = _native_chain(
            native(), states, starts, item, a, end, wallet.get(item, 0), check[1].get(item, 0)
        )
        if chain:
            revised, issue = _explain(*args, chain)
            if len(revised) > len(located) and located.keys() <= revised.keys():
                return revised, issue
    return located, why


def _native_chain(samples, states, starts, item, a, end, initial, target):
    """Return corroboration only for a contiguous increasing sequence.

    A later identical tab crop is a reminder, not another credit. Never
    interpolate across a missing step, observed reversal or reader change.
    """
    steps, returns = [], {}
    previous = initial
    reader = slot = None
    for at, meta in samples.get(item, ()):
        if not a < at <= end:
            continue
        amount = meta["value"]
        if meta["source"] == "tab" and previous == amount:
            continue
        if (
            not amount
            or type(meta.get("icon_score")) not in (float, int)
            or not 0 < meta["icon_score"] <= 1.00001
            or not isinstance(meta["reader"], str)
            or not isinstance(meta.get("origin"), list)
            or len(meta["origin"]) != 2
            or any(isinstance(n, bool) or not isinstance(n, int) or n < 0 for n in meta["origin"])
        ):
            return
        i = bisect_right(starts, at) - 1
        s = states[i]
        if s["b"] <= at or s["focus"] != "foreground" or s.get("entry") or s["kind"] not in HOME | FIELD:
            return
        if reader and reader != meta["reader"]:
            return
        reader = meta["reader"]
        if meta["source"] == "bag":
            if s["kind"] in HOME and not meta["paired"] and not s.get("panel") and s["wallet"] == "visible":
                returns.setdefault(s["a"], []).append((at, amount, False))
            continue
        if (
            not meta["paired"]
            or s["kind"] not in HOME
            or s.get("panel") != "stash"
            or amount < previous
            or amount > target
            or slot
            and slot != meta["origin"]
        ):
            return
        if meta.get("previous") != [item, previous, None] and (
            previous or meta.get("previous") not in (None, [None, 0, None])
        ):
            return
        slot = meta["origin"]
        steps.append((at, amount - previous))
        previous = amount
    if steps and previous == target:
        return steps, returns


def reconcile(states, rows, anchors, checks, points, returns, runs, diagnostics, samples):
    """Annotate only copied projection rows. Never mint, retime or reprice."""
    native = None

    def by_item():
        nonlocal native
        if native is None:
            native = defaultdict(list)
            for t, meta in sorted(samples(), key=lambda row: row[0]):
                if isinstance(meta.get("item"), str):
                    native[meta["item"]].append((t, meta))
        return native

    groups = defaultdict(list)
    starts = [s["a"] for s in states]
    full = {s["a"]: _view(s) for s in states if s.get("bag")}
    for i, r in enumerate(rows):
        if r["confirmed"] is not None:
            groups[r["confirmed"], r["item"]].append(i)
    for (end, name), indices in groups.items():
        group = [rows[i] for i in indices]
        if all(r["area"] or r.get("non_field") or r["delta"] <= 0 for r in group):
            continue
        parts, reason = _group(
            states,
            starts,
            full,
            name,
            end,
            group,
            anchors,
            checks,
            points,
            returns,
            runs,
            by_item if samples else None,
        )
        for i in indices:
            row = rows[i]
            pieces = parts.get(row["t"])
            if not pieces:
                if diagnostics is not None:
                    diagnostics[i] = reason
                continue
            for part in pieces:
                at = part["observed_at"]
                start = starts[bisect_right(starts, at) - 1]
                if any(t == at and isinstance(run, ProbeRun) for t, run, _ in runs.get((start, name), ())):
                    part["basis"] += " (inventory probe)"
            names = {p["area"]: p["scene"] for p in pieces}
            row.update(
                inferred=True,
                allocation=pieces,
                observed_at=pieces[0]["observed_at"],
                area=next(iter(names)) if len(names) == 1 else None,
                scene=" / ".join(names.values()),
                basis="; ".join(dict.fromkeys(p["basis"] for p in pieces)),
            )
