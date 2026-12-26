"""Derive observation candidates from one private stream. No posting or allocation."""
from collections import Counter
from hashlib import sha256
import json


def digest(*parts):
    return sha256(
        json.dumps(parts, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()[:32]


def event(scope, kind, t, proof, reason, evidence, **fields):
    return dict(
        v=1,
        **scope,
        kind=kind,
        t=t,
        proof=proof,
        status="review" if reason else "clear",
        id=digest(scope, kind, proof[0]),
        evidence=dict(reason=reason, **evidence),
        **fields,
    )


def signature(read):
    if read:
        return tuple(read[k] for k in ("item", "quantity", "price", "currency"))


def sales(scope, frames, cadence):
    """Oldest rows scroll off the top. A row with a covered label can persist.

    Positive multiplicity must come from simultaneous buttons, a clear break,
    or an observed change in the ordered text. Never count OCR calls.
    """
    active = []
    tracks = []
    last = blank = prev = None
    gap = False
    notifications = [f for f in frames if f["kind"] in ("gap", "notice")]
    for idx, f in enumerate(notifications):
        t = f["t"]
        if f["kind"] == "gap":
            gap = True
            for a in active:
                a["issue"] = "interrupted visibility"
            continue
        rows = f["rows"]
        if last is not None and t - last > max(1.6, cadence * 1.6):
            gap = True
        last = f.get("through", t)
        if not rows:
            if blank is None:
                blank = t
            if last - blank >= 0.42 or cadence >= 2:
                active = []
                gap = False
            prev = last
            continue
        if len({r["side"] for r in rows}) > 1:
            gap = True
        if gap:
            for a in active:
                a["issue"] = "unobserved boundary"
            active = []
        # A single blocked button must not create a second copy on its return.
        # Keep the proof in raw observations, rather than assigning it twice.
        if len(rows) < len(active) and idx + 1 < len(notifications):
            following = notifications[idx + 1]
            if (
                len(following.get("rows", [])) == len(active)
                and following["t"] - t < 0.7
            ):
                for a in active:
                    a["issue"] = "temporary row loss"
                continue
        n = min(len(rows), len(active))
        keys = [signature(r.get("read")) for r in rows]
        while n and any(
            a["key"] and k and a["key"] != k for a, k in zip(active[-n:], keys)
        ):
            n -= 1
        # OCR flicker in a stationary row is not proof of replacement.
        conflict = bool(active and n < min(len(active), len(rows)))
        if conflict and len(rows) == len(active) and not n:
            later = notifications[idx + 1] if idx + 1 < len(notifications) else {}
            if [signature(r["read"]) for r in later.get("rows", [])] != keys:
                n = len(rows)
        if conflict:
            for a in active:
                a["issue"] = "ambiguous replacement"
        visible = active[-n:] if n else []
        for j, (key, row) in enumerate(zip(keys, rows)):
            if j >= n:
                track = dict(
                    key=key,
                    obs=[],
                    start=t,
                    earliest=prev,
                    issue=(
                        "coverage gap"
                        if gap
                        else "ambiguous replacement"
                        if conflict
                        else None
                    ),
                )
                tracks.append(track)
                visible.append(track)
            track = visible[j]
            track["key"] = track["key"] or key
            track["obs"].append((t, f["id"] + f"/row/{j}", row))
        prev, active, blank, gap = last, visible, None, False

    for a in tracks:
        obs = a["obs"]
        if not a["key"]:
            # Preserve unrelated / unreadable notifications without minting a sale.
            yield event(
                scope,
                "gap",
                a["start"],
                [r[1] for r in obs],
                "unresolved notification",
                dict(last=obs[-1][0]),
            )
            continue
        item, units, price, currency = a["key"]
        reads = [o for o in obs if signature(o[2]["read"]) == a["key"]]
        reason = a["issue"]
        if len({o[0] for o in reads}) < 2 or reads[-1][0] - reads[0][0] < 0.1:
            reason = reason or "single legible observation"
        yield event(
            scope,
            "sale",
            a["start"],
            [o[1] for o in obs],
            reason,
            dict(
                earliest=a["earliest"],
                last=obs[-1][0],
                legible=len(reads),
                row=int(obs[0][1].split("/")[-1]),
                samples=len(obs),
                quantity_printed=reads[0][2]["read"]["quantity_printed"],
            ),
            item=item,
            units=units,
            amount=price,
            currency=currency,
        )


def summarize(f):
    counts = [Counter(), Counter()]
    issues = set()
    for x in f["items"]:
        if x.get("name"):
            counts[x["side"] == "bag"][x["name"]] += x.get("n", 0)
            if x["reason"]:
                issues.add(x["name"])
    return counts, issues


def visits(frames):
    """Only compare visible frames from one uninterrupted Earnings opening."""
    group = []
    for f in frames:
        if f["kind"] not in ("balance", "gap"):
            continue
        visible = f["kind"] == "balance" and f.get("visible")
        if group and (
            not visible
            or f.get("page_gap")
            or f.get("stream") != group[-1].get("stream")
            or f.get("opening") != group[-1].get("opening")
            or f["t"] - group[-1]["t"] > 2.5
        ):
            yield group
            group = []
        if visible:
            group.append(f)
    if group:
        yield group


def collections(scope, frames):
    """The original paired confirmation rules remain the only path to a collection."""
    for group in visits(frames):
        yield from _visit(scope, group)


def _obscured(pair):
    # A moving cursor can cover an otherwise empty cell. Require an independent
    # view of that exact cell as empty while every identified stack stays put.
    layouts, blocked, occupied = [], [], []
    for f, _, _ in pair:
        if any("merchant " not in p for p in f["problems"]):
            return True
        layouts.append(
            {
                (x["side"], x["slot"], x["name"], x.get("n"))
                for x in f["items"]
                if x.get("name")
            }
        )
        blocked.append(
            {
                x["slot"]
                for x in f["items"]
                if x["side"] == "merchant" and not x.get("name")
            }
        )
        occupied.append({x["slot"] for x in f["items"] if x["side"] == "merchant"})
    return bool(
        layouts[0] != layouts[1]
        or blocked[0] & occupied[1]
        or blocked[1] & occupied[0]
        or max(map(len, blocked)) > 3
    )


def _bag_minimum(f, asset):
    # These readers can see the same stack. Never add their totals, or
    # count the same native position twice. Older frames lack bag_cells.
    positive = (f.get("positive_only") or {}).get(asset, 0)
    cells = {
        (x["row"], x["column"]): x["quantity"]
        for x in f.get("bag_cells", ())
        if x["item"] == asset
    }
    visible = 0
    if f["controls"]["bag"] >= 0.70:
        visible = sum(
            x["n"]
            for x in f["items"]
            if x["side"] == "bag" and x.get("name") == asset and not x.get("reason")
        )
    return max(positive, sum(cells.values()), visible)


def other_held_stack(x, asset):
    """Only a digits-only rejection retains a verified, different identity."""
    return (
        asset and x.get("name") and x["name"] != asset and x.get("reason") == "digits"
    )


def conflicting_amount(frames, asset, source, bag_start, bag_end, *, fixed_total=True):
    """Reject a withdrawal path that contradicts the ordered, paired captures.

    A transfer conserves page + bag for this asset. Carry only the minimum
    possible bag forward. Its upper bound (total minus the visible page)
    applies to this capture alone, since more can be collected afterwards.
    Review clues with two incomplete endpoints lack a fixed combined total.
    """
    total = source + bag_start
    floor = bag_start
    for f in frames:
        page = [x for x in f["items"] if x["side"] == "merchant"]
        subtotal = sum(
            x["n"] for x in page if x.get("name") == asset and not x.get("reason")
        )
        if subtotal > source:
            return True
        if all(
            (x.get("name") and not x.get("reason")) or other_held_stack(x, asset)
            for x in page
        ):
            source = subtotal
            if fixed_total:
                floor = max(floor, total - subtotal)
        floor = max(floor, _bag_minimum(f, asset))
        if f.get("native_bag") is not None:
            amount = f["native_bag"].get(asset, 0)
            if amount < floor:
                return True
            floor = amount
        if floor > bag_end or (fixed_total and floor + subtotal > total):
            return True
    return False


def _visit(scope, group):
    if not group:
        return
    states = [(f, *summarize(f)) for f in group]
    anchors = []
    for left, right in zip(states, states[1:]):
        a, b = left[0], right[0]
        if 0.06 <= b["t"] - a["t"] <= 0.55 and left[1] == right[1]:
            if min(a["controls"]["bag"], b["controls"]["bag"]) < 0.70:
                continue
            anchors.append((left, right))
    if not anchors:
        yield event(
            scope,
            "gap",
            group[0]["t"],
            [group[0]["id"]],
            "no stable merchant pair",
            dict(last=group[-1]["t"]),
        )
        return
    start = anchors[0]
    moved = False
    for finish in anchors[1:]:
        (a, before, _), (b, _, _) = start
        (c, after, _), (d, _, _) = finish
        if before == after:
            # Keep the most recent clean pair preceding the change.
            if not any(r["problems"] for r in (c, d)):
                start = finish
            continue
        currencies = sorted(
            k
            for k in set().union(*before, *after)
            if any(old[k] != new[k] for old, new in zip(before, after))
        )
        withdrawals = [k for k in currencies if before[0][k] > after[0][k]]
        if not withdrawals:
            continue
        reason = None
        if any(
            before[0][k] - after[0][k] != after[1][k] - before[1][k]
            or before[0][k] <= after[0][k]
            for k in currencies
        ):
            reason = "inconsistent panel changes"
        if any(set(currencies) & bad for _, _, bad in (*start, *finish)):
            reason = "uncertain digits or artwork"
        if any("inventory landmark" in p for r in (a, b, c, d) for p in r["problems"]):
            reason = "inventory not verified"
        if _obscured(start) or _obscured(finish):
            reason = reason or "obstruction or unknown slot"
        for f, values, _ in (*start, *finish):
            if f.get("native") and (
                f.get("native_bag") is None
                or any(f["native_bag"].get(k, 0) != values[1][k] for k in currencies)
            ):
                reason = "native bag incomplete or disagrees"
        if a.get("native_bag") is not None and d.get("native_bag") is not None:
            if any(
                a["native_bag"].get(k, 0) != d["native_bag"].get(k, 0)
                for k in set(a["native_bag"]).union(d["native_bag"]) - set(currencies)
            ):
                reason = "other inventory changed"
        if c["t"] - b["t"] > 5:
            reason = "long observation gap"
        if reason and finish is not anchors[-1]:
            continue
        if not reason and any(
            conflicting_amount(
                (f for f in group if b["t"] < f["t"] <= c["t"]),
                k,
                before[0][k],
                before[1][k],
                after[1][k],
            )
            for k in currencies
        ):
            reason = "conflicting intermediate amount"
            # Preserve a failed interval as review. Only an independently
            # verified native closing pair can restart from it mid-visit.
            if finish is not anchors[-1] and any(
                not f.get("native") or f.get("native_bag") is None or f["problems"]
                for f in (c, d)
            ):
                continue
        keys = ("merchant_before", "bag_before", "merchant_after", "bag_after")
        fields = {
            key: {k: values[k] for k in currencies}
            for key, values in zip(keys, before + after)
        }
        proof = [
            r["id"] + "/" + leg
            for r, leg in ((a, "open"), (b, "open"), (c, "close"), (d, "close"))
        ]
        yield event(
            scope,
            "collection",
            c["t"],
            proof,
            reason,
            dict(earliest=b["t"], confirmed=d["t"]),
            **fields,
        )
        moved = True
        start = finish
    if not moved and any(x[1] != states[0][1] for x in states):
        yield event(
            scope,
            "gap",
            group[0]["t"],
            [group[0]["id"]],
            "no confirmed withdrawal",
            dict(last=group[-1]["t"]),
        )


def ordered(samples):
    unique = {}
    for f in samples:
        if unique.setdefault(f["id"], f) != f:
            raise ValueError("conflicting raw observation")
    return sorted(unique.values(), key=lambda r: (r["t"], r["id"]))


def derive(scope, samples, *, cadence=0.5):
    frames = ordered(samples)
    result = list(sales(scope, frames, cadence)) + list(collections(scope, frames))
    result.extend(
        event(
            scope,
            "gap",
            r["t"],
            [r["id"]],
            r["reason"],
            dict(last=r.get("through", r["t"])),
        )
        for r in frames
        if r["kind"] == "gap"
    )
    return sorted(result, key=lambda r: (r["t"], r["evidence"].get("row", 0), r["id"]))
