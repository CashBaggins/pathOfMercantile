"""Read-only location estimates. Never change a ledger movement's amount or observed time."""
from bisect import bisect_right
from collections import Counter
from datetime import datetime
import json
import math

from currency_status import CurrencyFeed
from inventory_value import covered
from stash_coverage import dedicated_page

HUBS = {"town", "hideout", "temple hub", "abyss hub"}
UNRESOLVED = {"unknown", "other area"}


def observations(states):
    """Comparable full inventories only. A repeated trace of one opening is not a second visit."""
    prior = None
    separated = False
    for s in states:
        if (
            s["focus"] != "foreground"
            or not s["code"]
            or s.get("login")
            or s.get("entry")
            or s.get("panel")
            or s.get("unreliable")
            or s["kind"] in HUBS | UNRESOLVED
        ):
            prior = None
            continue
        if s.get("bag"):
            view = json.loads(s["bag"])
            if view["stash"]:
                prior = None
                continue
            place = (s["code"], s.get("seed"))
            if prior and prior[0] == place and (separated or view["counts"] != prior[1]):
                yield s["code"], view["counts"] == prior[1]
            prior, separated = (place, view["counts"]), False
        elif s.get("wallet") == "hidden":
            separated = True


def _positive_cells(cells):
    """Only an unambiguous single stack can corroborate a matching gain."""
    by_item = {}
    for cell in cells:
        if not isinstance(cell, dict):
            continue
        name, n, score = cell.get("item"), cell.get("quantity"), cell.get("icon_score")
        row, col = cell.get("row"), cell.get("column")
        if (
            not isinstance(name, str)
            or not name
            or not all(isinstance(x, int) and not isinstance(x, bool) for x in (n, row, col))
            or type(score) not in (float, int)
            or not 0 < score <= 1.00001
            or n <= 0
            or not 1 <= row <= 5
            or not 1 <= col <= 12
        ):
            continue
        by_item[name] = n if name not in by_item else None
    return by_item


def point_index(states):
    """Index positive stack sightings at grab time, never at the delivery tick.

    The producer filters the cursor and accepts individual icons and counts.
    One cell establishes a lower bound, never a bag total or a missing stack.
    """
    points = {}
    starts = [s["a"] for s in states]
    for i, tick in enumerate(states):
        for frame in tick.get("bag_cells", ()):
            try:
                at = datetime.fromisoformat(frame["utc"])
                t = at.timestamp()
                cells = frame["items"]
            except (KeyError, TypeError, ValueError, OverflowError, OSError):
                continue
            if (
                at.utcoffset() is None
                or not 0 <= tick["a"] - t <= CurrencyFeed.CELL_TTL
                or not isinstance(cells, list)
                or not 1 <= len(cells) <= 60
                or not isinstance(frame.get("cursor_filtered"), bool)
            ):
                continue
            j = bisect_right(starts, t) - 1
            if j < 0 or t >= states[j]["b"]:
                continue
            source = states[j]
            if any(
                s["focus"] != "foreground"
                or s.get("panel")
                or s.get("unreliable")
                or s.get("login")
                or s["code"] != source["code"]
                or s.get("seed") != source.get("seed")
                or (k > j and (s.get("entry") or s["a"] > states[k - 1]["b"]))
                for k, s in enumerate(states[j : i + 1], j)
            ):
                continue
            for name, n in _positive_cells(cells).items():
                key = (source["a"], name)
                if key not in points or n is None or (points[key][0] is not None and n > points[key][0]):
                    points[key] = (n, t)
    return points


def candidate(spans, item, before, delta, *, receipt, recovered=None, points=None):
    """Only one possible field visit, with intact collection and no economic action.

    A corroborated lower bound can place an item *before* later vendor/stash
    activity. Such bounds cannot establish a decrease or the absence of an item.
    """
    visit = None
    origin = None
    opening_stash = True
    needs_bag = needs_sighting = False
    closing_stash = False
    base = before.get(item, 0)
    target = base + delta
    last = None
    for s in spans:
        if last is not None and s["a"] > last:
            return
        last = s["b"]
        if s.get("login") or not s["code"] or s["kind"] in UNRESOLVED or s.get("unreliable"):
            return
        if s["focus"] != "foreground":
            # The recorder still knows we stayed in a hub. Only a fresh full
            # inventory there can restore the comparison, never time alone.
            if (
                s["focus"] != "background"
                or visit
                or s.get("panel")
                or s["kind"] not in ("town", "hideout")
            ):
                return
            opening_stash = False
            needs_bag = needs_sighting = True
            continue
        view = json.loads(s["bag"]) if s.get("bag") else None
        panel = s.get("panel")
        if closing_stash and panel != "stash":
            return
        if panel or (view and view["stash"]):
            # The successful paired read may be inside a longer stash span.
            # Not every recorder tick during that visit has a bag split.
            if (
                opening_stash
                and s["kind"] in HUBS
                and panel in (None, "stash")
                and (not view or view["counts"] == before)
            ):
                needs_sighting |= not view
                continue
            # The closing paired check itself is allowed. Do not infer earnings
            # from a stash transfer alone.
            if receipt and visit and panel == "stash" and s["kind"] in HUBS:
                closing_stash = True
                continue
            return
        opening_stash = False
        visible = view["counts"] if view else s.get("bag_items", {})
        point, at = (points or {}).get((s["a"], item), (0, None))
        if point is None:  # Multiple stacks in one frame.
            return
        if s["kind"] in HUBS:
            if s["kind"] not in ("town", "hideout"):
                return
            if not visit:
                if max(point, visible.get(item, 0)) > base or (view and visible.get(item, 0) != base):
                    return
                if view and s["wallet"] == "visible":
                    needs_bag = False
            if visit and origin:
                if (
                    (view or not needs_sighting)
                    and visible.get(item) == target
                    and s["wallet"] == "visible"
                ):
                    return *origin, "return inventory", s["a"]
                if view and visible.get(item, 0) != base:
                    return
                if view:
                    origin = None
            continue
        if needs_bag:
            return
        key = (s["code"], s.get("seed"))
        if visit and (visit != key or s.get("entry")):
            return
        visit = key
        if s["scene"] and s["scene"] != "Atlas":
            origin = (s["code"], s["scene"])
        count = visible.get(item, 0)
        if max(count, point) > target:
            return
        if count == target and origin and s["wallet"] == "visible":
            return *origin, "field inventory" if view else "partial inventory", s["a"]
        if point == target and origin and not base and not view and not count:
            return *origin, "field cell", at
        if (
            recovered is not None
            and s["a"] <= recovered < s["b"]
            and origin
            and s["wallet"] == "visible"
            and not view
            and not count
        ):
            return *origin, "field stack and deposit", recovered
        if view:
            if count != base:
                return
            # A full read still showing the baseline rules out earlier pickup.
            origin = None
    if origin and not needs_sighting:
        return *origin, "single visit", None


def opening_for(anchors, t, item):
    """Skip an unrelated dedicated page, never skip a failed comparison."""
    for anchor in reversed(anchors):
        if anchor[0] >= t:
            continue
        scope = anchor[3] if len(anchor) > 3 else None
        if scope:
            if any(item in scope.get(k, ()) for k in ("held", "deferred", "manual", "overlap")):
                return
            if scope["panel"] != "currency" and item not in scope.get("confirmed", ()):
                continue
            if (
                scope["panel"] == "currency"
                and dedicated_page(item)
                and item not in scope.get("paired_items", ())
            ):
                return
        return anchor


def exchange_interval(spans, item, target):
    """Separate hub-only changes with item evidence. This does not establish a fill."""
    seen = False
    last = None
    for s in spans:
        if (
            s["kind"] not in HUBS
            or not s["code"]
            or s.get("login")
            or s.get("unreliable")
            or s["focus"] == "unobserved"
            or (last is not None and s["a"] > last)
        ):
            return False
        last = s["b"]
        if s["focus"] == "foreground" and s.get("panel") == "exchange" and s.get("bag"):
            view = json.loads(s["bag"])
            if not view["stash"] and view["counts"].get(item, 0) >= target:
                seen = True
    return seen


def _lost_before_stash(window, observed, item, target):
    """Missing evidence is fine. A complete inventory that lost the item is not."""
    for s in window:
        if s["a"] <= observed:
            continue
        if s.get("panel") == "stash":
            break
        if s.get("bag"):
            bag = json.loads(s["bag"])
            if bag["stash"]:
                break
            if bag["counts"].get(item, 0) < target:
                return True
    return False


def _field_deposit(window, name, delta, opening, closing, points):
    """Location estimate for a delayed receipt at an in-area stash.

    An earlier exchange or another visit invalidates whole-window inference.
    Start a narrower comparison only from a confirmed absence in a full
    field bag. Require repeated independent sightings, followed by the exact
    deposit in that instance. This never creates or retimes a transaction.
    """
    if (opening[1] is None or closing[1] is None or opening[2].get(name)
            or closing[2].get(name) or name not in opening[1]
            or closing[1].get(name, 0) - opening[1][name] != delta):
        return
    last = window[-1]
    key = last["code"], last.get("seed")
    if (not all(key) or last["kind"] in HUBS | UNRESOLVED or not last.get("scene")
            or last["scene"] == "Atlas" or not last.get("bag")
            or not json.loads(last["bag"])["stash"]):
        return
    sightings = set()
    deposited = False
    previous = None
    for s in window:
        bag = json.loads(s["bag"]) if s.get("bag") else None
        qty, at = points.get((s["a"], name), (0, None))
        partial = s.get("bag_items", {}).get(name, 0)
        if previous is None:
            # A prior sighting could be the same units moved between tabs.
            if qty is None or qty or partial or (bag and bag["counts"].get(name)):
                return
            if (not bag or bag["stash"] or s["focus"] != "foreground"
                    or s["wallet"] != "visible" or s.get("panel") or s.get("unreliable")
                    or (s["code"], s.get("seed")) != key):
                continue
            previous = s["b"]
            continue
        if (s["a"] > previous or (s["code"], s.get("seed")) != key or s.get("entry")
                or s.get("unreliable") or s["kind"] != last["kind"]
                or s.get("panel") not in (None, "stash")):
            return
        previous = s["b"]
        if (s["focus"] == "background" and qty == 0
                and not (bag or s.get("panel") or deposited or partial)):
            continue
        if s["focus"] != "foreground" or qty not in (0, delta) or partial not in (0, delta):
            return
        if s.get("panel") == "stash" or (bag and bag["stash"]):
            if len(sightings) < 2:
                return
            deposited = True
        elif deposited or (bag and bag["counts"].get(name, 0) != (delta if sightings or qty else 0)):
            return
        elif qty == delta and s["wallet"] == "visible" and at is not None:
            sightings.add(at)
    if deposited:
        return key[0], last["scene"], "field sightings before deposit", min(sightings)


def classify(states, moves, anchors, *, recovery=None):
    """Return independent area projections plus the evidence behind the totals."""
    rows = [dict(m) for m in moves]
    counts = Counter((m["confirmed"], m["item"]) for m in rows)
    points = point_index(states)
    closing = {a[0]: a for a in anchors}
    for m in rows:
        if m["area"] or m["delta"] <= 0 or m["seen"] == "Edit":
            continue
        if m["confirmed"] is None or counts[m["confirmed"], m["item"]] != 1:
            continue
        # A different stash page doesn't confirm this item's balance.
        name = m["item"]
        opening = opening_for(anchors, m["t"], name)
        if not opening or opening[2] is None:
            continue
        t, _, before = opening[:3]
        window = [s for s in states if s["b"] > t and s["a"] <= m["t"]]
        if not window or window[0]["a"] > t or window[-1]["b"] < m["t"]:
            continue
        if any(s.get("login") for s in states if t < s["a"] <= m["confirmed"]):
            continue
        receipt = m["seen"] == "Wallet check"
        check = closing.get(m["confirmed"])
        if check and (check[2] is None or not covered({name}, check[3] if len(check) > 3 else None)):
            continue
        if receipt and exchange_interval(window, name, before.get(name, 0) + m["delta"]):
            m["non_field"] = "exchange interval"
            continue
        if check and receipt and m["confirmed"] == m["t"]:
            deposit = _field_deposit(window, name, m["delta"], opening, check, points)
            if deposit:
                m["area"], m["scene"], m["basis"], m["observed_at"] = deposit
                m["inferred"] = True
                continue
        if any(s.get("panel") in {"exchange", "market", "merchant", "purchase", "buyback"} for s in window):
            continue
        clues = points if check and receipt and m["confirmed"] == m["t"] else None
        match = candidate(window, name, before, m["delta"], receipt=receipt, points=clues)
        if not match and recovery and receipt and not before.get(name):
            recovered = recovery(window, m, t)
            if recovered is not None:
                match = candidate(
                    window, name, before, m["delta"], receipt=True, points=clues, recovered=recovered
                )
        if (
            match
            and match[3] is not None
            and _lost_before_stash(window, match[3], name, before.get(name, 0) + m["delta"])
        ):
            continue
        if match:
            m["area"], m["scene"], m["basis"], m["observed_at"] = match
            m["inferred"] = True
    return rows


def project(folder, session, start, states, moves, anchors):
    """Use the same optional native corroboration on the board and in exit reviews."""
    import area_recovery

    return classify(states, moves, anchors, recovery=area_recovery.lookup(folder, session, start, anchors))


def summary(moves):
    def gross(group):
        ups = [m["div"] for m in group if m["delta"] > 0]
        return math.fsum(ups) if None not in ups else None

    hub = [m for m in moves if m.get("non_field")]
    inferred = [m for m in moves if m.get("inferred")]
    direct = [m for m in moves if m["area"] and not m.get("inferred")]
    missing = [m for m in moves if not m["area"] and not m.get("non_field")]
    positive = [m for m in missing if m["delta"] > 0]
    priced = [m for m in positive if m["div"] is not None]
    return dict(
        increases=len(positive),
        decreases=len(missing) - len(positive),
        inferred=len(inferred),
        inferred_gross=gross(inferred),
        hub=len(hub),
        hub_gross=gross(hub),
        direct=len(direct),
        direct_gross=gross(direct),
        pending=sum(m["confirmed"] is None for m in moves),
        wallet=sum(m["seen"] == "Wallet check" for m in missing),
        bag=sum(m["seen"] not in ("Wallet check", "Edit") for m in missing),
        gross=math.fsum(m["div"] for m in priced) if priced or not positive else None,
        unpriced=len(positive) - len(priced),
        largest=max(priced, key=lambda m: m["div"], default=None),
    )
