"""Log the displayed prediction once. Only evidence or an explicit review supplies actuals."""
import csv
import hashlib
import json
import math
import sqlite3
from contextlib import closing
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

import wealth

# Existing nine columns are predictions, including ProfitBenchmark and GoldCost.
LEGACY = "Timestamp ScanID Path StartCurrency InvestmentRaw InvestmentBenchmark ProfitBenchmark GoldCost Efficiency".split()
FIELDS = LEGACY + ("Session AlertUTC Status Prediction PredictedNet ActualNet NetVariance "
                   "Charged Refunded ActualGold GoldVariance MarkDiv ActualOrders Evidence Notes UpdatedUTC").split()
START_WINDOW = timedelta(minutes=5)
MAX_FOCUS_GAP = timedelta(minutes=5)


def pack(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def wallet_id(wallet):
    """Compare sizing quantities to a ledger row without copying holdings into the alert."""
    quantities = sorted((name, count) for name, count in wallet.items() if count)
    return hashlib.sha256(pack(quantities).encode("utf-8")).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def ledger(folder):
    return folder / "live" / "executed_trades.csv"


def history(folder):
    path = ledger(folder)
    if not path.is_file() or not path.stat().st_size:
        return []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not set(LEGACY) <= set(reader.fieldnames or []):
            raise ValueError("Unknown trade log format. Original file left intact.")
        rows = list(reader)
        for row in rows:
            if None in row or any(row.get(k) is None for k in LEGACY):
                raise ValueError("Incomplete trade log. Original file left intact.")
        return rows


def key(row):
    return row["ScanID"], row.get("Session"), row.get("AlertUTC")


def _receipts(row):
    """Paired wallet capture and signed movements are exclusive across alerts."""
    evidence = json.loads(row.get("Evidence") or "{}")
    if not isinstance(evidence, dict):
        return set()
    keys = {(e["segment"], e["observed_utc"]) for e in evidence.get("gold", ())
            if e.get("net") and e.get("segment") and e.get("observed_utc")}
    if evidence.get("at"):
        keys.add(("wallet", evidence["at"]))
    return keys


def store(folder, row, previous=None):
    """Serialize writers and reject stale edits. Preserve legacy rows and extra columns."""
    path = ledger(folder)
    with wealth._writer(path):
        rows = history(folder)
        if row.get("Status") in ("Review", "Matched"):
            proofs = _receipts(row)
            for other in rows:
                if key(other) != key(row) and proofs.intersection(_receipts(other)):
                    # Recheck under the writer lock. Keep any concurrent edit.
                    return next((r for r in rows if key(r) == key(row)), None)
        for i, old in enumerate(rows):
            if key(old) == key(row):
                if previous is None:
                    return old
                if old != previous:
                    raise ValueError("Trade changed. Reopen it before editing.")
                rows[i] = row
                break
        else:
            if previous is not None:
                raise ValueError("Trade no longer available.")
            rows.append(row)
        fields = list(dict.fromkeys(FIELDS + list(rows[0])))
        tmp = None
        try:
            with NamedTemporaryFile("w", dir=path.parent, delete=False,
                                    encoding="utf-8", newline="") as stream:
                tmp = Path(stream.name)
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows)
            tmp.replace(path)
        finally:
            if tmp:
                tmp.unlink(missing_ok=True)
    return row


def totals(orders, *, actual):
    """An unspent return was never consumed. A cancellation can still cost gold."""
    net = {}
    charged = refunded = 0
    if not orders:
        raise ValueError("Include at least one order.")
    for order in orders:
        give, take = order["give"], order["take"]
        offered, requested, fee = order["offered"], order["requested"], order["fee"]
        spent, received, refund = (order["spent"], order["received"], order["refund"]) if actual else (
            offered, requested, 0)
        if (not give or not take or give == take or any(type(n) is not int or n < 0
                for n in (offered, requested, fee, spent, received, refund))
                or not offered or not requested or spent > offered or refund > fee
                or bool(spent) != bool(received)):
            raise ValueError("Check amounts, charged gold and refund for each order.")
        if actual:
            status = order["status"]
            if status not in ("Filled", "Partial", "Cancelled"):
                raise ValueError("Choose Filled, Partial or Cancelled.")
            if status == "Filled" and received < requested:
                raise ValueError("Use Partial or Cancelled for an incomplete order.")
            if status == "Partial" and not 0 < received < requested:
                raise ValueError("A partial fill needs some but fewer than the requested units.")
            if status == "Cancelled" and received >= requested:
                raise ValueError("A cancelled order must have an unfilled remainder.")
        net[give] = net.get(give, 0) - spent
        net[take] = net.get(take, 0) + received
        charged += fee
        refunded += refund
    return net, charged, refunded


def prediction(alert):
    if not alert.get("profitable") or alert.get("replay") or not alert.get("session"):
        raise ValueError("Only a live league alert can be logged.")
    if "execution_model" in alert or "execution_assessment" in alert:
        from desk_assessment import official
        if not official(alert):
            raise ValueError("Only an assessed focused recommendation can be logged.")
    loop = alert["best_loop"]
    net, charged, _ = totals(loop["orders"], actual=False)
    if charged != loop["gold_cost"]:
        raise ValueError("Order fees differ from the original forecast.")
    row = dict.fromkeys(FIELDS, "")
    row.update(zip(LEGACY, map(str, [now(), alert["scan_id"], loop["path_string"],
               loop["start_currency"], loop["investment"], loop["investment_benchmark"],
               loop["profit_benchmark"], loop["gold_cost"], loop["efficiency"]])))
    row.update(Session=alert["session"], AlertUTC=alert["timestamp"], Status="Pending",
               Prediction=pack(alert), PredictedNet=pack(net), UpdatedUTC=row["Timestamp"])
    return row


def delta(after, before):
    return {k: after.get(k, 0) - before.get(k, 0) for k in dict.fromkeys([*before, *after])}


def result(row, status, net, charged, refunded):
    predicted = json.loads(row["PredictedNet"])
    variance = delta(net, predicted)
    rates = json.loads(row["Prediction"]).get("rates", {})
    mark = ""
    if net.keys() <= rates.keys() and all(math.isfinite(rates[k]) and rates[k] > 0 for k in net):
        mark = str(math.fsum(rates[k] * n for k, n in net.items()))
    return dict(row, Status=status, ActualNet=pack(net), NetVariance=pack(variance),
                Charged=str(charged), Refunded=str(refunded), ActualGold=str(charged - refunded),
                GoldVariance=str(charged - refunded - int(float(row["GoldCost"]))),
                MarkDiv=mark, UpdatedUTC=now())


def verify(folder, row, orders, notes="", *, evidence=None):
    """User-confirmed order details, including repeated attempts at the same leg."""
    plan = json.loads(row["Prediction"])["best_loop"]["orders"]
    for order in orders:
        leg = order["leg"]
        if type(leg) is not int or not 1 <= leg <= len(plan) or any(
                order[k] != plan[leg-1][k] for k in ("give", "take")):
            raise ValueError("Each order needs a leg from this forecast.")
    verified = result(row, "Verified", *totals(orders, actual=True))
    verified.update(ActualOrders=pack(orders), Notes=notes)
    if row["Status"] == "Verified":
        prior = json.loads(row["Evidence"] or "{}")
        prior.setdefault("revisions", []).append(dict(at=row["UpdatedUTC"], notes=row["Notes"],
                                                      orders=json.loads(row["ActualOrders"])))
        verified["Evidence"] = pack(prior)
    elif evidence is not None:
        verified["Evidence"] = pack(evidence)
    return store(folder, verified, previous=row)


def confirm_totals(folder, row):
    """Accept a reviewed interval without assuming which orders filled or were cancelled."""
    observed = json.loads(row["Evidence"] or "{}")
    if observed.get("unobserved"):
        raise ValueError("A route balance was not observed. Verify the individual orders.")
    if row["Status"] != "Review" or not observed.get("clean") or not observed.get("fees"):
        raise ValueError("Missing continuous fee evidence. Please enter orders instead.")
    fees = observed["fees"]
    updated = result(row, "Confirmed", observed["net"], -sum(v for v in fees if v < 0),
                     sum(v for v in fees if v > 0))
    return store(folder, updated, previous=row)


def gold_events(folder, start, end):
    db = folder / "observations.sqlite3"
    if not db.exists():
        return []
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=.2)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM wallet WHERE observed_utc >= ? AND observed_utc <= ? ORDER BY observed_utc",
            (start, end))
        events = []
        for r in rows:
            event = {k: r[k] for k in ("observed_utc", "previous_utc", "segment", "area",
                                       "context", "visibility", "net", "balance")}
            # Older recordings have no evidence of travel during a focus switch.
            if "crossed_areas" in r.keys() and r["crossed_areas"]:
                event["crossed_areas"] = json.loads(r["crossed_areas"])
            events.append(event)
        return events


def reliable_event(event, stamp, *, allow_resume):
    """Every debit or refund must have been seen directly after the alert."""
    if event["context"] != "hideout" or event["net"] is None or event.get("crossed_areas"):
        return False
    previous = event["previous_utc"]
    if event["net"]:
        return event["visibility"] == "visible" and bool(previous) and previous >= stamp
    if event["visibility"] in ("visible", "gap"):
        return True
    # The recorder emits a zero on focus return even when nothing changed.
    # Only bridge it for corroborated orders with explicit evidence of no travel.
    if (event["visibility"] != "interrupted" or not allow_resume or not previous
            or event.get("crossed_areas") != []):
        return False
    elapsed = datetime.fromisoformat(event["observed_utc"]) - datetime.fromisoformat(previous)
    return timedelta(0) < elapsed <= MAX_FOCUS_GAP


def neutral_intermediates(plan):
    """Transit bought before sale, never requiring an opening holding."""
    balance, funded = {}, set()
    for order in plan:
        give, take = order["give"], order["take"]
        balance[give] = balance.get(give, 0) - order["offered"]
        if balance[give] < 0:
            funded.add(give)
        balance[take] = balance.get(take, 0) + order["requested"]
    return {k for k, n in balance.items() if not n and k not in funded}


def _review_sequence(expected, fees):
    # Every planned debit in order, with at most a returned portion reposted
    # immediately at the same cost. This is evidence for review, never a fill.
    i = 0
    for debit in expected:
        if i >= len(fees) or fees[i] != debit:
            return False
        i += 1
        if i < len(fees) and fees[i] > 0:
            if fees[i] >= -debit or fees[i+1:i+2] != [-fees[i]]:
                return False
            i += 2
    return i == len(fees)


def observation(folder, row):
    """Use only the first clean inventory change after this exact live scan."""
    stamp = row["AlertUTC"]
    start = datetime.fromisoformat(stamp)
    alert = json.loads(row["Prediction"])
    scan_stamp = alert.get("scan_timestamp", stamp)
    if datetime.fromisoformat(scan_stamp) > start:
        return
    path = wealth.ledger(folder)
    if not path.exists():
        return
    baseline = prior = None
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for entry in csv.DictReader(stream):
            event = entry["Event"]
            if baseline is None:
                if event in ("Inventory", "Edit"):
                    prior = json.loads(entry["BalanceRead"] or "null")
                if event == "Scan" and entry["ScanID"] == row["ScanID"] and entry["Timestamp"] == scan_stamp:
                    baseline = {k: int(v or 0) for k, v in entry.items() if k not in wealth.FIELDS}
                    if "scan_timestamp" in alert and alert.get("sizing_wallet_id") != wallet_id(baseline):
                        return
                continue
            if event in ("Scan", "Edit"):
                return
            if event == "Inventory":
                break
        else:
            return
    audit = json.loads(entry["BalanceRead"] or "null")
    if not audit or audit.get("warnings") or audit.get("source") or entry["ScanID"] != row["ScanID"]:
        return
    end = datetime.fromisoformat(audit["at"])
    if end <= start or any(delta(audit["before"], baseline).values()):
        return
    predicted = json.loads(row["PredictedNet"])
    plan = alert["best_loop"]["orders"]
    paired = audit["stash"].keys() & audit["bag"].keys()
    missing = predicted.keys() - paired
    coverage = audit.get("coverage") or {}
    if any(set(predicted).intersection(coverage.get(k) or ())
           for k in ("held", "overlap", "deferred", "unresolved", "manual")):
        return
    if missing and (
        coverage.get("panel") != "currency"
        or not missing <= neutral_intermediates(plan)
        or any(k in audit["stash"] or k in audit["bag"] or baseline.get(k)
               or k in audit["before"] or k in (audit.get("carried") or ()) for k in missing)
    ):
        return
    after = {k: int(v or 0) for k, v in entry.items() if k not in wealth.FIELDS}
    changes = delta(after, baseline)
    if any(v for k, v in changes.items() if k not in predicted or k in missing):
        return
    net = {k: changes.get(k, 0) for k in predicted if k in paired}
    if not any(net.values()) or any(
            after.get(k, 0) != audit["bag"][k] + audit["stash"][k] for k in net):
        return
    # A CSV header can be extended later. Its backfilled zero is not a
    # measurement. Require the opening audit or an independent paired read.
    for k in net.keys() - audit["before"].keys():
        if not (prior and not prior.get("warnings") and not prior.get("source")
                and prior.get("at") == audit.get("beforeAt") and prior.get("at")
                and prior.get("bag", {}).get(k) == prior.get("stash", {}).get(k) == 0):
            return
    events = gold_events(folder, scan_stamp, audit["at"])
    if scan_stamp != stamp:
        if any(e["net"] for e in events if e["observed_utc"] < stamp):
            return
        events = [e for e in events if e["observed_utc"] >= stamp]
    changes_in_gold = [e for e in events if e["net"]]
    fees = [e["net"] for e in changes_in_gold]
    expected = [-o["fee"] for o in plan]
    # Bound the start, not the wait for another player to fill the order.
    # A stale alert must not claim an unrelated later transaction.
    first = changes_in_gold[0] if changes_in_gold else None
    started = bool(first and fees[0] == expected[0]
                   and reliable_event(first, stamp, allow_resume=False)
                   and start <= datetime.fromisoformat(first["observed_utc"]) <= start + START_WINDOW)
    if end > start + START_WINDOW and not started:
        return
    checked = audit.get("beforeAt")
    if not checked and prior and not prior["warnings"] and all(
            k in prior["bag"] and k in prior["stash"]
            and prior["bag"][k] + prior["stash"][k] == baseline.get(k, 0) for k in predicted):
        checked = prior["at"]
    fresh = bool(checked and start - timedelta(minutes=15) <= datetime.fromisoformat(checked) <= start)
    exact = fresh and net == predicted and fees == expected
    # A credit between individually visible planned charges can justify a
    # review after a focus change. It can never count as an exact match.
    charges_match = fresh and started and [v for v in fees if v < 0] == expected
    allow_resume = exact or (charges_match and any(v > 0 for v in fees))
    clean = (bool(fees) and len({(e["segment"], e["area"]) for e in events}) == 1 and
             all(reliable_event(e, stamp, allow_resume=allow_resume) for e in events) and
             all(e["balance"] - p["balance"] == e["net"] for p, e in zip(events, events[1:])))
    observed = dict(at=audit["at"], net=net, fees=fees, gold=events, clean=clean, fresh=fresh,
                    exact=exact, started_at=first["observed_utc"] if started else None)
    if missing:
        opening = alert.get("gold_read") or {}
        if not (fresh and started and clean and _review_sequence(expected, fees)
                and opening.get("session") and events[0]["balance"] - events[0]["net"] == opening.get("balance")
                and all(k in audit["before"] and k in baseline for k in net)
                and all(predicted[k] == v for k, v in net.items())
                and all(e["segment"] == opening["session"] for e in events)):
            return
        # A clean gold sequence cannot authorize confirming an incomplete wallet.
        observed.update(unobserved=sorted(missing), gold_clean=clean, clean=False, exact=False)
    return observed


def resume_pending(folder, selected=None):
    """Resume only an explicitly saved attempt after a desktop restart."""
    pending = next((r for r in reversed(history(folder))
                    if r.get("Status") == "Pending" and r.get("Prediction")
                    and (selected is None or key(r) == key(selected))), None)
    if not pending:
        return
    alert = json.loads(pending["Prediction"])
    if key(prediction(alert)) != key(pending):
        raise ValueError("Saved trade does not match its alert.")
    return reconcile(folder, alert)


def classify(row, observed):
    """Classify the evidence independently of any prior click on Log Trade."""
    observed = dict(observed, automatic_eligible=bool(
        observed["started_at"] and (observed["clean"] or observed.get("unobserved"))))
    fees = observed["fees"]
    if observed["clean"] and observed["exact"]:
        # Even a perfect net match cannot establish individual fill quantities.
        updated = result(row, "Matched", observed["net"], -sum(fees), 0)
    else:
        updated = dict(row, Status="Review", UpdatedUTC=now())
    updated["Evidence"] = pack(observed)
    return updated


def automatic_candidate(folder, alert):
    """Read only the alert, wallet and gold history. Never consult the trade log."""
    row = prediction(alert)
    evidence = observation(folder, row)
    if evidence and (evidence["clean"] or evidence.get("unobserved")) and evidence["started_at"]:
        return classify(row, evidence)


def reconcile(folder, alert, *, requested=False):
    """Retry from either Log Trade or the wallet callback. Never edit a reviewed outcome."""
    proposed = prediction(alert)
    saved = next((r for r in history(folder) if key(r) == key(proposed)), None)
    if saved and saved["Status"] != "Pending":
        return saved
    if requested and not saved:
        saved = store(folder, proposed)
    if not saved:
        candidate = automatic_candidate(folder, alert)
        return store(folder, candidate) if candidate else None
    observed = observation(folder, saved)
    if observed and (observed.get("unobserved") or
                     (not requested and not (observed["clean"] and observed["started_at"]))):
        return saved  # A wallet coincidence cannot release a pending funding hold.
    return store(folder, classify(saved, observed), previous=saved) if observed else saved


NAMES = {"Divine Orb": "Div", "Exalted Orb": "Ex", "Chaos Orb": "Chaos", "Orb of Alchemy": "Alch"}


def amount(n, currency):
    return f"{n:,} {NAMES.get(currency, currency)}"


def describe(order, actual=False):
    a, b = ("spent", "received") if actual else ("offered", "requested")
    return f"{amount(order[a], order['give'])} → {amount(order[b], order['take'])}"


def comparison(row):
    predicted = json.loads(row["PredictedNet"])
    actual = json.loads(row["ActualNet"] or "{}")
    for currency, n in predicted.items():
        yield currency, f"{n:+,}", f"{actual[currency]:+,}" if actual else "—", (
            f"{actual[currency]-n:+,}" if actual else "—")
    cost = int(float(row["GoldCost"]))
    yield "Gold cost", f"{cost:,}", f"{int(row['ActualGold']):,}" if actual else "—", (
        f"{int(row['GoldVariance']):+,}" if actual else "—")
    mark, estimate = row["MarkDiv"], float(row["ProfitBenchmark"])
    yield "Scan value (Div)", f"{estimate:+.5f}", f"{float(mark):+.5f}" if mark else "—", (
        f"{float(mark)-estimate:+.5f}" if mark else "—")


def evidence_text(row):
    data = json.loads(row["Evidence"] or "{}")
    if data.get("net"):
        wallet = ", ".join(f"{v:+,} {NAMES.get(k,k)}" for k,v in data["net"].items())
        gold = "  ".join(f"{v:+,}" for v in data["fees"]) or "unavailable"
        return f"Observed wallet   {wallet}    ·    Gold changes   {gold}"
    return ""


def details(row):
    if not row.get("Prediction"):
        return ["Legacy estimate only. No fill evidence."]
    lines = []
    if row["ActualGold"]:
        lines.append(f"{int(row['Charged']):,} charged   −   {int(row['Refunded']):,} refunded"
                     f"   =   {int(row['ActualGold']):,} gold spent")
    if row["Status"] == "Matched":
        lines.append("Wallet and fees match. Individual fills are unverified.")
        if any(e["visibility"] == "interrupted" for e in json.loads(row["Evidence"]).get("gold", [])):
            lines.append("Gold was unchanged across pauses in tracking. All fees were visible.")
    if row["Status"] == "Confirmed":
        lines.append("You confirmed the totals. Individual fills are unverified.")
    if row["Status"] == "Pending":
        lines.append("Waiting for wallet and gold evidence. You can enter the actual orders below.")
    if row["Status"] == "Review":
        obs = json.loads(row["Evidence"])
        if obs.get("unobserved"):
            lines.append("Missing paired balances for " + ", ".join(obs["unobserved"])
                         + ". Only observed changes shown. Verify orders before booking.")
        elif not obs["clean"]:
            lines.append("Gold readings were missing or interrupted. Enter orders to confirm the outcome.")
        elif not obs["fresh"]:
            lines.append("No recent starting wallet read. Check for other balance changes.")
        elif any(v > 0 for v in obs["fees"]):
            credit = sum(v for v in obs["fees"] if v > 0)
            lines.append(f"Observed {credit:,} gold back. Check the credit and wallet changes before confirming.")
        else:
            lines.append("Wallet changes or fees differed from the plan. Check for other activity.")
    if row["ActualNet"] and any(n < 0 for n in json.loads(row["ActualNet"]).values()):
        lines.append("Principal shortfall. The estimate uses scan prices and excludes gold.")
    else:
        lines.append("Scan value uses the original prices and excludes gold.")
    return lines


def display_lines(folder):
    rows = history(folder)
    if not rows:
        yield "No trades logged."
    for row in reversed(rows):
        yield f"Scan {row['ScanID']}   {row.get('Status') or 'Legacy'}   {row['Path']}"
        if row.get("Prediction"):
            for line in [("Change", "Predicted", "Actual", "Difference"), *comparison(row)]:
                yield "{:<22} {:>11} {:>11} {:>11}".format(*line)
            for i, order in enumerate(json.loads(row["Prediction"])["best_loop"]["orders"], 1):
                yield f"  Plan {i}   {describe(order)}   {order['fee']:,} gold"
            for order in json.loads(row["ActualOrders"] or "[]"):
                yield (f"  Leg {order['leg']}   {order['status']}   {describe(order)} posted"
                       f"   {describe(order, True)} filled   {order['fee']:,} gold, {order['refund']:,} returned")
        yield from details(row)
        if row.get("Notes"):
            yield row["Notes"]
        if row.get("Evidence") and evidence_text(row):
            yield evidence_text(row)
        yield ""
