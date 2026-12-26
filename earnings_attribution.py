"""One cash statement per wallet. Evidence names movements, never creates them."""
from collections import Counter, defaultdict
import csv
from pathlib import Path

import earnings
from historical_analysis import REVERSAL


def vendor_evidence(directory, sessions):
    """Optional measurement exports. Require a whole receipt, never individual price guesses."""
    result = {}
    if directory is None:
        return result
    # Reviewed groups take priority over automatic candidates and validation copies.
    for relative, price, name, total, status in (
        ("sales.csv", "gold", "base", "receipt_total", "confirmed"),
        ("Auto/sales.csv", "price", "tooltip", "receipt_net", "inferred"),
    ):
        groups = defaultdict(list)
        try:
            with (Path(directory) / relative).open(
                encoding="utf-8-sig", newline=""
            ) as f:
                for row in csv.DictReader(f, strict=True):
                    if row.get("session") not in sessions:
                        continue
                    if (
                        status == "inferred"
                        and row.get("status") != "automatic candidate"
                    ):
                        continue
                    if (
                        status == "confirmed"
                        and row.get("confidence") != "tooltip + wallet group"
                    ):
                        continue
                    groups[row["session"], row["receipt"]].append(row)
        except (OSError, KeyError, UnicodeError, csv.Error):
            continue
        for key, rows in groups.items():
            if key in result or not key[1]:
                continue
            try:
                items = [(r[name], int(r[price])) for r in rows]
                amount = sum(p for _, p in items)
                if any(not item or p <= 0 for item, p in items) or any(
                    int(r[total]) != amount for r in rows
                ):
                    continue
            except (KeyError, ValueError, TypeError):
                continue
            result[key] = dict(amount=amount, items=items, status=status)
    return result


def attach_stock(directory, observations):
    """Read the optional Tier 1 measurement export. A price multiple alone proves nothing."""
    if directory is None:
        return
    readings = {
        (o["session"], o["wallet_id"]): o for o in observations if o.get("wallet_id")
    }
    try:
        with (Path(directory) / "Auto" / "stones.csv").open(
            encoding="utf-8-sig", newline=""
        ) as f:
            records = list(csv.DictReader(f, strict=True))
    except (OSError, UnicodeError, csv.Error):
        return
    claims = defaultdict(list)
    for row in records:
        if row.get("match") != "matched":
            continue
        try:
            ids = row["wallet_ids"].split()
            group = [readings[row["session"], k] for k in ids]
            cost = int(row["cost"])
            n = int(row["expected"])
            if (
                not ids
                or len(set(ids)) != len(ids)
                or n <= 0
                or cost <= 0
                or cost % n
                or n != int(row["observed_increase"])
                or sum(o["delta"] for o in group) != -cost
                or any(o["delta"] >= 0 or o["delta"] % (cost // n) for o in group)
            ):
                continue
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        for o in group:
            claims[o["session"], o["wallet_id"]].append(
                (-o["delta"] // (cost // n), ids)
            )
    for key, values in claims.items():
        if len(values) == 1:
            units, ids = values[0]
            readings[key]["stock"] = dict(
                units=units, wallet_ids=ids, item="T1 Waystone"
            )


def stock_events(events, observations):
    """Supplement only intervals without an existing claim, including held claims."""
    by_session = defaultdict(list)
    claimed = set()
    for e in events:
        if any(
            isinstance(e.get(k), dict) and "Gold" in e[k] for k in ("costs", "flows")
        ):
            by_session[e["session"]].append(e["t"])
            claimed.add(identity(e))
    for o in observations:
        stock = o.get("stock")
        if not stock or o["wallet_id"] in claimed:
            continue
        if any(o["start"] < t <= o["t"] for t in by_session[o["session"]]):
            continue
        yield dict(
            v=1,
            account=o["account"],
            league=o["league"],
            session=o["session"],
            id=o["wallet_id"],
            t=o["t"],
            kind="acquisition",
            status="clear",
            confidence="inferred",
            item=stock["item"],
            units=stock["units"],
            costs={"Gold": -o["delta"]},
            proof=["stock/" + o["wallet_id"]],
            evidence=stock,
        )


def classify(line):
    if line["category"] in ("Other gains", "Field residual", "Unassigned costs"):
        return "unknown"
    if line.get("reviewed") or line.get("trade_match"):
        return "confirmed"
    return "inferred"


def identity(e):
    key = e.get("wallet_id", e["id"])
    return key if earnings.name(key) else None


def checked_events(events, observations):
    """One whole-reading claim per explicitly identified wallet movement.

    Equal amounts on different receipts are independent. A conflicting claim cannot
    replace or multiply a debit, including an acquisition reported again as spending.
    """
    rows = {
        (o["account"], o["league"], o["wallet_id"]): o
        for o in observations
        if o.get("wallet_id") and o["asset"] == "Gold"
    }
    claims = defaultdict(list)
    keep = []
    for e in events:
        flow = e.get("flows") or {}
        costs = e.get("costs") or {}
        if e.get("kind") not in ("acquisition", "spend", "income", "exchange") or not (
            isinstance(flow, dict)
            and isinstance(costs, dict)
            and ("Gold" in flow or "Gold" in costs)
        ):
            keep.append(e)
            continue
        key = (*earnings.scope(e), identity(e))
        if key not in rows and "wallet_id" not in e:
            keep.append(e)
            continue
        o = rows.get(key)
        value = costs.get("Gold") if e["kind"] == "acquisition" else flow.get("Gold")
        if not (
            o
            and earnings.integer(value)
            and o["session"] == e["session"]
            and o["start"] < e["t"] <= o["t"]
            and o["delta"] == (-value if e["kind"] == "acquisition" else value)
        ):
            keep.append(
                dict(
                    e,
                    status="review",
                    reason="Wallet identity, time or amount mismatch",
                )
            )
        elif e.get("status") == "clear":
            claims[key].append(e)
        else:
            keep.append(e)
    for group in claims.values():
        # Distinct proof references are allowed for an otherwise identical financial claim.
        # Do not merge a conflicting item, quantity or another currency leg.
        def signature(e):
            return earnings.canonical(
                {
                    k: e.get(k)
                    for k in (
                        "kind",
                        "item",
                        "units",
                        "category",
                        "costs",
                        "flows",
                        "reverses",
                        "fee_for",
                        "confidence",
                    )
                }
            )

        if (
            len({signature(e) for e in group}) == 1
            and len({e["id"] for e in group}) > 1
            and all(
                isinstance(e.get("proof"), list)
                and e["proof"]
                and all(map(earnings.name, e["proof"]))
                for e in group
            )
        ):
            primary = min(group, key=lambda e: (e["id"] != identity(e), e["id"]))
            keep.append(
                dict(
                    primary,
                    proof=sorted({p for e in group for p in e["proof"]}),
                    corroborated_by=sorted({e["id"] for e in group} - {primary["id"]}),
                )
            )
        elif len({e["id"] for e in group}) > 1:
            keep.extend(
                dict(
                    e, status="review", reason="Conflicting claims on one gold movement"
                )
                for e in group
            )
        else:
            keep.extend(group)
    return keep


def statement(cash, wallet, ledger):
    """Reclassify existing signed components without changing the raw wallet series."""
    if cash.get("net") is None:
        return cash
    by_seq = {w["seq"]: w for w in wallet if w.get("wallet_id")}
    by_id = {w["wallet_id"]: w for w in by_seq.values()}
    parts = defaultdict(list)
    for line in cash["lines"]:
        parts[line["seq"]].append(line)
    if set(parts) != {seq for seq, w in by_seq.items() if w["delta"]}:
        raise ValueError("Missing cash statement movement")
    linked = {}
    for seq, group in parts.items():
        w = by_seq.get(seq)
        if (
            not w
            or w["delta"] != sum(p["amount"] for p in group)
            or any(w["t"] != p["t"] for p in group)
        ):
            raise ValueError("Cash components disagree with gold observation")
        if len(w["links"]) == 1 and not w["residual"]:
            e = ledger[next(iter(w["links"]))]
            if e["session"] == w["session"] and identity(e) == w["wallet_id"]:
                linked[seq] = e
    # Reversals need actual two-sided support. Amount or proximity alone is insufficient.
    targets = defaultdict(list)
    for seq, e in linked.items():
        target = e.get("reverses")
        if earnings.name(target):
            targets[target].append(seq)
    paired = {}
    for key, ids in targets.items():
        if len(ids) != 1 or key not in by_id:
            continue
        seq = ids[0]
        sale = by_id[key]
        other = sale["seq"]
        if (
            other in parts
            and len(parts[seq]) == len(parts[other]) == 1
            and sale["t"] < by_seq[seq]["t"]
            and sale["delta"] > 0
            and sale["delta"] == -by_seq[seq]["delta"]
            and all(parts[i][0]["category"] not in REVERSAL for i in (seq, other))
        ):
            paired.update({seq: other, other: seq})
    lines = []
    totals = Counter()
    for raw in cash["lines"]:
        seq = raw["seq"]
        w = by_seq[seq]
        amount = raw["amount"]
        label = raw["category"]
        row = {
            k: raw.get(k)
            for k in ("seq", "t", "place", "amount", "basis", "links", "item", "note")
        }
        row.update(
            wallet_id=w["wallet_id"],
            balance=w["balance"],
            original=label,
            status=classify(raw),
        )
        e = linked.get(seq)
        vendor = w.get("vendor")
        if seq in paired:
            label = "Buybacks" if amount < 0 else "Reversed sales"
            buyback = linked[seq if amount < 0 else paired[seq]]
            row.update(
                status="inferred"
                if buyback.get("confidence") == "inferred"
                else "confirmed",
                links=[paired[seq]],
                basis=buyback.get("reviewed") or "Linked sale and buyback",
                item=buyback.get("category"),
                event=buyback["id"],
            )
        elif label in REVERSAL or len(parts[seq]) > 1:
            # Existing reviewed gross components cannot be replaced by a net match.
            pass
        elif (
            e
            and (not raw.get("reviewed") or row["status"] == "unknown")
            and e.get("confidence", "confirmed") in ("confirmed", "inferred")
        ):
            inferred = e.get("confidence") == "inferred"
            if not inferred or row["status"] != "confirmed":
                label = e.get("category") or e.get("item") or e["kind"]
                status = classify(dict(category=label, reviewed=not inferred))
                row.update(
                    status=status,
                    basis=e.get("reviewed")
                    or (
                        "Shop and inventory batch matched the wallet"
                        if w.get("stock")
                        else "Matched transaction and wallet ID"
                    ),
                    item=e.get("item"),
                    units=e.get("units"),
                    event=e["id"],
                )
        elif vendor and vendor["amount"] == amount and not raw.get("reviewed"):
            label = "Vendor receipts"
            row.update(
                status=vendor["status"],
                items=vendor["items"],
                basis="Reviewed tooltip group"
                if vendor["status"] == "confirmed"
                else "Candidate item prices match the wallet receipt",
            )
        row["category"] = label
        if seq in paired or raw["category"] in REVERSAL:
            bucket = "reversal"
        elif label == "Exchange returns" and amount > 0:
            bucket = "return"
        else:
            bucket = "receipt" if amount > 0 else "expense"
        row["bucket"] = bucket
        link = cash.get("gold_returns", {}).get(str(seq))
        if link and bucket == "receipt" and len(parts[seq]) == 1 and link["amount"] == amount:
            # An item match may corroborate a vendor sale or replace a map
            # hypothesis. Never credit the transaction and its link twice.
            compatible = ("Vendor receipts",) if link["source"] == "vendor" else ("Field residual", "Pickup sample")
            if label in compatible or (label == "Other gains" and not e):
                row["map_link"] = link
                row["basis"] = f'{row["basis"]} · ≈ {link["code"]} · {link["basis"]}'
        lines.append(row)
        totals[label] += amount

    def total(bucket):
        return sum(r["amount"] for r in lines if r["bucket"] == bucket)

    def unresolved(direction):
        return sum(
            abs(r["amount"])
            for r in lines
            if r["status"] == "unknown" and r["amount"] * direction > 0
        )

    receipts = total("receipt")
    costs = -total("expense") - total("return")
    credits = sum(max(0, r["amount"]) for r in lines)
    debits = credits - sum(r["amount"] for r in lines)
    if (
        total("reversal")
        or receipts - costs != cash["net"]
        or credits - debits != cash["net"]
    ):
        raise ValueError("Attributed cash does not reconcile")
    return dict(
        totals=dict(totals),
        lines=lines,
        credits=credits,
        debits=debits,
        receipts=receipts,
        costs=costs,
        net=cash["net"],
        unknown_in=unresolved(1),
        unknown_out=unresolved(-1),
    )
