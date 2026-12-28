"""Read archived inputs into a private execution journal. No observer is launched."""
import csv
import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from execution_evidence import elapsed, key, units, utc
from execution_routes import stop_at


def stamp(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="microseconds")


def posting_hints(report):
    """Find an uninterrupted prefix of possible fees. No balances or status change."""
    alert, events = report["forecast"], report["evidence"]
    start = utc(alert["timestamp"])
    scan = utc(alert.get("scan_timestamp", alert["timestamp"]))
    if "scan_timestamp" in alert:
        joins = [r for r in events if r["kind"] == "ledger" and r["facts"].get("baseline_join")]
        if len(joins) != 1 or joins[0]["facts"].get("sizing_matches") is not True:
            return []
    legs = alert["best_loop"]["orders"]
    result = []
    session = (alert.get("gold_read") or {}).get("session")
    previous = start
    closed = stop_at(alert, events)
    for r in events:
        if r["at"] < scan:
            continue
        f = r["facts"]
        if (
            r["kind"] == "ledger"
            and not f.get("baseline_join")
            and (f.get("row", {}).get("Event") in ("Scan", "Edit"))
        ):
            break
        if r["kind"] != "gold" or f.get("net") == 0:
            continue
        leg = legs[len(result)]
        if (
            not leg.get("fee")
            or not session
            or f.get("segment") != session
            or f.get("visibility") != "visible"
            or f.get("crossed_areas") != []
            or not f.get("previous_utc")
            or utc(f["previous_utc"]) < previous
            or not 0 < elapsed(utc(f["previous_utc"]), r["at"]) <= 5
            or f.get("net") != -leg["fee"]
            or (closed and r["at"] >= closed)
        ):
            break
        result.append(
            dict(
                leg=len(result) + 1,
                evidence_id=r["id"],
                fee=leg["fee"],
                bounds=[utc(f["previous_utc"]), r["at"]],
                proof_of_fill=False,
            )
        )
        previous = r["at"]
        if len(result) == len(legs):
            break
    return result


def wallet_tip(snapshot):
    """Cheap invalidation hint for late appends. Never a consumer checkpoint."""
    try:
        with closing(
            sqlite3.connect(Path(snapshot).resolve().as_uri() + "?mode=ro", uri=True, timeout=0.05)
        ) as db:
            return db.execute("SELECT rowid,id FROM wallet ORDER BY rowid DESC LIMIT 1").fetchone() or ()
    except (OSError, sqlite3.Error):
        return None  # Retain periodic reconciliation even without this optimization.


def _confirmed_sighting(row, start, stop):
    """Use only the recorder's confirmed repeat, never a candidate or a prior edge."""
    if row["focus"] != "foreground" or row["wallet_state"] != "visible":
        return None
    try:
        record = json.loads(row["sighting"])
        if not (
            record["state"] == "confirmed" and start <= utc(record["first"]) < utc(record["at"]) <= stop
        ):
            return None
        return dict(
            session=row["session"],
            first=utc(record["first"]),
            at=utc(record["at"]),
            n=units(record["n"], 3),
            value=units(record["value"]),
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def _points(journal, aid, data, raw, start, stop):
    """Append point observations separately from immutable interval revisions.

    UTC belongs to capture. The enclosing state is receipt context, not a
    sample of the bag. Never give a point a missing source area or seed.
    """
    if not raw:
        return
    try:
        trace = json.loads(raw)
    except (ValueError, TypeError):
        return
    if not isinstance(trace, dict):
        return
    for source in ("inventory_v1", "inventory_probe_v1", "bag_cells"):
        frames = trace.get(source)
        if not isinstance(frames, list):
            continue
        for frame in frames:
            if not isinstance(frame, dict):
                continue
            try:
                received = stamp(frame["receipt"]) if frame.get("receipt") is not None else None
                at = utc(frame["utc"]) if frame.get("utc") else None
                available = max(data["start"], received or data["start"], at or data["start"])
                if available > stop or (at and at < start):
                    continue
                point = {
                    k: frame[k]
                    for k in (
                        "id",
                        "opening",
                        "utc",
                        "receipt",
                        "panel",
                        "panel_at_receipt",
                        "area",
                        "seed",
                        "context_gap",
                        "context_bracket",
                        "held",
                        "cursor",
                        "cursor_filtered",
                        "mask",
                        "items",
                        "art",
                        "guard",
                        "gap",
                        "warning",
                        "generation",
                        "reasons",
                        "repeated",
                        "visibility_at_receipt",
                    )
                    if k in frame
                }
                fact = dict(
                    session=data["session"],
                    captured=at,
                    received=received,
                    available=available,
                    host_area=data["area"],
                    host_seed=trace.get("seed"),
                    host_panel=data["panel"],
                    focus=data["focus"],
                    point=point,
                )
                ref = key(data["session"], source, point.get("id") or at, fact)
            except (ValueError, TypeError, OverflowError, OSError):
                continue
            journal.observe(aid, "inventory_point", at or available, source, ref, fact)


def _read_telemetry(snapshot, start, stop):
    limits = (datetime.fromisoformat(start).timestamp(), datetime.fromisoformat(stop).timestamp())
    # Release the recorder snapshot BEFORE indexing, serializing or writing
    # the journal. A reader can otherwise delay the recorder's own commit.
    with closing(
        sqlite3.connect(Path(snapshot).resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        movements = db.execute(
            "SELECT * FROM wallet WHERE observed_utc BETWEEN ? AND ? " "ORDER BY observed_utc",
            (start, stop),
        ).fetchall()
        checks = []
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='currency_checks'").fetchone():
            checks = db.execute(
                "SELECT * FROM currency_checks WHERE confirmed_utc BETWEEN ? AND ?", (start, stop)
            ).fetchall()
        trace = "NULL"
        inventory = "NULL"
        if any(c[1] == "trace" for c in db.execute("PRAGMA table_info(gold_states)")):
            trace = "CASE WHEN json_valid(trace) THEN json_extract(trace,'$.gold_v1') END"
            inventory = "CASE WHEN panel='exchange' THEN trace END"
        states = db.execute(
            f"SELECT session,start,stop,focus,wallet_state,area,scene,panel,bag,{trace} AS sighting, "
            f"{inventory} AS exchange_trace "
            "FROM gold_states WHERE stop>=? AND start<=? ORDER BY start",
            limits,
        ).fetchall()
    return movements, checks, states


def import_telemetry(journal, aid, snapshot, start, stop, batch=None):
    """Copy observations only, never decide which order they belong to.

    The gold recorder extends its current interval. Distinct revisions are
    retained and unioned for coverage. Overlap from multiple sessions is not
    double counted. Include the recorder's session, even after a restart.
    """
    start, stop = utc(start), utc(stop)
    if start >= stop:
        raise ValueError("Empty evidence window")
    # Only share detached rows for exactly equal recorder windows in this
    # poll. Different cursors retain their own overlap and commit boundaries.
    slot = (snapshot, start, stop)
    if batch is None:
        movements, checks, states = _read_telemetry(*slot)
    else:
        if batch.get("window") != slot:
            # A catch-up window can be large. Release the previous one before
            # reading a different interval. A failed read never populates it.
            batch.pop("window", None)
            batch.pop("rows", None)
            batch["reads"] = batch.get("reads", 0) + 1
            before = time.perf_counter()
            try:
                batch["rows"] = _read_telemetry(*slot)
                batch["window"] = slot
            finally:
                batch["read_seconds"] = batch.get("read_seconds", 0) + (time.perf_counter() - before)
        movements, checks, states = batch["rows"]
    for row in movements:
        data = dict(row)
        if isinstance(data.get("crossed_areas"), str):
            data["crossed_areas"] = json.loads(data["crossed_areas"] or "null")
        journal.observe(aid, "gold", row["observed_utc"], "wallet", row["id"], data)
    for row in checks:
        journal.observe(
            aid,
            "currency_check",
            row["confirmed_utc"],
            "currency_checks",
            row["confirmed_utc"],
            dict(row),
        )
    for row in states:
        data = dict(row)
        # Keep existing immutable context IDs compatible. A repeated observation
        # is corroboration only. It cannot create a movement or a posting.
        if data.pop("sighting") and (proof := _confirmed_sighting(row, start, stop)):
            journal.observe(aid, "gold_sighting", proof["at"], "gold_v1", key(proof), proof)
        data["start"], data["stop"] = stamp(row["start"]), min(stop, stamp(row["stop"]))
        _points(journal, aid, data, data.pop("exchange_trace"), start, stop)
        if data["bag"]:
            data["bag"] = json.loads(data["bag"])
        ref = f'{row["session"]}/{row["start"]}/{data["stop"]}'
        journal.observe(aid, "context", data["stop"], "gold_states", ref, data)
    # In-order recorder checkpoints commit movements together with context.
    # Wall time, a currency check or an empty read must never advance this.
    return min(stop, stamp(max(row["stop"] for row in states))) if states else None


def _ledger_rows(ledger):
    with Path(ledger).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def import_starting_checks(journal, aid, snapshot, scan):
    """Import only the pre-scan currency visits. Never rewind the recorder cursor."""
    import trade_wallet

    for row in trade_wallet.starting_checks(snapshot, scan):
        at = row["confirmed_utc"]
        journal.observe(aid, "currency_check", at, "currency_checks", at, row)


def import_wallet(journal, aid, ledger, stop, batch=None):
    """Keep the exact sizing join separate from later balance reads and repricing."""
    import trade_log
    import trade_wallet

    scope, alert = journal._attempt(aid)
    baseline = alert.get("scan_timestamp", alert["timestamp"])
    currencies = {leg[k] for leg in alert["best_loop"]["orders"] for k in ("give", "take")}
    history = []
    # Each attempt builds its own sparse rows and validates its exact join.
    # Never cache rows, including an incomplete last row, into the next tick.
    if batch is None:
        batch = {}
    if batch.get("ledger") != ledger:
        batch["wallet"] = _ledger_rows(ledger)
        batch["ledger"] = ledger
    for row in batch["wallet"]:
        if None in row or None in row.values():
            raise ValueError("Incomplete wallet row")
        # A later wallet catalog expansion backfills old rows with zeros.
        # Preserve a stable private observation across header migrations.
        row = {
            k: v
            for k, v in row.items()
            if k in trade_log.wealth.FIELDS or v not in ("", "0") or k in currencies
        }
        at = row["Timestamp"]
        # Header expansion can also add a route currency. Preserve the
        # original absence. A nonzero change still fails the ID guard.
        extra = [k for k in currencies if row.get(k) in ("", "0")]
        if extra and (utc(at) >= utc(baseline) or row["Event"] in ("Inventory", "Edit")):
            rid = key(scope, "wealth_log", key(aid, at, row["Event"], row["ScanID"]))
            saved = journal.db.execute("SELECT body FROM readings WHERE id=?", (rid,)).fetchone()
            if saved:
                original = json.loads(saved[0])["facts"]["row"]
                for k in extra:
                    if k not in original:
                        del row[k]
        if utc(at) < utc(baseline):
            trade_wallet.retain(history, row)
            continue
        if utc(at) > utc(stop):
            continue
        exact = row["Event"] == "Scan" and row["ScanID"] == str(alert["scan_id"]) and at == baseline
        if exact:
            # Only a whole Currency reading with continuous amounts is a
            # prior inventory. Intervening scopes remain ledger evidence.
            continuous = all(
                int(h.get(k) or 0) == int(row.get(k) or 0) for h in history for k in currencies
            )
            for prior in history:
                event = prior["Event"]
                whole = event == "Inventory" and not (
                    json.loads(prior.get("BalanceRead") or "null") or {}
                ).get("source")
                journal.observe(
                    aid,
                    "inventory" if whole and continuous else "ledger",
                    prior["Timestamp"],
                    "wealth_log",
                    key(aid, prior["Timestamp"], event, prior["ScanID"]),
                    dict(row=prior, baseline_join=False, sizing_matches=None, price_only=False),
                )
        sizing = None
        if exact and "sizing_wallet_id" in alert:
            wallet = {k: int(v or 0) for k, v in row.items() if k not in trade_log.wealth.FIELDS}
            sizing = trade_log.wallet_id(wallet) == alert["sizing_wallet_id"]
        facts = dict(
            row=row, baseline_join=exact, sizing_matches=sizing, price_only=row["Event"] == "Refresh"
        )
        kind = "inventory" if row["Event"] == "Inventory" else "ledger"
        # The exact sizing join is relative to this alert. A later scan
        # may be both a new baseline and evidence for an older attempt.
        journal.observe(
            aid, kind, at, "wealth_log", key(aid, at, row["Event"], row["ScanID"]), facts
        )


def import_book(journal, aid, metadata, market_csv, ref, *, source_rows=None):
    """Keep source orientation, levels and stock units. Never use the opposite side's stock."""
    m = metadata
    if source_rows is None:
        with Path(market_csv).open(encoding="utf-8-sig", newline="") as stream:
            source_rows = list(csv.DictReader(stream))
    rows = [
        dict(r)
        for r in source_rows
        if r["lot_id"] == m["lot_id"]
        and r["scan_id"] == str(m["scan_id"])
        and r["timestamp_utc"] == m["timestamp_utc"]
    ]
    seen = set()
    for r in rows:
        side = r["trade_type"]
        idx = (side, r["row_num"])
        if (
            side not in ("available_trades", "competing_trades")
            or idx in seen
            or any(r[k] != m[k] for k in ("currency_have", "currency_want"))
            or not Decimal(r["ratio"]).is_finite()
            or Decimal(r["ratio"]) <= 0
            or int(r["stock"]) <= 0
        ):
            raise ValueError("Ambiguous or invalid depth")
        seen.add(idx)
        r["stock_unit"] = m["currency_want" if side == "available_trades" else "currency_have"]
    if not rows:
        raise ValueError("Missing book")
    at = datetime.fromisoformat(m["timestamp_utc"])
    if at.tzinfo is None:  # the scanner explicitly labels this field UTC
        at = at.replace(tzinfo=timezone.utc)
    data = dict(
        session=m["session"],
        scan_id=m["scan_id"],
        want=m["currency_want"],
        have=m["currency_have"],
        rows=rows,
        metadata=m,
    )
    return journal.observe(aid, "book", at.isoformat(), "scanner", ref, data, precision="second")


def oriented_book(reading, give, take):
    """Rates in take per give. Available stock in take, competing stock in give."""
    b = reading["facts"]
    if (give, take) not in ((b["have"], b["want"]), (b["want"], b["have"])):
        raise ValueError("Different market")
    reverse = give == b["want"]
    out = {"available": [], "competing": []}
    for r in b["rows"]:
        available = (r["trade_type"] == "available_trades") != reverse
        side = "available" if available else "competing"
        price = Decimal(r["ratio"])
        out[side].append(
            dict(
                rate=float(1 / price if reverse else price),
                stock=int(r["stock"]),
                unit=r["stock_unit"],
                level=int(r["row_num"]),
            )
        )
    for side in out:
        out[side].sort(key=lambda x: x["level"])
    spread = None
    if out["available"] and out["competing"]:
        spread = out["competing"][0]["rate"] - out["available"][0]["rate"]
    return dict(**out, spread=spread, evidence_id=reading["id"], at=reading["at"], give=give, take=take)


def placement_context(report, order):
    """Point to the closest before and after books separately. No forward filling."""
    give, take = order["give"], order["take"]
    lo, hi = order["placement_utc"]
    result = {}
    for r in report["evidence"]:
        if r["kind"] != "book" or {r["facts"]["want"], r["facts"]["have"]} != {give, take}:
            continue
        if r["at"] <= lo:
            side, offset = "before", elapsed(lo, r["at"])
        elif r["at"] >= hi:
            side, offset = "after", elapsed(hi, r["at"])
        else:
            side, offset = "within_window", 0
        if side not in result or abs(offset) < abs(result[side]["offset_s"]):
            result[side] = dict(oriented_book(r, give, take), offset_s=offset)
    return result


def card_candidates(reports, scope, card):
    """Return hints only. Slot, matching terms and disappearance never establish identity."""
    if card["kind"] != "card" or card["facts"].get("ambiguous") or card["facts"].get("occluded"):
        return []
    f = card["facts"]
    return [
        (report["attempt_id"], order["order_id"])
        for report in reports
        if report["scope"] == scope
        for order in report["orders"]
        if order["state"] in ("posted", "listed", "partial")
        and card["at"] >= order["last_card_at"]
        and all(f.get(k) == order[k] for k in ("give", "take", "requested", "offered"))
        and (not f.get("native_id") or f["native_id"] == order["order_id"])
    ]


def leg_sightings(report):
    """Index literal observations by compatible forecast legs without assigning a fill.

    This is useful before an order identity has been established, and on an
    interrupted session. Multiple compatible legs stay explicitly ambiguous.
    """
    alert = report["forecast"]
    start = utc(alert["timestamp"])
    legs = alert["best_loop"]["orders"]
    sightings = []
    assigned = {rid for claim in report["attributions"] for rid in claim["proof"]}
    for r in report["evidence"]:
        if r["kind"] != "card" or r["source"] != "order_cards" or r["at"] < start or r["id"] in assigned:
            continue
        f = r["facts"]
        terms = ("give", "take", "offered", "requested")
        if f.get("occluded") or any(f.get(k) is None for k in terms):
            continue
        hits = [i for i, leg in enumerate(legs, 1) if all(leg[k] == f[k] for k in terms)]
        if not hits:
            continue
        sightings.append(
            dict(
                at=r["at"],
                evidence_id=r["id"],
                possible_legs=hits,
                label=f.get("label"),
                buy_badge=f.get("buy_badge"),
                sell_badge=f.get("sell_badge"),
                uncertain=bool(f.get("ambiguous", True) or len(hits) != 1),
            )
        )
    return sightings


def import_panel(journal, attempts, packet):
    """Store order_cards.Reader output once per frame, even when nothing was visible.

    A candidate hint is deliberately not an attribution. A new session can
    supply evidence for many old attempts without reusing any one fill.
    """
    if packet.get("schema") != "order-card/1" or not packet.get("session"):
        raise ValueError("Unknown reader or session")
    ids = list(dict.fromkeys(attempts))
    if not ids:
        return []
    scopes = {journal._attempt(aid)[0] for aid in ids}
    if len(scopes) != 1:
        raise ValueError("Do not cross accounts or leagues")
    stamp = utc(packet["at"])
    ref = f'{packet["session"]}/{stamp}/{packet["digest"]}'
    for card in packet["cards"]:
        if (
            card["session"] != packet["session"]
            or card["frame_digest"] != packet["digest"]
            or card["layout"] != packet["layout"]
        ):
            raise ValueError("Mismatched frame")
    cards = []
    for aid in ids:
        journal.observe(aid, "panel", stamp, "order_cards", ref, packet)
        for i, gap in enumerate(packet["gaps"]):
            journal.observe(aid, "gap", stamp, "order_cards", f"{ref}/gap/{i}", gap)
        for i, card in enumerate(packet["cards"]):
            rid = journal.observe(aid, "card", stamp, "order_cards", f"{ref}/card/{i}", card)
            if aid == ids[0]:
                cards.append(rid)
    return cards
