"""Local, read-only adapter for the target comparison. No watcher or shared drive required."""
import argparse
import csv
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time

from ascan_settings import PROFILE, ROOT, read_json
import desk_quotes
import execution_planning
import scan_planner
import stash_coverage
import target_balance
import trade_gold
import trade_log
import wealth


def _identity(value):
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _inputs(profile):
    """A paired observation can advance without a new ledger row. Check both versions."""
    wallet = read_json(profile / "my_currency.json")
    paired = stash_coverage.latest_check(profile / "observations.sqlite3")
    audit = last = None
    if wealth.ledger(profile).is_file():
        with wealth.ledger(profile).open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                last = row
                if row.get("BalanceRead"):
                    audit = json.loads(row["BalanceRead"])
                elif row.get("Event") == "Edit":
                    audit = None
    if not last or wealth._counts(last) != {x: n for x, n in wallet.items() if n}:
        raise ValueError("Wallet and balance history disagree. Confirm the currency tab and bag.")
    if (
        not audit
        or not audit.get("at")
        or audit.get("warnings")
        or "bag" not in audit
        or "stash" not in audit
    ):
        raise ValueError("Confirm a paired wallet reading before comparing")
    coverage = audit.get("coverage") or {}
    at = audit["at"]
    if paired and paired[1] and paired[2] and desk_quotes.stamp(paired[0]) >= desk_quotes.stamp(at):
        at, coverage = paired[0], json.loads(paired[2])
    if coverage.get("panel") != "currency" or desk_quotes.stamp(at) > time.time():
        raise ValueError("Confirm the Currency tab with inventory visible")
    eligible = stash_coverage.funding_counts(wallet, coverage)
    held = {k for k in wallet if wallet[k] and k not in eligible}
    for field in ("held", "overlap", "manual", "deferred", "unresolved"):
        held.update(coverage.get(field, []))
    pending = [
        json.loads(r["Prediction"])["best_loop"]["orders"]
        for r in trade_log.history(profile)
        if r.get("Status") == "Pending"
    ]
    try:
        gold = trade_gold.confirmed(profile, time.time(), manual_age=True)
    except (OSError, ValueError, sqlite3.Error):
        gold = {}
    return dict(
        wallet=wallet,
        wallet_utc=at,
        wallet_id=trade_log.wallet_id(wallet),
        held=sorted(held),
        pending=pending,
        gold=gold.get("balance"),
        gold_utc=gold.get("confirmed_utc"),
        gold_session=gold.get("session"),
    )


def _saved(profile, number, fees):
    """Bind the desk snapshot to its exact decision and two-sided OCR coverage."""
    paths = list((profile / "live" / "plans").glob(f"*-{number}.desk.json"))
    if len(paths) != 1:
        raise ValueError("No unique saved desk snapshot for this scan")
    path = paths[0].with_suffix("").with_suffix("")
    desk, result, inputs, cover = (
        read_json(path.with_suffix(f".{kind}.json")) for kind in ("desk", "result", "input", "coverage")
    )
    if (
        not cover.get("capture_id")
        or cover["league"] != read_json(profile / "league.json")["league"]
        or cover["status"] not in ("complete", "partial")
        or cover["session"] != desk["session"]
        or cover["scan_id"] != number
        or desk["scan"] != number
        or path.name != f"{desk['session']}-{number}"
        or desk_quotes.stamp(desk["at"]) > time.time()
        or (cover["status"] == "partial" and cover != result.get("coverage"))
        or any(doc.get("coverage") and doc["coverage"] != cover for doc in (inputs, result))
    ):
        raise ValueError("Different scan, coverage or league")
    market, times = desk_quotes.market(result, desk, inputs)
    execution_planning.validate(market, inputs["request"], cover["status"] == "partial")
    verified = {tuple(item["pair"]): item for item in cover["markets"] if item.get("status") == "verified"}
    if (
        (cover["status"] == "complete" and len(verified) != len(cover["markets"]))
        or len({m["lot_id"] for m in cover["markets"]}) != len(cover["markets"])
        or len({tuple(m["pair"]) for m in cover["markets"]}) != len(cover["markets"])
        or len(verified) != len(desk["books"])
        or len(times) != len(desk["books"]) * 2
    ):
        raise ValueError("Ambiguous or incomplete desk evidence")
    for row in desk["books"]:
        edge = row["give"], row["take"]
        item = verified[edge]
        # Reconstruct discovery_coverage.depth_id from the persisted desk levels.
        levels = sorted(
            (side, i, float(p), int(n))
            for side, key in (("available_trades", "bids"), ("competing_trades", "asks"))
            for i, (p, n) in enumerate(row[key], 1)
        )
        stamp = datetime.strptime(item["utc"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        if stamp.timestamp() != times[edge] or sha256(repr(levels).encode()).hexdigest() != item["depth"]:
            raise ValueError("Book changed or depth cannot be verified")
        if any(inputs["fees"].get(k) != fees.get(k) for k in edge):
            raise ValueError("Posting fees have changed since capture")
    clocks = {pair: datetime.fromtimestamp(t, timezone.utc).isoformat() for pair, t in times.items()}
    info = dict(
        scan_id=number,
        session=desk["session"],
        capture_id=cover["capture_id"],
        coverage=cover["status"],
        coverage_id=_identity(cover),
        oldest_utc=min(clocks.values()),
        newest_utc=max(clocks.values()),
    )
    return market.depth, clocks, result["rates"], info


def _latest(profile):
    path = profile / "live" / "last_processed.json"
    if not path.is_file():
        return None
    obj = read_json(path)
    if not isinstance(obj, dict) or "last_processed_id" not in obj:
        raise ValueError("Missing last processed scan number")
    return obj["last_processed_id"]


def _changes(previous, out):
    """Compare original steps by value. Never transfer an old selection to a replacement."""

    def terms(plan):
        return [
            (step["give"], step["take"], step["offered"], step["requested"], step["fee"])
            for step in plan["orders"]
        ]

    matches = []
    for key in ("plans", "fallback"):
        for index, plan in enumerate(previous.get(key, [])):
            match = next((i for i, new in enumerate(out[key]) if terms(new) == terms(plan)), None)
            matches.append(dict(group=key, index=index, same_terms_index=match))
    return dict(
        previous_snapshot=previous.get("snapshot_id"),
        same_capture=bool(out["capture_id"]) and previous.get("capture_id") == out["capture_id"],
        wallet_changed=previous.get("wallet_id") != out["wallet_id"],
        budget_changed=previous.get("gold") != out["gold"] or previous.get("reserved") != out["reserved"],
        comparisons=matches,
    )


def review(profile, goal, *, scan_id=None, previous=None):
    """GUI worker entry. Names are full canonical currency names. Never stages or posts."""
    profile = Path(profile)
    latest = _latest(profile)
    number = latest if scan_id is None else scan_id
    if number is not None and (not isinstance(number, int) or isinstance(number, bool) or number <= 0):
        raise ValueError("Invalid scan number")
    fees = read_json(ROOT / "currency_gold_lookup.json")
    support = scan_planner.supported()
    info = dict(
        scan_id=number,
        session=None,
        capture_id=None,
        coverage="unavailable",
        oldest_utc=None,
        newest_utc=None,
    )
    warning = None
    try:
        depth, clocks, rates, info = _saved(profile, number, fees)
    except (ValueError, OSError, KeyError, TypeError, IndexError, ArithmeticError, AttributeError) as exc:
        depth, clocks, rates = {}, {}, {scan_planner.DIV: 1.0}
        warning = f"Books unavailable. Check scan coverage. {exc}"
    try:
        snap = _inputs(profile)
        out = target_balance.compare(
            goal,
            wallet=snap["wallet"],
            gold=snap["gold"],
            held=snap["held"],
            pending=snap["pending"],
            rates=rates,
            depth=depth,
            clocks=clocks,
            fees=fees,
            supported=support,
        )
        check = _inputs(profile)
    except (KeyError, TypeError, sqlite3.Error, AttributeError) as exc:
        raise ValueError("Check the goal, pending ledger and paired wallet") from exc
    if _latest(profile) != latest or any(
        check[k] != v for k, v in snap.items() if k not in ("wallet_utc", "gold_utc")
    ):
        raise ValueError("Balances, reservations or scan changed. Compare again.")
    out.update(info)
    out.update({k: check[k] for k in ("gold_utc", "wallet_id", "wallet_utc", "gold_session")})
    out["snapshot_id"] = _identity([check, info, goal, rates])
    if warning:
        out["warnings"].append(warning)
    if number != latest:
        out["warnings"].append("Earlier scan selected. Newer results exist.")
    if info["coverage"] == "partial":
        out["warnings"].append("Partial scan. Only independently verified books compared.")
    if info["oldest_utc"] and desk_quotes.stamp(info["oldest_utc"]) < desk_quotes.stamp(out["wallet_utc"]):
        out["warnings"].append("Quotes predate the latest wallet check. Recheck all legs.")
    if previous is not None:
        out["changes"] = _changes(previous, out)
        if any(row["same_terms_index"] is None for row in out["changes"]["comparisons"]):
            out["warnings"].append(
                "Earlier terms changed or were not retained. Review each alternative independently."
            )
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, default=PROFILE)
    parser.add_argument("--scan", type=int)
    parser.add_argument("--goal", required=True, type=Path, help="Private JSON goal outside the repository")
    args = parser.parse_args()
    try:
        print(
            json.dumps(
                review(args.profile, read_json(args.goal), scan_id=args.scan), indent=2, allow_nan=False
            )
        )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
