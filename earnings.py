"""Experimental merchant subledger. Pure rebuild from immutable, scoped observations."""
from collections import Counter, defaultdict
import json
import math


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def name(value):
    return isinstance(value, str) and bool(value.strip())


def integer(n):
    return isinstance(n, int) and not isinstance(n, bool)


def amount(n):
    return integer(n) and n > 0


def counts(values, *, signed=False):
    require(
        isinstance(values, dict)
        and values
        and all(
            name(k) and integer(n) and (signed or n >= 0) for k, n in values.items()
        ),
        "missing or malformed counts",
    )
    return values


def scope(event):
    return event["account"], event["league"]


def canonical(row):
    return json.dumps(row, sort_keys=True, allow_nan=False, separators=(",", ":"))


def incident(row, reason):
    evidence = row.get("evidence")
    end = evidence.get("last") if isinstance(evidence, dict) else None
    if type(end) not in (float, int) or not math.isfinite(end) or end < row["t"]:
        end = row["t"]
    return {
        k: row.get(k)
        for k in ("account", "league", "session", "id", "t", "kind", "proof")
    } | {"reason": reason, "through": end}


def review_groups(issues):
    """Only group overlapping visibility warnings. Preserve individual financial decisions."""
    active, groups = {}, []
    for issue in sorted(issues, key=lambda r: (r["t"], r["id"])):
        key = *scope(issue), issue["session"], issue["reason"]
        group = active.get(key) if issue["kind"] == "gap" else None
        if group is None or issue["t"] > group["through"]:
            group = dict(
                session=issue["session"],
                t=issue["t"],
                through=issue["through"],
                reason=issue["reason"],
                kind=issue["kind"],
                ids=[],
            )
            groups.append(group)
            if issue["kind"] == "gap":
                active[key] = group
        group["ids"].append(issue["id"])
        group["through"] = max(group["through"], issue["through"])
    return groups


def prepare(events, issues):
    """A conflicting revision or reuse of an occurrence with different IDs holds both."""
    groups = defaultdict(list)
    claims = defaultdict(set)
    for e in events:
        require(
            isinstance(e, dict)
            and integer(e.get("v"))
            and e["v"] == 1
            and all(
                name(e.get(k)) for k in ("account", "league", "session", "id", "kind")
            )
            and type(e.get("t")) in (int, float)
            and math.isfinite(e["t"]),
            "invalid event envelope",
        )
        require(
            isinstance(e.get("proof"), list)
            and e["proof"]
            and all(map(name, e["proof"])),
            "missing occurrence evidence",
        )
        key = (*scope(e), e["id"])
        groups[key].append(e)
        for ref in e["proof"]:
            claims[(*scope(e), ref)].add(key)
    conflicts = {key for ids in claims.values() if len(ids) > 1 for key in ids}
    order = {"acquisition": 0, "listing": 1, "sale": 2, "collection": 4}
    valid = []
    for key, copies in sorted(groups.items()):
        row = min(copies, key=canonical)
        if len({canonical(e) for e in copies}) > 1:
            issues.append(incident(row, "conflicting occurrence versions"))
        elif key in conflicts:
            issues.append(incident(row, "same evidence claimed twice"))
        elif row.get("status") != "clear" or row["kind"] == "gap":
            evidence = row.get("evidence")
            reason = evidence.get("reason") if isinstance(evidence, dict) else None
            issues.append(
                incident(row, row.get("reason") or reason or "review evidence")
            )
        else:
            valid.append(row)
    return sorted(
        valid, key=lambda e: (e["t"], order.get(e["kind"], 3), *scope(e), e["id"])
    )


def withdrawal(row):
    panels = [
        counts(row[k])
        for k in ("merchant_before", "merchant_after", "bag_before", "bag_after")
    ]
    require(all(p.keys() == panels[0].keys() for p in panels), "incomplete panel pair")
    result = {}
    for k in panels[0]:
        a, b, c, d = (p[k] for p in panels)
        require(a >= b and a - b == d - c, "merchant and bag disagree")
        if a > b:
            result[k] = a - b
    require(result, "no visible withdrawal")
    return result


def allocate(e, received, sales):
    """Do not search subsets by value. Only use an evidenced pool or explicit links."""
    links = Counter()
    if "allocations" in e:
        require("pool" not in e, "two allocation methods")
        links.update(counts(e["allocations"]))
    elif "pool" in e:
        pool = e["pool"]
        require(
            isinstance(pool, list)
            and all(map(name, pool))
            and len(set(pool)) == len(pool),
            "invalid pool",
        )
        eligible = defaultdict(list)
        for key in pool:
            s = sales[key]
            if s["open"]:
                eligible[s["currency"]].append(key)
        for asset, n in received.items():
            possible = eligible[asset]
            total = sum(sales[key]["open"] for key in possible)
            if len(possible) == 1 and n <= total:
                links[possible[0]] = n
            elif n == total:
                links.update({key: sales[key]["open"] for key in possible})
    unassigned = Counter(received)
    for key, n in links.items():
        s = sales[key]
        require(
            0 < n <= s["open"] and s["t"] <= e["t"], "allocation exceeds receivable"
        )
        unassigned[s["currency"]] -= n
    require(all(v >= 0 for v in unassigned.values()), "allocation exceeds collection")
    return dict(links), dict(+unassigned)


def inferred_pool(entry, sales, anchor):
    """Infer only on a closed, continuous observation chain from an empty merchant tab.

    The producer attests coverage (not the financial match). An observed starting
    amount must tie per currency and a gap invalidates all automatic links.
    """
    if not anchor or entry.get("continuous_from") != anchor:
        return None
    remaining = Counter()
    for sale in sales.values():
        if sale["open"]:
            remaining[sale["currency"]] += sale["open"]
    if not remaining or any(
        remaining[c] != n for c, n in entry["merchant_before"].items()
    ):
        return None
    return [key for key, sale in sales.items() if sale["open"]]


def post(events):
    """Only flows affect expected wallet movement. Sales accrue separately from settlement."""
    issues, ledger = [], []
    books = defaultdict(lambda: {"sales": {}, "listings": {}, "lots": {}})
    prepared = prepare(events, issues)
    interruptions = defaultdict(list)
    for issue in issues:
        interruptions[scope(issue)].append((issue["t"], issue["through"]))
    anchors = {}
    for e in prepared:
        book = books[scope(e)]
        sales, listings, lots = book["sales"], book["listings"], book["lots"]
        k, key = e["kind"], e["id"]
        entry = dict(e, flows={}, revenue={}, links={}, unassigned={})
        try:
            if k in ("acquisition", "listing", "sale"):
                require(
                    name(e["item"]) and amount(e["units"]), "invalid item or quantity"
                )
            if k == "merchant_empty":
                require(e.get("full_tab") is True, "no complete empty merchant view")
                # A fresh empty anchor ends eligibility without inventing a payment.
                unmatched = [s for s in sales.values() if s["open"]]
                if unmatched:
                    issues.append(incident(e, "empty tab with unresolved sales"))
                    for sale in unmatched:
                        sale.update(unresolved=sale["open"], open=0, empty_after=key)
                anchors[scope(e)] = (key, e["t"])
            elif k == "acquisition":
                costs = counts(e["costs"])
                require(all(costs.values()), "unconfirmed cost")
                entry["flows"] = {a: -n for a, n in costs.items()}
                lots[key] = dict(item=e["item"], available=e["units"], sold=0)
            elif k == "listing":
                lot = e.get("lot")
                if lot is not None:
                    stock = lots[lot]
                    require(
                        stock["item"] == e["item"] and stock["available"] >= e["units"],
                        "insufficient acquired stock",
                    )
                    stock["available"] -= e["units"]
                listings[key] = dict(item=e["item"], remaining=e["units"], lot=lot)
            elif k in ("reprice", "withdraw"):
                listing = listings[e["listing"]]
                require(listing["remaining"], "listing already closed")
                if k == "withdraw":
                    require(
                        amount(e["units"]) and listing["remaining"] >= e["units"],
                        "invalid withdrawal",
                    )
                    listing["remaining"] -= e["units"]
                    if listing["lot"]:
                        lots[listing["lot"]]["available"] += e["units"]
            elif k == "sale":
                require(name(e["currency"]) and amount(e["amount"]), "invalid proceeds")
                if "listing" in e:
                    listing = listings[e["listing"]]
                    require(
                        listing["item"] == e["item"]
                        and listing["remaining"] >= e["units"],
                        "insufficient listed stock",
                    )
                    listing["remaining"] -= e["units"]
                    if listing["lot"]:
                        lots[listing["lot"]]["sold"] += e["units"]
                sales[key] = dict(
                    t=e["t"],
                    session=e["session"],
                    item=e["item"],
                    currency=e["currency"],
                    amount=e["amount"],
                    open=e["amount"],
                )
                entry["revenue"] = {e["currency"]: e["amount"]}
            elif k == "collection":
                entry["flows"] = withdrawal(e)
                try:
                    criteria = e
                    if "allocations" not in e and "pool" not in e:
                        anchor, since = anchors.get(scope(e), (None, 0))
                        if not any(
                            start <= e["t"] and end >= since
                            for start, end in interruptions[scope(e)]
                        ):
                            pool = inferred_pool(e, sales, anchor)
                            if pool:
                                criteria = dict(e, pool=pool)
                                entry["inferred_from"] = anchor
                    links, remainder = allocate(criteria, entry["flows"], sales)
                except (KeyError, ValueError, TypeError) as error:
                    # This independently witnessed custody change survives a bad sale link.
                    links, remainder = {}, entry["flows"].copy()
                    issues.append(incident(e, "invalid links " + str(error)))
                for sale_id, n in links.items():
                    sales[sale_id]["open"] -= n
                entry.update(links=links, unassigned=remainder)
                if remainder:
                    entry["candidates"] = [
                        key
                        for key, s in sales.items()
                        if s["open"] and s["currency"] in remainder
                    ]
                    proposed = {}
                    for asset, n in remainder.items():
                        same = {
                            k: sales[k]["open"]
                            for k in entry["candidates"]
                            if sales[k]["currency"] == asset
                        }
                        if sum(same.values()) == n:
                            proposed.update(same)
                    if proposed:
                        entry["proposed_only"] = proposed
                    anchors.pop(scope(e), None)
                    issues.append(incident(e, "collection has unattributed proceeds"))
                # A proven empty tab rules out using a later collection to explain
                # these sales. It does not identify which earlier payment did.
                if e.get("full_tab") is True and not any(e["merchant_after"].values()):
                    for sale_id, sale in sales.items():
                        if sale["open"] and sale["currency"] in e["merchant_after"]:
                            sale["unresolved"] = sale["open"]
                            sale["open"] = 0
                            sale["empty_after"] = key
                            if not remainder:
                                issues.append(
                                    incident(e, "empty tab with unresolved sales")
                                )
            elif k == "transfer":
                require(
                    name(e["currency"])
                    and amount(e["amount"])
                    and name(e["from"])
                    and name(e["to"])
                    and e["from"] != e["to"],
                    "invalid internal transfer",
                )
            elif k in ("income", "spend", "exchange"):
                flows = counts(e["flows"], signed=True)
                require(
                    name(e["category"]) and all(flows.values()),
                    "missing flow classification",
                )
                if k == "exchange":
                    require(
                        min(flows.values()) < 0 < max(flows.values()),
                        "incomplete exchange",
                    )
                else:
                    require(
                        all((v > 0) == (k == "income") for v in flows.values()),
                        "wrong movement direction",
                    )
                entry["flows"] = flows.copy()
                if k == "income":
                    entry["revenue"] = flows.copy()
            else:
                raise ValueError("unrecognized event kind")
        except (KeyError, ValueError, TypeError) as error:
            anchors.pop(scope(e), None)
            issues.append(incident(e, "held " + str(error)))
            continue
        ledger.append(entry)
    for row in ledger:
        if row["kind"] not in ("acquisition", "listing", "withdraw", "sale"):
            continue
        book = books[scope(row)]
        item = (
            row.get("item")
            if row["kind"] != "withdraw"
            else book["listings"][row["listing"]]["item"]
        )
        flow = book.setdefault("item_flows", {}).setdefault(
            item, dict(acquired=0, listed=0, sold=0, withdrawn=0, unlinked_sales=0)
        )
        field = {
            "acquisition": "acquired",
            "listing": "listed",
            "withdraw": "withdrawn",
            "sale": "sold",
        }[row["kind"]]
        flow[field] += row["units"]
        if field == "sold" and "listing" not in row:
            flow["unlinked_sales"] += row["units"]
        flow["listing_change"] = flow["listed"] - flow["withdrawn"] - flow["sold"]
    return dict(
        ledger=ledger,
        exceptions=issues,
        review_groups=review_groups(issues),
        scopes=[
            dict(account=a, league=league, **book)
            for (a, league), book in sorted(books.items())
        ],
    )


def reconcile(events, observations):
    """Assign each nonzero flow to at most one consecutive observation interval.

    Observations contain the economic delta, after the shared reader's opening
    stock adjustment. Zero net intervals are important when money came and went.
    """
    result = post(events)
    series = defaultdict(list)
    for row in observations:
        require(
            amount(row.get("v"))
            and row["v"] == 1
            and name(row["asset"])
            and name(row["id"])
            and name(row["session"])
            and all(map(name, scope(row)))
            and integer(row["delta"])
            and row["start"] < row["t"]
            and math.isfinite(row["t"])
            and math.isfinite(row["start"]),
            "invalid observation",
        )
        series[(*scope(row), row["asset"])].append(row)
    flows = defaultdict(list)
    for event in result["ledger"]:
        for asset, n in event["flows"].items():
            flows[(*scope(event), asset)].append((event, n))
    result.update(wallet=[], pending=[])
    for key in sorted(series.keys() | flows.keys()):
        movements = flows[key]
        j, end = 0, -math.inf
        for row in sorted(series[key], key=lambda r: r["t"]):
            require(row["start"] >= end, "overlapping wallet intervals")
            end = row["t"]
            links = {}
            while j < len(movements) and movements[j][0]["t"] <= end:
                event, n = movements[j]
                j += 1
                if event["t"] <= row["start"]:
                    result["pending"].append(
                        dict(
                            id=event["id"],
                            account=key[0],
                            league=key[1],
                            asset=key[2],
                            amount=n,
                        )
                    )
                else:
                    links[event["id"]] = n
            expected = sum(links.values())
            residual = row["delta"] - expected
            if links or row["delta"] or row.get("opening"):
                result["wallet"].append(
                    dict(row, expected=expected, links=links, residual=residual)
                )
        for event, n in movements[j:]:
            result["pending"].append(
                dict(
                    id=event["id"],
                    account=key[0],
                    league=key[1],
                    asset=key[2],
                    amount=n,
                )
            )
    result["wallet"].sort(key=lambda x: (x["t"], x["asset"]))
    return result


def score(predictions, truth):
    """One-to-one by reviewed occurrence key and native amount. Never offset a miss by a duplicate."""

    def keys(rows):
        return Counter((x["occurrence"], x["currency"], x["amount"]) for x in rows)

    got, actual = keys(predictions), keys(truth)
    require(all(n == 1 for n in actual.values()), "duplicate reference")
    return dict(
        matched=sum((got & actual).values()),
        missed=sum((actual - got).values()),
        false_positives=sum((got - actual).values()),
        duplicate_credits=sum(n - 1 for n in got.values()),
    )
