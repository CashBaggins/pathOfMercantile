"""Offline execution evidence. No game input, publishing, balance or trade writes.

Raw readings are shared across attempts. An attribution is a separate append,
never an edit to a reading. See EXECUTION_EVIDENCE.md for the producer contract.
"""
import hashlib
import json
import sqlite3
from bisect import bisect_left, bisect_right
from collections import Counter
from contextlib import closing, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = "execution-evidence/v1"
CLAIMS = {
    "post",
    "listed",
    "partial",
    "completed",
    "terminal_review",
    "cancelled",
    "collected",
    "returned",
    "refund",
    "forfeited",
    "abandoned",
    "declined",
}
READINGS = {
    "gold",
    "gold_sighting",
    "inventory_point",
    "inventory",
    "ledger",
    "book",
    "card",
    "context",
    "gap",
    "editor",
    "commentary",
    "bag",
    "currency_check",
    "activity",
    "panel",
    "decision",
}


def pack(x):
    return json.dumps(x, allow_nan=False, sort_keys=True, separators=(",", ":"))


def key(*parts):
    return hashlib.sha256(pack(parts).encode()).hexdigest()


def utc(ts):
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        raise ValueError("Timezone required")
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def elapsed(a, b):
    return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds()


def posting_cards(cards):
    """Index the inclusive [-1, +3] second fee window, preserving delivery order.

    Historical reviews can include many later unrelated orders. Order by
    capture clock only to find the slice. Ties and late evidence must still
    reach the consumer in its original order.
    """
    ordered = sorted((datetime.fromisoformat(card["at"]), i) for i, card in enumerate(cards))

    def near(at):
        stamp = datetime.fromisoformat(at)
        left = bisect_left(ordered, (stamp - timedelta(seconds=1),))
        right = bisect_right(ordered, (stamp + timedelta(seconds=3), len(cards)))
        return [cards[i] for i in sorted(index for _, index in ordered[left:right])]

    return near


def units(n, minimum=0):
    if not isinstance(n, int) or isinstance(n, bool) or n < minimum:
        raise ValueError("Invalid quantity")
    return n


def rate(order):
    return units(order["requested"], 1) / units(order["offered"], 1)


def identity(scope, alert):
    if not all((scope, alert["session"], alert["scan_id"])):
        raise ValueError("Missing player/league scope, session or scan")
    return key(scope, alert["session"], str(alert["scan_id"]), utc(alert["timestamp"]))


class Journal:
    """One private sidecar. SQLite transactions enforce exclusive use of evidence."""

    def __init__(self, path):
        path = Path(path)
        # Never initialise an existing unrelated SQLite file.
        if path.exists():
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as check:
                if check.execute("PRAGMA application_id").fetchone()[0] != 0x45455831:
                    raise ValueError("Not an execution journal")
        self.db = sqlite3.connect(path)
        self.db.executescript(
            """
            PRAGMA application_id = 0x45455831;
            PRAGMA foreign_keys = ON;
            CREATE TABLE IF NOT EXISTS attempts (
              id TEXT PRIMARY KEY, scope TEXT NOT NULL, alert TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS readings (
              id TEXT PRIMARY KEY, scope TEXT NOT NULL, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS links (
              attempt TEXT REFERENCES attempts, reading TEXT REFERENCES readings,
              PRIMARY KEY (attempt, reading));
            CREATE TABLE IF NOT EXISTS claims (
              id TEXT PRIMARY KEY, attempt TEXT REFERENCES attempts, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS used (
              reading TEXT PRIMARY KEY REFERENCES readings, claim TEXT REFERENCES claims);
            CREATE TABLE IF NOT EXISTS orders (
              scope TEXT, id TEXT, attempt TEXT REFERENCES attempts, PRIMARY KEY(scope,id));
        """
        )

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    def start(self, scope, alert):
        aid = identity(scope, alert)
        if utc(alert.get("scan_timestamp", alert["timestamp"])) > utc(alert["timestamp"]):
            raise ValueError("Scan after alert")
        forecast = alert["best_loop"]["orders"]
        if not forecast:
            raise ValueError("No forecast")
        for order in forecast:
            rate(order)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO attempts VALUES(?,?,?)", (aid, scope, pack(alert)))
            if self._attempt(aid)[1] != alert:
                raise ValueError("Conflicting alert at same identity")
        return aid

    def _attempt(self, aid):
        row = self.db.execute("SELECT scope,alert FROM attempts WHERE id=?", (aid,)).fetchone()
        if not row:
            raise KeyError(aid)
        return row[0], json.loads(row[1])

    def observe(self, aid, kind, at, source, ref, facts, *, precision="observed"):
        """ref identifies one immutable reading, not a mutable file or slot."""
        scope = self.db.execute("SELECT scope FROM attempts WHERE id=?", (aid,)).fetchone()
        if scope is None:
            raise KeyError(aid)
        scope = scope[0]
        if kind not in READINGS or not all((ref, source, precision)):
            raise ValueError("Invalid reading")
        rid = key(scope, source, ref)
        body = pack(
            dict(id=rid, kind=kind, at=utc(at), source=source, ref=ref, facts=facts, precision=precision)
        )
        # A live consumer commits a whole batch and its durable cursor together.
        with nullcontext() if self.db.in_transaction else self.db:
            self.db.execute("INSERT OR IGNORE INTO readings VALUES(?,?,?)", (rid, scope, body))
            if self.db.execute("SELECT body FROM readings WHERE id=?", (rid,)).fetchone()[0] != body:
                raise ValueError("Evidence reference reused with different facts")
            self.db.execute("INSERT OR IGNORE INTO links VALUES(?,?)", (aid, rid))
        return rid

    def _rows(self, aid):
        facts = self.db.execute(
            "SELECT body FROM readings JOIN links ON reading=id WHERE attempt=?", (aid,)
        )
        claims = self.db.execute("SELECT body FROM claims WHERE attempt=? ORDER BY rowid", (aid,))
        return (
            {r["id"]: r for r in (json.loads(x[0]) for x in facts)},
            [json.loads(x[0]) for x in claims],
        )

    def attribute(self, aid, kind, oid, proof, *, method, **details):
        """Positive, reviewed or native-ID evidence only. Never assign by slot or balance."""
        if kind not in CLAIMS or method not in {"reviewed", "native_id"} or not proof:
            raise ValueError("Missing positive evidence")
        scope, alert = self._attempt(aid)
        body = dict(kind=kind, order_id=oid, proof=list(proof), method=method, facts=details)
        cid = key(aid, body)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("SELECT 1 FROM claims WHERE id=?", (cid,)).fetchone():
                return cid
            raw, claims = self._rows(aid)
            body["id"] = cid
            _reduce(alert, raw, claims + [body])
            if kind == "post":
                self.db.execute("INSERT INTO orders VALUES(?,?,?)", (scope, oid, aid))
            self.db.execute("INSERT INTO claims VALUES(?,?,?)", (cid, aid, pack(body)))
            for rid in proof:
                # The same frame/debit cannot settle two different orders.
                if raw[rid]["kind"] in {"gold", "card", "editor"}:
                    self.db.execute("INSERT INTO used VALUES(?,?)", (rid, cid))
        return cid

    def export(self, aid):
        scope, alert = self._attempt(aid)
        raw, claims = self._rows(aid)
        orders, summary = _reduce(alert, raw, claims)
        evidence = sorted(raw.values(), key=lambda x: (x["at"], x["id"]))
        report = dict(
            schema=SCHEMA,
            scope=scope,
            attempt_id=aid,
            forecast=alert,
            evidence=evidence,
            attributions=claims,
            orders=list(orders.values()),
            observations=summary,
        )
        from execution_sources import leg_sightings, placement_context, posting_hints

        summary["posting_hints"] = posting_hints(report)
        summary["unassigned_sightings"] = leg_sightings(report)
        for order in orders.values():
            order["books"] = placement_context(report, order)
            if order.get("last_open_at"):
                order["open_context_seconds"] = context_seconds(
                    raw.values(), order["placement_utc"][1], order["last_open_at"]
                )
        return report

    def replay(self, aid):
        """Read-only candidate. Never promotes an automated inference into a reviewed claim."""
        from execution_replay import reconstruct

        return reconstruct(self.export(aid))

    def pending(self, scope):
        ids = self.db.execute("SELECT id FROM attempts WHERE scope=?", (scope,))
        return [
            i
            for (i,) in ids
            if self.export(i)["observations"]["state"]
            not in ("settled", "declined", "closed_incomplete")
        ]


def _reduce(alert, raw, claims):
    forecast = alert["best_loop"]["orders"]
    start = utc(alert["timestamp"])
    orders = {}
    decision = None
    for c in claims:
        kind, oid, f = c["kind"], c["order_id"], c["facts"]
        rows = [raw[x] for x in c["proof"]]
        cards = [r for r in rows if r["kind"] == "card"]
        gold = [r for r in rows if r["kind"] == "gold"]
        if kind in ("abandoned", "declined"):
            if (
                c["method"] != "reviewed"
                or decision
                or oid
                or gold
                or cards
                or (kind == "declined" and orders)
                or max(r["at"] for r in rows) < start
            ):
                raise ValueError("Invalid decision")
            decision = kind
            continue
        if not oid or decision == "declined" or len(gold) > 1:
            raise ValueError("Invalid order")
        if c["method"] == "native_id" and (
            not cards
            or any(
                r["facts"].get("native_id") != oid or r["facts"].get("confirmed") is not True
                for r in cards
            )
        ):
            raise ValueError("Ambiguous order identity")
        if len(cards) != 1:
            raise ValueError("One direct observation required per attribution")
        if gold and kind not in ("post", "refund"):
            raise ValueError("Unrelated gold event")
        at = cards[0]["at"]
        if at < start:
            raise ValueError("Before actual alert")
        if kind == "post":
            leg = units(f["leg"], 1)
            if oid in orders or leg > len(forecast):
                raise ValueError("Invalid leg or duplicate order")
            plan = forecast[leg - 1]
            pair = (plan["give"], plan["take"])
            if (f["give"], f["take"]) != pair:
                raise ValueError("Pair mismatch")
            prev = f.get("replaces")
            recovered = f.get("relisted_from")
            if recovered is not None:
                source = orders.get(recovered)
                if (
                    prev is not None
                    or not source
                    or source["state"] != "completed"
                    or source["leg"] != leg
                    or source["returned"] != f["offered"]
                    or source["last_card_at"] > utc(f["earliest"])
                    or any(o.get("relisted_from") == recovered for o in orders.values())
                ):
                    raise ValueError("No confirmed recovered stack")
            if prev is not None and (
                prev not in orders
                or orders[prev]["leg"] != leg
                or orders[prev]["state"] != "cancelled"
                or orders[prev]["last_card_at"] > at
                or any(o["replaces"] == prev for o in orders.values())
            ):
                raise ValueError("Unconfirmed replacement")
            lo, hi = utc(f["earliest"]), utc(f["latest"])
            if not start <= lo <= hi <= at:
                raise ValueError("Invalid posting window")
            fee = None
            if gold:
                debit = gold[0]["facts"]
                if isinstance(debit["net"], bool):
                    raise ValueError("Invalid posting fee")
                fee = units(-debit["net"], 1)
                if (
                    debit.get("visibility") != "visible"
                    or debit.get("crossed_areas") != []
                    or not debit.get("previous_utc")
                    or utc(debit["previous_utc"]) < start
                    or utc(debit["previous_utc"]) != lo
                    or gold[0]["at"] != hi
                    or not 0 < elapsed(lo, hi) <= 5
                    or units(f["displayed_fee"], 1) != fee
                    or not any(
                        r["kind"] == "editor"
                        and start <= r["at"] <= hi
                        and all(
                            r["facts"].get(k) == f[k]
                            for k in ("give", "take", "requested", "offered", "displayed_fee")
                        )
                        for r in rows
                    )
                ):
                    raise ValueError("Uncorroborated fee")
            o = orders[oid] = dict(
                order_id=oid,
                leg=leg,
                give=pair[0],
                take=pair[1],
                offered=f["offered"],
                requested=f["requested"],
                posted_rate=rate(f),
                predicted_rate=rate(plan),
                replaces=prev,
                relisted_from=recovered,
                placement_utc=[lo, hi],
                alert_to_post_s=[elapsed(start, v) for v in (lo, hi)],
                fee=fee,
                refund_confirmed=0,
                forfeited=None,
                state="posted",
                spent=None,
                received=None,
                collected=0,
                returned=0,
                last_card_at=at,
                claim_ids=[],
            )
            quote = raw[f["quote_id"]] if f.get("quote_id") else None
            if quote:
                q = quote["facts"]
                if (
                    quote["kind"] != "book"
                    or quote["at"] > start
                    or str(q["scan_id"]) != str(alert["scan_id"])
                    or q["session"] != alert["session"]
                    or {q["want"], q["have"]} != set(pair)
                ):
                    raise ValueError("Wrong quote")
                o.update(
                    quote_id=quote["id"],
                    quote_to_alert_s=elapsed(quote["at"], start),
                    quote_to_post_s=[elapsed(quote["at"], v) for v in (lo, hi)],
                )
        else:
            o = orders[oid]
            if at < o["last_card_at"]:
                raise ValueError("Out of order observation")
        for card in cards:
            fields = card["facts"]
            if any(fields.get(k) != o[k] for k in ("give", "take", "offered", "requested")):
                raise ValueError("Different order terms")
            review_only = kind == "terminal_review" and fields.get("reasons") == ["terminal_counters"]
            if (
                (fields.get("ambiguous") and not review_only)
                or fields.get("occluded")
                or fields.get("native_id", oid) != oid
            ):
                raise ValueError("Uncertain card")
            if o["state"] == "terminal_review" and kind == "completed" and c["method"] != "reviewed":
                raise ValueError("Review terminal counters before settlement")
        o["claim_ids"].append(c["id"])
        o["last_card_at"] = at
        if kind == "post":
            if "initial" in f:
                initial = f["initial"]
                if initial["kind"] not in {"listed", "partial", "completed"}:
                    raise ValueError("Invalid posting status")
                _apply(o, initial["kind"], initial, at, [], cards)
            continue
        _apply(o, kind, f, at, gold, cards)
    return orders, _summary(orders, decision, forecast, raw, start)


def _apply(o, kind, f, at, gold, cards):
    previous = o["state"]
    card = cards[-1]["facts"]
    if kind == "terminal_review":
        if (
            previous not in ("posted", "listed", "partial", "terminal_review")
            or card.get("label") != "completed"
        ):
            raise ValueError("No unresolved completion display")
        buy, sell = units(card["buy_badge"]), units(card["sell_badge"])
        o.setdefault("ended_by", at)
        o.update(
            state=kind,
            terminal_display=dict(
                at=at,
                buy_badge=buy,
                sell_badge=sell,
                evidence_id=cards[-1]["id"],
                displayed_rate=card.get("displayed_rate"),
            ),
        )
        return
    if previous == "terminal_review" and kind != "completed":
        raise ValueError("Need reviewed terminal quantities first")
    if kind in ("refund", "forfeited"):
        residual_credit = (
            kind == "refund"
            and previous == "completed"
            and o["offered"] > o["spent"]
            and o["requested"] > o["received"]
        )
        if (
            (previous != "cancelled" and not residual_credit)
            or o["fee"] is None
            or o["forfeited"] is not None
        ):
            raise ValueError("No open fee question")
        left = o["fee"] - o["refund_confirmed"]
        if kind == "refund":
            if not gold or gold[0]["facts"].get("visibility") != "visible":
                raise ValueError("Need an order-specific credit")
            credit = gold[0]["facts"]
            n = units(credit["net"], 1)
            if (
                residual_credit
                and (o["refund_confirmed"] + n) * o["requested"]
                != (o["requested"] - o["received"]) * o["fee"]
            ):
                raise ValueError("Credit does not match unfilled requested units")
            if (
                n > left
                or cards[-1]["facts"].get("refund") != n
                or credit.get("crossed_areas") != []
                or not credit.get("previous_utc")
                or utc(credit["previous_utc"]) < o["ended_by"]
                or not 0 < elapsed(utc(credit["previous_utc"]), gold[0]["at"]) <= 5
                or abs(elapsed(gold[0]["at"], at)) > 5
            ):
                raise ValueError("Refund mismatch")
            o["refund_confirmed"] += n
        elif cards[-1]["facts"].get("forfeited") != left:
            raise ValueError("No explicit fee disposition")
        else:
            o["forfeited"] = left
        return
    if kind in ("collected", "returned"):
        limit = (
            o["received"]
            if kind == "collected"
            else (o["offered"] - o["spent"] if previous in ("cancelled", "completed") else None)
        )
        n = units(f["total"], 1)
        if limit is None or not o[kind] < n <= limit or card.get(kind) != n:
            raise ValueError("Unconfirmed withdrawal")
        o[kind] = n
        return
    if previous in ("completed", "cancelled"):
        raise ValueError("Already terminal")
    if card.get("status") != kind:
        raise ValueError("Missing positive order status")
    spent, received = units(f["spent"]), units(f["received"])
    if (
        spent > o["offered"]
        or spent < (o["spent"] or 0)
        or received < (o["received"] or 0)
        or (o["spent"] is not None and ((spent == o["spent"]) != (received == o["received"])))
        or bool(spent) != bool(received)
        or card.get("remaining") != o["offered"] - spent
        or card.get("collectible") != received - o["collected"]
    ):
        raise ValueError("Unexplained fill or collection")
    confirmed_residual = (
        previous == "terminal_review"
        and kind == "completed"
        and card.get("verified_residual") == o["offered"] - spent
        and spent > 0
        and card.get("verified_residual") == o["terminal_display"]["sell_badge"]
        and received == o["terminal_display"]["buy_badge"] + o["collected"]
    )
    if (
        (kind == "completed") != (spent == o["offered"] or confirmed_residual)
        or (kind == "listed" and spent)
        or (kind == "partial" and not spent)
    ):
        raise ValueError("Status and quantities disagree")
    if spent and not o.get("spent"):
        o["first_fill_window"] = [o.get("last_open_at", o["placement_utc"][0]), at]
    o.update(
        state=kind,
        spent=spent,
        received=received,
        last_fill_read_at=at,
        fill_rate=received / spent if spent else None,
    )
    if kind in ("completed", "cancelled"):
        o.setdefault("ended_by", at)
    else:
        o["last_open_at"] = at


def _summary(orders, decision, forecast, raw, start):
    units_net = Counter()
    filled, charged, refunded = set(), 0, 0
    unresolved = False
    for o in orders.values():
        charged += o["fee"] or 0
        refunded += o["refund_confirmed"]
        lo, hi = o["placement_utc"]
        o["wait_s"] = [
            max(0, elapsed(hi, o.get("last_open_at", hi))),
            elapsed(lo, o["ended_by"]) if "ended_by" in o else None,
        ]
        given, got = o["spent"], o["received"]
        if given is not None:
            units_net[o["give"]] -= given
            units_net[o["take"]] += got
        if o["state"] == "terminal_review":
            unresolved = True
            o.update(
                remaining_at_last_read=None, uncollected=None, locked_at_last_read=None, return_due=None
            )
            continue
        o["remaining_at_last_read"] = None if given is None else o["offered"] - given
        o["uncollected"] = None if got is None else got - o["collected"]
        o["locked_at_last_read"] = 0 if "ended_by" in o else o["remaining_at_last_read"]
        o["return_due"] = o["offered"] - given - o["returned"] if "ended_by" in o else 0
        if o["state"] == "completed":
            filled.add(o["leg"])
            if (
                o["fee"]
                and given < o["offered"]
                and got < o["requested"]
                and o["refund_confirmed"] * o["requested"] != (o["requested"] - got) * o["fee"]
            ):
                unresolved = True
        if "ended_by" not in o or o["return_due"] or o["uncollected"] or o["fee"] is None:
            unresolved = True
        if o["state"] == "cancelled" and o["forfeited"] is None and o["refund_confirmed"] != o["fee"]:
            unresolved = True
    state = "declined" if decision == "declined" else "unobserved"
    if orders or decision == "abandoned":
        if unresolved:
            state = "unresolved"
        elif len(filled) == len(forecast):
            state = "settled"
        elif decision == "abandoned":
            state = "closed_incomplete"
        else:
            state = "incomplete"
    latest = max((r["at"] for r in raw.values()), default=start)
    return dict(
        state=state,
        decision=decision,
        last_evidence_utc=latest,
        observed_fill_net=dict(units_net),
        confirmed_charges=charged,
        confirmed_refunds=refunded,
        gold_outflow_observed=charged - refunded,
        realized_net=dict(units_net) if state == "settled" else None,
        context_seconds=context_seconds(raw.values(), start, latest),
    )


def context_seconds(rows, start, stop):
    """Union interval coverage. A visible panel isn't evidence of keyboard use."""
    cuts = Counter()
    bounds = {start: Counter(), stop: Counter()}
    for r in rows:
        if r["kind"] not in ("context", "gap", "activity"):
            continue
        f = r["facts"]
        a, b = max(start, utc(f["start"])), min(stop, utc(f["stop"]))
        if a >= b:
            continue
        if r["kind"] == "gap":
            label = "unknown"
        elif r["kind"] == "activity":
            label = f["label"]
            if label not in ("managing", "waiting"):
                raise ValueError("Unknown activity")
        elif f["focus"] == "background":
            label = "background"
        elif f["focus"] != "foreground":
            label = "unknown"
        else:
            label = "exchange_visible" if f.get("panel") == "exchange" else "other_foreground"
        bounds.setdefault(a, Counter())[label] += 1
        bounds.setdefault(b, Counter())[label] -= 1
    counts, last = Counter(), start
    for ts, delta in sorted(bounds.items()):
        labels = {k for k in cuts if cuts[k] > 0}
        explicit = labels & {"managing", "waiting"}
        group = explicit or labels
        counts[
            next(iter(group)) if len(group) == 1 and "unknown" not in labels else "unknown"
        ] += elapsed(last, ts)
        cuts.update(delta)
        last = ts
    return {k: round(v, 6) for k, v in counts.items() if v}
