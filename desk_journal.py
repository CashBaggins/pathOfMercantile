"""Passive desk views. Never open a journal writer, touch claim tables or infer a fill."""
from contextlib import closing
import json
import sqlite3
from math import ceil

import execution_options
import execution_shadow
import portfolio
import scan_protocol
import stash_coverage
import trade_log
from desk_quotes import stamp


def read(profile):
    root = execution_shadow.folder(profile)
    health = scan_protocol.read(root / "health.json", {})
    path = root / "journal.sqlite3"
    if not path.is_file():
        return [], health
    uri = path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=0.05)) as db:
        if db.execute("pragma application_id").fetchone()[0] != 0x45455831:
            raise ValueError("Check journal identity")
        # A newer scan must not hide capital from an older one.
        rows = db.execute(
            """SELECT result FROM latest
            WHERE json_extract(result,'$.status') NOT IN ('skipped','no_verified_post','awaiting_post')
            ORDER BY json_extract(result,'$.status')='reconciled',json_extract(result,'$.alert_utc') DESC"""
        )
        views = [json.loads(body) for (body,) in rows]
    return [v for v in views if v["schema"] == "execution-shadow/v1" and v.get("requires_review")], health


def latest_pair(profile):
    import wealth

    check = stash_coverage.latest_check(profile / "observations.sqlite3")
    audit = wealth.last_read(profile) or {}
    times = []
    if check and check[1] and check[2] and json.loads(check[2]).get("panel") == "currency":
        times.append(stamp(check[0]))
    if (
        audit.get("at")
        and "bag" in audit
        and "stash" in audit
        and not audit.get("warnings")
        and (audit.get("coverage") or {}).get("panel", "currency") == "currency"
    ):
        times.append(stamp(audit["at"]))
    return max(times, default=0)


def free_balances(profile, wallet):
    """Recheck any holds opened since the last engine quote without modifying them."""
    eligible = stash_coverage.funding_counts(wallet, stash_coverage.latest(profile))
    pending = [
        json.loads(row["Prediction"])["best_loop"]["orders"]
        for row in trade_log.history(profile)
        if row.get("Status") == "Pending"
    ]
    return portfolio.available(eligible, pending)


def returned(view):
    if view.get("status") not in ("recovery", "cancelled") or not view.get("orders"):
        return False
    o = view["orders"][-1]
    return bool(o.get("last_pickup") and o.get("returned", 0) > 0 and view.get("confidence") == "observed")


def current(health, now, session=None):
    """Check liveness and known producer identities for this live comparison."""
    try:
        age = now - stamp(health["at"])
        capture_age = now - health["observer_reported"]
    except (KeyError, TypeError, ValueError):
        return False
    # An older report can omit a producer ID. A known different recorder
    # cannot refresh this attempt, even with a healthy journal heartbeat.
    observer = health.get("observer")
    recorder = health.get("recorder") or {}
    if not isinstance(observer, dict) or not isinstance(recorder, dict):
        return False
    identities = (session, observer.get("session"), recorder.get("session"), health.get("observer_recorder"))
    known = {s for s in identities if isinstance(s, str) and s}
    return (
        0 <= age <= 15
        and 0 <= capture_age <= 15
        and recorder.get("state") != "ended"
        and len(known) <= 1
        and observer.get("status") in ("observing", "away", "waiting_for_exchange")
        and health.get("capture") == "available"
        and not any(health.get(k) for k in ("errors", "backlog", "stopped"))
    )


def choices(view, context, paired, record, wallet):
    """Use only collected, corroborated quantities and the budget from a later sizing."""
    orders = view.get("orders", [])
    if not returned(view):
        return "Only collected residuals can be compared.", []
    last = orders[-1]
    if any(
        o.get("spent") is None
        or o.get("received") is None
        or not o.get("last_pickup")
        or o.get("net_fee") is None
        for o in orders
    ):
        return "Collection evidence incomplete.", []
    at = max(stamp(o["last_pickup"]) for o in orders)
    if paired < at:
        return "Show inventory and currency stash together after collection.", []
    if (
        not context
        or min(context["clocks"].values()) < at
        or stamp(record["gold_read"]["confirmed_utc"]) < at
    ):
        return "Get a new sale quote after the wallet and gold checks.", []
    if wallet != context["wallet"]:
        return "Balances changed since sizing. Recheck the sale with free funds.", []
    market = context["market"]
    x, y = last["give"], last["take"]
    if (x, y) not in market.depth:
        return "Scan the sale pair and both Divine marks.", []
    n = last["returned"]
    if n <= 0 or market.wallet.get(x, 0) < n:
        return "Returned units are unavailable or reserved.", []
    change = portfolio.net(
        [dict(give=o["give"], take=o["take"], offered=o["spent"], requested=o["received"]) for o in orders]
    )
    if not set(change) <= set(market.rates):
        return "Include Divine marks for all currencies in this trade.", []
    sunk = sum(o["net_fee"] for o in orders)
    request = ceil(n * last["requested"] / last["offered"])
    best = execution_options.single_limit(market.depth[x, y], n)[1]
    wants = sorted({q for q in (request, request - 1, best, best - 1) if q > 0}, reverse=True)
    compare = execution_options.exit_options(
        market, change, sunk, x, y, state="collected", sizes=[n], requests=wants
    )
    return "Independent exits · Collect before reusing capital. Total includes observed net fees.", compare[
        "scenarios"
    ]
