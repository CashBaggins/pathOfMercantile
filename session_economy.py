"""Read-only context for the original signed ledger. No inferred fills or bookings."""
from collections import Counter, defaultdict
from contextlib import closing
from types import SimpleNamespace
import math
import sqlite3

from earnings_feed import LiveFeed
import area_evidence
import historical_analysis as history


def _indexed(rows):
    indexed = defaultdict(list)
    for i, m in enumerate(rows):
        if m.get("confirmed") is not None:
            indexed[m["confirmed"]].append(i)
    return indexed


def _windows(markers, rows, changes, states):
    """Bound observations by actual checks. A retained scan ID is not a trade."""
    by_check = _indexed(rows)
    counts = Counter(c["seq"] for c in changes)
    last_end = None
    scan = None
    for mark in markers:
        if mark["event"] == "Scan":
            scan = mark
            continue
        if mark["event"] == "Refresh":
            continue
        opening, scan = scan, None
        if (not opening or mark["event"] != "Inventory" or not mark.get("items")
                or not mark.get("scan") or mark["scan"] != opening["scan"]
                or mark.get("lower") is None or mark.get("observed") is None):
            continue
        a, b = opening["t"], mark["observed"]
        if not mark["lower"] <= a < b <= mark["t"] or (last_end is not None and a < last_end):
            continue
        indices = by_check[mark["t"]]
        if (not indices or any(rows[i]["t"] != mark["t"] or rows[i]["seen"] != "Wallet check"
                               or rows[i].get("area") or rows[i].get("allocation") for i in indices)
                or len(indices) != len(mark["items"])
                or {rows[i]["item"]: rows[i]["delta"] for i in indices} != mark["items"]):
            continue
        # The exchange must have independent item evidence. A scan, a hideout,
        # a fee, or a matching forecast on its own is insufficient.
        linked = [i for i in indices if rows[i].get("non_field") == "exchange interval"]
        if not linked:
            continue
        group = [g for g in changes if a < g["b"] <= b]
        if (not group or any(counts[g["seq"]] != 1 or g["a"] < a or g["mixed"] or g["away"]
                             or g["kind"] not in history.HUBS or g["panels"] != ["exchange"]
                             for g in group)):
            continue
        spans = [s for s in states if s["a"] < b and s["b"] > a]
        if any(s.get("login") or s.get("unreliable") or s["focus"] == "unobserved"
               or s.get("panel") not in (None, "exchange", "stash") for s in spans):
            continue
        # The prior wallet comparison can start well before this scan.
        # Do not borrow a bag sighting from a different attempt.
        within = [s for s in spans if s["a"] >= a]
        linked = [i for i in linked if (
            a <= rows[i]["exchange_observation"]["seen"] <= b if rows[i].get("exchange_observation")
            else area_evidence.exchange_interval(within, rows[i]["item"], rows[i]["delta"])
        )]
        if not linked:
            continue
        # Negative and positive observations are separate even when a refund
        # and repost net to zero. A positive without principal is unresolved.
        paid = returned = 0
        for change in group:
            n = change["net"]
            paid += max(0, -n)
            returned += max(0, n)
            if returned > paid:
                break
        else:
            if not paid:
                continue
            marks = [rows[i].get("div") for i in indices]
            labels = {c.get("trade") for c in group}
            label = next(iter(labels)) if len(labels) == 1 else None
            if (labels != {None} and (not label or not label.startswith(f"Scan {mark['scan']} · "))):
                continue
            last_end = mark["t"]
            yield dict(scan=mark["scan"], start=a, observed=b, t=mark["t"], indices=indices,
                       partial=bool(mark.get("partial") or opening.get("partial")),
                       exchange=linked, gold=[c["seq"] for c in group], paid=paid, returned=returned,
                       value=None if None in marks else math.fsum(marks), trade=label,
                       gap=any(c.get("visibility") == "gap" for c in group),
                       mixed=any(s["kind"] not in history.HUBS for s in spans))


def _continuous(states, a, b, code, *, wallet=False):
    """No missing interval, other interaction, login or change of place."""
    cursor = a
    exchange = False
    for s in states:
        if s["b"] <= a or s["a"] >= b:
            continue
        if (not code or s["a"] > cursor or s.get("code") != code or s.get("kind") not in history.HUBS
                or s.get("focus") != "foreground" or s.get("login") or s.get("unreliable")
                or s.get("panel") not in (None, "exchange")
                or (wallet and s.get("wallet") != "visible")):
            return False
        exchange |= s.get("panel") == "exchange"
        cursor = max(cursor, s["b"])
    return exchange and cursor >= b > a


def _exchange_gold(changes, states):
    """Gold observations can bracket a charge and return without a scan or fill."""
    counts = Counter(g["seq"] for g in changes)
    prior = None
    for g in changes:
        debit, prior = prior, None
        if (counts[g["seq"]] != 1 or g.get("panels") != ["exchange"]
                or g.get("visibility") != "visible" or g.get("kind") not in history.HUBS
                or g.get("mixed") or g.get("away") or g.get("movement") or g.get("trade")
                or not _continuous(states, g["a"], g["b"], g.get("code"), wallet=True)):
            continue
        if g["net"] < 0:
            prior = g
            yield g["seq"], None
        elif (debit and 0 < g["net"] <= -debit["net"] and debit["b"] <= g["a"]
              and debit.get("balance") is not None
              and debit["balance"] + g["net"] == g.get("balance")
              and _continuous(states, debit["a"], g["b"], g["code"], wallet=True)):
            yield g["seq"], debit["seq"]


def _cash(history_data, windows, changes, states=()):
    """Retag only whole unexplained lines. Keep reviewed splits and clock flags."""
    cash = history_data.get("cash")
    if not cash:
        return None
    lines = list(cash["lines"])
    source = {c["seq"]: c for c in changes}
    positions = defaultdict(list)
    for i, line in enumerate(lines):
        positions[line["seq"]].append(i)
    # A narrower observation may survive even when a different part of the
    # wallet interval is mixed. A protected debit cannot justify a new return.
    estimates = [dict(gold=[seq], debit=debit) for seq, debit in _exchange_gold(changes, states)]
    accepted = set()
    for w in [*windows, *estimates]:
        if w.get("debit") is not None and w["debit"] not in accepted:
            continue
        for seq in w["gold"]:
            if len(positions[seq]) != 1:
                continue
            i, = positions[seq]
            line = lines[i]
            if (line.get("reviewed") or line.get("trade_match") or line.get("links")
                    or any(line.get(k) for k in ("item", "note", "price", "recording"))
                    or line["amount"] != source[seq]["net"]
                    or line["category"] not in ("Other gains", "Unassigned costs")
                    or (line["category"], line["basis"]) != history.infer(source[seq])):
                continue
            label = "Other exchange fees" if line["amount"] < 0 else "Exchange returns"
            accepted.add(seq)
            basis = (f"Scan {w['scan']}" if "scan" in w else
                     f"Return after debit {w['debit']}" if w.get("debit") is not None else "Visible charge")
            lines[i] = dict(line, category=label, campaign="Unknown",
                            basis=f"{basis} · estimated from exchange interval · {line['basis']}")
    if lines == cash["lines"]:
        return None
    result = history.totals_for(lines, changes)
    return dict(cash=result, rates=history.receipt_rates(result, history_data["focus"]))


def _merchant_events(folder, sid):
    """Reuse the passive consumer read path. Never open a shadow ledger or seal a stream."""
    path = folder / "live" / "merchant" / "observations.sqlite3"
    if not path.is_file():
        return ()
    wallet = SimpleNamespace(wallet=("desktop", folder.name))
    with closing(LiveFeed(path, sid, wallet)) as feed:
        owner = feed.db.execute("SELECT gold_session, state FROM producer WHERE session=? AND stream=?",
                                (sid, feed.stream)).fetchall()
        if owner != [(sid, "closed")]:
            return ()
        feed.refresh()
        return () if feed.pending else feed.events


def _merchant(markers, rows, events):
    """Associate an observed withdrawal with an existing wallet entry, never a second sale."""
    by_check = _indexed(rows)
    collections = [e for e in events if e["kind"] == "collection"]
    sales = [e for e in events if e["kind"] == "sale"]
    proposals = []
    for mark in markers:
        if mark["event"] != "Inventory" or mark.get("lower") is None or not mark.get("observed"):
            continue
        a, b = mark["lower"], mark["observed"]
        for i in by_check[mark["t"]]:
            m = rows[i]
            asset, n = m["item"], m["delta"]
            if (n <= 0 or not a < b <= mark["t"] or m["seen"] != "Wallet check" or m["t"] != mark["t"]
                    or m.get("area") or m.get("allocation") or m.get("non_field")
                    or (mark.get("items") or {}).get(asset) != n):
                continue
            candidates = [e for e in collections if a < e["t"] <= b and asset in e["merchant_before"]]
            if len(candidates) != 1:
                continue
            event, = candidates
            proof = event["evidence"]
            if (not all(asset in event[k] for k in ("merchant_after", "bag_before", "bag_after"))
                    or not a < proof["earliest"] < event["t"] <= proof["confirmed"] <= b
                    or event["merchant_before"][asset] - event["merchant_after"][asset] != n
                    or event["bag_after"][asset] - event["bag_before"][asset] != n):
                continue
            # A repeated notification can span gaps. Report the evidence,
            # never sum notices or claim that this identifies the sold item.
            notices = [e for e in sales if e["currency"] == asset and e["amount"] == n
                       and a < e["t"] <= event["t"]]
            if event["status"] != "clear" and not notices:
                continue
            proposals.append(dict(index=i, collection=event["id"], observed=event["t"],
                                  reason=proof.get("reason"), review=event["status"] != "clear",
                                  notices=[dict(id=e["id"], t=e["t"]) for e in notices]))
    claims = Counter((p["collection"], rows[p["index"]]["item"]) for p in proposals)
    for p in proposals:
        if claims[p["collection"], rows[p["index"]]["item"]] == 1:
            yield p


def project(folder, data, projected):
    """Pure reporting projection. Indices address the original earnings array."""
    try:
        windows = list(_windows(data["currency"], projected, data["changes"], data["states"]))
    except (KeyError, ValueError, TypeError, IndexError, AttributeError):
        data["warnings"].append("Incomplete scan evidence. Scan associations unavailable.")
        windows = []
    result = {}
    evidence = {str(i): m["exchange_observation"] for i, m in enumerate(projected)
                if m.get("exchange_observation")}
    if evidence:
        result["exchange"] = evidence
    if windows:
        result["windows"] = windows
    try:
        # A signed historical enrichment has its own matched cash and pace.
        # Do not replace one side of that comparison with a fresh estimate.
        statement = None if data.get("enrichment") else _cash(
            data.get("history") or {}, windows, data["changes"], data["states"])
        if statement:
            result.update(statement)
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        data["warnings"].append("Incomplete exchange evidence. Original gold statement retained.")
    if data["ended"] and any(m["delta"] > 0 and not m.get("area") and not m.get("non_field")
                            and m["seen"] == "Wallet check" for m in projected):
        try:
            events = _merchant_events(folder, data["id"])
            merchant = list(_merchant(data["currency"], projected, events))
            if merchant:
                result["merchant"] = merchant
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, sqlite3.Error):
            data["warnings"].append("Merchant evidence unavailable. Wallet entries unchanged.")
    return result
