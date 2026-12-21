"""Financial attribution and review totals for the private experimental report."""
from collections import Counter, defaultdict
from earnings import canonical, score
from earnings_shadow import digest


def aggregate(result, sid):
    """Group native amounts. Absence is never evidence of an observed zero."""
    events = [r for r in result["ledger"] if r["session"] == sid]
    indexed = {r["id"]: r for r in result["ledger"]}
    book = defaultdict(Counter)
    lines = defaultdict(Counter)
    references = defaultdict(list)
    # Show a separate payment next to its purchase without posting a new flow.
    # Only verified wallet debits with explicit purchase links are eligible.
    fees = defaultdict(int)
    for row in result["wallet"]:
        if (
            row["session"] != sid
            or row["asset"] != "Gold"
            or row["delta"] >= 0
            or row["residual"]
            or len(row["links"]) != 1
        ):
            continue
        fee = indexed[next(iter(row["links"]))]
        key = fee.get("fee_for")
        if not isinstance(key, str):
            continue
        purchase = indexed.get(key)
        if (
            fee["kind"] == "spend"
            and fee["session"] == sid
            and row.get("wallet_id") == fee.get("wallet_id", fee["id"])
            and purchase
            and purchase["kind"] == "acquisition"
            and purchase["session"] == sid
            and "Gold" not in purchase["costs"]
        ):
            fees[key] -= row["delta"]
    compared = Counter()

    def add(asset, field, n, label=None, event=None):
        book[asset][field] += n
        if label is not None:
            lines[field, label][asset] += n
            if event["id"] not in references[field, label]:
                references[field, label].append(event["id"])

    for event in events:
        kind = event["kind"]
        category = event.get("category") or event.get("item") or kind
        for a, n in event["revenue"].items():
            add(
                a,
                "sales" if kind == "sale" else "income",
                n,
                "Merchant · " + str(category) if kind == "sale" else category,
                event,
            )
        if kind == "transfer":
            add(
                event["currency"],
                "transfers",
                event["amount"],
                event["from"] + " → " + event["to"],
                event,
            )
        for a, n in event["flows"].items():
            if kind == "collection":
                add(a, "collected", n)
                add(a, "linked", n - event["unassigned"].get(a, 0))
                add(a, "unlinked", event["unassigned"].get(a, 0))
            elif kind == "exchange":
                add(a, "exchange", n, category, event)
                add(a, "exchange_in" if n > 0 else "exchange_out", n)
            elif n < 0:
                add(a, "spent", n, category, event)
                if kind == "acquisition":
                    add(a, "purchases", n)
    for row in result["wallet"]:
        if row["session"] != sid:
            continue
        a = row["asset"]
        add(a, "change", row["delta"])
        add(a, "explained", row["expected"])
        add(a, "residual", row["residual"])
        add(a, "unexplained_up", max(0, row["residual"]))
        add(a, "unexplained_down", min(0, row["residual"]))
        add(a, "discrepancies", int(bool(row["residual"])))
        add(a, "opening", row.get("opening", 0))
        if a != "Gold" and row["links"]:
            compared["intervals"] += 1
            if not row["residual"]:
                compared["agree"] += 1
            if row.get("crosses_start"):
                compared["cross_session"] += 1
    for row in result["pending"]:
        if indexed[row["id"]]["session"] == sid:
            add(row["asset"], "pending", row["amount"])
            add(row["asset"], "pending_count", 1)
    outstanding = []
    for b in result["scopes"]:
        for key, s in b["sales"].items():
            if s["open"] or s.get("unresolved"):
                outstanding.append(dict(s, id=key))
    holds = {
        r["id"]
        for r in result["exceptions"]
        if r["session"] == sid
        and r["kind"] in ("sale", "collection")
        and r["id"] not in indexed
    }
    checks = Counter()
    for e in events:
        if e["kind"] in ("sale", "collection"):
            checks["accepted"] += 1
            if not e.get("reviewed"):
                checks["automatic"] += 1
    native = [x for a, x in book.items() if a != "Gold"]
    compare = [x for x in native if "change" in x]
    if any(x["discrepancies"] for x in compare):
        balance = "Differences found"
    elif any(x.get("pending_count") for x in native):
        balance = "Awaiting wallet"
    elif any(
        "collected" in x or "spent" in x or "income" in x or "exchange" in x
        for x in compare
    ):
        balance = "Observed changes agree"
    else:
        balance = "Insufficient evidence"
    marks = [r for r in result.get("marks", []) if r["session"] == sid]
    cash = next(
        (s.get("gold_statement") for s in result.get("sessions", []) if s["id"] == sid),
        None,
    )
    if cash and cash.get("net") is not None:
        # The native ledger alone can omit every receipt classified by session review.
        # Keep its interval residuals in wallet for audit, not as the cash statement.
        gold = book["Gold"]
        unknown = cash["unknown_in"] - cash["unknown_out"]
        gold["change"] = cash["net"]
        gold["residual"] = unknown
        gold["explained"] = cash["net"] - unknown
        gold["unexplained_up"] = cash["unknown_in"]
        gold["unexplained_down"] = -cash["unknown_out"]
        gold["discrepancies"] = sum(x["status"] == "unknown" for x in cash["lines"])
        gold["income"] = cash["receipts"]
        gold["spent"] = -cash["costs"]

    def total(key):
        if marks and all(r.get(key) is not None for r in marks):
            return sum(r[key] for r in marks)

    priced = next((r for r in reversed(marks) if r.get("session_ex") is not None), None)
    return dict(
        assets=dict(book),
        acquisition_fees=dict(fees),
        sources=[
            dict(kind=k, label=label, amounts=dict(counts), events=references[k, label])
            for (k, label), counts in lines.items()
        ],
        outstanding=outstanding,
        posted=checks["accepted"],
        automatic=checks["automatic"],
        held=len(holds),
        comparison={k: compared[k] for k in ("intervals", "agree", "cross_session")},
        balance=balance,
        priced_at=priced["t"] if priced else None,
        net=priced["session_ex"] if priced else None,
        repricing=total("revaluation_ex"),
        quantities=total("quantity_ex"),
        unobserved=total("unobserved_ex"),
        newly_visible=total("opening_ex"),
        last_mark=marks[-1]["t"] if marks else None,
    )


def coverage(samples, events):
    """Counts describe what we saw, never the percentage of time with no missed sales."""
    counts = Counter()
    quiet = []
    first = last = None
    spans = []
    for r in samples:
        t = r["t"]
        end = max(t, r.get("through", t))
        first = t if first is None else min(first, t)
        last = end if last is None else max(last, end)
        if r.get("reason") == "recognition pending":
            counts["pending"] += 1
        elif r["kind"] == "notice":
            if r.get("rows"):
                counts["notices"] += 1
            else:
                counts["quiet"] += 1
                quiet.append(dict(id=r["id"], start=t, end=end))
        elif r["kind"] == "balance":
            counts["panels"] += 1
        elif r["kind"] == "gap":
            counts["gaps"] += 1
            spans.append((t, end))
    until = duration = 0
    for t, end in sorted(spans):
        duration += max(0, end - max(until, t))
        until = max(until, end)
    return dict(
        counts={
            k: counts[k] for k in ("pending", "notices", "quiet", "panels", "gaps")
        },
        first=first,
        last=last,
        gap_seconds=duration,
        inputs=len(samples),
        quiet_sample=sorted(quiet, key=lambda r: digest(r["id"]))[:6],
        candidates=sum(e["kind"] in ("sale", "collection") for e in events),
    )


def predictions(events):
    """Stable occurrence keys, independent of the observed amount. No price rounding."""
    from earnings import withdrawal

    rows = []
    for e in events:
        if e.get("status") != "clear" or e["kind"] not in ("sale", "collection"):
            continue
        if e["kind"] == "sale":
            amounts = {e["currency"]: e["amount"]}
        else:
            amounts = withdrawal(e)
        for currency, n in amounts.items():
            rows.append(
                dict(
                    occurrence=e["kind"] + "/" + e["proof"][0],
                    currency=currency,
                    amount=n,
                )
            )
    return rows


def validate(lock, audit):
    """Score only explicitly reviewed occurrence keys, including quiet negatives."""
    if audit["lock"] != digest(canonical(lock)):
        raise ValueError("review belongs to a different prediction set")
    checked = set(audit["checked"])
    if not checked or any(r["occurrence"] not in checked for r in audit["truth"]):
        raise ValueError("unscoped reference")
    return score(
        [r for r in lock["predictions"] if r["occurrence"] in checked], audit["truth"]
    )
