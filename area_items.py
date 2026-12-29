"""Reversible map estimates. Nothing here books a wallet movement.

Use item-level bag and tab state. A single vacant slot cannot establish
inventory-wide absence. A covered balance can independently bound a gain.
Rebuild from the current prefix so a receipt can replace or cancel estimates.
"""
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from math import isfinite
import json

import area_probe
from currency_status import CurrencyFeed
from area_evidence import bag_units, comparison_blocked
from inventory_value import _capture_time, covered
from stash_coverage import dedicated_page


MAX_DELIVERY_SECONDS = 1.5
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
    units: int | None
    field: int
    interrupted: bool
    vacancy: float | None
    repeated: bool
    on_tab: bool
    slot: int
    digit_hold: bool = False
    competing_until: float | None = None
    carry_reset: float | None = None
    episode_start: float | None = None

    def part(self, tab):
        source = (
            "Field stack"
            if self.field == self.units
            else "Stack grew by return"
            if self.field
            else "First return"
        )
        if self.digit_hold:
            source = "Repeated item identity, quantity from linked deposit"
        if self.interrupted and self.field:
            source = "Field portion before interrupted return"
        return dict(
            area=self.area,
            scene=self.scene,
            units=self.field if self.interrupted and self.field else self.units,
            observed_at=self.at,
            tab_at=tab,
            basis=("First stash view" if self.on_tab else source)
            + (" and tab change" if tab is not None else " and wallet change"),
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
        guarded_tab = (
            stream == "inventory_v1"
            and row.get("panel") == "currency"
            and row.get("guard") == "Reading"
            and row.get("cursor") is False
            and row.get("panel_at_receipt") in (None, "stash")
            and states[j].get("panel") == "stash"
            and states[j]["kind"] in HOME
            and row.get("area") in (None, states[j]["code"])
            and row.get("seed") in (None, states[j].get("seed"))
        )
        if (
            not 0 <= row["receipt"] - at <= MAX_DELIVERY_SECONDS
            or row["receipt"] > states[-1]["b"]
            or row.get("warning")
            or not guarded_tab
            and (
                row.get("held")
                or not row["area"]
                or not row["seed"]
                or row["area"] != states[j]["code"]
                or row["seed"] != states[j].get("seed")
            )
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
    # A paired bag is a snapshot of holdings, never a withdrawal or pickup by itself.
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
    """Index field segments, first returns and the first paired stash.

    Count an excursion to a different instance as a competing source even
    when it has no observations. A returning parent keeps earlier evidence.
    """
    groups = []
    for i, s in enumerate(states):
        key = s["code"], s.get("seed"), s["kind"]
        if not groups or groups[-1][0] != key or s.get("entry"):
            groups.append((key, i))
    visits, nested, stash = {}, {}, {}
    for n, ((code, seed, kind), first) in enumerate(groups[:-1]):
        (_, _, home), last = groups[n + 1]
        if kind != "map" or not code or not seed or home not in HOME:
            continue
        bound = groups[n + 2][1] if n + 2 < len(groups) else len(states)
        opened = interrupted = False
        if n and groups[n - 1][0][2] not in HOME and groups[n - 1][0][0]:
            nested[first] = states[first]["a"]
            if n >= 2 and groups[n - 2][0] == (code, seed, kind):
                # Credit what's already visible before a side trip, once.
                for i in range(groups[n - 2][1], groups[n - 1][1]):
                    u = states[i]
                    if u.get("panel") or u.get("login") or u.get("unreliable"):
                        break
                    visits[i] = first, last, False
        for i in range(first, bound):
            s = states[i]
            if s.get("login") or s.get("unreliable"):
                break
            if s.get("panel"):
                if s["panel"] == "stash" and i >= last and not interrupted:
                    # Only the first contiguous stash, before a vendor or
                    # other interaction. Its cells need independent support.
                    for k in range(i, bound):
                        if states[k].get("panel") != "stash" or states[k]["focus"] != "foreground":
                            break
                        stash[k] = first, last, False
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
    return visits, nested, stash


def _signals(states, starts, exposure=None, tab_masks=None, *, frames=None, inventories=None):
    visits, nested, stash = _trips(states)
    empty, groups, seen = {}, defaultdict(list), defaultdict(list)
    cleared = {}
    occupied = defaultdict(list)
    first_tab = set()
    digit_names = defaultdict(set)
    other_hold = set()
    tab_opened = {}
    source_start = {}
    labels = {s["code"]: s["scene"] for s in states if s["scene"]}
    epoch = 0
    if frames is None:
        frames = _frames(states, starts)
    for at, j, mask, points, currency in frames:
        if currency and tab_masks is not None and tab_masks.setdefault(at, mask) != mask:
            tab_masks[at] = ""  # simultaneous conflict cannot confirm a vacancy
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
        if currency and (context := stash.get(j) or visits.get(j)):
            tab_opened.setdefault(context[0], at)
        for slot, item, count in points:
            seen[item].append(at)
            if exposure is not None:
                # Duplicate feeds at one instant do not add inventory.
                values = exposure[item].setdefault(at, {})
                if values.setdefault(slot, count) != count:
                    values[slot] = None
            origin = (stash.get(j) or visits.get(j)) if currency else visits.get(j)
            if origin:
                first, last, interrupted = origin
                key = item, first, last
                if currency:
                    if j < last or tab_opened[first] != at or groups.get(key):
                        continue
                    first_tab.add(key)
                if j < first:
                    source_start[key] = min(starts[j], source_start.get(key, starts[first]))
                if count:
                    occupied[first, slot].append((at, item))
                group = groups[item, first, last]
                # A background segment cannot increase a known field
                # amount. Retain an otherwise clean return for a later
                # independent comparison of covered endpoints.
                if (
                    interrupted
                    and any(v[3] for v in group)
                    and not any(v[3] and v[1] == slot and v[2] for v in group)
                ):
                    continue
                if not count and mask and mask[slot] == "q" and not currency:
                    digit_names[key].add(at)
                elif not count:
                    other_hold.add(key)
                group.append((at, slot, count, j < last, empty.get(slot)))
    # A complete inventory may supply counter-evidence. Missing or partial
    # grids cannot. Keep observed currency-panel stacks solely as carry clues.
    full = defaultdict(list)
    if inventories is None:
        inventories = []
    for j, s in enumerate(states):
        if not s.get("bag"):
            continue
        try:
            bag = json.loads(s["bag"])
            counts = bag["counts"]
            if not isinstance(counts, dict) or any(not _int(n) or n < 0 for n in counts.values()):
                continue
            if s["focus"] == "foreground" and not s.get("unreliable") and not s.get("login"):
                inventories.append((s["a"], counts))
            for name, n in counts.items():
                if n:
                    seen[name].append(s["a"])
                    if exposure is not None:
                        exposure[name].setdefault(s["a"], {None: n})
            if j in visits and bag.get("stash") is False:
                full[visits[j][0]].append((s["a"], counts))
        except INVALID:
            continue
    for times in seen.values():
        times.sort()
    # An unobserved map is still a possible source. Remember the end
    # of the last *different* instance, including across portal returns.
    predecessor, episodes = {}, {}
    previous = competitor = episode = None
    for i, s in enumerate(states):
        if (
            s.get("panel")
            or s.get("login")
            or s.get("unreliable")
            or (s["kind"] != "map" and s.get("code"))
        ):
            episode = None
        # A stack seen repeatedly after leaving an economic panel could
        # already have been acquired there. As with a competing map, a new
        # cell, an independent bag absence or a settled step can separate it.
        if s.get("panel") in TRADE:
            competitor = s["b"]
        if s["kind"] != "map":
            continue
        key = (s["code"], s.get("seed"))
        if previous and key != previous[0]:
            competitor = max(previous[1], competitor) if competitor is not None else previous[1]
        if not episode or episode[0] != key:
            episode = key, s["a"]
        episodes[i] = episode[1]
        predecessor[i] = competitor
        previous = key, s["b"]
    stacks = defaultdict(list)
    for (name, first, last), hits in groups.items():
        # Different openings can confirm possession. They aren't separate
        # gains. A move, decrease, conflicting count or concurrent split
        # cannot supply this path's single-stack amount.
        valid = [(a, slot, n, field, vacancy) for a, slot, n, field, vacancy in hits if n]
        digit_hold = not valid and len(digit_names[name, first, last]) >= 2
        if digit_hold and (name, first, last) not in other_hold:
            valid = hits
        if not valid or len({p[1] for p in valid}) != 1:
            continue
        if not digit_hold and any(
            x[2] > y[2] or x[0] == y[0] and x[2] != y[2] for x, y in zip(valid, valid[1:])
        ):
            continue
        peak = valid[-1][2]
        at, slot, _, _, vacancy = next(x for x in valid if x[2] == peak)
        # A later explicit vacancy or replacement before reaching the tab
        # breaks this path even if the rest of that grid is unreadable.
        if cleared.get((first, slot), float("-inf")) >= at or any(
            t >= at and other != name for t, other in occupied[first, slot]
        ):
            continue
        if vacancy is not None and vacancy >= valid[0][0]:
            continue
        # An item first found on returning from a nested encounter
        # could belong to either visit. A subsequent empty → stack or
        # quantity that was already present before leaving is independent.
        if digit_hold and (vacancy is None or first in nested):
            continue
        if first in nested and (vacancy is None or vacancy < nested[first]):
            prior = [n for a, _, n, *_ in valid if a < nested[first]]
            resumed = [n for a, _, n, *_ in valid if a >= nested[first]]
            if not prior or not resumed or max(prior) != resumed[0]:
                continue
        # A temporary same-slot quantity hold is superseded by a fresh
        # matching read. A different slot or a final hold is still open.
        last_clear = valid[-1][0]
        if not digit_hold and any(
            not n and (a >= last_clear or pos != slot) for a, pos, n, *_ in hits
        ):
            continue
        if any(t >= at and counts.get(name, 0) != peak for t, counts in full[first]):
            continue
        s = states[first]
        field = max((n for _, _, n, inside, _ in valid if inside and n), default=0)
        broken = any(
            states[k]["focus"] != "foreground" for k in range(last, bisect_right(starts, at))
        )
        if broken and field:
            at = next(x[0] for x in valid if x[2] == field and x[3])
        competing = predecessor.get(first)
        if competing is not None:
            # A new field cell plus a matching deposit can distinguish the
            # later visit. A stack first seen at home needs a real boundary.
            if (
                vacancy is not None and vacancy >= competing and (field or vacancy >= starts[first])
            ) or any(competing <= t < at and not counts.get(name) for t, counts in inventories):
                competing = None
        stacks[name].append(
            Stack(
                source_start.get((name, first, last), s["a"]),
                s["code"],
                s["seed"],
                labels.get(s["code"], s["code"]),
                at,
                peak,
                field,
                broken,
                vacancy,
                len({a for a, _, n, *_ in valid if n == peak}) > 1,
                (name, first, last) in first_tab,
                slot,
                digit_hold,
                competing,
                next(
                    (
                        t
                        for t, counts in reversed(inventories)
                        if t < starts[first] and not counts.get(name)
                    ),
                    None,
                ),
                episodes[first],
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
                and isinstance(x.get("reader"), str)
                and x["reader"]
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
                    or not 0 <= row["receipt"] - at <= MAX_DELIVERY_SECONDS
                    or row["receipt"] > states[-1]["b"]
                    or row.get("warning")
                    or row["panel"] != "currency"
                    or row["guard"] != "Reading"
                    or row["cursor"] is not False
                    or not states[j].get("seed")
                    or not states[j].get("code")
                    or row.get("area") not in (None, states[j]["code"])
                    or row.get("seed") not in (None, states[j]["seed"])
                    or row.get("panel_at_receipt") not in (None, "stash")
                    or any(
                        u["focus"] != "foreground"
                        or u.get("unreliable")
                        or u.get("login")
                        or u["kind"] not in HOME
                        or u.get("panel") not in (None, "stash")
                        or u.get("seed") != states[j]["seed"]
                        or u["code"] != states[j]["code"]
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
                # A missing recorder bracket precludes a continuous link,
                # not an independent stock level on an identified tab.
                # Require actual stash context for such detached samples.
                if not row.get("area") or not row.get("seed"):
                    if states[j].get("panel") == "stash":
                        for cell in result["tab"]:
                            if cell["kind"] == "stack" and cell["item"] not in held:
                                yield (
                                    at,
                                    dict(
                                        source="tab",
                                        paired=True,
                                        origin=cell["slot"],
                                        item=cell["item"],
                                        value=cell["count"],
                                        icon_score=cell["score"],
                                        reader="inventory_v1/" + row["id"].split("/")[0],
                                        previous=None,
                                    ),
                                )
                    history.reset()
                    continue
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


def _series(ring, paired, lo, hi, opening=None):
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
    # Prefer a complete native chain. A diagnostic link can arrive *after*
    # the durable series has already seen that level. Do not graft it onto
    # a repeated level as though another change took place.
    if a.keys() <= paired.keys() and opening is not None:
        first = a[min(a)]
        prefix = [x[2] for t, x in sorted(paired.items()) if lo < t < min(a)]
        if (isinstance(first[3], list) and len(first[3]) == 3 and first[3][2] is None
                and prefix and first[3][1] == prefix[-1] != opening):
            # The buffer starts late. The durable series independently
            # proves the missing levels. Keep its full chronology. Only
            # attach corroborating links at actual observed changes.
            previous = opening
            result = dict(paired)
            for at, stamp in sorted(b.items()):
                link = a[at][3] if at in a else None
                if link and not stamp[3] and previous != stamp[2]:
                    result[at] = (*stamp[:3], link)
                previous = stamp[2]
            return result
    if all(t in ring or not x[3] for t, x in b.items()):
        return ring
    return {}  # disjoint positive changes require a continuous observer


def _match(name, options, ticks, seen, lo, hi, opening, barriers, *, closing, exposure, tab_masks=None):
    """Reserve each excursion and tab step once within one item comparison."""
    previous = opening
    scope = None
    parts = []
    waiting = []
    boundary = settled = lo
    unlocated_at = None
    debt = 0
    for at, stamp in sorted(ticks.items()):
        if at <= lo:
            # A covered wallet starts a new comparison. Never let a stale
            # reader ID before that boundary veto a linked opening step.
            continue
        if at > hi:
            break
        if stamp is None:
            return []
        _, slot, value, prior = stamp
        if scope is not None and (slot != scope[1] or scope[0] != stamp[0] and value != previous):
            return []  # a move between slots is not a gain
        scope = stamp[:2]
        if previous == value:
            if prior is not None and (not isinstance(prior, list) or prior[:2] != [name, previous]):
                return []  # a missing intervening step, possibly a reversal
            continue
        change = value - previous
        linked = prior == [name, previous, None]
        previous = value
        # Guarded positive levels can support an endpoint difference.
        # A missing predecessor does not assert a continuous poll link.
        if not linked and (
            prior is not None or closing is None and not stamp[0].startswith("inventory_v1/")
        ):
            return []
        if change < 0:
            # The tab alone cannot tell spending from a withdrawal. Require
            # fresh evidence after any possible return of that principal.
            if closing is not None:
                # A later, independently observed outflow can offset loot.
                # No matching rise after a withdrawal is accepted as income.
                if not linked or not parts:
                    return []
                debt -= change
                boundary, waiting = at, []
                continue
            debt -= change
            boundary, waiting, parts = at, [], []
            continue
        if debt:
            if closing is not None:
                return []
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
            # A separate positive deposit can discharge a previously seen
            # stack without explaining where that earlier stack came from.
            pos = bisect_right(seen, at) - 1
            if pos < 0 or seen[pos] <= settled:
                settled = at
            else:
                held = exposure.get(seen[pos], {}).values()
                if held and all(held) and sum(held) == change:
                    settled = at
            boundary, waiting = at, []
            continue
        if available[0].competing_until is not None and available[0].competing_until > settled:
            # An ambiguous return can end custody of that stack without
            # locating its origin. Require the exact slot to clear on the
            # same paired frame as the matching rise. Never allocate it.
            prior_stack = available[0]
            mask = tab_masks.get(at, "") if tab_masks else ""
            pos = bisect_right(seen, at) - 1
            if (len(available) == 1 and not waiting and prior_stack.repeated
                    and not (prior_stack.on_tab or prior_stack.interrupted or prior_stack.digit_hold)
                    and prior_stack.units == change and mask[prior_stack.slot:prior_stack.slot + 1] == "."
                    and pos >= 0 and prior_stack.at <= seen[pos] < at
                    and exposure.get(seen[pos]) == {prior_stack.slot: change}):
                boundary = settled = unlocated_at = at
            continue
        waiting.append((at, change))
        # Require ALL still-possible stacks. A matching subset can conceal
        # a carry, a partial deposit or an equally plausible earlier map.
        if any(x.digit_hold for x in available):
            # A quantity hold is never a unit. Only a single, independently
            # linked unit step, later reconciled by the wallet, can size it.
            if (
                len(available) != 1
                or len(waiting) != 1
                or not linked
                or change != 1
                or closing is None
            ):
                continue
            available = [replace(available[0], units=change)]
        if sum(x.units for x in available) != sum(n for _, n in waiting):
            continue
        if any(x.vacancy is None and not x.repeated for x in available):
            continue
        # Never reuse a vacancy to turn the same carried stack into two trips.
        if any(
            current.vacancy is None or current.vacancy <= prior.at
            for prior, current in zip(available, available[1:])
        ):
            continue
        if len(waiting) > 1 and len({(x.area, x.seed) for x in available}) != 1:
            continue
        # A known earlier holding, including one first seen in a hub, has
        # priority over a later apparent pickup. Don't choose the last map.
        first = available[0]
        before = bisect_right(seen, max(settled, first.carry_reset or settled))
        # A repeated field reading in the same uninterrupted instance can
        # confirm possession after a telemetry gap. Never time a drop in it.
        origin = first.episode_start if first.field and first.repeated else first.entry
        if before < len(seen) and seen[before] < min(first.entry, origin or first.entry):
            boundary, waiting = at, []
            continue
        # A return first seen after a focus change may still explain a
        # deposit. Reserve its step even when origin is not yet defensible.
        # This prevents the next independent map from inheriting its veto.
        if any(x.interrupted and not x.field for x in available) and (
            closing is None
            or not linked
            or len(available) != 1
            or not first.repeated
            or first.vacancy is None
            or len(waiting) != 1
        ):
            settled = boundary = at
            waiting = []
            continue
        for x in available:
            if unlocated_at is not None and not (
                x.vacancy is not None and x.vacancy >= x.entry
                or x.carry_reset is not None and x.carry_reset > unlocated_at
            ):
                continue  # a vacancy before the ambiguous deposit cannot start the next stack
            parts.append(x.part(at))
        settled = at
        boundary, waiting = at, []
    if closing is not None:
        attributed = sum(p["units"] for p in parts)
        if debt:
            # Only a fully explained sequence, with independently linked
            # debits and a real closing balance. Never backsolve spending.
            if previous != closing or opening + attributed - debt != closing or closing == opening:
                return []
            for p in parts:
                p["outflow"] = debt
        elif previous > closing:
            return []
    return parts


def _visible(name, scope, since, at):
    """Wallet supplies positive sightings, never an implied bag zero or a split."""
    try:
        t = scope["visible_at"]
        surfaces = scope["visible"]
        stash, bag = surfaces["stash"][name], surfaces["bag"].get(name)
        if (not scope.get("invalid") and type(t) in (float, int) and since < t <= at
                and _int(stash) and stash > 0
                and (bag is None or _int(bag) and bag > 0)):
            return t, stash, bag
    except INVALID:
        return None


def _carried_deferral(name, anchor, opening, last_hold):
    """An unrelated page may echo the original hold without retrying it.

    Keep only the already witnessed tab path. This is neither a new sighting
    nor permission to use a held total for an ordinary wallet comparison.
    """
    at, _, bag, scope = anchor
    try:
        page = scope["panel"]
        if (page not in ("ritual", "essence", "runes") or scope.get("invalid")
                or name not in scope["deferred"] or page == dedicated_page(name, scope=scope)
                or bag is None or bag.get(name)
                or any(name in scope.get(k, ()) for k in (
                    "held", "overlap", "manual", "corrections", "bag_aliases",
                    "portable", "confirmed", "scoped_bag", "paired_items"))):
            return False
        view = scope["views"][page]
        return (_capture_time(scope["unresolved"][name]) == opening
                and last_hold < _capture_time(view["at"]) <= at
                and not any(name in view.get(k, ()) for k in ("bag", "stacks", "unknown"))
                and not any(name in values for values in scope.get("visible", {}).values()))
    except INVALID:
        return False


def _windows(name, anchors, end):
    """Only a split can start a comparison. Held visits require the tab path."""
    holds = []
    start = balance = carried = opening = None
    last = None
    repeated = {at for at, count in Counter(a[0] for a in anchors).items() if count > 1}
    for anchor in anchors:
        at, wallet, _, scope = anchor
        if at in repeated or last is not None and at < last:
            start = balance = carried = None
            holds = []
            continue
        last = at
        if at > end:
            break
        if comparison_blocked(scope, name):
            if (start is not None and not carried
                    and (wallet is None or wallet.get(name) == balance)):
                # A repeated page can arrive as an unchanged checkpoint
                # without a wallet row. It still cannot start a comparison.
                if (holds and type(opening) in (int, float) and opening <= start
                        and _carried_deferral(name, anchor, opening, holds[-1][0])):
                    continue
                if wallet is not None:
                    visit = _visible(name, scope, holds[-1][0] if holds else start, at)
                    if visit:
                        holds.append(visit)
                        continue
            holds = []
            start = balance = carried = None
            continue
        remaining = bag_units(anchor, name)
        if remaining is None and not covered({name}, scope):
            continue
        # An unchanged bag cannot lend a total across a withheld comparison.
        after = wallet.get(name, 0) if wallet is not None else balance
        if wallet is None and holds:
            after = None
        elif wallet is None and after is None and scope:
            after = scope.get("rechecked", {}).get(name)
        if start is not None and at > start and after is not None and remaining is not None:
            yield start, at, balance, after, carried, remaining, holds
        holds = []
        balance, carried = after, remaining
        start = at if after is not None and carried is not None else None
        opening = (scope or {}).get("visible_at")
        if scope and scope.get("panel") == "currency" and opening is None:
            try:
                opening = _capture_time(scope["views"]["currency"]["at"])
            except INVALID:
                pass
    if start is not None and start < end:
        yield start, end, balance, None, carried, None, holds


def _panel_change(s, name, stack, departure, until, carried, as_of, *, ceiling=None):
    """Panel frames cannot locate a pickup, but can disprove retention."""
    for stream in ("inventory_v1", "inventory_probe_v1", "bag_cells"):
        for row in s.get(stream, ()):
            try:
                at = area_probe._utc(row)
                if not departure <= at <= until or row.get("held") or row.get("warning"):
                    continue
                expected = carried if at < stack.at else stack.units
                if stream == "bag_cells":
                    if not 0 <= s["a"] - at <= CurrencyFeed.CELL_TTL:
                        continue
                    cells = _cells(row)
                else:
                    if (not at <= row["receipt"] <= as_of or row["receipt"] - at > MAX_DELIVERY_SECONDS
                            or row.get("area") != s["code"] or row.get("seed") != s.get("seed")):
                        continue
                    counts = area_probe._counts(row)
                    if expected and row["mask"][stack.slot] == ".":
                        return True
                    cells = ((slot, item, counts[item]) for slot, item, *_ in row["items"])
                for slot, item, units in cells:
                    if ceiling is not None and item == name and units:
                        # Later receipts can add stacks. Only the original
                        # cell witnesses retention of the field quantity.
                        if units > ceiling or (slot == stack.slot and units < expected):
                            return True
                        continue
                    if units and ((item == name and (units != expected or slot != stack.slot))
                                  or (expected and slot == stack.slot and item != name)):
                        return True
            except INVALID:
                continue
    return False


def _retained_growth(name, options, states, starts, lo, hi, carried, remaining, frames, inventories):
    """A stack still carried at settlement can isolate one leg of a longer check.

    Compare like-for-like splits, never allocate the whole pooled increase
    from a sighting. Require an independent pre-trip observation and retain
    only a single transition in the same cell. Earlier visits at the old
    count and later visits at the new count aren't competing acquisitions.
    """
    x = next((s for s in options if lo < s.entry <= s.at < hi and s.units == remaining), None)
    if not x or not x.repeated or x.digit_hold or x.on_tab or x.interrupted:
        return None
    departure = paired_at = None
    # A cursor can obscure a known stack. A verified vacancy, replacement,
    # other stack or different amount breaks this particular explanation.
    for j in range(bisect_right(frames, (lo, len(states))), len(frames)):
        at, index, mask, items, currency = frames[j]
        if at > hi:
            break
        if mask and mask[x.slot] == "." and (at >= x.at or departure is not None):
            return None
        for slot, item, units in items:
            if item == name:
                if slot != x.slot or units is not None and units != (carried if at < x.at else remaining):
                    return None
                if units and at < x.entry:
                    departure = at
                elif units and at > x.at and currency and states[index].get("panel") == "stash":
                    paired_at = at
            elif slot == x.slot and units and (at >= x.at or departure is not None):
                return None
    if not carried:
        departure = x.carry_reset
        if departure is None or x.vacancy is None or x.vacancy < departure:
            return None
    if departure is None or not lo < departure < x.entry or paired_at is None:
        return None
    for j in range(bisect_left(inventories, (departure,)), len(inventories)):
        t, counts = inventories[j]
        if t > hi:
            break
        if counts.get(name, 0) != (carried if t < x.at else remaining):
            return None
    origin = (x.area, x.seed)
    entered = False
    for i in range(bisect_right(starts, departure) - 1, bisect_right(starts, hi)):
        s = states[i]
        if (s.get("login") or s.get("unreliable")
                or departure < s["a"] and states[i - 1]["b"] != s["a"]):
            return None
        if s["focus"] == "unobserved":
            # Same-instance resumption before an in-map sighting. A return
            # sighting alone cannot localize a gain across an unknown gap.
            if not (entered and x.field == remaining and s["b"] <= x.at
                    and i + 1 < len(states)
                    and not s.get("code") and not s.get("panel")
                    and all((q["code"], q.get("seed")) == origin for q in (states[i - 1], states[i + 1]))):
                return None
            continue
        panel = s.get("panel")
        if panel and _panel_change(s, name, x, departure, hi, carried, states[-1]["b"]):
            return None
        counts = s.get("bag_items")
        count = counts.get(name) if isinstance(counts, dict) else None
        if count and count != (carried if s["b"] <= x.at else remaining):
            return None
        if s["a"] <= x.at:
            if panel in TRADE or panel == "vendor" and s["a"] > departure:
                return None
            if s["kind"] not in HOME:
                if (s["code"], s.get("seed")) != origin:
                    return None
                entered = True
            elif entered and panel == "stash":
                return None
        elif panel in TRADE:
            # A price search or exchange after observing the rise needs
            # positive continuity afterwards. Never bridge actual processing.
            if panel not in ("market", "exchange") or s["b"] > paired_at:
                return None
    return x if entered else None


def _return_panels(states, begin, stop, x, entry, departure):
    """Bound the field sighting and the first storage visit to one trip."""
    origin = (x.area, x.seed)
    returned = stash = after_store = None
    exchange = None
    last_trade = departure
    gap = None
    for i in range(begin, stop):
        s = states[i]
        panel = s.get("panel")
        if (s.get("login") or s.get("unreliable")
                or i > begin and states[i - 1]["b"] != s["a"]):
            return None
        if stash and panel != "stash" and after_store is None:
            after_store = s["a"]
        if s["focus"] == "unobserved":
            # A gap bracketed by the same instance before a positive
            # sighting, or the same hub after storage, cannot add units.
            if (i == begin or s["a"] < entry or panel or s.get("code") or i + 1 == stop
                    or s["b"] > x.at and not stash):
                return None
            if gap is None:
                gap = states[i - 1]
            continue
        if gap is not None:
            if not gap.get("seed") or any(gap.get(k) != s.get(k) for k in ("code", "seed")):
                return None
            gap = None
        if s["kind"] not in HOME:
            if returned or panel or (s["code"], s.get("seed")) != origin:
                return None
        elif s["a"] <= x.at:
            if panel or s["a"] >= entry:
                return None
        else:
            returned = returned or s["a"]
            if panel == "stash":
                stash = stash or s["a"]
            if panel in TRADE:
                if panel not in ("exchange", "market") or (stash and panel == "exchange"):
                    return None
                if not stash:
                    last_trade = s["b"]
                    if panel == "exchange":
                        exchange = exchange or s["a"]
    if stash is not None:
        return returned, exchange, last_trade, stash, after_store
    return None


def _field_portion(name, options, states, starts, frames, inventories, lo, hi, old, new,
                   carried, remaining, ring, paired):
    """Locate a witnessed increase before subsequent business at home.

    A later payout or conversion can enlarge the receipt. It cannot locate
    its excess on the map. Require independent before/after bag observations
    and a matching transfer or retention. Never infer either wallet endpoint.
    """
    candidates = [x for x in options if lo < x.at < hi and x.field]
    if len(candidates) != 1:
        return []
    x = candidates[0]
    if not x.repeated or x.field != x.units or not x.seed or x.interrupted:
        return []
    entry = x.episode_start or x.entry
    first = bisect_left(inventories, (entry,))
    if not first:
        return []
    departure, bag = inventories[first - 1]
    base = bag.get(name, 0)
    gain = x.field - base
    begin = bisect_right(starts, departure) - 1
    stop = bisect_right(starts, hi)
    if (not lo < departure < entry or base > carried or not 0 < gain <= new - old
            or states[begin]["kind"] not in HOME):
        return []
    if base != carried:
        # A previously carried stack must already be accounted for in
        # storage. An empty bag alone could equally well reflect spending.
        if not any(lo < t <= departure and tick and tick[2] == old - base
                   for series in (ring, paired) for t, tick in series.items()):
            return []

    timing = _return_panels(states, begin, stop, x, entry, departure)
    if not timing:
        return []
    returned, exchange, last_trade, stash, after_store = timing
    # Follow only a nondecreasing bag into the first stash. A decrease
    # before that, or an increase after storage, breaks this explanation.
    peak = x.field
    witnessed = bracketed = cleared = False
    for j in range(first, len(inventories)):
        at, counts = inventories[j]
        if at > hi:
            break
        units = counts.get(name, 0)
        if at < x.at:
            if units != base:
                return []
        elif at < stash:
            if units < peak or units > base + new - old:
                return []
            if units != peak and (not exchange or at < exchange):
                return []
            peak = units
            if units == x.field and returned <= at and (not exchange or at <= exchange):
                witnessed = True
            if at >= last_trade and at >= returned:
                bracketed = True
        elif units != remaining:
            return []
        elif after_store is None or at <= after_store:
            cleared = True
    if remaining > peak or (after_store and not cleared):
        return []

    stored = replace(x, units=remaining)
    for i in range(begin, stop):
        s = states[i]
        counts = s.get("bag_items")
        qty = counts.get(name) if isinstance(counts, dict) else None
        if s["a"] >= stash:
            if after_store and s["a"] >= after_store:
                if qty and qty != remaining:
                    return []
                if s.get("panel") and _panel_change(
                        s, name, stored, after_store, hi, base, states[-1]["b"]):
                    return []
            continue
        if _int(qty) and qty and (qty > peak or s["a"] >= x.at and qty < x.field
                    or s["b"] <= x.at and qty != base):
            return []
        if s.get("panel") and _panel_change(
                s, name, x, departure, stash, base, states[-1]["b"],
                ceiling=peak if s["panel"] == "exchange" and peak > x.field else None):
            return []
    for j in range(bisect_left(frames, (departure,)), len(frames)):
        at, _, mask, items, _ = frames[j]
        if at > hi:
            break
        if at >= stash:
            if after_store and at >= after_store and any(
                    item == name and n and n != remaining for _, item, n in items):
                return []
            continue
        expected = base if at < x.at else x.field
        if expected and mask and mask[x.slot] == ".":
            return []
        for slot, item, units in items:
            # A clear original cell can also bracket an unrelated panel.
            # It cannot establish a larger pooled count or an empty bag.
            if slot == x.slot and item == name and units == x.field and at >= returned:
                if not exchange or at <= exchange:
                    witnessed = True
                if at >= last_trade and peak == x.field:
                    bracketed = True
            if slot == x.slot and expected and (item != name or units and units < expected):
                return []
            if item == name and units:
                if exchange and at >= exchange and peak > x.field:
                    if units > peak:
                        return []
                elif slot != x.slot or units != expected:
                    return []
    if not witnessed or not bracketed:
        return []
    parts = _consistent_return(name, x, ring, paired, lo, hi, old, new, carried, remaining,
                               deposited=carried - base)
    if parts:
        basis = ("Field increase before exchange, later bag growth excluded"
                 if peak > x.field else "Field increase before later hub activity")
        parts[0].update(units=gain, basis=basis)
    return parts


def _return_difference(
    name,
    options,
    seen,
    states,
    starts,
    lo,
    hi,
    old,
    new,
    carried,
    remaining,
    ring,
    paired,
):
    """Compare independent covered balances around one possible source.

    The first post-run inventory may be visible only beside the stash.
    A positive check alone cannot distinguish loot from a withdrawal.
    Require the change in held units as well, before any alternative source.
    """
    candidates = [x for x in options if lo < x.entry <= x.at < hi]
    if len(candidates) != 1:
        return []
    x = candidates[0]
    gain = new - old
    if (
        (x.interrupted and (x.field or not x.repeated))
        or x.units is None
        or x.units != carried + gain
        or remaining > x.units
        or not (x.repeated or x.on_tab or x.vacancy is not None)
    ):
        return []
    if carried and not x.repeated:
        return []
    if not carried and bisect_right(seen, max(lo, x.carry_reset or lo)) != bisect_right(
        seen, x.entry - 1e-6
    ):
        return []
    origin = (x.area, x.seed)
    entered = False
    for i in range(max(0, bisect_right(starts, lo) - 1), bisect_right(starts, hi)):
        s = states[i]
        if i and lo < s["a"] and states[i - 1]["b"] != s["a"]:
            return []
        if s.get("login") or s.get("unreliable") or s["focus"] == "unobserved":
            return []
        if s.get("panel") in TRADE or s.get("panel") == "vendor" and s["a"] <= x.at:
            return []
        if s["kind"] not in HOME:
            if (s["code"], s.get("seed")) != origin:
                return []
            entered = True
        if entered and s.get("panel") == "stash" and s["a"] < x.at and not x.on_tab:
            return []
    if not entered:
        return []
    return _consistent_return(name, x, ring, paired, lo, hi, old, new, carried, remaining)


def _consistent_return(name, x, ring, paired, lo, hi, old, new, carried, remaining, *, deposited=0):
    # Missing samples are allowed. A contrary same-item observation is
    # not. Either source can veto a transfer, prior withdrawal or return.
    for at in ring.keys() & paired.keys():
        if lo < at <= hi and (not ring[at] or not paired[at] or ring[at][1:3] != paired[at][1:3]):
            return []
    for series in (ring, paired):
        before = old - carried
        position = reader = None
        for at, tick in sorted(series.items()):
            if not lo < at <= hi:
                continue
            if tick is None:
                return []
            current, slot, value, prior = tick
            if position is not None and (slot != position or reader != current and before != value):
                return []
            position, reader = slot, current
            if value < before or value > new - remaining or (at <= x.at and value > old - carried + deposited):
                return []
            if prior is not None and prior not in ([name, before, None], [name, value, None]):
                return []
            before = value
    part = x.part(None)
    part.update(units=new - old, basis=("Growth above carried balance" if carried else part["basis"]))
    return [part]


def _reobserved(name, ring, paired, holds, stacks, lo, hi, opening):
    """An unavailable early poll need not erase a later fresh starting state.

    Require the original level on the paired tab after that gap, a matching
    held sighting, then an independently clear bag before the first trip.
    Keep every contrary number, location change and post-entry gap binding.
    """
    first = next((x for x in stacks if lo < x.entry < hi), None)
    if not first or not first.carry_reset or first.carry_reset <= lo:
        return lo
    gap = max((t for t, tick in ring.items() if lo < t < first.carry_reset and not tick), default=None)
    if gap is None:
        return lo
    for at, value, bag in holds:
        if value != opening or bag or at >= first.carry_reset:
            return lo
        if at <= gap:
            continue
        if not any(gap < t <= at and tick for t, tick in paired.items()):
            return lo
        slots = set()
        for source in (paired, ring):
            for t, tick in source.items():
                if not lo < t <= hi:
                    continue
                if not tick:
                    if source is paired or t in paired:
                        return lo
                    continue
                slots.add(tick[1])
                if t <= at and (tick[2] != opening or tick[3] not in (None, [name, opening, None])):
                    return lo
        return at if len(slots) == 1 else lo
    return lo


def _corroborated(ticks, holds, lo, hi, opening, closing):
    """The same stash stack must independently explain each visible subtotal.

    Keep the recorded tab chronology, including intervening changes. Never
    subtract two lower bounds or assume an unseen withdrawal was a sale.
    """
    previous = opening
    steps = []
    for at, tick in sorted(ticks.items()):
        if not lo < at <= hi:
            continue
        if not tick or tick[2] < previous:
            return False
        previous = tick[2]
        steps.append((at, previous))
    if closing is not None and previous > closing:
        return False
    i = 0
    for at, value, _ in holds:
        while i < len(steps) and steps[i][0] <= at:
            i += 1
        # The diagnostic stream can contain only changes. Its unchanged
        # prefix must agree with the opening, never an inferred zero.
        if (steps[i - 1][1] if i else opening) != value:
            return False
    return True


def _held_parts(parts, stacks, holds, closing, group, hi):
    """Reserve any timed wallet portions before projecting a residual.

    A field/first-return observation plus a matching tab rise supplies the
    origin. A hold alone cannot corroborate a pickup. Require a fresh item
    baseline after a known carry, even when another slot was vacant.
    """
    evidence = {x.at: x for x in stacks}
    supported = []
    for part in parts:
        x = evidence[part["observed_at"]]
        if (x.digit_hold or x.on_tab or not x.repeated or x.vacancy is None
                or x.interrupted and not x.field or closing is None and part["tab_at"] > holds[-1][0]):
            continue
        # A visible carry before entry, or a stack still in the bag at
        # deposit, can explain an apparent rise. A later run owns its
        # own evidence. Absence from a partial view says nothing.
        next_entry = min((y.entry for y in stacks if y.entry > part["tab_at"]), default=float("inf"))
        if any(bag and ((x.carry_reset or 0) < at < x.entry or part["tab_at"] <= at < next_entry)
               for at, _, bag in holds):
            continue
        supported.append(part)
    if not supported:
        return

    # One confirmation can settle several maps, including units already
    # timed by the bag ledger. Never assign those again at the wallet.
    used = defaultdict(list)
    receipt = None
    for i, m in group:
        if (m["delta"] <= 0 or m.get("non_field") or m.get("allocation")
                or m["confirmed"] != (hi if closing is not None else None)):
            return
        if m["seen"] == "Wallet check":
            if receipt or closing is None or m.get("area") or m["t"] != hi:
                return
            receipt = i, m
            continue
        if m["t"] > supported[-1]["tab_at"]:
            # A later bag increment cannot be part of an earlier deposit.
            continue
        matches = [
            j for j, p in enumerate(supported)
            if evidence[p["observed_at"]].entry <= m["t"] < p["tab_at"]
            and m["seen"] == p["scene"] and m.get("area") in (None, p["area"])
        ]
        if len(matches) != 1:
            return
        used[matches[0]].append((i, m))
    annotations = {}
    for j, timed in used.items():
        p = supported[j]
        if sum(m["delta"] for _, m in timed) != p["units"]:
            return
        for i, m in timed:
            if not m.get("area"):
                annotations[i] = dict(m, area=p["area"], scene=p["scene"], inferred=True,
                                      provisional=closing is None, basis=p["basis"], observed_at=p["observed_at"])
    rest = [p for j, p in enumerate(supported) if j not in used]
    if closing is not None and sum(p["units"] for p in rest) > (receipt[1]["delta"] if receipt else 0):
        return
    return rest, receipt, annotations


def project(states, rows, anchors, samples, prices, *, report_evidence=None):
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
    exposure = defaultdict(dict)
    tab_masks = {}
    frames, inventories = _frames(states, starts), []
    stacks, seen = _signals(states, starts, exposure, tab_masks, frames=frames, inventories=inventories)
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
    for name in sorted(stacks):
        for lo, hi, old, new, carried, remaining, holds in _windows(name, anchors, end):
            if bisect_right(logins, lo) != bisect_right(logins, hi):
                continue
            group = [(i, m) for i, m in groups[name] if lo < (m["confirmed"] or m["t"]) <= hi]
            if holds:
                if remaining:
                    continue
                if new is not None and (new <= old or sum(m["delta"] for _, m in group) != new - old):
                    continue
            elif new is None:
                if group:
                    continue  # including the wallet's own provisional estimate
            elif new == old or len(group) != 1:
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
            if holds:
                lo = _reobserved(name, tabs[name], paired[name], holds, stacks[name], lo, hi, old)
            ticks = _series(tabs[name], paired[name], lo, hi, old - carried)
            if holds and not _corroborated(ticks, holds, lo, hi, old, new):
                continue
            parts = []
            if not carried and not remaining:
                parts = _match(
                    name,
                    stacks[name],
                    ticks,
                    seen[name],
                    lo,
                    hi,
                    old,
                    barriers,
                    closing=new,
                    exposure=exposure[name],
                    tab_masks={t: tab_masks[t] for t in paired[name] if t in tab_masks} if holds else None,
                )
            if holds:
                reserved = _held_parts(parts, stacks[name], holds, new, group, hi)
                if not reserved:
                    continue
                parts, receipt, annotations = reserved
                for idx, row in annotations.items():
                    output[idx] = row
                if receipt:
                    i, m = receipt
            elif not parts and new is not None and new > old:
                parts = _return_difference(
                    name,
                    stacks[name],
                    seen[name],
                    states,
                    starts,
                    lo,
                    hi,
                    old,
                    new,
                    carried,
                    remaining,
                    tabs[name],
                    paired[name],
                )
                if not parts and remaining == carried + new - old:
                    x = _retained_growth(name, stacks[name], states, starts, lo, hi,
                                         carried, remaining, frames, inventories)
                    if x:
                        parts = _consistent_return(name, x, tabs[name], paired[name],
                                                   lo, hi, old, new, carried, remaining)
                if not parts:
                    parts = _field_portion(name, stacks[name], states, starts, frames, inventories,
                                           lo, hi, old, new, carried, remaining, tabs[name], paired[name])
            if not parts:
                continue
            if new is None or parts[0].get("outflow"):
                if new is not None:
                    # The whole receipt is net of a verified later decrease.
                    # Do not assign that net to an arbitrary subset of maps.
                    output[i] = dict(m, area_offset=parts[0]["outflow"])
                    for part in parts:
                        part["before_outflow"] = True
                        part.pop("outflow")
                rate = prices.get(name)
                if type(rate) not in (int, float) or not isfinite(rate) or rate <= 0:
                    rate = None
                for p in parts:
                    pending.append(
                        dict(
                            p,
                            provisional=new is None,
                            inferred=True,
                            confirmed=None if new is None else hi,
                            t=p["observed_at"],
                            item=name,
                            delta=p["units"],
                            div=None if rate is None else rate * p["units"],
                        )
                    )
                continue
            left = m["delta"] - sum(p["units"] for p in parts)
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
                basis="Item and balance reconciliation",
            )
    if report_evidence is not None:
        # Only a successful projection can rule out an existing claim.
        report_evidence.update(anchors=anchors, paired=paired, tabs=tabs, stacks=stacks,
                               exposure=exposure)
    return output, pending
