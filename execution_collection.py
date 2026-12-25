"""Private collection evidence. No writer, financial decision or screen input.

A personal card identifies what was available. A separate bag transition
can show a pickup. Preserve both even when settlement cannot be proved.
"""
from collections import Counter, defaultdict

from execution_evidence import elapsed, key, units
from execution_replay import _safe_exchange
from gold_activities import activity


def _item(point):
    """Decode only individually positive cells and explicit clear squares."""
    mask = point.get("mask")
    out = {}
    if not isinstance(mask, str) or len(mask) != 60 or set(mask) - set("+qhiosug?."):
        return None
    for i, name, count, score in point.get("items", ()):
        if (
            not 0 <= units(i) < 60
            or i in out
            or not isinstance(name, str)
            or not name
            or not 0 <= score <= 1.00001
        ):
            return None
        if mask[i] == "+":
            out[i] = (name, units(count, 1))
        elif mask[i] in "qh" and count is None:
            out[i] = (name, None)
        else:
            return None
    if any(index not in out for index, c in enumerate(mask) if c in "+qh"):
        return None
    art = dict(point.get("art", ()))
    return [(c, *out.get(i, (None, None)), art.get(i)) for i, c in enumerate(mask)]


def _rises(old, new):
    """Never backsolve from a wallet, an unknown cell or a disappearing icon."""
    amounts = Counter()
    affected = []
    for i, (a, b) in enumerate(zip(old, new)):
        if a == b:
            if a[0] not in ".+" and not a[3]:
                return None
            continue
        if b[0] != "+" or (a[0] != "." and (a[0] != "+" or a[1] != b[1])):
            return None
        amount = b[2] - (a[2] or 0)
        if amount <= 0:
            return None
        amounts[b[1]] += amount
        affected.append(i)
    if not amounts:
        return None
    # A held unrelated item may stay unchanged. An unreadable quantity of
    # the moving currency could hide a stack split or merge.
    if any(c in "qh" and name in amounts for c, name, _, _ in new):
        return None
    return amounts, affected


def _guard(f):
    p = f["point"]
    if (
        not f.get("session")
        or not f.get("captured")
        or not f.get("received")
        or not 0 <= elapsed(f["captured"], f["received"]) <= 1.5
        or f["focus"] != "foreground"
        or f["host_panel"] != "exchange"
        or activity(f["host_area"]) not in ("hideout", "town")
        or not f.get("host_seed")
        or p.get("area") not in (None, f["host_area"])
        or p.get("seed") not in (None, f["host_seed"])
        or p.get("context_gap")
        or p.get("gap")
        or p.get("warning")
        or p.get("panel") not in ("exchange", "bag")
        or p.get("panel_at_receipt", "exchange") != "exchange"
        or p.get("cursor")
        or p.get("cursor_filtered")
        or not p.get("opening")
        or (p.get("held") and "h" not in p.get("mask", ""))
        or not p.get("id")
    ):
        return None
    return f["session"], f["host_area"], f["host_seed"], p["opening"], p.get("generation")


def _adjacent(a, b):
    left, right = a["facts"], b["facts"]
    origin = _guard(left)
    if not origin or origin != _guard(right) or not 0 < elapsed(a["at"], b["at"]) <= 1.5:
        return False
    x, y = (str(f["point"]["id"]).rsplit("/", 1) for f in (left, right))
    # IDs within one opening may skip suppressed unchanged polls. Loss and
    # resets are separate gap records. Never bridge a different reader run.
    return (
        len(x) == len(y) == 2
        and bool(x[0])
        and x[0] == y[0]
        and x[1].isdecimal()
        and y[1].isdecimal()
        and int(x[1]) < int(y[1])
    )


def _targets(view, report):
    support = view.get("support") or {}
    if support.get("conversions") == "supported_conversions":
        legs = report["forecast"]["best_loop"]["orders"]
        for item in support["personal_orders"]:
            leg = item["leg"]
            linked = [
                order
                for order in view["orders"]
                if order["leg"] == leg and order["posting_proofs"][1] in item["card_ids"]
            ]
            yield dict(
                leg=leg,
                order_id=linked[0]["order_id"] if len(linked) == 1 else key("card", item["first_id"]),
                state="completed",
                first_terminal=item["terminal"],
                terminal_bounds=item["terminal_bounds"],
                first_display=item["terminal_counters"],
                witness=item["card_ids"],
                post=item["first_id"],
                **{k: legs[leg - 1][k] for k in ("offered", "requested", "give", "take")},
            )
    else:
        for order in view["orders"]:
            yield dict(
                order,
                witness=order.get("terminal_witnesses", order["posting_proofs"]),
                post=order["posting_proofs"][1],
            )


def _terminal_candidates(targets, by_id):
    for target in targets:
        for rid in target["witness"]:
            r = by_id.get(rid)
            if not r or r["kind"] != "card" or r["source"] != "order_cards":
                continue
            f = r["facts"]
            if (
                f.get("label") in ("completed", "cancelled")
                and f["label"] == target["state"]
                and all(f.get(k) == target[k] for k in ("give", "take", "offered", "requested"))
                and "counter_conflict" not in (f.get("reasons") or [])
            ):
                yield target, r


def _link(witnesses, currency, session, at):
    options = {}
    for order, r in witnesses:
        if r["facts"].get("session") != session or not 0 <= elapsed(r["at"], at) <= 2:
            continue
        for field, role, badge in [
            ("take", "received", "buy_badge"),
            ("give", "returned", "sell_badge"),
        ]:
            if order[field] != currency:
                continue
            n = (order.get("first_display") or {}).get(badge)
            if n == 0 or (n is None and (role == "returned" or order["state"] == "cancelled")):
                continue
            ident = order["order_id"], role
            if ident not in options or r["at"] > options[ident][1]["at"]:
                options[ident] = order, r, role, n
    if len(options) == 1:
        return next(iter(options.values()))


def _blocked(rows, lo, hi, session, area, order=None):
    possible_credit = False
    for r in rows:
        f = r["facts"]
        if r["kind"] == "context":
            if f["stop"] < lo or f["start"] > hi:
                continue
            if (
                f.get("session") != session
                or f.get("focus") != "foreground"
                or f.get("area") != area
                or f.get("panel") != "exchange"
            ):
                return True
        elif lo <= r["at"] <= hi:
            if r["kind"] == "gold" and f.get("net") != 0:
                # A simultaneous return may show the unused request fee.
                # Only allow one compatible observation. This cannot create
                # a credit or change either fee calculation.
                buy = (order.get("first_display") or {}).get("buy_badge") if order else None
                if (
                    possible_credit
                    or buy is None
                    or not order.get("unit_fee")
                    or not f.get("net")
                    or f["net"] < 0
                    or f.get("segment") != session
                    or f.get("context") != "hideout"
                    or f.get("visibility") != "visible"
                    or f.get("crossed_areas") != []
                    or not f.get("previous_utc")
                    or not 0 < elapsed(f["previous_utc"], r["at"]) <= 5
                    or f["net"] != (order["requested"] - buy) * order["unit_fee"]
                ):
                    return True
                possible_credit = True
            if r["kind"] == "gap" and f.get("reason") != "partial_card":
                return True
            if r["kind"] == "panel" and (f.get("visible_count") or 0) > 1:
                return True
    return False


def _transition(rows, witnesses, first, second, repeat, old, new):
    if old is None or new is None or not _adjacent(first, second):
        return
    diff = _rises(old, new)
    if not diff:
        return
    changes, cells = diff
    f = second["facts"]
    lo, hi = first["at"], second["at"]
    records = []
    for currency, qty in changes.items():
        linked = _link(witnesses, currency, f["session"], hi)
        if not linked:
            return
        order, card, role, badge = linked
        if _blocked(rows, min(card["at"], lo), hi, f["session"], f["host_area"], order):
            return
        # A different personal card, including another order in the same
        # slot, can explain the change. Never bind by amount alone.
        if any(
            r["kind"] == "card"
            and min(lo, card["at"]) <= r["at"] <= hi
            and r["id"] not in order["witness"]
            for r in rows
        ):
            return
        proof = [first["id"], second["id"], card["id"]]
        if badge is None:
            # A hidden payout needs another stable positive read. A quote
            # is never substituted for the missing counter.
            if (
                not repeat
                or not _adjacent(second, repeat)
                or _blocked(rows, hi, repeat["at"], f["session"], f["host_area"])
            ):
                return
            check = _item(repeat["facts"]["point"])
            if not check or any(check[i] != new[i] for i in cells):
                return
            proof.append(repeat["id"])
        records.append(
            dict(
                order_id=order["order_id"],
                leg=order["leg"],
                role=role,
                currency=currency,
                quantity=qty,
                bounds=[max(lo, order["terminal_bounds"][0]), hi],
                proof=proof,
                cells=[i for i in cells if new[i][1] == currency],
                basis="bag cells",
                session=f["session"],
                source=second["source"],
                available=max(
                    x["facts"]["available"]
                    for x in [first, second] + ([repeat] if len(proof) > 3 else [])
                ),
                location="source"
                if first["facts"]["point"].get("area") and f["point"].get("area")
                else "host only",
                area=f["host_area"],
                seed=f["host_seed"],
            )
        )
    if len({rec["order_id"] for rec in records}) == 1:
        yield from records


def _old_receipts(view, by_id):
    for order in view["orders"]:
        for p in order["pickups"]:
            before, after, _ = p["proof"]
            f = by_id[after]["facts"]
            role = p["role"]
            yield dict(
                order_id=order["order_id"],
                leg=order["leg"],
                role=role,
                currency=order["give" if role == "returned" else "take"],
                quantity=p["quantity"],
                bounds=[
                    min(max(order["terminal_bounds"][0], by_id[before]["facts"]["start"]), p["at"]),
                    p["at"],
                ],
                proof=p["proof"],
                basis="exchange bag totals",
                session=f["session"],
                area=f.get("area"),
                available=by_id[after]["at"],
            )


def _snapshot(rows, witnesses):
    """Older complete bag totals can bracket one aggregate change.

    Positive-only cell sightings are never complete snapshots.
    """
    snapshots = {}
    for r in rows:
        f = r["facts"]
        if r["kind"] == "context" and f.get("bag") and not f["bag"].get("stash"):
            snapshots[(f["session"], f["start"])] = r
    seq = sorted(snapshots.values(), key=lambda e: e["facts"]["start"])
    for first, second in zip(seq, seq[1:]):
        a, b = first["facts"], second["facts"]
        # The stop time may be a later extension of the same stale sample.
        lo, hi = a["start"], b["start"]
        if (
            a["session"] != b["session"]
            or a.get("area") != b.get("area")
            or activity(b.get("area")) not in ("hideout", "town")
            or not 0 < elapsed(lo, hi) <= 5
            or _blocked(rows, lo, hi, b["session"], b["area"])
        ):
            continue
        if not all(_safe_exchange(q) for q in (a, b)):
            continue
        x, y = a["bag"]["counts"], b["bag"]["counts"]
        diff = {
            k: units(y.get(k, 0)) - units(x.get(k, 0)) for k in set(x) | set(y) if x.get(k) != y.get(k)
        }
        if len(diff) != 1:
            continue
        currency, qty = next(iter(diff.items()))
        link = _link(witnesses, currency, b["session"], hi)
        if not link or qty <= 0:
            continue
        order, card, role, badge = link
        if (
            qty != badge
            or _blocked(rows, min(lo, card["at"]), hi, b["session"], b["area"])
            or any(
                r["kind"] == "card"
                and min(lo, card["at"]) <= r["at"] <= hi
                and r["id"] not in order["witness"]
                for r in rows
            )
        ):
            continue
        yield dict(
            order_id=order["order_id"],
            leg=order["leg"],
            role=role,
            currency=currency,
            quantity=qty,
            bounds=[max(lo, order["terminal_bounds"][0]), hi],
            proof=[first["id"], second["id"], card["id"]],
            basis="aggregate bag change",
            session=b["session"],
            area=b["area"],
            available=second["at"],
        )


def _points(rows, witnesses, issues):
    streams = defaultdict(list)
    seen = {}
    invalid = set()
    points = (
        r
        for r in rows
        if r["kind"] == "inventory_point" and r["source"] in ("inventory_v1", "inventory_probe_v1")
    )
    for r in sorted(points, key=lambda p: (p["at"], p["facts"]["available"])):
        f = r["facts"]
        source_id = f["point"].get("id")
        if source_id:
            ident = (f["session"], r["source"], source_id)
            if ident in seen:
                # A second receipt can corroborate the same immutable sample.
                # Keep the first observation and its original availability.
                old = seen[ident]
                if dict(old, point=None, received=None, available=None) == dict(
                    f, point=None, received=None, available=None
                ) and dict(old["point"], receipt=None) == dict(f["point"], receipt=None):
                    continue
                invalid.add(ident)
                issues.append("conflicting inventory source identity")
            seen[ident] = f
        streams[r["source"]].append(r)

    def grid(r):
        f = r["facts"]
        if (f["session"], r["source"], f["point"].get("id")) in invalid:
            return None
        try:
            return _item(f["point"])
        except (ValueError, TypeError, KeyError, IndexError, OverflowError):
            issues.append("invalid inventory grid")
            return None

    # A supplemental probe can corroborate the same change on a different
    # clock. Never add two streams together or bridge different openings.
    for source in ("inventory_v1", "inventory_probe_v1"):
        events = streams[source]
        if not events:
            continue
        # Keep only adjacent grids. A long-open attempt may span many visits.
        old = grid(events[0])
        for i, (first, second) in enumerate(zip(events, events[1:])):
            repeat = events[i + 2] if i + 2 < len(events) else None
            new = grid(second)
            if repeat and invalid and grid(repeat) is None:
                repeat = None
            yield from _transition(rows, witnesses, first, second, repeat, old, new)
            old = new
        return


def _seen(rows, witnesses):
    """A positive-only feed preserves a sighting. No before count is implicit."""
    result = []
    for r in rows:
        f = r["facts"]
        if (
            r["kind"] != "inventory_point"
            or r["source"] != "bag_cells"
            or f["point"].get("cursor_filtered")
            or f["focus"] != "foreground"
            or f["host_panel"] != "exchange"
            or activity(f["host_area"]) not in ("town", "hideout")
        ):
            continue
        for item in f["point"].get("items", []):
            link = _link(witnesses, item["item"], f["session"], r["at"])
            if link:
                result.append(
                    dict(
                        leg=link[0]["leg"],
                        currency=item["item"],
                        visible=units(item["quantity"], 1),
                        cell=[item["row"], item["column"]],
                        at=r["at"],
                        proof=r["id"],
                    )
                )
    return result


def _counter_changes(witnesses):
    """Record a shrinking payout separately. It cannot also count as a bag transfer."""
    last = {}
    for order, card in sorted(witnesses, key=lambda x: x[1]["at"]):
        f = card["facts"]
        for badge in ("buy_badge", "sell_badge"):
            value = f.get(badge)
            if value is None or (
                f.get("occluded") and (f.get("field_visibility") or {}).get(badge) != "visible"
            ):
                continue
            identity = (order["order_id"], f.get("session"), badge)
            before = last.get(identity)
            if before and 0 < elapsed(before["at"], card["at"]) <= 2 and before["facts"][badge] > value:
                yield dict(
                    order_id=order["order_id"],
                    leg=order["leg"],
                    badge=badge,
                    before=before["facts"][badge],
                    after=value,
                    bounds=[before["at"], card["at"]],
                    proof=[before["id"], card["id"]],
                )
            last[identity] = card


def attach(view, report, rows):
    """A shadow annotation only. Never completes a route or authorizes funds."""
    if view["confidence"] in ("conflict", "uncertain"):
        return
    support = view.get("support") or {}
    end = (view.get("bounds") or support.get("wallet") or {}).get("end")
    if end:
        rows = [r for r in rows if r["at"] <= end]
    by_id = {r["id"]: r for r in rows}
    targets = list(_targets(view, report))
    if not targets:
        return
    witnesses = list(_terminal_candidates(targets, by_id))
    supported = support.get("conversions") == "supported_conversions"
    fixed = [] if supported else list(_old_receipts(view, by_id))
    result = dict(
        schema="execution-collection/v1",
        disputed=False,
        counter_changes=list(_counter_changes(witnesses)),
        orders=[],
        withdrawals=fixed,
        issues=[],
        claims=[],
        sightings=[],
        complete=False,
    )
    by_order = defaultdict(list)
    for rec in fixed:
        by_order[rec["order_id"]].append(rec)
    if witnesses and not view.get("totals"):
        try:
            result["sightings"] = _seen(rows, witnesses)
            candidates = list(_points(rows, witnesses, result["issues"]))
            if supported and not any(
                e["kind"] == "inventory_point" and e["source"] != "bag_cells" for e in rows
            ):
                candidates = list(_snapshot(rows, witnesses))
            for rec in candidates:
                if rec["order_id"] not in {p["order_id"] for p in fixed}:
                    by_order[rec["order_id"]].append(rec)
        except (KeyError, TypeError, ValueError, IndexError, AttributeError) as exc:
            result["issues"].append(f"unusable inventory observation: {exc}")
    for order in targets:
        oid = order["order_id"]
        events = by_order[oid]
        amounts = Counter()
        counters = order.get("first_display") or {
            name: entry["value"] for name, entry in order.get("badges", {}).items() if entry
        }
        for rec in events:
            amounts[rec["role"]] += rec["quantity"]
        received, returned = amounts["received"], amounts["returned"]
        expected = counters.get("buy_badge")
        refund = counters.get("sell_badge")
        state = "partial fill" if order.get("partials") else "posted"
        if order.get("first_terminal"):
            state = "collectible"
        if events and events[0]["basis"] == "exchange bag totals":
            state = "collected" if order["progress"] == "collected" else "partial withdrawal"
        elif events:
            if received > (expected if expected is not None else order["requested"]) or returned > (
                refund or 0
            ):
                result["issues"].append("withdrawal quantities exceed one card")
                amounts.clear()
            else:
                result["withdrawals"].extend(events)
                state = "partial withdrawal"
                if received == expected and returned == refund:
                    state = "displayed quantities collected"
                elif received and (expected is None or received == expected):
                    state = "payout supported"
        result["orders"].append(
            dict(
                order_id=oid,
                leg=order["leg"],
                give=order["give"],
                take=order["take"],
                posted_proof=order["post"],
                terminal=order.get("first_terminal"),
                terminal_bounds=order.get("terminal_bounds"),
                card=order["state"],
                counters=counters,
                progress=state,
                quantities=dict(amounts),
            )
        )
    # Reserve a source point once even after redelivery on a different poll.
    claims = set()
    for movement in result["withdrawals"]:
        after = by_id[movement["proof"][1]]
        f = after["facts"]
        if after["kind"] == "inventory_point":
            claim = key(after["source"], f["session"], f["point"]["id"])
        else:
            claim = key("snapshot", f["session"], f["start"], movement["currency"])
        movement["claim"] = claim
        claims.add(claim)
    result["claims"] = sorted(claims)
    result["complete"] = (
        all(o["progress"] in ("collected", "displayed quantities collected") for o in result["orders"])
        and not result["issues"]
        and targets[-1]["state"] == "completed"
        and {o["leg"] for o in targets}
        == set(range(1, len(report["forecast"]["best_loop"]["orders"]) + 1))
    )
    view["collection"] = result
