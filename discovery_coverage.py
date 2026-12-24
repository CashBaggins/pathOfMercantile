"""Desktop discovery evidence. A market is one physical book, in both directions."""
from datetime import datetime, timezone
import math
import time

import pandas as pd

import scan_planner as planner
import scan_protocol as protocol


def discovery(request):
    return bool(request and request.get("policy") == planner.POLICY
                and request.get("mode") == "discovery" and not request.get("selected"))


def terminal(shared, state, config, league, request):
    """Only a finished, same-service discovery may have local book failures."""
    done = protocol.read(shared / "ocr_complete.json")
    if not discovery(request) or done.get("status") != "incomplete":
        protocol.verify_result(shared, state, config, league)
        return done
    pairs = protocol.pairs(config)
    if (state.get("phase") != "finished" or state.get("league") != league
            or done.get("latest_complete_scan") != state["last_scan_id"]
            or done.get("session") != state.get("session")
            or done.get("service") != state.get("service")
            or protocol.service_id(shared, league) != state.get("service")
            or state.get("pairs") != pairs or request["pairs"] != pairs
            or state.get("trade_limits") != config.get("trade_limits")
            or done.get("expected") != len(pairs) or type(done.get("processed")) is not int
            or not 0 <= done["processed"] < len(pairs)
            or any((shared / "pending").glob(f"scan_{state['last_scan_id']:06d}_*"))):
        raise ValueError("Incomplete or recovered OCR. Check laptop output and run a new scan.")
    return done


def reason(error):
    message = str(error).lower()
    if "ratio" in message or "decimal" in message:
        return "Ratio unconfirmed"
    if "stock" in message:
        return "Stock unconfirmed"
    if "timestamp" in message or "clock" in message:
        return "Capture time invalid"
    if "metadata" in message:
        return "Capture identity mismatch"
    if "duplicate" in message:
        return "Duplicate depth"
    if "capture" in message:
        return "Image and rows disagree"
    return "Invalid market rows"


def _lot(rows, item, state, shared, check, reader):
    lot = item["lot_id"]
    name = lot + ".json"
    meta = shared / "completed" / name
    if not meta.is_file():
        failed = protocol.read(shared / "failed" / name, {})
        if (failed.get("lot_id") == lot and failed.get("session") == state["session"]
                and [failed.get("currency_have"), failed.get("currency_want")] == item["pair"]):
            item["utc"] = failed.get("timestamp_utc")
            item["reason"] = "No two-sided depth" if failed.get("status") == "no_depth" else "OCR failed"
        else:
            item["reason"] = "Capture missing"
        return
    item["utc"] = protocol.read(meta).get("timestamp_utc")
    if rows.empty:
        item["reason"] = "No OCR rows"
        return
    if not (rows.currency_have.eq(item["pair"][0]) & rows.currency_want.eq(item["pair"][1])).all():
        raise ValueError("Capture metadata does not match the requested pair")
    for col in ("row_num", "ratio", "stock"):
        rows[col] = pd.to_numeric(rows[col], errors="coerce")
    if (not rows.row_num.isin(range(1, 6)).all() or not rows.stock.gt(0).all()
            or not rows.stock.mod(1).eq(0).all() or not rows.ratio.gt(0).all()
            or not rows.ratio.map(math.isfinite).all()):
        raise ValueError("Malformed depth")
    sides = {"available_trades", "competing_trades"}
    if set(rows.trade_type) != sides:
        raise ValueError("Missing or unexpected depth side")
    if rows.duplicated(["trade_type", "row_num"]).any():
        raise ValueError("Duplicate depth")
    if rows.timestamp_utc.nunique(dropna=False) != 1:
        raise ValueError("Inconsistent timestamp")
    stamp = datetime.strptime(str(item["utc"]), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    if not int(state["started"]) <= stamp.timestamp() <= time.time():
        raise ValueError("Capture clock outside this scan")
    check(rows, state["last_scan_id"], shared, state["league"], session=state["session"], reader=reader)
    item["status"] = "verified"


def inspect(frame, state, done, shared, check, reader):
    """Bind by ordinal first. Never reassign unexpected rows to another pair."""
    scan = state["last_scan_id"]
    pairs = state["pairs"]
    if not pairs or len(planner.normalize(pairs)) != len(pairs):
        raise ValueError("Invalid or duplicate planned market")
    lots = {f"scan_{scan:06d}_{i:03d}": list(pair) for i, pair in enumerate(pairs)}
    if frame is None:
        if done["processed"]:
            raise ValueError("Cannot read the scan ledger")
        frame = pd.DataFrame(columns=["lot_id"])
    if not frame.lot_id.isin(lots).all() or (len(frame) and not frame.scan_id.eq(scan).all()):
        raise ValueError("Unexpected capture identity in the scan ledger")
    outcomes, verified = [], {}
    for lot, pair in lots.items():
        item = dict(lot_id=lot, pair=pair, status="excluded", utc=None)
        outcomes.append(item)
        rows = frame.loc[frame.lot_id.eq(lot)].copy()
        try:
            _lot(rows, item, state, shared, check, reader)
        except (OSError, ValueError, KeyError, TypeError, IndexError, OverflowError, AttributeError) as exc:
            item.update(reason=reason(exc), detail=str(exc))
        if item["status"] == "verified":
            verified[lot] = rows
    if len(verified) > done["processed"]:
        raise ValueError("OCR completion count disagrees with saved books")
    # Rates use only direct Divine-in-Have books. Removing a mark disables
    # every edge touching that currency, including conversions and residuals.
    marks = {planner.DIV} | {lots[k][1] for k in verified if lots[k][0] == planner.DIV}
    usable = []
    for item in outcomes:
        if item["status"] == "verified":
            missing = set(item["pair"]) - marks
            if missing:
                item.update(status="blocked", reason="Missing Divine price", missing=sorted(missing))
            else:
                usable.append(verified[item["lot_id"]])
    coverage = dict(status="complete" if len(usable) == len(lots) else "partial",
                    requested=len(lots), verified=len(verified), usable=len(usable),
                    session=state["session"], scan_id=scan, league=state["league"],
                    capture_id=state.get("capture_id"), service=state["service"],
                    started=state["started"], ocr=done, markets=outcomes)
    return coverage, pd.concat(usable) if usable else None


def usable_pairs(coverage):
    return {tuple(m["pair"]) for m in coverage["markets"] if m["status"] == "verified"}


def independent(request, ranked, usable):
    """Missing direct sales must not lower the benchmark for a quoted loop.

    The original request determines counterfactuals. All sizes with the same
    ordered route and funding legs have the same conservative dependencies.
    """
    requested = planner.normalize(request["pairs"])
    present = planner.normalize(usable)
    kept, withheld = [], set()
    for row in ranked:
        candidate = planner.summarize(row)
        planner._keep_comparisons(candidate, requested)
        missing = planner.dependencies(candidate) - present
        if missing:
            withheld.add((tuple(candidate["route"]), tuple(map(tuple, candidate["legs"]))))
        else:
            kept.append(row)
    return kept, len(withheld)


def empty_result(evidence, request):
    return dict(session=evidence["session"], scan_id=evidence["scan_id"],
                timestamp=datetime.now(timezone.utc).isoformat(), coverage=evidence,
                profitable=False, best_loop=None, policy=request["policy"],
                plan=dict(mode="discovery", count=len(request["pairs"]), candidates=[],
                          previous=request["previous"], selected=None))


def partial(record):
    return (record.get("coverage") or {}).get("status") == "partial"
