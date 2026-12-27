"""Read-only review of serial personal cards inside one paired wallet interval.

A terminal display, a bag sighting and a wallet difference are distinct facts.
This projection never creates orders, reduces holds, or supplies realized totals.
"""
import execution_progress
from execution_evidence import elapsed, units, utc
from execution_replay import _audit, _boundaries, _read_accounts, _safe_exchange, require
from execution_routes import CLOSE, FIELDS, IMPLICIT_LINK_SECONDS, decisions
from trade_log import neutral_intermediates


def _runs(rows, session, *, fragments=False):
    """Separate appearances by witnessed empty panels. Never count samples as orders."""
    cards = {r["at"]: r for r in rows if r["kind"] == "card"}
    require(len(cards) == sum(r["kind"] == "card" for r in rows), "concurrent cards")
    groups = []
    empty = group = None
    for r in rows:
        if r["kind"] != "panel":
            continue
        f = r["facts"]
        require(r["source"] == "order_cards" and f["session"] == session, "foreign panel")
        count = f.get("visible_count")
        require(count in (None, 0, 1) and len(f["cards"]) <= 1, "multiple orders")
        if not f["cards"]:
            if count == 0 and f.get("empty_counter") is True:
                empty, group = r, None
            else:
                empty = None
            continue
        c = cards.pop(r["at"])
        data = c["facts"]
        require(
            c["source"] == "order_cards"
            and data["session"] == session
            and count != 0
            and not f.get("empty_counter"),
            "ambiguous panel",
        )
        if group is None:
            require(
                count == 1 and empty and empty["at"] < r["at"]
                and (fragments or elapsed(empty["at"], r["at"]) <= 3), "no witnessed appearance"
            )
            group = []
            groups.append((empty, group))
        group.append(c)
    require(not cards and groups, "missing personal panels")
    return groups


def _listing_reasons(f, terms, reasons):
    """Check visible counters independently of the reader's derived flag."""
    offered, requested = terms["offered"], terms["requested"]
    held, bought = f.get("sell_badge"), f.get("buy_badge")
    visibility = f["field_visibility"]
    for key, count in (("sell_badge", held), ("buy_badge", bought)):
        if count is not None:
            require(visibility.get(key) == "visible", "hidden counter")
            units(count, 1 if key == "sell_badge" else 0)
    require(
        f.get("remaining") in (None, held) and f.get("collectible") in (None, bought), "conflicting counters"
    )
    if f.get("status") == "partial":
        require(held and bought and offered and held < offered, "unverified partial")
    else:
        require(f.get("status") in (None, "listed"), "conflicting listing status")
    if bought is not None and requested is not None:
        require(bought <= units(requested, 1), "impossible buy counter")
    if held is not None and offered is not None:
        require(held <= units(offered, 1), "impossible remainder")
        if bought is not None:
            require((held < offered) == (bought > 0), "conflicting counters")
            if requested is not None:
                # Same limit as the strict replay, only with both counters.
                require(bought * offered >= (offered - held) * requested, "partial below limit")

    # Older readers also flagged a reduced listing when the buy badge
    # was unreadable. Ignore only that derived reason for review. Keep
    # the original observation intact and never infer a fill from it.
    if (
        "inconsistent_listing" in reasons
        and "buy_badge" in reasons
        and bought is None
        and visibility.get("buy_badge") in ("covered", "unreadable")
        and f.get("status") == "listed"
        and f.get("offered") is not None
        and held is not None
        and held < offered
    ):
        return reasons - {"inconsistent_listing"}
    return reasons


def _display(empty, group):
    values = {}
    for k in (*FIELDS, "slot", "native_id"):
        seen = {r["facts"][k] for r in group if r["facts"].get(k) is not None}
        require(len(seen) <= 1, "conflicting card terms")
        values[k] = next(iter(seen), None)
    require(
        values["slot"] and (values["give"] or values["take"]) and (values["offered"] or values["requested"]),
        "unidentified card",
    )
    last = empty
    terminal = None
    for r in group:
        f = r["facts"]
        reasons = set(f.get("reasons") or ())
        if f["label"] == "listed":
            reasons = _listing_reasons(f, values, reasons)
        require(
            (not f.get("ambiguous") or reasons)
            and reasons
            <= {
                *FIELDS,
                "buy_badge",
                "sell_badge",
                "terminal_counters",
                "incomplete_view",
            },
            "ambiguous card",
        )
        require(
            all(
                f["field_visibility"].get(k) == "visible" for k in (*FIELDS, "label") if f.get(k) is not None
            ),
            "hidden field",
        )
        if f["label"] == "completed":
            terminal = terminal or r
        else:
            require(not terminal and f["label"] == "listed", "changed or cancelled order")
            last = r
    require(terminal, "still listed")
    # First readable counters may already reflect a withdrawal. Preserve them
    # with their own clocks. Never use them as totals received or returned.
    counters = {}
    for name in ("sell_badge", "buy_badge"):
        sample = next(
            (
                r
                for r in group
                if r["facts"]["label"] == "completed"
                and r["facts"].get(name) is not None
                and r["facts"]["field_visibility"].get(name) == "visible"
            ),
            None,
        )
        if sample:
            counters[name] = dict(id=sample["id"], at=sample["at"], value=units(sample["facts"][name]))
    return dict(
        **values,
        counters=counters,
        appearance=[empty["at"], group[0]["at"]],
        terminal=[last["at"], terminal["at"]],
        empty_id=empty["id"],
        first_id=group[0]["id"],
        terminal_id=terminal["id"],
        last_id=group[-1]["id"],
        samples=len(group),
    )


def _wallet(report, legs, fragments):
    # Narrow only this review, never the settlement boundary. An absent transit
    # currency has no measured delta even if the forecast would net it to zero.
    assets = {o[k] for o in legs for k in ("give", "take")}
    unseen = neutral_intermediates(legs)
    start = utc(report["forecast"]["timestamp"])
    for r in report["evidence"]:
        if r["source"] != "wealth_log" or r["at"] < start and not r["facts"]["baseline_join"]:
            continue
        row = r["facts"]["row"]
        unseen.difference_update(k for k in list(unseen) if row.get(k) not in (None, "", "0", 0))
        if row["Event"] == "Inventory":
            audit = _audit(row)
            for field in ("before", "stash", "bag", "carried"):
                unseen.difference_update(audit.get(field) or ())
            break
    if fragments:
        wallet = _read_accounts(report, assets - unseen, snapshots_only=True)
        require(wallet.get("partial_checks"), "no intermediate snapshot")
    else:
        wallet = _boundaries(report, assets - unseen)
    require(any(wallet["delta"].values()), "no measured movement")
    return wallet, sorted(unseen)


def review(report, view, direct_change, *, fragments=False):
    alert = report["forecast"]
    legs = alert["best_loop"]["orders"]
    session = alert["gold_read"]["session"]
    wallet, unseen = _wallet(report, legs, fragments)
    start, end = wallet["start"], wallet["end"]
    rows = [r for r in report["evidence"] if start <= r["at"] <= end]
    require(
        not any(
            r["kind"] == "card"
            and r["at"] < start
            and (r["facts"].get("give"), r["facts"].get("take")) == (legs[0]["give"], legs[0]["take"])
            for r in report["evidence"]
        ),
        "opening order predates alert",
    )
    require(
        session
        and view["confidence"] != "conflict"
        and not any(r["facts"]["decision"] in CLOSE for r in decisions(alert, rows)),
        "closed or disputed",
    )
    require(not any(r["kind"] == "gap" and r["facts"].get("reason") == "expired" for r in rows), "expired")
    changes, issues = [], []
    balance = alert["gold_read"]["balance"]
    for r in rows:
        f = r["facts"]
        if r["kind"] == "context":
            require(f["session"] == session, "other session")
            if f.get("panel") not in (None, "stash", "exchange") or str(f.get("area")).startswith("Map"):
                issues.append("other activity")
        if r["kind"] != "gold":
            continue
        require(
            r["source"] == "wallet" and f["segment"] == session and balance + f["net"] == f["balance"],
            "gold continuity",
        )
        balance = f["balance"]
        if f.get("crossed_areas"):
            issues.append("travel")
        if not f["net"]:
            continue
        require(f["context"] == "hideout" and utc(f["previous_utc"]) >= start, "outside window")
        require(not changes or changes[-1]["at"] <= utc(f["previous_utc"]), "overlapping movements")
        changes.append(
            dict(
                id=r["id"],
                at=r["at"],
                previous=utc(f["previous_utc"]),
                net=f["net"],
                balance=balance,
                direct=bool(direct_change(r)),
            )
        )
    debits = [e for e in changes if e["net"] < 0]
    credits = [e for e in changes if e["net"] > 0]
    require(all(e["direct"] for e in credits), "uncertain credit")
    runs = _runs(rows, session, fragments=fragments)
    if fragments:
        require(not issues and all(x["direct"] for x in debits), "unrelated activity or uncertain gold")
        return _fragments(view, wallet, unseen, rows, legs, session, runs, changes)
    require(len(runs) == len(debits) >= len(legs), "extra or missing post")
    anchor = max([start] + [r["at"] for r in decisions(alert, rows) if r["at"] < debits[0]["previous"]])
    require(elapsed(anchor, debits[0]["at"]) <= IMPLICIT_LINK_SECONDS, "stale alert")
    require(len({(o["give"], o["take"]) for o in legs}) == len(legs), "repeated direction")
    cards = []
    for (empty, group), debit in zip(runs, debits):
        c = _display(empty, group)
        first = c["appearance"][1]
        # Same jitter allowance as the strict fee reader. For a recorder gap
        # retain the net movement only when it spans the observed appearance.
        if debit["direct"]:
            require(-1 <= elapsed(debit["at"], first) <= 3, "unrelated debit")
        else:
            require(debit["previous"] <= empty["at"] < first <= debit["at"], "unrelated gap")
        hits = [
            (i, leg)
            for i, leg in enumerate(legs, 1)
            if all(c[k] == leg[k] or c[k] is None and leg[k] in unseen for k in ("give", "take"))
        ]
        require(len(hits) == 1, "unrelated or ambiguous direction")
        i, leg = hits[0]
        prev = cards[-1] if cards else None
        require(i in ((prev["leg"], prev["leg"] + 1) if prev else (1,)), "unexpected route")
        c.update(leg=i, gold_id=debit["id"])
        unit, rem = divmod(units(leg["fee"], 1), units(leg["requested"], 1))
        require(not rem and unit, "unknown fee basis")
        if debit["direct"]:
            qty, remainder = divmod(-debit["net"], unit)
            require(not remainder and c["requested"] in (None, qty), "incompatible charge")
            c["fee_units"] = qty  # requested units implied by fee, never a fill
        else:
            require(not prev and c["give"] and c["take"] and len(runs) > len(legs), "ambiguous debit")
            issues.append("first movement spans gap")
        if not prev:
            require(c["offered"] == leg["offered"] and c["give"] and c["take"], "different start")
            if debit["direct"] and c["fee_units"] != leg["requested"]:
                editor = next(
                    (
                        r
                        for r in reversed(rows)
                        if r["kind"] == "editor"
                        and r["source"] == "editor_feed"
                        and r["at"] <= debit["previous"]
                        and r["facts"]["session"] == session
                    ),
                    None,
                )
                expected = dict(leg, fee=-debit["net"], requested=c["fee_units"])
                require(
                    editor
                    and editor["facts"].get("ready")
                    and not editor["facts"].get("gap")
                    and editor["facts"]["observed"] == expected,
                    "unconfirmed changed start",
                )
                c["editor_id"] = editor["id"]
                issues.append("changed start")
        elif i == prev["leg"]:
            require(
                (prev["offered"], prev["requested"]) != (c["offered"], c["requested"]),
                "indistinguishable repost",
            )
            available = prev["counters"].get("sell_badge")
            credit = next((e for e in credits if prev["terminal"][1] <= e["at"] < debit["at"]), None)
            require(
                (available and available["value"] and c["offered"] == available["value"])
                or (credit and credit["net"] == -debit["net"]),
                "no evidence of residual",
            )
            if credit:
                c["preceding_credit_id"] = credit["id"]
            issues.append("possible replacement")
        cards.append(c)
    require(cards[-1]["leg"] == len(legs), "incomplete route")
    require(
        {e["id"] for e in credits} == {c["preceding_credit_id"] for c in cards if "preceding_credit_id" in c},
        "other credit",
    )
    bag, stack_proofs = {}, {}
    for asset in unseen:
        buy = next(c for c in cards if legs[c["leg"] - 1]["take"] == asset)
        sale = next(c for c in cards if legs[c["leg"] - 1]["give"] == asset)
        seen = next(
            (
                r
                for r in rows
                if r["kind"] == "context"
                and _safe_exchange(r["facts"])
                and buy["terminal"][1] <= r["facts"]["start"] < sale["appearance"][1]
                and (r["facts"].get("bag") or {}).get("counts", {}).get(asset)
                == buy["requested"]
                == sale["offered"]
                and buy["requested"]
            ),
            None,
        )
        if seen is None:
            pair = execution_progress.transit(rows, session, asset, buy, sale)
            require(pair, "no named intermediate")
            seen = pair[-1]
            stack_proofs[asset] = [r["id"] for r in pair]
        bag[asset] = seen["id"]
        issues.append("unmeasured intermediate balance")
    window = dict(
        wallet=wallet,
        unobserved=unseen,
        bag=bag,
        cards=cards,
        gold=changes,
        issues=sorted(set(issues)),
        disputed=False,
    )
    if stack_proofs:
        window["stack_proofs"] = stack_proofs
    try:
        window["progress"] = execution_progress.trace(window, rows, legs, session, runs)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError):
        window["issues"].append("incomplete inventory evidence")
    return window


def _fragments(view, wallet, unseen, rows, legs, session, runs, changes):
    """Personal displays around a mid-execution wallet. Never extend a posting chain."""
    require(view["orders"] and runs, "no posting anchor")
    debits = [e for e in changes if e["net"] < 0]
    checkpoint = wallet["partial_checks"][0]["at"]
    require(debits and debits[0]["at"] < checkpoint < debits[-1]["previous"], "no continued activity")
    require(len({(o["give"], o["take"]) for o in legs}) == len(legs), "repeated direction")
    cards, paired, credits = [], set(), set()
    for empty, group in runs:
        c = _display(empty, group)
        # Context only. Require a unique debit bracketed by a witnessed
        # empty panel and the first card, including recorder jitter.
        lo, hi = c["appearance"]
        candidates = [
            d for d in debits if lo <= d["at"] and elapsed(d["at"], hi) >= -1 and d["previous"] <= hi
        ]
        require(len(candidates) == 1 and candidates[0]["id"] not in paired, "ambiguous debit")
        d = candidates[0]
        paired.add(d["id"])
        directions = [
            (i, leg)
            for i, leg in enumerate(legs, 1)
            if all(c[k] == leg[k] or (c[k] is None and leg[k] in unseen) for k in ("give", "take"))
        ]
        require(len(directions) == 1, "unrelated or ambiguous card")
        i, leg = directions[0]
        unit, rem = divmod(units(leg["fee"], 1), units(leg["requested"], 1))
        require(unit and not rem and -d["net"] % unit == 0, "unknown fee basis")
        c.update(leg=i, gold_id=d["id"], fee_units=-d["net"] // unit)
        require(c["requested"] in (None, c["fee_units"]), "different request")
        if not cards:
            require(
                i == 1
                and d == debits[0]
                and view["orders"][0]["posting_proofs"][:2] == [d["id"], c["first_id"]],
                "different first post",
            )
        else:
            prev = cards[-1]
            require(prev["leg"] <= i and prev["terminal"][1] < d["at"], "overlap or reordered")
            if prev["leg"] == i:
                residual = prev["counters"].get("sell_badge")
                require(
                    residual
                    and residual["value"] == c["offered"]
                    and c["offered"]
                    and prev["offered"]
                    and prev["offered"] > c["offered"],
                    "indistinct retry",
                )
                seen = [e for e in changes if e["net"] > 0 and prev["terminal"][1] <= e["at"] < d["at"]]
                require(len(seen) <= 1, "ambiguous credits")
                if seen:
                    c["preceding_credit_id"] = seen[0]["id"]
                    credits.add(seen[0]["id"])
        cards.append(c)
    require(credits == {e["id"] for e in changes if e["net"] > 0}, "unexplained credit")
    # A missed panel can still have an independent named bag observation.
    # Keep its debit unassigned, even when the predicted fee fits exactly.
    unpaired = [d for d in debits if d["id"] not in paired]
    missing = [i for i in range(1, len(legs) + 1) if not any(c["leg"] == i for c in cards)]
    require(len(unpaired) == len(missing), "other debit")
    sightings, transit = {}, {}
    for i, debit in zip(missing, unpaired):
        leg = legs[i - 1]
        before = next((c for c in reversed(cards) if c["leg"] < i), None)
        after = next((c for c in cards if c["leg"] > i), None)
        require(
            before
            and after
            and leg["take"] in unseen
            and before["terminal"][1] < debit["previous"]
            and debit["at"] < after["appearance"][0],
            "unbounded missing display",
        )
        proof = execution_progress.stack_pair(
            rows, session, leg["take"], after["offered"], debit["at"], after["appearance"][0]
        )
        require(proof, "no independent stack")
        sightings[leg["take"]] = [r["id"] for r in proof]
        transit[leg["take"]] = dict(
            quantity=after["offered"],
            at=[r["at"] for r in proof],
            proof=sightings[leg["take"]],
            source=proof[0]["source"],
        )
    window = dict(
        wallet=wallet,
        cards=cards,
        gold=changes,
        unobserved=unseen,
        disputed=False,
        unpaired=[d["id"] for d in unpaired],
        stack_proofs=sightings,
        transit=transit,
        issues=["trading across an intermediate balance check", "individual orders unverified"],
    )
    window["progress"] = execution_progress.trace(window, rows, legs, session, runs)
    return window
