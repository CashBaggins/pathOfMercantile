"""Optional, in-memory comparison of frozen historical reviews. No posting API.

Each input has the unmodified session_review result under 'review', the exact
area_evidence rows under 'located', closing 'rates', 'activity' seconds and
source 'refs' by gold sequence or wallet index. A private reviewer pins each
decision against those inputs. Pinning detects drift, not authenticity.
Only the comparison namespace is derived. Omit the packet to remove it.
"""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
import math

import area_evidence
from history_enrichment import digest


def _require(ok):
    if not ok:
        raise ValueError("Unsupported historical comparison")


def _utc(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def _cash(v):
    return (v.get("economy") or {}).get("cash") or (v.get("history") or {}).get("cash") or {}


def _anchor(sources, row):
    """Bind only the evidence used by this decision, not unrelated movements."""
    sid, kind = row["session_id"], row["kind"]
    src = sources[sid]
    v = src["review"]
    _require(sid == v["id"] and v["eligibility"]["included"])
    boundary = [sid, v["start"], v["end"], v["ended"]]
    if kind == "activity":
        return boundary, src["activity"]
    _require(v["ended"])
    if kind == "purchase":
        return boundary, v["opening"], v["between_sessions"], [
            c for c in v["changes"] if c["seq"] in row["fee_sequences"]]
    if kind == "paired":
        second = sources[row["following"]]["review"]
        _require(v["end"] <= second["start"] and second["ended"] and second["eligibility"]["included"]
                 and second["id"] == row["following"])
        _require(not any(v["end"] <= x["review"]["start"] < second["start"]
                         and x["review"]["eligibility"]["included"] for x in sources.values()))
        return [[x["id"], x["start"], x["end"], x["currency"], x["between_sessions"],
                 x["earnings"], sources[x["id"]]["rates"]] for x in (v, second)]
    i = row["seq"] if kind == "gold" else row["index"]
    _require(type(i) is int and i >= 0)
    ref = src["refs"][f"{kind}/{i}"]
    _require(ref and type(row["signed_qty"]) is int and row["signed_qty"] != 0)
    if kind == "gold":
        change, = [c for c in v["changes"] if c["seq"] == i]
        _require(row["wallet_id"] and row["wallet_id"] == ref["wallet_id"] and row["balance"] == change["balance"]
                 and row["asset"] == "Gold" and row["signed_qty"] == change["net"]
                 and row["at_utc"] == _utc(change["b"]) and row["previous_utc"] == _utc(change["a"]))
        parts = [[r["category"], r["amount"]] for r in _cash(v)["lines"] if r["seq"] == i]
        _require(parts == row["native"] and sum(n for _, n in parts) == change["net"])
        return boundary, ref, change, parts, (v.get("gold_returns") or {}).get(str(i))
    _require(kind == "currency")
    move, located = v["earnings"][i], src["located"][i]
    _require(row["csv_rows"] and row["csv_rows"] == ref["csv_rows"]
             and row.get("paired_utc") == ref.get("paired_utc"))
    for fact in (move, located):
        _require(fact["confirmed"] is not None and not fact.get("provisional")
                 and row["asset"] == fact["item"] and row["signed_qty"] == fact["delta"]
                 and row["at_utc"] == _utc(fact["t"]) and row["confirmed_utc"] == _utc(fact["confirmed"])
                 and row["closing_div"] == fact["div"])
    return boundary, ref, move, located


def pin(sources, row, revision):
    """For the independent private packet builder, never re-pin while applying."""
    return dict(row=row, checksum=digest([revision, row, _anchor(sources, row)]))


def _value(qty, prices):
    return sum((Decimal(str(prices[k])) * n for k, n in qty.items() if n), Decimal(0))


def _statement(src, basis):
    v, rates = src["review"], src["rates"]
    _require(v["id"] == basis["session"])
    paid, opening = Counter(), Counter()
    for m in v["earnings"]:
        _require(m["confirmed"] is not None and m["div"] is not None)
        paid[m["item"]] += m["delta"]
    for check in v["between_sessions"]:
        opening.update(check["items"])
    carry = Counter(basis["carry_qty"])
    close = Counter(basis["close_qty"])
    _require(all(type(n) is int and n >= 0 for source in (carry, close) for n in source.values()))
    _require(paid == Counter(basis["performance_qty"]) and opening == Counter(basis["opening_qty"]))
    quantities = carry.copy()
    quantities.update(opening)
    quantities.update(paid)
    _require(quantities == close)
    start = Decimal(basis["start"])
    result = dict(start=start, mark=_value(carry, rates) - start, open=_value(opening, rates),
                  delta=_value(paid, rates), stop=_value(close, rates))
    _require(all(abs(n - Decimal(basis[k])) < Decimal("1e-12") for k, n in result.items()))
    _require(math.isclose(result["stop"], v["currency"][-1]["fixed"], abs_tol=1e-10, rel_tol=0)
             and math.isclose(result["delta"], math.fsum(m["div"] for m in v["earnings"]),
                              abs_tol=1e-10, rel_tol=0))
    return result


def _bridge(sources, row):
    """One atomic quantity comparison across two closes, valued on both bases."""
    left, right = sources[row["session_id"]], sources[row["following"]]
    a, b = row["previous"]
    x, y = _statement(left, a), _statement(right, b)
    _require(x["stop"] == y["start"] and Counter(a["close_qty"]) == Counter(b["carry_qty"]))
    last = max(r["t"] for r in left["review"]["currency"] if r["event"] == "Inventory")
    units, seen = Counter(), set()
    for m in sorted(row["decisions"], key=lambda x: datetime.fromisoformat(x["utc"])):
        k, n = m["asset"], m["qty"]
        key = m["capture"], k
        _require(m["capture"] and key not in seen and m["session"] == a["session"] and type(n) is int and n
                 and m["posting"] is False and m["method"] in ("exchange", "equipment", "crafting")
                 and m["gold_added"] == m["income_added"] == 0 and m["confidence"])
        seen.add(key)
        clock = datetime.fromisoformat(m["utc"])
        _require(clock.tzinfo and last < clock.timestamp() <= left["review"]["end"])
        units[k] += n
        _require(a["close_qty"].get(k, 0) + units[k] >= 0)
    _require(seen and units == Counter(row["amounts"]))
    u, w = _value(units, left["rates"]), _value(units, right["rates"])
    px = dict(x, stop=x["stop"] + u, delta=x["delta"] + u)
    py = dict(y, start=px["stop"], open=y["open"] - w, mark=y["mark"] + w - u)
    for statement in (px, py):
        _require(sum(statement[k] for k in ("start", "open", "delta", "mark")) == statement["stop"])
    return (x, px), (y, py)


def _expense(src, statement, row):
    """Optional reclassification, limited to a supported negative opening residual."""
    asset = row["asset"]
    n = row["quantity"]
    _require(type(n) is int and n < 0 and n == row["opening_residual"]
             and row["evidence"] and row["confidence"] and row["posting"] is False)
    value = _value({asset: n}, src["rates"])
    return dict(statement, open=statement["open"] - value, delta=statement["delta"] + value)


def _valid_target(src, row):
    kind = row["kind"]
    _require(row.get("posting") is False and not row.get("conflicts"))
    if kind in ("paired", "purchase"):
        return kind, None
    if kind == "activity":
        spans = sorted((datetime.fromisoformat(a), datetime.fromisoformat(b))
                       for a, b, _ in row.get("spans", ()))
        _require(all(a.tzinfo and b.tzinfo and a < b for a, b in spans)
                 and all(a[1] <= b[0] for a, b in zip(spans, spans[1:])))
        _require(all(n >= 0 for n in row["seconds"].values()) and all(n >= 0 for n in row["before"].values())
                 and row["seconds"] == src["activity"] and row["source"]
                 and math.isclose(sum(row["before"].values()), sum(row["seconds"].values()), abs_tol=1e-5))
        return "activity", None
    q = row["signed_qty"]
    i = row["seq"] if kind == "gold" else row["index"]
    if "trade" in row:
        trade = row["trade"]
        ref = src["refs"][f"{kind}/{i}"]
        _require(all(ref["attempt"][k] == trade[k] for k in (
                     "source_id", "attempt_id", "scanner_session", "scan_key", "scan", "alert_utc", "at"))
                 and trade["settlement"] is False and type(trade["expected_rows"]) is int
                 and trade["expected_rows"] > 0
                 and trade["attempt_id"] and trade["attempt_id"] == row["attempt_id"]
                 and trade["source_id"] and trade["scanner_session"] and trade["alert_utc"]
                 and trade["scan_key"] and trade["credit"] is False
                 and str(trade["scan"]) == str(row["scan"]) and trade["footage"])
        if kind == "currency":
            m = src["located"][i]
            _require(not (m["area"] or m.get("allocation") or m.get("area_offset")
                          or row.get("merchant_evidence")))
        return "trade", (kind, i)
    _require(row["channel"] and row["confidence"])
    if kind == "gold":
        parts = row["proposed"]
        _require(all(label and type(n) is int for label, n in parts) and sum(n for _, n in parts) == q)
        return "gold", i
    m = src["located"][i]
    # Only explain an unassigned increase. No reassignment of an offset,
    # previous allocation, conversion, notice or merchant collection.
    _require(q > 0 and m["div"] is not None and m["div"] >= 0 and not (m["area"] or m.get("non_field") or m.get("allocation")
                            or m.get("area_offset") or row.get("merchant_evidence")
                            or row.get("attempt_id") or row["native"]
                            or src["refs"][f"currency/{i}"].get("attempt")))
    parts = row["proposed"]
    _require(all(label and type(n) is int and n > 0 for label, n in parts.items())
             and sum(parts.values()) == q)
    return "area", i


def project(sources, packet=None, *, revision, purchases=False):
    """Return fresh sidecars. Originals and official automatic status never change."""
    result = {sid: {k: v for k, v in src.items() if k != "comparison"} for sid, src in sources.items()}
    if (not isinstance(packet, dict) or not isinstance(packet.get("entries"), list)
            or packet.get("revision") != revision or not revision):
        return result
    candidates = defaultdict(dict)
    bad = (ValueError, TypeError, KeyError, IndexError, ArithmeticError, AttributeError, OSError)
    for entry in packet["entries"]:
        try:
            row = entry["row"]
            sid = row["session_id"]
            if digest([revision, row, _anchor(result, row)]) != entry["checksum"]:
                continue
            target = _valid_target(result[sid], row)
            candidates[sid, target][entry["checksum"]] = row
        except bad:
            continue

    # Never chain independent pair studies across a shared boundary.
    usage = Counter(s for (sid, (category, _)), group in candidates.items() if category == "paired"
                    for r in group.values() for s in (sid, r["following"]))
    for (sid, (category, key)), options in candidates.items():
        if len(options) != 1:
            continue  # Conflicting interpretations of this one event.
        row, = options.values()
        if category == "purchase":
            continue  # Needs a separately accepted two-session bridge.
        if category == "paired":
            key = row["following"]
            if usage[sid] != 1 or usage[key] != 1:
                continue
            try:
                ((x, px), (y, py)) = _bridge(result, row)
            except bad:
                continue
            second = dict(original=y, adjusted=py, from_session=sid)
            optional = candidates.get((key, ("purchase", None)), {})
            if purchases and len(optional) == 1:
                expense, = optional.values()
                try:
                    k = expense["asset"]
                    residual = row["previous"][1]["opening_qty"].get(k, 0) - row["amounts"].get(k, 0)
                    _require(residual == expense["quantity"] and expense["from_session"] == sid)
                    second["adjusted"] = _expense(result[key], py, expense)
                    second["expense"] = expense
                except bad:
                    pass
            first = dict(original=x, adjusted=px, evidence=row)
            for session, state in ((sid, first), (key, second)):
                for name in ("original", "adjusted"):
                    state[name] = {k: str(value) for k, value in state[name].items()}
                result[session].setdefault("comparison", {})["wallet"] = state
        else:
            view = result[sid].setdefault("comparison", {})
            if category == "activity":
                view[category] = row
            else:
                view.setdefault(category, []).append(row)
    return result


def summary(src):
    """Explain the same signed rows. No booking for sales, offsets or timings."""
    v = src["review"]
    view = src.get("comparison", {})
    result = {}
    cash = _cash(v)
    if cash and v.get("opening") is not None:
        categories = Counter(cash["totals"])
        for row in view.get("gold", ()):
            for label, amount in row["native"]:
                categories[label] -= amount
            for label, amount in row["proposed"]:
                categories[label] += amount
        _require(sum(categories.values()) == cash["net"])
        result["gold"] = dict(net=cash["net"], categories=dict(categories))
    posted = [m for m in src["located"] if m["confirmed"] is not None and not m.get("provisional")]
    if posted:
        gross = area_evidence.summary(posted, src.get("estimates", ()))
        if not gross["unpriced"]:
            extra = math.fsum(r["closing_div"] for r in view.get("area", ()))
            _require(extra <= gross["gross"] + 1e-10)
            result["unassigned"] = max(0.0, gross["gross"] - extra)
            result["additional_inferred"] = extra
    attempts = defaultdict(list)
    for r in view.get("trade", ()):
        attempts[r["trade"]["attempt_id"]].append(r["trade"])
    result["reviewed_attempts"] = {
        key: ("complete evidence" if len({r["source_id"] for r in group}) == len(group)
              and all(r["expected_rows"] == len(group) for r in group) else "partial evidence")
        for key, group in attempts.items()
    }
    return result
