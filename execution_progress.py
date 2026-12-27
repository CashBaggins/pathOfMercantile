"""Order-by-order evidence in an already bounded review. Never a settlement.

The strict reducer owns posting and collection claims. Here even a full set of
withdrawals corroborates only the personal displays, not ownership of a route.
"""
from collections import Counter, defaultdict

import execution_collection as bag
from execution_evidence import key, units
from execution_routes import FIELDS


def _points(rows, session):
    """Deduplicate at the producer, not the journal delivery, boundary."""
    points, invalid = {}, set()
    for row in rows:
        if row["kind"] != "inventory_point" or row["source"] not in ("inventory_v1", "inventory_probe_v1"):
            continue
        f = row["facts"]
        p = f.get("point") or {}
        if not isinstance(p, dict) or not p.get("id") or not f.get("available"):
            # An unreadable sample is a break even between two good samples.
            points[key("invalid", row["id"])] = row
            invalid.add(key("invalid", row["id"]))
            continue
        rid = key(row["source"], f.get("session"), p["id"])
        previous = points.setdefault(rid, row)
        # Clock of delivery can change. A changed source sample is a conflict.
        old = previous["facts"]
        if (
            f.get("session") != session
            or f.get("captured") != row["at"]
            or dict(f, received=None, available=None, point=None)
            != dict(old, received=None, available=None, point=None)
            or dict(p, receipt=None) != dict(old["point"], receipt=None)
        ):
            invalid.add(rid)
    for rid, row in points.items():
        f = row["facts"]
        cells = None
        try:
            if rid not in invalid and bag._guard(f):
                cells = bag._item(f["point"])
        except (KeyError, TypeError, ValueError, IndexError):
            pass  # Keep the break in the observation chain.
        yield row, rid, cells


def transit(rows, session, asset, buy, sale):
    """Fallback for a missing aggregate bag reading. Two explicit stable grids
    can corroborate a named transit stack, never an account endpoint.
    """
    count = buy["requested"]
    if not (count and count == sale["offered"] and buy["take"] == asset == sale["give"]):
        return
    return stack_pair(rows, session, asset, count, buy["terminal"][1], sale["appearance"][0])


def stack_pair(rows, session, asset, count, start, end):
    """Keep a positive two-sample bag fact independent of its possible origin."""
    if not count:
        return
    for r in rows:
        if r["kind"] == "context" and start <= r["facts"]["start"] < end:
            named = (r["facts"].get("bag") or {}).get("counts", {})
            if asset in named and named[asset] != count:
                return
    last = None
    for r, _, cells in _points(rows, session):
        if r["source"] != "inventory_v1" or not start <= r["at"] < end:
            continue
        amounts = [(i, c[2]) for i, c in enumerate(cells or ()) if c[1] == asset]
        if not amounts or any(q is None for _, q in amounts) or sum(q for _, q in amounts) != count:
            last = None
            continue
        if (
            last
            and last[1] == amounts
            and bag._adjacent(last[0], r)
            and not bag._blocked(rows, last[0]["at"], r["at"], session, r["facts"]["host_area"])
        ):
            return last[0], r
        last = (r, amounts)


def _badges(group):
    """Capture counter transitions. A late first sighting can be a remainder."""
    changes = defaultdict(list)
    conflict = False
    for row in group:
        f = row["facts"]
        if f["label"] != "completed":
            continue
        for badge, alias in (("buy_badge", "collectible"), ("sell_badge", "remaining")):
            value = f.get(badge)
            if value is None or f["field_visibility"].get(badge) != "visible":
                continue
            values = changes[badge]
            units(value)
            if f.get(alias) not in (None, value) or (values and value > values[-1]["value"]):
                conflict = True
            if not values or values[-1]["value"] != value:
                values.append(dict(id=row["id"], at=row["at"], value=value))
    return dict(changes), conflict


def _bracket(first, second, group, badge):
    """Adjacent polls or a visible transition during consecutive captures.

    The latter is a bounded bag difference only. It cannot relax the
    collection reducer's adjacency rule or create a pickup claim.
    """
    if bag._adjacent(first, second):
        return "adjacent"
    a, b = first["facts"], second["facts"]
    run, _, left = a["point"]["id"].rpartition("/")
    other, _, right = b["point"]["id"].rpartition("/")
    if (
        not run
        or run != other
        or not left.isdecimal()
        or not right.isdecimal()
        or int(right) != int(left) + 1
        or bag._guard(a) != bag._guard(b)
    ):
        return
    prior = None
    for r in group:
        f = r["facts"]
        value = f.get(badge)
        if f["label"] != "completed" or value is None or f["field_visibility"].get(badge) != "visible":
            continue
        if r["at"] <= first["at"]:
            prior = value
        elif r["at"] <= second["at"] and (prior is None or value < prior):
            return "counter transition"


def _changes(rows, group, card, order, old, sample):
    before, _, prior = old
    row, rid, cells = sample
    if not prior or not cells or before["at"] >= row["at"]:
        return
    diff = bag._rises(prior, cells)
    if not diff:
        return
    amounts, indices = diff
    if not set(amounts) <= {card["give"], card["take"]}:
        return
    f = row["facts"]
    for name, qty in amounts.items():
        role = "take" if name == card["take"] else "give"
        badge = "buy_badge" if role == "take" else "sell_badge"
        basis = _bracket(before, row, group, badge)
        if not basis:
            continue
        witness = next(
            (
                w
                for w in reversed(group)
                if card["terminal"][1] <= w["at"] <= before["at"]
                and w["facts"].get(badge) is not None
                and w["facts"]["field_visibility"].get(badge) == "visible"
            ),
            None,
        )
        if bag._blocked(rows, before["at"], row["at"], f["session"], f["host_area"], order):
            continue
        # The fee confirmation can arrive after the first terminal badge
        # but before both bag samples. That one aligned debit is already
        # accounted for. Other intervening events invalidate the badge link
        # only, never the independently measured bag difference.
        if witness and witness["at"] < before["at"]:
            prior_events = (r for r in rows if r["id"] != card["gold_id"])
            if bag._blocked(prior_events, witness["at"], before["at"], f["session"], f["host_area"], order):
                witness = None
        yield dict(
            role=role,
            asset=name,
            increase=qty,
            bounds=[before["at"], row["at"]],
            source=row["source"],
            available=max(f["available"], before["facts"]["available"]),
            proof=[before["id"], row["id"]],
            claim=rid,
            basis=basis,
            slots=[i for i in indices if cells[i][1] == name],
            counter_id=witness["id"] if witness else None,
            counter_at=witness["at"] if witness else None,
            counter=witness["facts"][badge] if witness else None,
        )


def _movement(rows, points, group, card, stop, unit):
    """Only the primary stream can measure increases across this episode."""
    empty = next(
        (
            r
            for r in rows
            if r["kind"] == "panel"
            and group[-1]["at"] < r["at"] <= stop
            and r["facts"].get("empty_counter")
            and r["facts"].get("visible_count") == 0
        ),
        None,
    )
    stop_at = empty["at"] if empty else group[-1]["at"]
    order = dict(
        first_display={"buy_badge": (card["counters"].get("buy_badge") or {}).get("value")},
        requested=card["requested"],
        unit_fee=unit,
    )
    old = None
    chain_start = card["terminal"][1]
    for sample in points:
        row = sample[0]
        if row["source"] != "inventory_v1" or row["at"] < card["terminal"][1]:
            continue
        if row["at"] >= stop:
            break
        if old:
            changes = list(_changes(rows, group, card, order, old, sample))
            if not changes:
                # Two valid rises either side of a drop, blind interval or
                # other activity are still facts, but cannot be added together.
                if not (
                    old[2]
                    and old[2] == sample[2]
                    and bag._adjacent(old[0], row)
                    and not bag._blocked(
                        rows,
                        old[0]["at"],
                        row["at"],
                        row["facts"]["session"],
                        row["facts"]["host_area"],
                        order,
                    )
                ):
                    chain_start = row["at"]
            for change in changes:
                change["chain_start"] = chain_start
                yield change
        old = sample
        # Allow the first bag poll bracketing the witnessed empty panel.
        # A later coincident amount cannot explain the withdrawal.
        if row["at"] >= stop_at:
            break


def _sightings(points, card, stop, assets):
    # Preserve split stacks, not repeated polls. Probe readings may show
    # additional stages but never supply another increment to the main feed.
    seen = {}
    for row, rid, cells in points:
        if not cells or not card["terminal"][1] <= row["at"] < stop:
            continue
        f = row["facts"]
        for asset in assets:
            stacks = [[i, c[2]] for i, c in enumerate(cells) if c[1] == asset]
            if stacks and seen.get(asset) != stacks:
                yield dict(
                    asset=asset,
                    stacks=stacks,
                    id=row["id"],
                    at=row["at"],
                    source=row["source"],
                    available=f["available"],
                    source_key=rid,
                )
            seen[asset] = stacks


def _return_interval(rows, previous, retry, debits, session):
    """Compare a residual to an independent series of named stack totals.

    Missing coverage stays a gap. This only describes two endpoints and
    cannot establish a time of collection or another financial receipt.
    """
    from execution_replay import _safe_exchange

    asset = previous["give"]
    qty = (previous["counters"].get("sell_badge") or {}).get("value")
    if not (asset and qty and retry["give"] == asset and retry["offered"] == qty):
        return
    lo = max(previous["terminal"][1], debits[previous["gold_id"]]["at"])
    hi = debits[retry["gold_id"]]["previous"]
    credit = next(r for r in rows if r["id"] == retry["preceding_credit_id"])
    series = []
    for r in rows:
        f = r["facts"]
        if r["kind"] != "context" or f.get("session") != session or not _safe_exchange(f):
            continue
        count = (f.get("bag") or {}).get("counts", {}).get(asset)
        if count is None or not lo <= f["start"] <= f["stop"] <= hi:
            continue
        if f["stop"] <= credit["facts"]["previous_utc"]:
            # The last explicit reading before the credit is the baseline.
            # Early displays may still include principal offered to the exchange.
            series = []
        elif f["start"] < credit["at"] or not series:
            continue
        if series and (series[-1]["at"] > f["start"] or count < series[-1]["value"]):
            return
        if not series or count != series[-1]["value"]:
            series.append(dict(id=r["id"], at=f["start"], value=units(count), source=r["source"]))
    if series and series[-1]["value"] - series[0]["value"] == qty:
        return dict(asset=asset, difference=qty, observations=series)


def _comparison(rows, points, card, stop, group):
    """Named cells only. Compare bounded observations, never infer a withdrawal.

    A terminal display can fall between two consecutive inventory polls.
    Preserve both clocks and any holes. Never chain across openings or
    reclassify unmatched art as a known stack or a zero account balance.
    """
    clear = card["clear_at"]
    source = [
        p for p in points if p[0]["source"] == "inventory_v1" and card["appearance"][0] <= p[0]["at"] < stop
    ]
    start = max((i for i, (r, _, _) in enumerate(source) if r["at"] < card["terminal"][1]), default=0)
    samples, total, unknown = [], Counter(), set()
    prev = None
    for row, rid, cells in source[start:]:
        if not cells:
            if prev or row["at"] >= card["terminal"][1]:
                return
            continue
        if prev:
            a, prior = prev
            left, right = a["facts"], row["facts"]
            prefix, _, x = left["point"]["id"].rpartition("/")
            other, _, y = right["point"]["id"].rpartition("/")
            if a["at"] < card["terminal"][1] and bag._guard(left) != bag._guard(right):
                # After reopening use only the new baseline, never subtract across it.
                prev = row, cells
                if row["at"] >= clear:
                    return
                continue
            if not (
                prefix
                and prefix == other
                and x.isdecimal()
                and y.isdecimal()
                and int(x) < int(y)
                and a["at"] < row["at"]
                and bag._guard(left) == bag._guard(right)
            ):
                return
            named = []
            for i, (old, new) in enumerate(zip(prior, cells)):
                if old[0] == new[0] == "?":
                    unknown.add(i)
                elif old[0] in ".+" and new[0] in ".+":
                    if old[:3] != new[:3]:
                        named.append((old, new))
                else:
                    return
            if named:
                rises = bag._rises(*zip(*named))
                if not rises or not set(rises[0]) <= {card["give"], card["take"]}:
                    return
                adjacent = bag._adjacent(a, row)
                witnessed = row["at"] >= clear or any(a["at"] < r["at"] <= row["at"] for r in group)
                if not adjacent and (int(y) != int(x) + 1 or not witnessed):
                    return
                total.update(rises[0])
                samples.append(
                    dict(
                        claim=rid,
                        proof=[a["id"], row["id"]],
                        bounds=[a["at"], row["at"]],
                        available=max(left["available"], right["available"]),
                        adjacent=adjacent,
                        increases=dict(rises[0]),
                    )
                )
        prev = row, cells
        if row["at"] >= clear:
            break
    if not samples:
        return
    lo, hi = samples[0]["bounds"][0], samples[-1]["bounds"][1]
    gaps = []
    for row in rows:
        f = row["facts"]
        if row["kind"] == "context" and f["start"] < hi and f["stop"] > lo:
            if f.get("focus") != "foreground" or f.get("panel") not in (None, "exchange"):
                return
        if row["kind"] == "gap" and lo <= row["at"] <= hi and f.get("reason") != "partial_card":
            if f.get("reason") not in ("queue_full", "sampling_gap"):
                return
            gaps.append(row["id"])
    for asset, field, badge in (("give", "offered", "sell_badge"), ("take", "requested", "buy_badge")):
        qty = total[card[asset]]
        count = (card["counters"].get(badge) or {}).get("value")
        if qty > card[field] or (qty and count is not None and qty < count):
            return
        if asset == "give" and qty and count is not None and qty != count:
            return
    return dict(
        source="inventory_v1",
        increases=dict(total),
        opaque_slots=sorted(unknown),
        samples=samples,
        gaps=gaps,
    )


def trace(window, rows, legs, session, groups):
    """Attach independent leg facts only. Failures cannot remove the base review."""
    cards = window["cards"]
    debits = {e["id"]: e for e in window["gold"] if e["net"] < 0}
    points = list(_points(rows, session))
    # _blocked only consumes these hazards. Avoid rescanning every sample per change.
    hazards = [r for r in rows if r["kind"] in ("context", "gold", "panel", "gap")]
    orders = []
    for i, card in enumerate(cards):
        leg = legs[card["leg"] - 1]
        group = groups[i][1]
        stop = window["wallet"]["end"]
        if i + 1 < len(cards):
            stop = min(cards[i + 1]["appearance"][0], debits[cards[i + 1]["gold_id"]]["previous"])
        for rid in window.get("unpaired", ()):
            if card["terminal"][1] < debits[rid]["previous"] < stop:
                stop = debits[rid]["previous"]
        badges, conflict = _badges(group)
        for badge, field in (("sell_badge", "offered"), ("buy_badge", "requested")):
            if card[field] and any(r["value"] > card[field] for r in badges.get(badge, [])):
                conflict = True
        unit = leg["fee"] // leg["requested"] if card["requested"] else None
        debit = debits[card["gold_id"]]
        item = dict(
            leg=card["leg"],
            card_id=card["first_id"],
            card_ids=[r["id"] for r in group],
            badges=badges,
            partials=[
                dict(
                    id=r["id"],
                    at=r["at"],
                    remaining=r["facts"]["sell_badge"],
                    collectible=r["facts"]["buy_badge"],
                )
                for r in group
                if r["facts"].get("status") == "partial" and r["facts"]["label"] == "listed"
            ],
            gaps=[
                dict(id=r["id"], at=r["at"], reason=r["facts"].get("reason"))
                for r in rows
                if r["kind"] == "gap"
                and r["facts"].get("reason") != "partial_card"
                and (cards[i - 1]["terminal"][1] if i else window["wallet"]["start"])
                <= r["at"]
                <= card["terminal"][1]
            ],
            observations=list(_sightings(points, card, stop, (leg["give"], leg["take"]))),
            movements=[],
            counter_conflict=conflict,
        )
        if not conflict and debit["direct"]:
            # Bound the work to this card, including contexts spanning it.
            local = [
                r
                for r in hazards
                if r["at"] >= card["terminal"][1] and (r["facts"].get("start") or r["at"]) <= stop
            ]
            item["movements"] = list(_movement(local, points, group, card, stop, unit))
            # Agreement is between independent readings. A late badge can
            # explain a suffix of split pickups without explaining the rest.
            item["agreement"] = {}
            for role, field in (("take", "requested"), ("give", "offered")):
                increases = [m for m in item["movements"] if m["role"] == role]
                if not increases or not all(card[k] for k in FIELDS):
                    continue
                if sum(m["increase"] for m in increases) > card[field]:
                    item["counter_conflict"] = True
                    continue
                total = 0
                for m in reversed(increases):
                    if m["chain_start"] != increases[-1]["chain_start"]:
                        break
                    total += m["increase"]
                    if total == m["counter"] and m["counter_at"] >= m["chain_start"]:
                        item["agreement"][role] = dict(quantity=total, badge_id=m["counter_id"])
            if item["counter_conflict"]:
                item["agreement"].clear()
        if i and cards[i - 1]["leg"] == card["leg"]:
            previous = cards[i - 1]
            item["possible_relist_of"] = previous["first_id"]
            credit = next((e for e in window["gold"] if e["id"] == card.get("preceding_credit_id")), None)
            payout = previous["counters"].get("buy_badge")
            if (
                credit
                and payout
                and previous.get("fee_units")
                and not orders[-1]["counter_conflict"]
                and credit["net"]
                == (previous["fee_units"] - payout["value"]) * (leg["fee"] // leg["requested"])
            ):
                item["compatible_credit_id"] = credit["id"]
                if observed := _return_interval(rows, previous, card, debits, session):
                    item["residual_comparison"] = observed
        if window["wallet"].get("display_only") and not item["counter_conflict"]:
            try:
                item["comparison"] = _comparison(rows, points, card, stop, group)
            except (KeyError, TypeError, AttributeError, ValueError, ArithmeticError, IndexError):
                item["comparison"] = None  # A malformed optional point cannot erase a personal card.
        orders.append(item)
    gold_ids = {e["id"] for e in window["gold"]}
    return dict(
        session=session,
        orders=orders,
        gold_sources={
            r["id"]: dict(source=r["source"], ref=r.get("ref")) for r in rows if r["id"] in gold_ids
        },
    )
