"""Read-only economics for Trade Tracking's execution-replay/v1 candidates."""
from collections import Counter

from execution_evidence import elapsed, units, utc
from execution_replay import integer_limits
from portfolio import mark


def settlement(replay, rates, *, mistakes=(), include_movements=False):
    """Reconcile observed cash movements at frozen marks, retaining review status.

    The caller identifies mistakes. A cancellation or relist alone says nothing
    about intent. A positive credit counts only at its own observation time.
    """
    if (
        replay["schema"] != "execution-replay/v1"
        or replay["status"] != "corroborated_candidate"
        or replay["issues"]
        or not replay["orders"]
    ):
        raise ValueError("Incomplete settlement")
    mistakes = set(mistakes)
    start, end = (utc(replay["bounds"][k]) for k in ("start", "end"))
    ledger, postings, seen = [], [], set()
    for o in replay["orders"]:
        ident = o["order_id"]
        if ident in seen or o["state"] not in ("completed", "cancelled"):
            raise ValueError("Duplicate or unresolved posting")
        seen.add(ident)
        fee, credit = units(o["fee"], 1), units(o["credit"])
        posted = utc(o["charge_bounds"][1])
        ledger.append((posted, -fee, o["give"], -units(o["offered"], 1)))
        if credit:
            if not o.get("credit_proof") or not o.get("credit_at") or utc(o["credit_at"]) < posted:
                raise ValueError("Missing credit evidence")
            ledger.append((utc(o["credit_at"]), credit, "", 0))
        receipts = Counter()
        for pickup in o["pickups"]:
            asset = {"returned": o["give"], "received": o["take"]}[pickup["role"]]
            count = units(pickup["quantity"], 1)
            receipts[pickup["role"]] += count
            ledger.append((utc(pickup["at"]), 0, asset, count))
        if (
            receipts["returned"] != o["offered"] - o["spent"]
            or receipts["received"] != o["received"]
            or fee < credit
            or fee - credit != o["net_fee"]
        ):
            raise ValueError("Inconsistent receipts")
        postings.append(
            dict(
                order_id=ident,
                state=o["state"],
                mistake=ident in mistakes,
                relist=bool(o.get("relisted_from")),
                gross=fee,
                credited=credit,
                retained=fee - credit,
                terminal_wait_s=o["approx_wait_seconds"],
                pickup_delay_s=elapsed(o["first_terminal"], o["first_pickup"]),
            )
        )
    if mistakes - seen:
        raise ValueError("Unknown mistake ID")

    # Tie policy is debit before receipt. A replaced order can still be on
    # the card when the player posts its replacement with separate capital.
    flow, needed = Counter(), Counter()
    gold = peak = 0
    ledger.sort()
    for at, movement, asset, quantity in ledger:
        if not start <= at <= end:
            raise ValueError("Outside paired settlement")
        gold -= movement
        peak = max(peak, gold)
        if asset:
            flow[asset] += quantity
            needed[asset] = max(needed[asset], -flow[asset])
    gross = sum(p["gross"] for p in postings)
    totals = dict(net=dict(flow), gross=gross, credits=gross - gold, net_gold=gold)
    if totals != replay["totals"] or dict(flow) != replay["bounds"]["delta"]:
        raise ValueError("Unreconciled settlement")
    value = mark(flow, rates)
    error_cost = sum(p["retained"] for p in postings if p["mistake"])
    result = dict(
        attempt_id=replay["attempt_id"],
        requires_review=True,
        postings=postings,
        peak_gold_draw=peak,
        outside_units=dict(+needed),
        mistake_fees=error_cost,
        other_fees=gold - error_cost,
        portfolio_change=value,
        div_per_million=value * 1e6 / gold if gold else None,
        **totals,
    )
    if include_movements:
        result["movements"] = ledger
    return result


def lot_probe(offered, requested, spent, received):
    """Experimental hard-cap arithmetic only. Never predicts a fill or closure."""
    test = integer_limits(offered, requested, spent, received)
    lot = test["exact_rate_lot"]
    return dict(
        **test,
        lot_output=lot * requested // offered,
        forced_residual=test["remaining"] - test["maximum_feasible"],
        residual_if_exact_only=test["remaining"] - test["maximum_feasible"] // lot * lot,
    )
