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

import inventory_value
import wealth
import trade_wallet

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


def _balances(entry):
    return {k: int(v or 0) for k, v in entry.items() if k not in wealth.FIELDS}


def _closing(rows, scan_id, start, baseline, names):
    """Cross independent receipts, never search forward for a better economic result."""
    previous, captured = baseline, start
    first_before = None
    checkpoints = []
    last = None
    for entry in rows:
        if entry["Event"] in ("Scan", "Edit"):
            return
        if entry["Event"] != "Inventory":
            continue
        audit = json.loads(entry.get("BalanceRead") or "null")
        if not isinstance(audit, dict) or entry["ScanID"] != scan_id:
            return
        after = _balances(entry)
        if audit == last and after == previous:
            continue  # Exact redelivery is not a new frame or economic change.
        last = audit
        scope = audit.get("coverage", {})
        before = audit.get("before")
        if (not isinstance(scope, dict) or scope.get("invalid") or audit.get("invalid")
                or audit.get("partial_edit") or audit.get("unidentified")
                or any(not isinstance(audit.get(k), dict) for k in ("before", "stash", "bag"))
                or not isinstance(audit.get("carried", {}), dict) or not audit.get("at")
                or any(type(n) is not int or n < 0 for n in before.values())
                or any(delta(before, previous).values())):
            return
        at = datetime.fromisoformat(audit["at"])
        if not captured < at <= datetime.fromisoformat(entry["Timestamp"]):
            return
        captured = at
        if first_before is None:
            first_before = before
        changes = {k: n for k, n in delta(after, previous).items() if n}
        proof = inventory_value.receipt_evidence(audit, after)
        if names.intersection(proof["blocked"]) or names.intersection(audit.get("opening", {})):
            return
        source = audit.get("source")
        panel = scope.get("panel", source or "currency")
        if panel == "currency" and source in (None, "currency"):
            # This is the first whole endpoint, even if unchanged or inexact.
            if audit.get("warnings") or changes.keys() - names:
                return
            return audit, after, first_before, checkpoints, proof["splits"]

        # A scoped write is neither a new opening nor a closing observation.
        # Check custody of each independent change against this exact frame.
        if (source != panel or panel not in ("currency_partial", "essence", "ritual", "runes")
                or (audit.get("warnings") and panel != "currency_partial")
                or names.intersection(changes) or changes.keys() - proof["splits"].keys()
                or any(type(n) is not int or not 0 <= n <= previous.get(k, 0)
                       for k, n in audit.get("carried", {}).items() if k in names)):
            return
        if panel == "currency_partial" and (
            scope.get("panel") != panel or scope.get("partial_at", audit["at"]) != audit["at"]
            or set(scope.get("confirmed", ())) != audit["bag"].keys()
            or audit["bag"].keys() != audit["stash"].keys()
        ):
            return
        checkpoints.append(dict(at=audit["at"], panel=panel, separate=changes))
        previous = after


def observation(folder, row):
    """Compare the exact sizing snapshot with its first independent Currency close."""
    stamp = row["AlertUTC"]
    start = datetime.fromisoformat(stamp)
    alert = json.loads(row["Prediction"])
    scan_stamp = alert.get("scan_timestamp", stamp)
    if datetime.fromisoformat(scan_stamp) > start:
        return
    path = wealth.ledger(folder)
    if not path.exists():
        return
    predicted = json.loads(row["PredictedNet"])
    plan = alert["best_loop"]["orders"]
    history = []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream)
        for entry in rows:
            trade_wallet.retain(history, entry)
            if (entry["Event"] == "Scan" and entry["ScanID"] == row["ScanID"]
                    and entry["Timestamp"] == scan_stamp):
                break
        else:
            return
        baseline = _balances(entry)
        if (("scan_timestamp" in alert or "sizing_wallet_id" in alert)
                and alert.get("sizing_wallet_id") != wallet_id(baseline)):
            return
        close = _closing(rows, row["ScanID"], start, baseline, set(predicted))
    if not close:
        return
    audit, after, before, checkpoints, splits = close
    end = datetime.fromisoformat(audit["at"])
    paired = audit["stash"].keys() & audit["bag"].keys()
    missing = predicted.keys() - paired
    coverage = audit.get("coverage") or {}
    if missing and (
        coverage.get("panel") != "currency"
        or not missing <= neutral_intermediates(plan)
        or any(k in audit["stash"] or k in audit["bag"] or baseline.get(k)
               or k in before or k in audit["before"] or k in (audit.get("carried") or ()) for k in missing)
    ):
        return
    changes = delta(after, baseline)
    net = {k: changes.get(k, 0) for k in predicted if k in paired}
    if not any(net.values()) or net.keys() - splits.keys() or any(changes.get(k) for k in missing):
        return
    # A CSV header can be extended later. Its backfilled zero is not a
    # measurement. Require the opening audit or an independent paired read.
    prior = json.loads(history[0].get("BalanceRead") or "null") if history else None
    omitted = net.keys() - before.keys()
    for k in omitted:
        if not (prior and not prior.get("warnings") and not prior.get("source")
                and prior.get("at") and not baseline.get(k)
                and prior.get("bag", {}).get(k) == prior.get("stash", {}).get(k) == 0):
            return
    try:
        checks = trade_wallet.starting_checks(folder / "observations.sqlite3", scan_stamp)
    except sqlite3.Error:
        checks = []  # A busy or older recorder cannot supply an unchanged visit.
    opening = trade_wallet.opening(history, checks, baseline, net, before,
                                   audit.get("beforeAt"), scan_stamp, stamp)
    fresh = opening["status"] == "fresh"
    # Keep the existing settlement gate. A carried zero, a lookback across
    # other tabs or a visit alone may support review but cannot grant credit.
    direct = opening["direct_fresh"] and (bool(audit.get("beforeAt")) or len(history) == 1)
    if omitted and prior["at"] != audit.get("beforeAt"):
        if not (fresh and opening["rechecked"]):
            return
        direct = False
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
    exact = direct and net == predicted and fees == expected
    # A credit between individually visible planned charges can justify a
    # review after a focus change. It can never count as an exact match.
    charges_match = direct and started and [v for v in fees if v < 0] == expected
    allow_resume = exact or (charges_match and any(v > 0 for v in fees))
    clean = (bool(fees) and len({(e["segment"], e["area"]) for e in events}) == 1 and
             len({e["observed_utc"] for e in changes_in_gold}) == len(fees) and
             all(reliable_event(e, stamp, allow_resume=allow_resume) for e in events) and
             all(e["balance"] - p["balance"] == e["net"] for p, e in zip(events, events[1:])))
    observed = dict(at=audit["at"], net=net, fees=fees, gold=events, clean=clean, fresh=fresh, opening=opening,
                    exact=exact, started_at=first["observed_utc"] if started else None)
    if checkpoints:
        origin = alert.get("gold_read") or {}
        if events and (
            (origin.get("session") and any(e["segment"] != origin["session"] for e in events))
            or (origin.get("balance") is not None and events[0]["balance"] - (events[0]["net"] or 0)
                != origin["balance"])
        ):
            return
        observed["checkpoints"] = checkpoints
    if missing:
        opening = alert.get("gold_read") or {}
        if not (fresh and started and clean and _review_sequence(expected, fees)
                and opening.get("session") and events[0]["balance"] - events[0]["net"] == opening.get("balance")
                and all(k in before and k in baseline for k in net)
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
    pinned = saved is not None
    if pinned and any(json.loads(saved[k]) != json.loads(proposed[k])
                      for k in ("Prediction", "PredictedNet")):
        return saved
    if requested and not saved:
        saved = store(folder, proposed)
    if not saved:
        candidate = automatic_candidate(folder, alert)
        return store(folder, candidate) if candidate else None
    observed = observation(folder, saved)
    # Review rows do not reserve funding. Neither a retry nor reopening an
    # existing pin is permission to free it on partial or conflicting evidence.
    if pinned and observed and not (observed["clean"] and observed["exact"] and observed["started_at"]):
        return saved
    if observed and observed.get("unobserved"):
        return saved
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
            opening = obs.get("opening") or {}
            lines.append({
                "stale": "The starting balance was checked over 15 minutes before the alert.",
                "conflict": "Starting balances conflict or have unresolved coverage. Check the affected currencies.",
                "missing": "Missing a paired starting balance for one or more route currencies.",
            }.get(opening.get("status"), "Starting wallet freshness was not verified."))
        elif any(v > 0 for v in obs["fees"]):
            credit = sum(v for v in obs["fees"] if v > 0)
            lines.append(f"Observed {credit:,} gold back. Check the credit and wallet changes before confirming.")
        else:
            expected = json.loads(row["PredictedNet"])
            planned = [-leg["fee"] for leg in json.loads(row["Prediction"])["best_loop"]["orders"]]
            if obs.get("opening", {}).get("rechecked"):
                lines.append("A Currency recheck corroborates the starting balances.")
            for name, change in obs["net"].items():
                if name in expected and change != expected[name]:
                    lines.append(f"{name} change {change:+,} vs {expected[name]:+,} planned.")
            if obs["fees"] != planned:
                lines.append(f"Gold debits {sum(-v for v in obs['fees']):,} vs {-sum(planned):,} planned.")
                if len(obs["fees"]) == len(planned):
                    for i, (fee, plan) in enumerate(zip(obs["fees"], planned), 1):
                        if fee != plan:
                            lines.append(f"Debit {i} was {-fee:,} vs {-plan:,} planned.")
            if obs["net"] == expected and obs["fees"] == planned:
                lines.append("The comparison agrees, but individual orders still need verification.")
    if row["ActualNet"] and any(n < 0 for n in json.loads(row["ActualNet"]).values()):
        lines.append("Principal shortfall. The estimate uses scan prices and excludes gold.")
    else:
        lines.append("Scan value uses the original prices and excludes gold.")
    return lines


def _display_lines(window, view, alert, debits, credits):
    """Keep terminal observations separate from route attribution and P&L."""
    steps = window["progress"]["orders"]
    lines = [
        f"{len(steps)} personal orders shown complete · Settlement and profit unverified",
        f"Gold in window · {debits:,} debited · {credits:,} credited · {debits-credits:,} net spent",
    ]
    costs = {e["id"]: e["net"] for e in window["gold"]}
    for c, s in zip(window["cards"], steps):
        leg = c["leg"]
        give, take = (NAMES.get(c[k], c[k]) for k in ("give", "take"))
        quote = alert["best_loop"]["orders"][leg - 1]
        prefix = "Possible relist" if s.get("possible_relist_of") else f"Leg {leg}"
        notes = [f"{prefix} · Posted {c['offered']} {give} → {c['requested']} {take}"]
        if not s.get("possible_relist_of") and (c["offered"], c["requested"]) != (
            quote["offered"],
            quote["requested"],
        ):
            notes.append(f"quoted {quote['offered']} → {quote['requested']}")
        notes.append(f"{-costs[c['gold_id']]:,} gold")
        if s.get("compatible_credit_id"):
            notes.append(f"prior credit {costs[s['compatible_credit_id']]:,} fits unused request")
        if s["partials"]:
            notes.append("partial fill observed")
        lines.append(" · ".join(notes))
        notes = []
        for badge, label, asset in (
            ("buy_badge", "first visible payout", take),
            ("sell_badge", "residual", give),
        ):
            if shown := c["counters"].get(badge):
                notes.append(f"{label} {shown['value']} {asset}")
        if diff := s.get("comparison"):
            delta = ", ".join(f"+{q} {NAMES.get(k,k)}" for k, q in diff["increases"].items())
            notes.append(f"visible stacks {delta}")
            if c["take"] not in diff["increases"]:
                notes.append("payout pickup unresolved")
            if diff["gaps"] or not all(x["adjacent"] for x in diff["samples"]):
                notes.append("sampling gap")
            if diff["opaque_slots"]:
                notes.append("partial bag coverage")
        else:
            notes.append("pickup unresolved")
        lines.append("  " + " · ".join(notes))
    reason = (
        "Opening wallet stale" if "stale sizing wallet" in view["issues"] else "No isolated wallet proof"
    )
    lines.append(f"{reason} · Need independent pickup and balance evidence before attributing proceeds.")
    return lines


def _route_lines(window):
    check = window.get("route_check")
    if not check:
        return []
    if check["status"] == "historical_comparison":
        delta = ", ".join(f"{n:+,} {NAMES.get(k,k)}" for k, n in check["wallet_delta"].items())
        lines = [f"Earlier wallet comparison only · {delta} · attribution unverified"]
    else:
        lines = ["Route corroborated by wallet, personal orders and gold · pickups and profit unverified"]
    if check["replacements"]:
        lines.append(f"{len(check['replacements'])} reductions fit returned stacks, credits and reposts.")
    for item in check["indirect"]:
        lines.append(
            f"{item['asset']} payout unreadable · next order requires {item['required']:,} · inferred only"
        )
    return lines


def review_packet(view, alert):
    """A read-only companion to history. Never an input to classify or store."""
    from execution_evidence import key as digest

    window = view.get("review_window") or view.get("review_fragments") or view.get("observed_sequence")
    if not window or window["disputed"] or not window.get("progress"):
        return
    progress = window["progress"]
    wallet = window["wallet"]
    debits = [e for e in window["gold"] if e["net"] < 0]
    direct = sum(-e["net"] for e in debits if e["direct"])
    credits = sum(e["net"] for e in window["gold"] if e["net"] > 0)
    packet = dict(
        session=alert["session"],
        alert=alert["timestamp"],
        prediction=digest(alert),
        receipts=[["wallet", wallet["end"]]]
        + [["wallet", p["at"]] for p in wallet.get("partial_checks", ())]
        + [[progress["session"], e["at"]] for e in window["gold"]],
    )
    if wallet.get("display_only"):
        lines = _display_lines(window, view, alert, direct, credits)
        lines[-1:-1] = _route_lines(window)
        return dict(packet, lines=lines)
    net = ", ".join(f"{q:+,} {NAMES.get(k,k)}" for k, q in wallet["delta"].items())
    missing = ", ".join(window["unobserved"])
    lines = [
        f"Observed wallet · {net}" + (f" · Unknown · {missing}" if missing else ""),
        f"Direct debits {direct:,} gold · credits {credits:,} · "
        + (
            "gross cost unresolved across gap"
            if any(not e["direct"] for e in debits)
            else f"net spent {direct-credits:,} in window"
        ),
    ]
    lines.extend(_route_lines(window))
    if window["issues"]:
        lines.append("Check " + ", ".join(window["issues"]))
    linked = {rid for o in view["orders"] for rid in o["posting_proofs"]}
    if wallet.get("snapshots_only"):
        lines.append("Separate observations only · settlement unverified")
        for check in wallet["partial_checks"]:
            names = ", ".join(
                f"{qty:,} {NAMES.get(asset,asset)}" for asset, qty in sorted(check["confirmed"].items())
            )
            lines.append(f"Partial check {check['at']} · {names or 'no confirmed route amounts'}")
        for debit in debits:
            if debit["id"] in window["unpaired"]:
                lines.append(f"{-debit['net']:,} gold debit without a personal card · {debit['at']}")
        for asset, sighting in window.get("transit", {}).items():
            lines.append(f"Seen in bag {sighting['quantity']} {NAMES.get(asset,asset)} · origin unverified")
    by_id = {d["id"]: d for d in debits}
    for card, step in zip(window["cards"], progress["orders"]):
        debit = by_id[card["gold_id"]]

        def name(field):
            asset = card[field]
            return NAMES.get(asset, asset) or "?"

        terms = f"{card['offered'] or '?'} {name('give')} → {card['requested'] or '?'} {name('take')}"
        notes = ["linked" if card["first_id"] in linked else "unlinked display"]
        notes.append(f"{-debit['net']:,} gold debit" if debit["direct"] else "net across gap")
        if not card["requested"] and card.get("fee_units"):
            notes.append(f"debit fits a request for {card['fee_units']:,} {name('take')}")
        if any(g["reason"] in ("away", "expired", "panel_closed") for g in step["gaps"]):
            notes.append("interrupted view")
        if step.get("possible_relist_of"):
            notes.append("possible relist")
        if step.get("compatible_credit_id"):
            credit = next(g for g in window["gold"] if g["id"] == step["compatible_credit_id"])
            notes.append(f"{credit['net']:,} gold credit fits unfilled request")
        if comparison := step.get("residual_comparison"):
            series = comparison["observations"]
            notes.append(f"bag {series[0]['value']}→{series[-1]['value']} {name('give')} fits residual")
        if step["partials"]:
            partial = step["partials"][-1]
            notes.append(
                f"listed with {partial['remaining']} {name('give')} left, "
                f"{partial['collectible']} {name('take')} available"
            )
        if step["counter_conflict"]:
            notes.append("conflicting quantities")
        else:
            for badge, role in (("buy_badge", "take"), ("sell_badge", "give")):
                counts = step["badges"].get(badge)
                if counts and counts[0]["value"]:
                    amounts = (
                        "→".join(str(e["value"]) for e in counts)
                        if len(counts) <= 4
                        else (f"{counts[0]['value']}→…→{counts[-1]['value']}")
                    )
                    notes.append(("payout " if role == "take" else "residual ") + amounts)
                rises = [str(m["increase"]) for m in step["movements"] if m["role"] == role]
                if rises:
                    changes = ", ".join(f"+{x}" for x in rises)
                    notes.append(
                        f"bag {changes} {name(role)}"
                        if len(rises) <= 4
                        else f"{len(rises)} bag increases in {name(role)}"
                    )
                agreed = step.get("agreement", {}).get(role)
                if agreed:
                    notes.append(f"{agreed['quantity']} {name(role)} pickup consistent with badge")
        # A positive stack may be all that survived. Never add a snapshot
        # to a measured increase, or replace an unknown item on the card.
        for asset in dict.fromkeys(x["asset"] for x in step["observations"]):
            if any(m["asset"] == asset for m in step["movements"]):
                continue
            samples = [x for x in step["observations"] if x["asset"] == asset]
            # A later probe may identify the stack but miss its digits.
            # Preserve the last legible sighting with an explicit caveat.
            for sample in reversed(samples):
                values = [v for _, v in sample["stacks"]]
                if None not in values:
                    qty = str(sum(values))
                    break
            else:
                qty = "?"
            later = " (later count unclear)" if qty != "?" and sample is not samples[-1] else ""
            notes.append(f"seen in bag {qty} {NAMES.get(asset,asset)}{later}")
        prefix = "Display near leg" if wallet.get("snapshots_only") else "Leg"
        lines.append(f"{prefix} {card['leg']} · {terms} · " + " · ".join(notes))
    return dict(packet, lines=lines)


def _reviews(folder, rows):
    """Join the last atomic journal publication only on the history read path."""
    from execution_evidence import key as digest, utc

    def normalize(proofs):
        return {(origin, utc(at)) for origin, at in proofs}

    try:
        from execution_shadow import folder as shadow_folder

        path = shadow_folder(folder) / "cohort.json"
        if not path.is_file():
            return {}
        data = json.loads(path.read_bytes())
        result, blocked = {}, set()
        occupied = [(key(r), normalize(_receipts(r))) for r in rows]
        proposed = {}
        for entry in data["opportunities"]:
            review = entry.get("trade_review")
            if not review:
                continue
            identity = (str(entry["scan"]), review["session"], review["alert"])
            matched = [r for r in rows if key(r) == identity]
            if identity in result:
                blocked.add(identity)
            if matched and (
                len(matched) != 1
                or matched[0]["Status"] not in ("Review", "Pending")
                or digest(json.loads(matched[0]["Prediction"])) != review["prediction"]
            ):
                continue
            events = normalize(review["receipts"])
            if not events:
                continue
            if any(other != identity and events.intersection(seen) for other, seen in occupied):
                continue
            for event in events:
                other = proposed.setdefault(event, identity)
                if other != identity:
                    blocked.update((other, identity))
            if isinstance(review["lines"], list) and all(isinstance(x, str) for x in review["lines"]):
                result[identity] = review["lines"]
        return {k: v for k, v in result.items() if k not in blocked}
    except (OSError, KeyError, TypeError, ValueError, AttributeError, ImportError):
        return {}  # Optional shadow evidence must never hide the real ledger.


def display_lines(folder):
    rows = history(folder)
    reviews = _reviews(folder, rows)
    if not rows and not reviews:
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
        if key(row) in reviews:
            yield "Shadow evidence · no additional trade"
            yield from reviews.pop(key(row))
        if row.get("Notes"):
            yield row["Notes"]
        if row.get("Evidence") and evidence_text(row):
            yield evidence_text(row)
        yield ""
    for (scan, _, at), lines in sorted(reviews.items(), key=lambda item: item[0][2], reverse=True):
        yield f"Scan {scan}   Shadow review · unbooked   {at}"
        yield from lines
        yield ""
