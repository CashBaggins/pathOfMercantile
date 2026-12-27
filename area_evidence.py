"""Read-only location estimates. Never change a ledger movement's amount or observed time."""
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import datetime
import json
import logging
import math

import area_probe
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


def point_index(states, *, returns=None):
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
            spans = states[j : i + 1]
            if any(
                s["focus"] != "foreground"
                or s.get("unreliable")
                or s.get("login")
                or s["code"] != source["code"]
                or s.get("seed") != source.get("seed")
                or (k > j and (s.get("entry") or s["a"] > states[k - 1]["b"]))
                for k, s in enumerate(spans, j)
            ):
                continue
            # A clean grab can arrive one tick into a vendor interaction.
            # Keep these separate from standalone points. A grab made while
            # selling can corroborate a carried stack but cannot locate it.
            if any(s.get("panel") for s in spans):
                if (returns is not None and source["kind"] in ("town", "hideout")
                        and all(s.get("panel") in (None, "vendor") for s in spans)):
                    for name, n in _positive_cells(cells).items():
                        returns[source["a"], name].append((t, n, bool(source.get("panel"))))
                continue
            for name, n in _positive_cells(cells).items():
                key = (source["a"], name)
                # A merged span can contain several grabs. Do not silently
                # choose the largest of two incompatible stack counts.
                prior = points.get(key)
                if prior is not None and prior[0] != n:
                    points[key] = (None, t)
                elif prior is None or t < prior[1]:
                    points[key] = (n, t)
    return points


def reopened_at_home(spans, at):
    """A later opening can contain salvage or other unobserved hub proceeds."""
    closed = False
    for s in reversed(spans):
        if s["a"] > at:
            continue
        if s["kind"] not in ("town", "hideout"):
            break
        if s["focus"] == "foreground":
            if closed and s["wallet"] in ("visible", "unreadable"):
                return True
            closed |= s["wallet"] == "hidden"
        if s.get("entry"):
            break
    return False


def candidate(spans, item, before, delta, *, receipt, recovered=None, points=None, scoped_base=None):
    """Only one possible field visit, with intact collection and no economic action.

    A corroborated lower bound can place an item *before* later vendor/stash
    activity. Such bounds cannot establish a decrease or the absence of an item.
    """
    visit = None
    origin = None
    opening_stash = True
    needs_bag = False
    # A scoped opening/closing pair can support a sighting of this item,
    # but cannot support a whole-bag "single visit" inference on its own.
    needs_sighting = scoped_base is not None
    base = before.get(item, 0) if scoped_base is None else scoped_base
    closing_stash = False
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
                and (not view or view["counts"] == before
                     or (before is None and view["counts"].get(item, 0) == base))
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
                    if reopened_at_home(spans, s["a"]):
                        return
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


def partial_check(anchor):
    return bool(anchor and len(anchor) > 3 and anchor[3] and anchor[3].get("panel") == "currency_partial")


def comparison_blocked(scope, item):
    """A failed attempt bounds this item, unlike a page that never checked it."""
    if not scope:
        return False
    if scope.get("invalid"):
        return True  # Damaged checkpoint. Even its attempted names are unknown.
    # Legacy and unchanged checks can carry exclusions without a receipt.
    for field in ("blocked", "held", "overlap", "manual", "deferred"):
        names = scope.get(field)
        if isinstance(names, (list, tuple, set, frozenset, dict)) and item in names:
            return True
    return False


def bag_units(anchor, item):
    """Read one covered split, never a bag baseline for wallet subtraction.

    anchors() validates both panels against the wallet before providing
    scoped_bag. It stores positive counts sparsely, so an absent key is
    zero only inside that validated scope. No split means unknown.
    """
    if not anchor:
        return None
    _, wallet, bag = anchor[:3]
    scope = anchor[3] if len(anchor) > 3 else None
    if partial_check(anchor):
        bag = scope.get("scoped_bag")
        if wallet is None or not isinstance(bag, dict) or item not in scope.get("confirmed", ()):
            return None
        n = bag.get(item, 0)
        if type(n) is not int or not 0 <= n <= wallet.get(item, 0):
            return None
    if bag is None or not covered({item}, scope):
        return None
    return bag.get(item, 0)


def opening_for(anchors, t, item):
    """Skip an unrelated dedicated page, never skip a failed comparison."""
    for anchor in reversed(anchors):
        if anchor[0] >= t:
            continue
        scope = anchor[3] if len(anchor) > 3 else None
        if scope:
            if comparison_blocked(scope, item):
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
    observations = {}
    unique, conflicts = {}, set()
    starts = [s["a"] for s in spans]
    last = None
    for i, s in enumerate(spans):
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
        if s.get("panel") != "exchange":
            continue
        for row in s.get("inventory_probe_v1", ()):
            try:
                key = row["id"]
                if not isinstance(key, str) or not key:
                    continue
                if unique.setdefault(key, row) != row:
                    conflicts.add(key)
                    continue
                if (row.get("gap") or row.get("held") or row.get("warning")
                        or row["panel"] != "exchange" or not row["seed"]
                        or row["visibility"] not in {"visible", "unreadable"}):
                    continue
                at = area_probe._utc(row)
                j = bisect_right(starts, at) - 1
                if (j < 0 or j > i or not 0 <= row["receipt"] - at <= 1.5
                        or row["receipt"] > spans[-1]["b"]
                        or any(z.get("panel") != "exchange" or z["focus"] != "foreground"
                               or z["code"] != row["area"] or z.get("seed") != row["seed"]
                               for z in spans[j:i+1])):
                    continue
                if area_probe._counts(row).get(item) == target:
                    observations.setdefault(row["id"], at)
            except (ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError):
                continue
    return seen or len({at for key, at in observations.items() if key not in conflicts}) >= 2


def _exchange_rise(spans, item, before, after, delta):
    """An exchange bag change can include returned principal.

    Use the rise only as context for the signed wallet difference. After
    another location, require an independent baseline on return, before
    stash access or any other possible source. Never trim an arbitrary
    suffix around a pickup already visible outside the exchange.
    """
    field = [i for i, s in enumerate(spans) if s["kind"] not in HUBS]
    if not field and after <= before + delta:
        return  # ordinary hub-only interval handled by exchange_interval
    if any(not s.get("code") or s.get("login") or s.get("unreliable")
           or s["focus"] == "unobserved" or s.get("panel") not in (None, "exchange", "stash")
           or (i and s["a"] > spans[i-1]["b"]) for i, s in enumerate(spans)):
        return
    if field:
        # Only a single interruption of exchange activity. The post-return
        # bag must account for the entire opening position before it rises.
        if (len(field) != field[-1] - field[0] + 1
                or not any(s.get("panel") == "exchange" for s in spans[:field[0]])):
            return
        for i in field:
            s = spans[i]
            if (s["kind"] != "map" or s.get("panel") or s.get("bag_items", {}).get(item)
                    or s.get("bag") and json.loads(s["bag"])["counts"].get(item, 0) > before
                    or any(item in _positive_cells(frame["items"]) for frame in s.get("bag_cells", ()))
                    or any(cell[1] == item for tag in ("inventory_probe_v1", "inventory_v1")
                           for row in s.get(tag, ()) for cell in row.get("items", ()))):
                return
    baseline = pickup = None
    for s in spans[field[-1] + 1 if field else 0:]:
        panel = s.get("panel")
        if panel == "stash":
            if pickup is not None:
                break  # deposit can move the proceeds
            if field:
                return
            baseline = None
            continue
        if s["focus"] != "foreground" or not s.get("bag"):
            continue
        bag = json.loads(s["bag"])
        if bag.get("stash") is not False:
            return
        n = bag["counts"].get(item, 0)
        if type(n) is not int or n < 0:
            return
        if n == before and panel == "exchange":
            baseline, pickup = s["a"], None
        elif n > before and not pickup:
            if baseline is None or panel != "exchange" or n < max(before + delta, after):
                return
            pickup = s["a"]
        elif pickup is not None and n < max(before + delta, after):
            return
    if pickup is not None:
        return dict(start=baseline, seen=pickup, basis="Bag rose during exchange")


def _conflict_after(window, observed, item, target, points, closing_bag):
    """An early match must survive contradictory evidence later in the interval."""
    stash = cleared = False
    previous = origin = None
    for s in window:
        if s["a"] <= observed:
            previous = s["b"]
            origin = s["code"], s.get("seed")
            continue
        if (s["a"] != previous or s.get("unreliable") or s.get("login")
                or s["focus"] == "unobserved" or s["kind"] in UNRESOLVED):
            return True
        previous = s["b"]
        if (not cleared and s["kind"] not in HUBS
                and (s.get("entry") or origin != (s["code"], s.get("seed")))):
            return True
        bag = json.loads(s["bag"]) if s.get("bag") else None
        qty, _ = points.get((s["a"], item), (0, None))
        if qty is None:
            return True
        full = bag["counts"].get(item, 0) if bag else None
        seen = max(qty, s.get("bag_items", {}).get(item, 0), full or 0)
        if seen > target or (cleared and (seen or _panel_sighting(s, item))):
            return True
        stash |= s.get("panel") == "stash" or bool(bag and bag["stash"])
        if full is not None and full < target:
            if not stash or closing_bag > full:
                return True
            cleared = True
    return False


def _panel_sighting(s, name):
    """A cell delivered during an interaction can veto a clean start, never prove a gain."""
    return s.get("panel") and any(
        name in _positive_cells(frame["items"])
        for frame in s.get("bag_cells", ())
        if isinstance(frame, dict) and isinstance(frame.get("items"), list)
    )


def _field_deposit(window, name, delta, opening, closing, points):
    """Location estimate for a delayed receipt at an in-area stash.

    An earlier exchange or another visit invalidates whole-window inference.
    Start a narrower comparison only from a confirmed absence in a full
    field bag. Require repeated independent sightings, followed by the exact
    deposit in that instance. This never creates or retimes a transaction.
    """
    if (opening[1] is None or closing[1] is None or bag_units(opening, name) != 0
            or bag_units(closing, name) != 0
            or (name not in opening[1] and not partial_check(opening))
            or closing[1].get(name, 0) - opening[1].get(name, 0) != delta):
        return
    last = window[-1]
    key = last["code"], last.get("seed")
    final = json.loads(last["bag"]) if last.get("bag") else None
    if (not all(key) or last["kind"] in HUBS | UNRESOLVED or not last.get("scene")
            or last["scene"] == "Atlas" or not final or not final["stash"]
            or final["counts"].get(name)
            or last["wallet"] != "visible" or last.get("bag_items", {}).get(name)):
        return
    sightings = set()
    deposited = False
    baseline = False
    end = window[0]["a"]
    for s in window:
        if s["a"] != end:
            return
        end = s["b"]
        bag = json.loads(s["bag"]) if s.get("bag") else None
        qty, at = points.get((s["a"], name), (0, None))
        partial = s.get("bag_items", {}).get(name, 0)
        if s.get("login") or s["focus"] == "unobserved" or s.get("unreliable"):
            return
        if not baseline:
            # A prior sighting could be the same units moved between tabs.
            if qty is None or qty or partial or (bag and bag["counts"].get(name)) or _panel_sighting(s, name):
                return
            if (not bag or bag["stash"] or s["focus"] != "foreground"
                    or s["wallet"] != "visible" or s.get("panel") or s.get("unreliable")
                    or (s["code"], s.get("seed")) != key):
                continue
            baseline = True
            continue
        if ((s["code"], s.get("seed")) != key or s.get("entry")
                or s["scene"] == "Atlas" or s["kind"] != last["kind"]
                or s.get("panel") not in (None, "stash")):
            return
        if (s["focus"] == "background" and not sightings and qty == 0
                and not (bag or s.get("panel") or deposited or partial)):
            continue
        if s["focus"] != "foreground" or qty not in (0, delta) or partial not in (0, delta):
            return
        if s.get("panel") == "stash" or (bag and bag["stash"]):
            if (len(sightings) < 2 or (bag and bag["counts"].get(name, 0) not in (0, delta))
                    or (deposited and (qty or partial or (bag and bag["counts"].get(name))))):
                return
            deposited = True
        elif deposited or (bag and bag["counts"].get(name, 0) != (delta if sightings or qty else 0)):
            return
        elif (qty == delta and s["wallet"] == "visible" and at is not None
              and opening[0] < at < closing[0]):
            sightings.add(at)
    if deposited:
        return key[0], last["scene"], "field sightings before deposit", min(sightings)


def _inventory_runs(states):
    """Index optional inventory_v1 by source span. Never infer an absence.

    Only attach bracketed, independent bag captures. Deduplicate the new
    stream by ID and capture time. A gap ends the run, even if the next
    sample looks identical. A suppressed slot cannot prove a quantity.
    """
    starts = [s["a"] for s in states]
    ids, frames = {}, {}
    run = 0
    for i, s in enumerate(states):
        for row in s.get("inventory_v1", ()):
            try:
                if row.get("gap"):
                    run += 1
                    continue
                event = row["id"]
                if not isinstance(event, str) or not event:
                    raise ValueError
                if event in ids:
                    if ids[event] != row:
                        return {}  # ambiguous producer identity
                    continue
                ids[event] = row
                utc = datetime.fromisoformat(row["utc"])
                at = utc.timestamp()
                j = bisect_right(starts, at) - 1
                if (utc.utcoffset() is None or not 0 <= row["receipt"] - at <= 1.5
                        or not 0 <= j <= i or at >= states[j]["b"]
                        or row["panel"] != "bag" or row["held"] is not False
                        or row["panel_at_receipt"] or row.get("warning")
                        or row["guard"] not in ("Bag", "Bag unclear", "Move cursor")
                        or row["cursor"] is not (row["guard"] == "Move cursor")
                        or not row["seed"] or not row["area"]):
                    raise ValueError
                if any(x.get("login") or x.get("unreliable") or x.get("panel")
                       or x["focus"] != "foreground" or x["code"] != row["area"]
                       or x.get("seed") != row["seed"]
                       or (k > j and (x.get("entry") or x["a"] != states[k - 1]["b"]))
                       for k, x in enumerate(states[j:i + 1], j)):
                    raise ValueError
                mask = row["mask"]
                if len(mask) != 60 or set(mask) - set("+qhicosug?.~"):
                    raise ValueError
                slots = {k for k, flag in enumerate(mask) if flag in "+qh"}
                values = {}
                for slot, name, n, score in row["items"]:
                    if (type(slot) is not int or slot not in slots or not isinstance(name, str)
                            or not name or type(score) not in (int, float) or not 0 < score <= 1.00001):
                        raise ValueError
                    slots.remove(slot)
                    if mask[slot] == "+" and (type(n) is not int or n < 1):
                        raise ValueError
                    # A named but unreadable or second stack vetoes an exact match.
                    values[name] = n if mask[slot] == "+" and name not in values else None
                if slots:
                    raise ValueError
                if at in frames and frames[at][2] != values:
                    return {}
                frames.setdefault(at, (starts[j], run, values))
            except (KeyError, TypeError, ValueError, AttributeError, OSError, OverflowError):
                run += 1

    output = defaultdict(list)
    for at, (start, segment, values) in sorted(frames.items()):
        for name, n in values.items():
            output[start, name].append((at, segment, n))
    return output


def _map_trip(window, name, total, points, closing_bag, runs, *, first_read=None,
              lower=None, upper=None):
    """Locate existing units. A paired bag split and a later clear are distinct.

    A narrow field-to-wallet comparison can end with units still in the bag.
    Crossing another visit or relying on the return alone needs stronger proof.
    """
    home = {"town", "hideout"}
    samples = []
    previous = window[0]["a"]
    # The caller already checked item coverage, an empty opening split and
    # exact wallet conservation. A later full baseline may narrow this window.
    opening = window[0]
    paired_start = first_read is None and opening["kind"] in home and opening["focus"] == "foreground"
    started = paired_start
    positive = False
    for s in window:
        if (s["a"] != previous or s.get("login") or s.get("unreliable")
                or s["focus"] not in ("foreground", "background")):
            return
        previous = s["b"]
        bag = json.loads(s["bag"]) if s.get("bag") else None
        qty, at = points.get((s["a"], name), (0, None))
        extra = runs.get((s["a"], name), ())
        if extra and lower is not None:
            extra = [r for r in extra if lower < r[0] <= upper]
        counts = {n for _, _, n in extra}
        if qty is None or None in counts or len(counts) > 1 or (qty and counts and qty not in counts):
            return
        full = bag["counts"].get(name, 0) if bag else None
        n = max(qty, s.get("bag_items", {}).get(name, 0), full or 0, *counts)
        if (n > total or (full is not None and n != full)
                or (not positive and _panel_sighting(s, name))):
            return
        stash = s.get("panel") == "stash" or (bag and bag["stash"])
        # The last complete, standalone empty reading before the first
        # sighting can narrow a multi-map interval. Never reset past a sighting.
        if (not positive and full == 0 and not stash and not s.get("panel")
                and s["kind"] in home and s["focus"] == "foreground"
                and s["wallet"] == "visible" and s.get("seed")):
            samples.clear()
            paired_start = False
            started = True
        positive |= bool(n)
        if not started:
            if n:
                return
            continue
        samples.append((s, full, qty, at, n, stash, extra))
    if not samples:
        return

    visit = returned = scene = None
    interrupted = return_break = False
    paused_before_pickup = False
    stashing = cleared = full_return = reentered = False
    field, arrival, levels = set(), set(), {}
    by_run = defaultdict(set)
    opening_stash = paired_start
    peak = 0
    remainder = total
    for s, full, qty, at, n, stash, extra in samples:
        panel = s.get("panel")
        key = s["code"], s.get("seed")
        hub = s["kind"] in home
        if cleared:
            if n or _panel_sighting(s, name) or panel in {"exchange", "merchant", "purchase", "market", "buyback"}:
                return
            continue
        if not all(key):
            return
        if visit is None and hub:
            if paired_start and (s["focus"] != "foreground" or key != (opening["code"], opening.get("seed"))):
                return
            if opening_stash and stash and not n and panel in (None, "stash") and not s.get("entry"):
                continue
            opening_stash = False
            if n or panel or stash or (s is not samples[0][0] and s.get("entry")):
                return
            interrupted |= s["focus"] == "background"
            continue
        if not hub:
            if s["kind"] != "map" or panel or stash or (visit and key != visit):
                return
            if s["focus"] == "background":
                # An observed focus change inside a single instance is not
                # a missing timeline. Never use it as evidence of possession.
                # Require a local empty baseline and stronger proof below.
                if (not visit or paired_start or first_read is not None or peak
                        or returned or stashing or s.get("entry") or full is not None
                        or n or s.get("bag_cells") or s.get("bag_items")
                        or s.get("inventory_v1")):
                    return
                paused_before_pickup = True
                continue
            if returned:
                # A portal back to the same instance after stashing is
                # compatible only with no further sightings of this item.
                if not stashing or n or not field:
                    return
                returned = None
                reentered = True
            elif visit and s.get("entry"):
                # A same-seed re-entry after an already timed, complete
                # field read cannot move that acquisition to another map.
                if first_read is None or s["a"] <= first_read or peak != total:
                    return
            visit = key
            if s["scene"] and s["scene"] != "Atlas":
                scene = s["scene"]
            if stashing:
                if n:
                    return
                continue
            if (full is not None or n) and n < peak:
                return
            peak = max(peak, n)
            for stamp, segment, count in extra:
                if count == total:
                    by_run[segment].add(stamp)
            if n:
                times = [stamp for stamp, _, count in extra if count == n]
                if qty == n:
                    times.append(at)
                levels.setdefault(n, min(times, default=s["a"]))
            if qty == total:
                field.add(at)
            continue

        if returned and (returned != key or s.get("entry")):
            return
        returned = key
        if panel not in (None, "vendor", "stash"):
            return
        if s["focus"] != "foreground":
            if not field or panel or n or full is not None:
                return
            interrupted = return_break = True
            continue
        if stash:
            if not (field or arrival or by_run):
                return
            stashing = True
        if stashing:
            # Opening a stash is not itself a transfer. The unchanged
            # stack may remain in the bag across several open/close cycles.
            if n and (reentered or n > remainder):
                return
            # A smaller point could just be one of several stacks. Only
            # a complete split can constrain the amount left after moving.
            if full is not None:
                remainder = full
                cleared = full == 0
            continue
        if (full is not None or n) and n < peak:
            return
        if panel:
            # A vendor cannot establish a stack's origin.
            if not (field or by_run) or n > peak:
                return
        elif n == total:
            if qty == total:
                arrival.add(at)
            if full is not None:
                full_return = True
            levels.setdefault(n, at if qty == total else s["a"])
        peak = max(peak, n)
    if not (visit and returned and scene) or not 0 <= closing_bag <= remainder:
        return
    if paused_before_pickup:
        # Require independent foreground captures, then a complete empty
        # bag at the stash. A town sighting or a later check alone cannot
        # bridge a focus break. Leave both economic timestamps untouched.
        if (len(field) >= 2 and cleared and not interrupted and not reentered
                and not closing_bag):
            return visit[0], scene, "repeated field sightings after focus resumed", levels
        return
    if first_read is not None:
        # This was already booked from a full bag delta, before the first
        # paired wallet check of this session. Never borrow an older wallet.
        if (cleared and full_return and len(field) >= 2 and min(field) <= first_read
                and not reentered and not return_break):
            return visit[0], scene, "field delta before first wallet", levels
        return
    # Origin is established before interacting in town. A vendor-adjacent
    # frame cannot establish origin, and the absence of a later full bag
    # is not evidence against it. Do not carry this exception past a second
    # visit, a focus break on return or an unexplained disappearance.
    if not reentered and not return_break and window[-1].get("panel") in (None, "stash"):
        # Never add the legacy and v1 counts. They may describe one grab.
        for run, times in by_run.items():
            if len(times) >= 2 and len(field) < 2:
                basis = ("repeated probe map sightings and wallet"
                         if isinstance(run, area_probe.ProbeRun)
                         else "repeated guarded map sightings and wallet")
                return visit[0], scene, basis, levels
        if (not cleared or paired_start or not (arrival or full_return)) and len(field) >= 2:
            return visit[0], scene, "repeated map sightings and wallet", levels
    if not cleared or paired_start:
        return
    # Repeated full-bag ticks may all describe one read. Require distinct
    # grab times, and corroborate across both sides of a hub focus break.
    if field and (arrival or full_return) and (len(field) >= 2 or not interrupted):
        return visit[0], scene, "map stack before deposit", levels
    if (not field and not interrupted and len(arrival) >= 2 and full_return
            and not reopened_at_home(window, min(arrival))):
        return visit[0], scene, "return bag before deposit", levels


def _first_trip(states, row, check, points, runs):
    """An already settled, inventory-timed delta can precede the first wallet.

    Only narrow its location when the full bag pair is still available.
    First-seen stored wealth and receipts timed at sync never qualify.
    """
    name, total, at = row["item"], row["delta"], row["t"]
    end, wallet = check[:2]
    if (at >= end or row["seen"] in ("Wallet check", "Edit") or not wallet
            or wallet.get(name, 0) < total or bag_units(check, name) != 0):
        return
    prior = source = None
    for s in states:
        if s["a"] > at:
            break
        if not s.get("bag"):
            continue
        view = json.loads(s["bag"])
        if s["a"] == at:
            if (not view["stash"] and view["counts"].get(name) == total
                    and s["wallet"] == "visible" and s["kind"] == "map"
                    and s["scene"] == row["seen"]):
                source = s
            break
        prior = s if (not view["stash"] and not view["counts"].get(name)
                      and s["kind"] in ("town", "hideout") and not s.get("panel")
                      and s["wallet"] == "visible" and s["focus"] == "foreground") else None
    if prior and source:
        window = [s for s in states if prior["a"] <= s["a"] <= end]
        if window[-1]["b"] >= end and window[-1]["kind"] in ("town", "hideout"):
            return _map_trip(window, name, total, points, 0, runs, first_read=at,
                             lower=prior["a"], upper=end)


def _wallet_at(anchors, since, at, item):
    """A bag-only recheck can reuse a total, never across a failed comparison."""
    for stamp, wallet, _, *rest in reversed(anchors):
        if not since <= stamp <= at:
            continue
        scope = rest[0] if rest else None
        if comparison_blocked(scope, item):
            return None
        if wallet is not None and covered({item}, scope):
            return wallet
        if wallet is None and scope and item in scope.get("rechecked", {}):
            return scope["rechecked"]
    return None


def _windows(states):
    """Index the ordered, disjoint timeline once for all settled items."""
    starts = [s["a"] for s in states]
    stops = [s["b"] for s in states]
    logins = [s["a"] for s in states if s.get("login")]

    def between(left, right):
        return states[bisect_right(stops, left):bisect_right(starts, right)]

    def crossed_login(left, right):
        return bisect_right(logins, right) > bisect_right(logins, left)

    return between, crossed_login


def _map_deposits(states, rows, anchors, points, checks, runs, between):
    # A full inventory may already have timed part of a gain. Reconcile the
    # entire item at one check before annotating any of its component rows.
    groups = defaultdict(list)
    for r in rows:
        if r["confirmed"] is not None:
            groups[r["confirmed"], r["item"]].append(r)
    for (end, name), group in groups.items():
        if any(r["area"] or r.get("allocation") or r.get("non_field") or r["delta"] <= 0
               or r["seen"] == "Edit" or r["t"] > end for r in group):
            continue
        check = checks.get(end)
        start = opening_for(anchors, end, name)
        if check and end == anchors[0][0] and len(group) == 1:
            row = group[0]
            match = _first_trip(states, row, check, points, runs)
            if match:
                code, scene, basis, _ = match
                row.update(area=code, scene=scene, inferred=True, basis=basis, observed_at=row["t"])
            continue
        remaining = bag_units(check, name)
        if (remaining is None or not check[1] or bag_units(start, name) != 0
                or any(r["t"] <= start[0] for r in group)):
            continue
        wallet = _wallet_at(anchors, states[0]["a"], start[0], name)
        total = sum(r["delta"] for r in group)
        # A covered partial explicitly checked both sides even for an
        # opening zero absent from the sparse wallet. Legacy reads may not.
        if (wallet is None or (name not in wallet and not partial_check(start))
                or check[1].get(name, 0) - wallet.get(name, 0) != total):
            continue
        window = between(start[0], end)
        if (not window or window[0]["a"] > start[0] or window[-1]["b"] < end
                or window[-1]["kind"] not in ("town", "hideout")):
            continue
        match = _map_trip(window, name, total, points, remaining, runs,
                          lower=start[0], upper=end)
        if not match or len({r["t"] for r in group}) != len(group):
            continue
        code, scene, basis, levels = match
        qty, times = 0, []
        for r in sorted(group, key=lambda r: r["t"]):
            qty += r["delta"]
            if (r["seen"] not in ("Wallet check", scene) or qty not in levels
                    or not start[0] < levels[qty] <= r["t"]):
                break
            times.append((r, levels[qty]))
        else:
            for r, at in times:
                r.update(area=code, scene=scene, basis=basis, observed_at=at, inferred=True)


def classify(states, moves, anchors, *, recovery=None, diagnostics=None):
    """Return independent area projections plus the evidence behind the totals."""
    rows = [dict(m) for m in moves]
    if not states:
        return rows
    between, crossed_login = _windows(states)
    counts = Counter((m["confirmed"], m["item"]) for m in rows)
    probes = area_probe.index(states)
    runs = _inventory_runs(states)
    for key, values in probes.items():
        runs.setdefault(key, []).extend(values)
    returns = defaultdict(list)
    points = point_index(states, returns=returns)
    # Conflicting checks at one instant block that comparison. Do not
    # silently pick the last one or suppress unrelated wallet intervals.
    closing = {}
    for anchor in anchors:
        t = anchor[0]
        closing[t] = (t, {}, None, None) if t in closing else anchor
    anchors = list(closing.values())
    for m in rows:
        if m["area"] or m.get("allocation") or m.get("non_field") or m["delta"] <= 0 or m["seen"] == "Edit":
            continue
        if (m["confirmed"] is None or not m["t"] <= m["confirmed"] <= states[-1]["b"]
                or counts[m["confirmed"], m["item"]] != 1):
            continue
        # A different stash page doesn't confirm this item's balance.
        name = m["item"]
        opening = opening_for(anchors, m["t"], name)
        before = bag_units(opening, name)
        if before is None:
            continue
        t = opening[0]
        window = between(t, m["t"])
        if not window or window[0]["a"] > t or window[-1]["b"] < m["t"]:
            continue
        if crossed_login(t, m["confirmed"]):
            continue
        receipt = m["seen"] == "Wallet check"
        check = closing.get(m["confirmed"])
        after = bag_units(check, name)
        scoped = partial_check(opening) or partial_check(check)
        if (check and after is None) or (scoped and not check):
            continue
        if check and receipt:
            wallet = _wallet_at(anchors, states[0]["a"], t, name)
            if (wallet is None or check[1] is None
                    or check[1].get(name, 0) - wallet.get(name, 0) != m["delta"]):
                continue
        if check and receipt and m["t"] == m["confirmed"]:
            try:
                rise = _exchange_rise(window, name, before, after, m["delta"])
            except (TypeError, KeyError, ValueError, IndexError, AttributeError):
                rise = None  # local optional evidence
            if rise:
                m.update(non_field="exchange interval", exchange_observation=rise)
                continue
        if check and after > before + m["delta"]:
            continue
        if receipt and exchange_interval(window, name, before + m["delta"]):
            m["non_field"] = "exchange interval"
            continue
        if probes and not area_probe.bracket(probes, window, name, t, m["t"],
                                             before, m["delta"], points, runs):
            continue
        if check and receipt and m["confirmed"] == m["t"]:
            deposit = _field_deposit(window, name, m["delta"], opening, check, points)
            if deposit:
                m["area"], m["scene"], m["basis"], m["observed_at"] = deposit
                m["inferred"] = True
                continue
            if window[-1]["kind"] not in HUBS:
                # Do not fall back to a weaker first-sighting rule after a
                # contradictory or incomplete in-instance deposit.
                continue
        if any(s.get("panel") in {"exchange", "market", "merchant", "purchase", "buyback"} for s in window):
            continue
        clues = points if check and receipt and m["confirmed"] == m["t"] else None
        evidence = dict(receipt=receipt, points=clues, scoped_base=before if scoped else None)
        match = candidate(window, name, opening[2], m["delta"], **evidence)
        if not match and recovery and receipt and not before:
            recovered = recovery(window, m, t)
            if recovered is not None:
                match = candidate(window, name, opening[2], m["delta"], recovered=recovered, **evidence)
        if (
            match
            and match[3] is not None
            and _conflict_after(window, match[3], name, before + m["delta"],
                                points, after if check else 0)
        ):
            continue
        if match:
            m["area"], m["scene"], m["basis"], m["observed_at"] = match
            m["inferred"] = True
    _map_deposits(states, rows, anchors, points, closing, runs, between)
    from area_flow import reconcile

    reconcile(states, rows, anchors, closing, points, returns, runs, diagnostics,
              getattr(recovery, "samples", None))
    return rows


def project(folder, session, start, states, moves, anchors):
    """Use the same optional native corroboration on the board and in exit reviews."""
    import area_recovery

    return classify(states, moves, anchors, recovery=area_recovery.lookup(folder, session, start, anchors))


def display(folder, session, start, states, moves, anchors, prices, *, retained_tabs=(), review_rows=None,
            report_evidence=None):
    """Return location annotations and reversible estimates, never a combined ledger."""
    import area_items
    import area_recovery

    rows = project(folder, session, start, states, moves, anchors)
    if not states or not anchors or not any(s.get("inventory_v1") or s.get("inventory_probe_v1") for s in states):
        return rows, []
    try:
        samples = None
        if review_rows is not None:
            samples = area_recovery.review_tabs(session, review_rows, states)
        legacy = samples is None
        if legacy:
            samples = area_recovery.recent_tabs(folder, session, start, states[-1]["b"])
        if legacy and retained_tabs:
            # _tab collapses equal native and retained facts by item and
            # capture time. The wallet receives neither source.
            durable = area_recovery.retained_tabs(retained_tabs, session, start, states[-1]["b"])
            samples = (*samples, *durable)
        return area_items.project(states, rows, anchors, samples, prices, report_evidence=report_evidence)
    except (ValueError, KeyError, TypeError, OSError, OverflowError, IndexError) as exc:
        # An optional display hint must never invalidate the priced wallet.
        logging.warning("Item-level area estimates unavailable: %s", exc)
        return rows, []


def area_parts(moves):
    """Only area aggregation expands a shared settlement. No new ledger rows."""
    for m in moves:
        parts = m.get("allocation")
        if not parts or m["area"]:
            yield m
            continue
        if sum(part["units"] for part in parts) != m["delta"]:
            raise ValueError("Unbalanced area allocation")
        for part in parts:
            value = None if m["div"] is None else m["div"] * part["units"] / m["delta"]
            # The financial clock stays on the receipt. A later trip (or
            # unresolved remainder) cannot inherit the first trip's sighting.
            evidence = {k: part[k] for k in ("basis", "observed_at", "tab_at") if k in part}
            yield dict(m, area=part["area"], scene=part["scene"], div=value, delta=part["units"],
                       inferred=bool(part["area"]), **evidence)


def summary(moves, estimates=()):
    def gross(group):
        ups = [m["div"] for m in group if m["delta"] > 0]
        return math.fsum(ups) if None not in ups else None

    # A partially placed movement contributes only its residual to unassigned gross.
    residuals = [p for p in area_parts(moves) if p.get("allocation") and not p["area"]
                 and p.get("inferred") is False]
    hub = [m for m in moves if m.get("non_field")]
    inferred = [m for m in moves if m.get("inferred")]
    offsets = [p for p in estimates if p.get("before_outflow") and not p.get("provisional")]
    direct = [m for m in moves if m["area"] and not m.get("inferred")]
    missing = [m for m in moves if not m["area"] and not m.get("allocation")
               and not m.get("non_field") and not m.get("area_offset")]
    missing.extend(residuals)
    positive = [m for m in missing if m["delta"] > 0]
    priced = [m for m in positive if m["div"] is not None]
    return dict(
        increases=len(positive),
        decreases=len(missing) - len(positive),
        inferred=len(inferred) + sum(bool(m.get("area_offset")) for m in moves),
        inferred_gross=gross(p for p in area_parts(inferred + offsets) if p["area"]),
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
