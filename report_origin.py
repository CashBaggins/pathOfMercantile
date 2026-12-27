"""Closed review only. Explain part of a signed movement, never book another one."""
from collections import Counter, defaultdict
import json

import area_items as items
from session_economy import _continuous, _exchange_gold


def _bags(states):
    for s in states:
        if (not s.get("bag") or s["focus"] != "foreground" or s.get("login")
                or s.get("unreliable")):
            continue
        try:
            bag = json.loads(s["bag"])
            counts = bag["counts"]
            if (isinstance(counts, dict) and type(bag.get("stash")) is bool
                    and all(type(n) is int and n >= 0 for n in counts.values())):
                yield s["a"], counts, bag["stash"], s.get("panel")
        except items.INVALID:
            continue


def _levels(name, ring, paired, lo, hi, old):
    """Distinct levels in one slot. Never treat a reader reset as a deposit."""
    series = items._series(ring, paired, lo, hi, opening=old)
    slot = None
    levels = []
    previous = old
    for t, v in sorted(series.items()):
        if not lo < t <= hi:
            continue
        if not v or (slot and v[1] != slot) or (v[3] is not None and v[3] != [name, previous, None]):
            return []
        slot, previous = v[1:3]
        if not levels or levels[-1][1] != previous:
            levels.append((t, previous))
    return levels


def _origin(name, units, stacks, lo, limit, states, exposure):
    # Reuse the field / first-return classifier. Neither an amount in storage
    # nor an item first seen while using the exchange supplies a source.
    hits = [x for x in stacks.get(name, ()) if lo < x.at <= limit]
    if len(hits) != 1:
        return None
    x, = hits
    if (not x.repeated or x.units != units or x.on_tab or x.digit_hold or x.interrupted
            or x.competing_until is not None or not x.seed or x.vacancy is None
            or x.carry_reset is None or not lo < x.carry_reset < x.entry <= x.at
            or not lo < x.vacancy < x.at):
        return None
    if any(x.carry_reset < t < x.at for t in exposure.get(name, {})):
        return None
    for s in states:
        if s["b"] <= x.entry or s["a"] > x.at:
            continue
        if (s.get("panel") or s["focus"] == "unobserved" or s.get("unreliable") or s.get("login")
                or (s["kind"] == "map" and (s["code"], s.get("seed")) != (x.area, x.seed))):
            return None
    return x


def _after_spend(name, old, low, last, fee, bags, states, exposure, stacks):
    """A lower balance *before* a new stack. A tab withdrawal alone proves nothing."""
    at, stash = low
    deposit, close = last
    prior = [b for b in bags if b[0] <= fee["a"]]
    if not prior or not (fee["b"] <= at < deposit and stash < close < old
                         and _continuous(states, prior[-1][0], at, fee["code"])):
        return None
    _, before, tab, panel = prior[-1]
    if tab or panel != "exchange" or before.get(name):
        return None
    # Count visible carried principal too. Partial counts are a lower bound,
    # so require an independent matching stack, reset and later reconciliation.
    cells = exposure.get(name, {})
    returned = cells.get(at)
    whole = [counts.get(name, 0) for t, counts, *_ in bags if t == at]
    if whole:
        if len(set(whole)) != 1 or (returned and
                                    (not all(returned.values()) or sum(returned.values()) != whole[0])):
            return None
        principal = whole[0]
    elif returned and len(returned) == 1 and None not in returned and all(returned.values()):
        principal = sum(returned.values())
    else:
        return None  # Absence from a partial bag is never a zero.
    # A gold charge alone could be an unrelated posting. Require an
    # independently observed new asset alongside the returned principal.
    if not any(other != name and not before.get(other) and points.get(at) and all(points[at].values())
               and any(fee["b"] <= t < at and point == points[at] and cells.get(t) == returned
                       for t, point in points.items())
               for other, points in exposure.items()):
        return None
    units = close - stash - principal
    x = _origin(name, units, stacks, at, deposit, states, exposure)
    if not x or units <= 0:
        return None
    if not any(x.at <= t < deposit and not tab and counts.get(name) == units
               for t, counts, tab, _ in bags):
        return None
    if any((t < x.at and (t >= x.carry_reset or point != returned))
           or (t >= x.at and list(point.values()) != [units])
           for t, point in cells.items() if at < t <= deposit):
        return None
    if any(s.get("panel") == "exchange" or (s["a"] >= x.entry and (
            s.get("panel") in items.TRADE or s["kind"] == "map" and s["a"] > x.at))
           for s in states if at < s["a"] < deposit):
        return None
    return dict(method="after spend", units=units, outflow=old - close + units,
                low=close - units, before=at, after=x.at), x


def _conversion(name, units, low, last, fee, bags, states, exposure):
    """A single exchange debit between complete bags, then a matching deposit."""
    at, balance = low
    deposit, close = last
    if not (at < fee["a"] < fee["b"] < deposit and close - balance == units):
        return None
    before = [b for b in bags if at < b[0] <= fee["a"]]
    after = [b for b in bags if fee["b"] <= b[0] < deposit]
    if not before or not after:
        return None
    a, first, tab, panel = before[-1]
    b, second, other_tab, other_panel = after[0]
    if (tab or other_tab or panel != "exchange" or other_panel not in (None, "exchange")
            or first.get(name) or second.get(name) != units
            or not _continuous(states, a, b, fee["code"])):
        return None
    gone = {k for k in first.keys() | second.keys() if first.get(k) != second.get(k)} - {name}
    if len(gone) != 1:
        return None
    source, = gone
    if (not first.get(source) or second.get(source)
            or any(a < t < b and (stash or counts not in (first, second))
                   for t, counts, stash, _ in bags)
            or any(b <= t <= deposit for t in exposure.get(source, {}))
            or any(t < fee["b"] or list(point.values()) != [units]
                   for t, point in exposure.get(name, {}).items() if at <= t < deposit)):
        return None
    return dict(method="conversion", units=units, source=source, spent=first[source],
                before=a, after=b)


def _proposal(m, lo, hi, old, close, levels, changes, bags, states, exposure, stacks, claimed):
    low, last = levels
    group = [c for c in changes if lo < c["b"] <= hi and "exchange" in c.get("panels", ())]
    if len(group) != 1 or group[0]["net"] >= 0:
        return None
    fee, = group
    if (fee["a"] < lo or not states or states[0]["a"] > lo or states[-1]["b"] < hi
            or any(left["b"] < right["a"] for left, right in zip(states, states[1:]))
            or any(s.get("unreliable") or s.get("login") or s["focus"] == "unobserved" for s in states)):
        return None
    name = m["item"]
    if m["delta"] < 0:
        if m.get("allocation"):
            return None
        pair = _after_spend(name, old, low, last, fee, bags, states, exposure, stacks)
        if not pair:
            return None
        p, x = pair
    else:
        parts = m.get("allocation", ())
        credit = sum(part["units"] for part in parts if part["area"])
        if (parts and (sum(part["units"] for part in parts) != m["delta"]
                       or any(part["units"] <= 0 or part["area"] and
                              (part.get("tab_at") or hi) > low[0] for part in parts))):
            return None
        p = _conversion(name, m["delta"] - credit, low, last, fee, bags, states, exposure)
        if not p:
            return None
        source = p["source"]
        # A sale can be supported even when the item was carried in or its
        # value was already counted. Only the unbooked case can add map yield.
        x = None if source in claimed else _origin(source, p["spent"], stacks, lo, low[0], states, exposure)
        if x and (any(s.get("panel") in items.TRADE - {"exchange"} or s["kind"] == "map"
                      for s in states if x.at < s["a"] <= p["after"])
                  or any(sum(n for n in point.values() if n) > p["spent"]
                         for t, point in exposure.get(source, {}).items() if x.at <= t <= p["before"])
                  or any(n.get(source, 0) != p["spent"] and panel != "exchange"
                         for t, n, _, panel in bags if x.at <= t <= p["before"])):
            x = None
    if any(s.get("panel") in items.TRADE or s["kind"] == "map" for s in states if s["a"] > p["after"]):
        return None
    if x:
        p.update(area=x.area, scene=x.scene, seed=x.seed, observed_at=x.at)
    return dict(p, fee=fee["seq"], deposit=last[0], confirmed=hi, inferred=True,
                div=None if m["div"] is None else m["div"] * p["units"] / m["delta"])


def reconcile(data, rows, economy, *, anchors, tabs, paired, stacks, exposure):
    """Original row indices and prices. Return a disposable area-only projection."""
    changes = data["changes"]
    cash = economy.get("cash") or (data.get("history") or {}).get("cash") or {}
    charges = {seq for seq, prior in _exchange_gold(changes, data["states"]) if prior is None}
    charges.intersection_update(l["seq"] for l in cash.get("lines", ())
                                if l["category"] == "Other exchange fees" and l["amount"] < 0
                                and not l.get("reviewed") and not l.get("trade_match"))
    adjusted = list(rows)
    if not charges or not data["ended"]:
        return [], adjusted
    claims = {x["index"] for x in economy.get("merchant", ())}
    claims.update(i for w in economy.get("windows", ()) for i in w["indices"])
    estimates = {m["item"] for m in data.get("area_estimates", ())}
    booked = {m["item"] for m in rows} | estimates
    by_item = defaultdict(list)
    for i, m in enumerate(rows):
        by_item[m["item"]].append(i)
    proposed = []
    for name, indices in by_item.items():
        if name in estimates:
            continue
        for lo, hi, old, close, carried, remaining, holds in items._windows(name, anchors, data["end"]):
            if carried != 0 or remaining != 0 or holds or old is None or close is None or old == close:
                continue
            group = [i for i in indices if lo < rows[i]["t"] <= hi or lo < (rows[i].get("confirmed") or lo) <= hi]
            if len(group) != 1 or group[0] in claims:
                continue
            i, = group
            m = rows[i]
            if (m.get("confirmed") != hi or m["t"] != hi or m["seen"] != "Wallet check"
                    or m["delta"] != close - old or m.get("area") or m.get("non_field")
                    or m.get("area_offset") or m.get("exchange_observation")):
                continue
            levels = _levels(name, tabs.get(name, {}), paired.get(name, {}), lo, hi, old)
            if len(levels) != 2 or levels[-1][1] != close:
                continue
            states = [s for s in data["states"] if s["b"] > lo and s["a"] < hi]
            p = _proposal(m, lo, hi, old, close, levels, changes, list(_bags(states)),
                          states, exposure, stacks, booked)
            if p and p["fee"] in charges:
                proposed.append(dict(p, index=i))
    links = []
    used = Counter(p["fee"] for p in proposed)
    for p in proposed:
        if used[p["fee"]] != 1:
            continue
        links.append(p)
        if not p.get("area"):
            continue
        i = p["index"]
        m = rows[i]
        # Replace only the unresolved portion. For spending, the positive
        # component is paired with its larger debit solely in this view.
        if p["method"] == "after spend":
            adjusted[i] = dict(m, delta=-p["outflow"], area_offset=p["outflow"],
                               div=None if m["div"] is None else m["div"] - p["div"])
            adjusted.append(dict(m, area=p["area"], scene=p["scene"], delta=p["units"],
                                 observed_at=p["observed_at"], inferred=True, div=p["div"]))
            continue
        parts = [q for q in m.get("allocation", ()) if q["area"]]
        parts.append(dict(area=p["area"], scene=p["scene"], observed_at=p["observed_at"],
                          units=p["units"], basis=p["method"], estimate=True))
        adjusted[i] = dict(m, allocation=parts)
    return sorted(links, key=lambda p: p["index"]), adjusted
