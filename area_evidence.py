"""Read-only location estimates. Never change a ledger movement's amount or observed time."""
from collections import Counter
import json
import math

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
            if prior and prior[0] == s["code"] and (separated or view["counts"] != prior[1]):
                yield s["code"], view["counts"] == prior[1]
            prior, separated = (s["code"], view["counts"]), False
        elif s.get("wallet") == "hidden":
            separated = True


def candidate(spans, item, before, delta, *, receipt):
    """Only one possible field visit, with intact collection and no economic action.

    A corroborated lower bound can place an item *before* later vendor/stash
    activity. Such bounds cannot establish a decrease or the absence of an item.
    """
    visit = None
    origin = None
    entered = False
    last = None
    for s in spans:
        if last is not None and s["a"] > last:
            return
        last = s["b"]
        if (
            s["focus"] != "foreground"
            or s.get("login")
            or not s["code"]
            or s["kind"] in UNRESOLVED
            or s.get("unreliable")
        ):
            return
        view = json.loads(s["bag"]) if s.get("bag") else None
        panel = s.get("panel")
        if panel or (view and view["stash"]):
            if not entered and panel in (None, "stash") and view and view["counts"] == before:
                continue
            # The closing paired check itself is allowed. Do not infer earnings
            # from a stash transfer alone.
            if receipt and visit and panel == "stash" and s["kind"] in HUBS:
                continue
            return
        entered = True
        if s["kind"] in HUBS:
            if s["kind"] not in ("town", "hideout"):
                return
            if view and not visit and view["counts"] != before:
                return
            if visit and origin:
                visible = view["counts"] if view else s.get("bag_items", {})
                if visible.get(item) == before.get(item, 0) + delta:
                    return origin
                if view and view["counts"].get(item, 0) != before.get(item, 0):
                    return
                if view:
                    origin = None
            continue
        key = (s["code"], s.get("seed"))
        if visit and (visit != key or s.get("entry")):
            return
        visit = key
        if s["scene"] and s["scene"] != "Atlas":
            origin = (s["code"], s["scene"])
        visible = view["counts"] if view else s.get("bag_items", {})
        count = visible.get(item, 0)
        if count > before.get(item, 0) + delta:
            return
        if count == before.get(item, 0) + delta:
            return origin
        if view:
            if count != before.get(item, 0):
                return
            # A full read still showing the baseline rules out earlier pickup.
            origin = None
    return origin


def classify(states, moves, anchors):
    """Return independent area projections plus the evidence behind the totals."""
    rows = [dict(m) for m in moves]
    counts = Counter((m["confirmed"], m["item"]) for m in rows)
    for m in rows:
        if m["area"] or m["delta"] <= 0 or m["seen"] == "Edit":
            continue
        if m["confirmed"] is None or counts[m["confirmed"], m["item"]] != 1:
            continue
        # The previous paired check is a safe opening only in this session.
        opening = next((a for a in reversed(anchors) if a[0] < m["t"]), None)
        if not opening or opening[2] is None:
            continue
        t, _, before, *scope = opening
        if scope and scope[0]:
            src, name = scope[0], m["item"]
            if (
                name in src.get("held", [])
                or name in src.get("deferred", [])
                or (src.get("panel") != "currency" and name not in src.get("confirmed", []))
                or (
                    src.get("panel") == "currency"
                    and dedicated_page(name)
                    and name not in src.get("paired_items", [])
                )
            ):
                continue
        window = [s for s in states if s["b"] > t and s["a"] <= m["t"]]
        if not window or window[0]["a"] > t or window[-1]["b"] < m["t"]:
            continue
        if any(s.get("login") for s in states if t < s["a"] <= m["confirmed"]):
            continue
        match = candidate(window, m["item"], before, m["delta"], receipt=m["seen"] == "Wallet check")
        if match:
            m["area"], m["scene"] = match
            m["inferred"] = True
    return rows


def summary(moves):
    missing = [m for m in moves if not m["area"]]
    positive = [m for m in missing if m["delta"] > 0]
    priced = [m for m in positive if m["div"] is not None]
    return dict(
        increases=len(positive),
        decreases=len(missing) - len(positive),
        inferred=sum(bool(m.get("inferred")) for m in moves),
        direct=sum(bool(m["area"]) and not m.get("inferred") for m in moves),
        pending=sum(m["confirmed"] is None for m in moves),
        wallet=sum(m["seen"] == "Wallet check" for m in missing),
        bag=sum(m["seen"] not in ("Wallet check", "Edit") for m in missing),
        gross=math.fsum(m["div"] for m in priced) if priced or not positive else None,
        unpriced=len(positive) - len(priced),
        largest=max(priced, key=lambda m: m["div"], default=None),
    )
