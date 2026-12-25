"""Reversible map estimates. Nothing here books a wallet movement.

Use positive, separately captured stack and tab evidence. An empty cell is
a prerequisite for a trajectory, never proof that the bag lacked an item.
Rebuild from the current prefix so a receipt can replace or cancel estimates.
"""
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import isfinite
import json

import area_probe
from currency_status import CurrencyFeed
from inventory_value import covered


HOME = {"town", "hideout"}
TRADE = {
    "exchange",
    "purchase",
    "merchant",
    "buyback",
    "market",
    "trade",
    "crafting",
    "salvage",
}
INVALID = (
    KeyError,
    TypeError,
    ValueError,
    IndexError,
    OSError,
    OverflowError,
    AttributeError,
)


@dataclass(frozen=True)
class Stack:
    entry: float
    area: str
    seed: str
    scene: str
    at: float
    units: int
    field: int
    interrupted: bool
    vacancy: float

    def part(self, tab):
        source = (
            "Field stack"
            if self.field == self.units
            else "Stack grew by return"
            if self.field
            else "First return"
        )
        if self.interrupted:
            source = "Field portion before interrupted return"
        return dict(
            area=self.area,
            scene=self.scene,
            units=self.field if self.interrupted else self.units,
            observed_at=self.at,
            tab_at=tab,
            basis=source + " and tab change",
            estimate=True,
        )


def _int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _cells(row):
    """Legacy positive cells. No visibility or empty-cell claim."""
    if not isinstance(row["cursor_filtered"], bool) or not 1 <= len(row["items"]) <= 60:
        raise ValueError
    for c in row["items"]:
        i, j = c["row"], c["column"]
        n, name, score = c["quantity"], c["item"], c["icon_score"]
        if (
            _int(i)
            and _int(j)
            and 1 <= i <= 5
            and 1 <= j <= 12
            and isinstance(name, str)
            and name
            and _int(n)
            and n > 0
            and type(score) in (int, float)
            and 0 < score <= 1.00001
        ):
            yield (i - 1) * 12 + j - 1, name, n


def _capture(row, stream, states, starts, delivery):
    at = area_probe._utc(row)
    j = bisect_right(starts, at) - 1
    if j < 0 or j > delivery or at >= states[j]["b"]:
        raise ValueError
    if stream == "bag_cells":
        if not 0 <= starts[delivery] - at <= CurrencyFeed.CELL_TTL:
            raise ValueError
        points, mask = list(_cells(row)), ""
    else:
        if (
            not 0 <= row["receipt"] - at <= 1.5
            or row["receipt"] > states[-1]["b"]
            or row.get("held")
            or row.get("warning")
            or not row["area"]
            or not row["seed"]
            or row["area"] != states[j]["code"]
            or row["seed"] != states[j].get("seed")
        ):
            raise ValueError
        if stream == "inventory_probe_v1":
            area_probe._source(row, at, delivery, starts, states)
        elif row["panel"] == "bag":
            if (
                row["guard"] not in ("Bag", "Bag unclear", "Move cursor")
                or row["cursor"] is not (row["guard"] == "Move cursor")
                or row.get("held") is not False
                or row.get("panel_at_receipt")
            ):
                raise ValueError
        elif row["panel"] != "currency" or row.get("guard") != "Reading":
            raise ValueError
        counts = area_probe._counts(row)
        mask = row["mask"]
        points = [(slot, name, counts[name]) for slot, name, *_ in row["items"]]
    for k in range(j, delivery + 1):
        s = states[k]
        if (
            s["focus"] != "foreground"
            or s.get("unreliable")
            or s.get("login")
            or s["code"] != states[j]["code"]
            or s.get("seed") != states[j].get("seed")
            or k > j
            and (s.get("entry") or states[k - 1]["b"] != s["a"])
        ):
            raise ValueError
    # Currency panels can show a vacancy or a carried item, never a pickup.
    currency = row.get("panel") == "currency"
    if states[j].get("panel") and not (currency and states[j]["panel"] == "stash"):
        raise ValueError
    return at, j, mask, points, currency


def _frames(states, starts):
    ids, collisions = {}, set()
    for i, s in enumerate(states):
        for tag in ("inventory_v1", "inventory_probe_v1", "bag_cells"):
            for row in s.get(tag, ()):
                if not isinstance(row, dict) or row.get("gap"):
                    continue
                token = row.get("utc" if tag == "bag_cells" else "id")
                if not isinstance(token, str) or not token:
                    continue
                key = tag, token
                if key in ids and ids[key][0] != row:
                    collisions.add(key)
                else:
                    ids.setdefault(key, (row, i))
    frames = []
    for key, (row, i) in ids.items():
        if key not in collisions:
            try:
                frames.append(_capture(row, key[0], states, starts, i))
            except INVALID:
                continue
    return sorted(frames, key=lambda x: x[0])


def _trips(states):
    """Only map → first return. Stop before any possible hub interaction."""
    groups = []
    for i, s in enumerate(states):
        key = s["code"], s.get("seed"), s["kind"]
        if not groups or groups[-1][0] != key or s.get("entry"):
            groups.append((key, i))
    visits = {}
    for n, ((code, seed, kind), first) in enumerate(groups[:-1]):
        (_, _, home), last = groups[n + 1]
        if kind != "map" or not code or not seed or home not in HOME:
            continue
        bound = groups[n + 2][1] if n + 2 < len(groups) else len(states)
        opened = interrupted = False
        for i in range(first, bound):
            s = states[i]
            if s.get("panel") or s.get("login") or s.get("unreliable"):
                break
            if i >= last:
                visible = s.get("wallet") in ("visible", "unreadable")
                if s["focus"] != "foreground":
                    interrupted = True
                    if opened:
                        break
                    continue
                if opened and not visible:
                    break
                opened |= visible
            visits[i] = first, last, interrupted
    return visits


def _signals(states, starts):
    visits = _trips(states)
    empty, groups, seen = {}, defaultdict(list), defaultdict(list)
    cleared = {}
    occupied = defaultdict(list)
    labels = {s["code"]: s["scene"] for s in states if s["scene"]}
    epoch = 0
    for at, j, mask, points, currency in _frames(states, starts):
        while epoch <= j:
            s = states[epoch]
            if s.get("login") or s.get("unreliable") or s["focus"] == "unobserved":
                empty.clear()
            epoch += 1
        for slot, flag in enumerate(mask):
            if flag == ".":
                empty[slot] = at
                if not currency and j in visits:
                    cleared[visits[j][0], slot] = at
        for slot, item, count in points:
            seen[item].append(at)
            if not currency and j in visits:
                first, last, interrupted = visits[j]
                if count:
                    occupied[first, slot].append((at, item))
                group = groups[item, first, last]
                # A background arrival cannot establish a new source.
                # An already observed field stack can survive it, but
                # never increase its credited amount across the gap.
                if interrupted and not any(v[3] and v[1] == slot and v[2] for v in group):
                    continue
                group.append((at, slot, count, j < last, empty.get(slot)))
    # A complete inventory may supply counter-evidence. Missing or partial
    # grids cannot. Keep observed currency-panel stacks solely as carry clues.
    full = defaultdict(list)
    for j, s in enumerate(states):
        if not s.get("bag"):
            continue
        try:
            bag = json.loads(s["bag"])
            counts = bag["counts"]
            if not isinstance(counts, dict) or any(not _int(n) or n < 0 for n in counts.values()):
                continue
            for name, n in counts.items():
                if n:
                    seen[name].append(s["a"])
            if j in visits and bag.get("stash") is False:
                full[visits[j][0]].append((s["a"], counts))
        except INVALID:
            continue
    for times in seen.values():
        times.sort()
    stacks = defaultdict(list)
    for (name, first, last), hits in groups.items():
        # Different openings can confirm possession. They aren't separate
        # gains. A move, decrease, conflicting count or concurrent split
        # cannot supply this path's single-stack amount.
        valid = [(a, slot, n, field, vacancy) for a, slot, n, field, vacancy in hits if n]
        if not valid or len({p[1] for p in valid}) != 1:
            continue
        if any(x[2] > y[2] or x[0] == y[0] and x[2] != y[2] for x, y in zip(valid, valid[1:])):
            continue
        peak = valid[-1][2]
        at, slot, _, _, vacancy = next(x for x in valid if x[2] == peak)
        # A later explicit vacancy or replacement before reaching the tab
        # breaks this path even if the rest of that grid is unreadable.
        if cleared.get((first, slot), float("-inf")) >= at or any(
            t >= at and other != name for t, other in occupied[first, slot]
        ):
            continue
        if vacancy is None or vacancy >= valid[0][0]:
            continue
        if any(not n and (a >= at or pos != slot) for a, pos, n, *_ in hits):
            continue
        if any(t >= at and counts.get(name, 0) != peak for t, counts in full[first]):
            continue
        s = states[first]
        field = max((n for _, _, n, inside, _ in valid if inside), default=0)
        broken = any(
            states[k]["focus"] != "foreground" for k in range(last, bisect_right(starts, at))
        )
        if broken:
            if not field:
                continue
            at = next(x[0] for x in valid if x[2] == field and x[3])
        stacks[name].append(
            Stack(
                s["a"],
                s["code"],
                s["seed"],
                labels.get(s["code"], s["code"]),
                at,
                peak,
                field,
                broken,
                vacancy,
            )
        )
    return stacks, seen


def _tab(samples, states, starts):
    """Take only paired, positive counts from the native metadata ring."""
    by_name = defaultdict(dict)
    for at, x in samples:
        try:
            i = bisect_right(starts, at) - 1
            if i < 0 or at >= states[i]["b"] or x["source"] != "tab" or x["paired"] is not True:
                continue
            n, name, slot = x["value"], x.get("item"), tuple(x["origin"])
            if (
                not isinstance(name, str)
                or not name
                or len(slot) != 2
                or any(not _int(v) or v < 0 for v in slot)
            ):
                continue
            s = states[i]
            stamp = None
            if (
                s["focus"] == "foreground"
                and s["kind"] in HOME
                and s.get("panel") in (None, "stash")
                and _int(n)
                and n > 0
                and x.get("reader")
                and not x.get("reason")
                and type(x.get("icon_score")) in (float, int)
                and 0 < x["icon_score"] <= 1.00001
            ):
                stamp = (x["reader"], slot, n, x.get("previous"))
            ticks = by_name[name]
            ticks[at] = stamp if ticks.get(at, stamp) == stamp else None
        except INVALID:
            continue
    return by_name


def _paired(states, starts):
    """Optional durable paired observations. Keep pre-extension traces usable."""
    if not any(
        isinstance(r, dict) and "tab_v1" in r for s in states for r in s.get("inventory_v1", ())
    ):
        return
    try:
        from inventory_signals import History, tab_samples
    except ImportError:
        return
    history = History()
    arrivals, conflicts = {}, set()
    for s in states:
        for r in s.get("inventory_v1", ()):
            if isinstance(r, dict) and isinstance(r.get("id"), str):
                if arrivals.setdefault(r["id"], r) != r:
                    conflicts.add(r["id"])
    delivered = set()
    for i, s in enumerate(states):
        if (
            s["focus"] != "foreground"
            or s.get("unreliable")
            or s.get("login")
            or s.get("entry")
            or s.get("panel") not in (None, "stash")
            or (i and states[i - 1]["b"] != s["a"])
        ):
            history.reset()
        for row in s.get("inventory_v1", ()):
            try:
                if row.get("id") in conflicts:
                    history.reset()
                    continue
                if "tab_v1" not in row or row.get("gap") or row.get("tab_gap"):
                    history.reset()
                    continue
                if row["id"] in delivered:
                    continue
                delivered.add(row["id"])
                # A blocked wallet can still have independent cell evidence.
                # Validate the source context without releasing the hold.
                at = area_probe._utc(row)
                j = bisect_right(starts, at) - 1
                if (
                    j < 0
                    or j > i
                    or at >= states[j]["b"]
                    or not 0 <= row["receipt"] - at <= 1.5
                    or row["receipt"] > states[-1]["b"]
                    or row.get("warning")
                    or row["panel"] != "currency"
                    or row["guard"] != "Reading"
                    or row["cursor"] is not False
                    or not row["seed"]
                    or not row["area"]
                    or any(
                        u["focus"] != "foreground"
                        or u.get("unreliable")
                        or u.get("login")
                        or u["kind"] not in HOME
                        or u.get("panel") not in (None, "stash")
                        or u.get("seed") != row["seed"]
                        or u["code"] != row["area"]
                        or (k > j and (u.get("entry") or states[k - 1]["b"] != u["a"]))
                        for k, u in enumerate(states[j : i + 1], j)
                    )
                ):
                    history.reset()
                    continue
                result = history.push("inventory_v1", row)
                if result.get("gap") or result.get("tab_gap"):
                    history.reset()
                    continue
                held = {name for slot, name, *_ in row["items"] if row["mask"][slot] in "qh"}
                for t, meta in tab_samples(result):
                    if meta["item"] in held:
                        meta = dict(meta, reason="simultaneous uncertain bag stack")
                    yield t, meta
                # A cleared or replaced stack invalidates its former path.
                # Do not turn an empty slot into a zero wallet balance.
                for cell in result["tab"]:
                    old = cell["prior"]
                    if old and old["kind"] == "stack" and old["item"] != cell["item"]:
                        yield (
                            at,
                            dict(
                                source="tab",
                                paired=True,
                                item=old["item"],
                                value=None,
                                origin=cell["slot"],
                            ),
                        )
            except INVALID:
                history.reset()


def _series(ring, paired, lo, hi):
    """One chain per item and wallet interval. Never splice or sum sources."""
    if not paired:
        return ring
    if not ring:
        return paired

    # Repeated samples are not separate deposits. Prefer the durable series
    # if it includes the same transitions. Preserve ring-only evidence for
    # older traces or an incomplete optional extension.
    def steps(ticks):
        return {
            t: x
            for t, x in ticks.items()
            if lo < t <= hi
            and (not x or not isinstance(x[3], list) or len(x[3]) != 3 or x[2] != x[3][1])
        }

    a, b = steps(ring), steps(paired)
    for t in ring.keys() & paired.keys():
        if not lo < t <= hi:
            continue
        x, y = ring[t], paired[t]
        if not x or not y or x[1:3] != y[1:3] or (x[3] and y[3] and x[3] != y[3]):
            return {}
    if any(x is None for x in b.values()) or any(x is None for x in a.values()):
        return {}
    if a.keys() <= paired.keys() and all(paired[t][3] for t in a if a[t][3]):
        return paired
    if all(t in ring or not x[3] for t, x in b.items()):
        return ring
    return {}  # disjoint positive changes require a continuous observer


def _match(name, options, ticks, seen, lo, hi, opening, barriers, *, closing):
    """Reserve each excursion and tab step once within one item comparison."""
    previous = opening
    scope = None
    parts = []
    waiting = []
    boundary = lo
    debt = 0
    for at, stamp in sorted(ticks.items()):
        if at <= lo:
            if stamp:
                scope = stamp[:2]
            continue
        if at > hi:
            break
        if stamp is None or scope is not None and stamp[:2] != scope:
            return []
        scope = stamp[:2]
        _, _, value, prior = stamp
        if closing is not None and value > closing:
            return []  # a later net receipt cannot absorb the observed tab path
        if previous == value:
            if prior is not None and prior != [name, previous, None]:
                return []  # a missing intervening step, possibly a reversal
            continue
        change = value - previous
        linked = prior == [name, previous, None]
        previous = value
        if not linked:
            return []
        if change < 0:
            # The tab alone cannot tell spending from a withdrawal. Require
            # fresh evidence after any possible return of that principal.
            if closing is not None:
                return []
            debt -= change
            boundary, waiting, parts = at, [], []
            continue
        if debt:
            debt = max(0, debt - change)
            boundary, waiting = at, []
            continue
        if bisect_right(barriers, boundary) != bisect_right(barriers, at):
            # Only evidence gathered after the last competing source can
            # explain this increase. The tab baseline still has to agree.
            last = barriers[bisect_right(barriers, at) - 1]
            boundary, waiting = last, []
        available = [x for x in options if boundary < x.entry <= x.at < at]
        if waiting and any(x.at >= waiting[0][0] for x in available):
            boundary = waiting[-1][0]
            waiting = []
            available = [x for x in available if x.entry > boundary]
        if not available:
            boundary, waiting = at, []
            continue
        waiting.append((at, change))
        # Require ALL still-possible stacks. A matching subset can conceal
        # a carry, a partial deposit or an equally plausible earlier map.
        if sum(x.units for x in available) != sum(n for _, n in waiting):
            continue
        # Never reuse a vacancy to turn the same carried stack into two trips.
        if any(current.vacancy <= prior.at for prior, current in zip(available, available[1:])):
            continue
        if len(waiting) > 1 and len({(x.area, x.seed) for x in available}) != 1:
            continue
        # A known earlier holding, including one first seen in a hub, has
        # priority over a later apparent pickup. Don't choose the last map.
        before = bisect_right(seen, boundary)
        if before < len(seen) and seen[before] < available[0].entry:
            boundary, waiting = at, []
            continue
        parts.extend(x.part(at) for x in available)
        boundary, waiting = at, []
    return parts


def _windows(name, anchors, end):
    start = balance = None
    last = None
    repeated = {at for at, count in Counter(a[0] for a in anchors).items() if count > 1}
    for at, wallet, bag, scope in anchors:
        if at in repeated or last is not None and at < last:
            start = balance = None
            continue
        last = at
        if at > end:
            break
        if not covered({name}, scope):
            if scope and any(
                name in scope.get(k, ()) for k in ("held", "overlap", "manual", "deferred")
            ):
                start = balance = None
            continue
        after = wallet.get(name, 0) if wallet is not None else balance
        if (
            start is not None
            and at > start
            and after is not None
            and bag is not None
            and not bag.get(name)
        ):
            yield start, at, balance, after
        balance = after
        start = at if after is not None and bag is not None and not bag.get(name) else None
    if start is not None and start < end:
        yield start, end, balance, None


def project(states, rows, anchors, samples, prices):
    """Return detached financial annotations and *separate* unbooked parts.

    Never mutate movements. A covered check ends a candidate even if the
    wallet is unchanged. A new projection supersedes the previous one.
    """
    pending = []
    if not anchors or not states:
        return rows, pending
    starts = [s["a"] for s in states]
    tabs = _tab(samples, states, starts)
    paired = _tab(_paired(states, starts), states, starts)
    if not tabs and not paired:
        return rows, pending
    stacks, seen = _signals(states, starts)
    end = states[-1]["b"]
    barriers = [
        s["a"]
        for i, s in enumerate(states)
        if (
            s.get("panel") in TRADE
            or s.get("login")
            or s.get("unreliable")
            or s["focus"] == "unobserved"
            or (i and states[i - 1]["b"] < s["a"])
        )
    ]
    logins = [s["a"] for s in states if s.get("login")]
    groups = defaultdict(list)
    output = list(rows)
    for i, m in enumerate(rows):
        groups[m["item"]].append((i, m))
    for name in sorted((tabs.keys() | paired.keys()) & stacks.keys()):
        for lo, hi, old, new in _windows(name, anchors, end):
            if bisect_right(logins, lo) != bisect_right(logins, hi):
                continue
            group = [(i, m) for i, m in groups[name] if lo < (m["confirmed"] or m["t"]) <= hi]
            if new is None:
                if group:
                    continue  # including the wallet's own provisional estimate
            elif new <= old or len(group) != 1:
                continue
            else:
                i, m = group[0]
                if (
                    m.get("area")
                    or m.get("allocation")
                    or m.get("non_field")
                    or m["delta"] != new - old
                    or m["seen"] != "Wallet check"
                    or m["confirmed"] != hi
                    or m["t"] != hi
                ):
                    continue
            parts = _match(
                name,
                stacks[name],
                _series(tabs[name], paired[name], lo, hi),
                seen[name],
                lo,
                hi,
                old,
                barriers,
                closing=new,
            )
            if not parts:
                continue
            if new is None:
                rate = prices.get(name)
                if type(rate) not in (int, float) or not isfinite(rate) or rate <= 0:
                    rate = None
                for p in parts:
                    pending.append(
                        dict(
                            p,
                            provisional=True,
                            inferred=True,
                            confirmed=None,
                            t=p["observed_at"],
                            item=name,
                            delta=p["units"],
                            div=None if rate is None else rate * p["units"],
                        )
                    )
                continue
            left = new - old - sum(p["units"] for p in parts)
            if left < 0:
                continue
            places = {p["area"]: p["scene"] for p in parts}
            if left:
                parts.append(
                    dict(
                        area=None,
                        scene="Unassigned",
                        basis="Unresolved residual",
                        observed_at=hi,
                        units=left,
                    )
                )
            output[i] = dict(
                m,
                inferred=True,
                allocation=parts,
                observed_at=parts[0]["observed_at"],
                area=next(iter(places)) if not left and len(places) == 1 else None,
                scene=" / ".join(places.values()),
                basis="Item and tab reconciliation",
            )
    return output, pending
