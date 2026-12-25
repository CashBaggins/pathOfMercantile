"""Read-only contract for supported postings. Never size, rank or promote a comparison."""
from datetime import datetime
from math import isclose, isfinite
import time

from scan_protocol import QUOTE_TTL
from scan_planner import summarize


def integer(value):
    # JSON true is not a valid posting quantity or candidate index.
    return isinstance(value, int) and not isinstance(value, bool)


def aligned(idea, detail, orders, manual):
    """Check identity and the engine's support flags, without re-solving a book."""
    return (
        isinstance(orders, list)
        and bool(orders)
        and isinstance(detail["required"], dict)
        and isinstance(detail["retained"], dict)
        and all(
            isfinite(detail[key])
            for key in (
                "funding_gold",
                "capital_div",
                "funding_div",
                "composition_div",
                "cycle_div",
                "sale_premium_div",
                "portfolio_div",
                "liquid_mark_div",
            )
        )
        and detail["supported"] is True
        and detail["comparison_only"] is (not manual)
        and detail["parent_indices"] is None
        and detail["terms"] == orders
        and detail["postings"] == len(orders) == len(detail["depth"])
        and detail["funding_orders"] == idea["funding"]
        and [[o["give"], o["take"]] for o in orders] == idea["legs"]
        and detail["delta"] == idea["surplus"]
        and detail["gross_gold"] == idea["gold"]
        and isfinite(detail["trading_div"])
        and detail["trading_div"] == idea["profit"] > 0
        and isclose(detail["div_per_million"], idea["efficiency"])
        and all(
            point["margin"] >= 0
            and point["stock"] >= order["requested"]
            and all(isinstance(point[key], bool) for key in ("needs_best", "rounding_sensitive"))
            and point["sweep_output"] >= order["requested"]
            and all(integer(order[k]) and order[k] > 0 for k in ("offered", "requested", "fee"))
            for point, order in zip(detail["depth"], orders)
        )
    )


def _validate(record):
    a = record["execution_assessment"]
    plan = record["plan"]
    ideas, details = plan["candidates"], a["candidates"]
    selected = plan.get("selected")
    winner = record.get("best_loop")
    manual = bool(winner)
    if (
        record.get("execution_model") != 2
        or a["version"] != 1
        or a["modeled_only"] is not True
        or not isinstance(ideas, list)
        or not isinstance(details, list)
        or len(ideas) > 3
        or not all(key in a for key in ("rounding_stress", "inventory_comparison", "change_from_selection"))
        or not isinstance(a["splits"], list)
        or not isinstance(a["best_price_removed"], list)
        or any(
            not isinstance(s, dict) or s.get("comparison_only") is not True or "alternative" not in s
            for s in a["best_price_removed"] + ([a["rounding_stress"]] if a["rounding_stress"] else [])
        )
        or record.get("replay")
        or record.get("problem")
        or record.get("waiting_balance")
        or record.get("profitable") is not manual
        or len(ideas) != len(details)
        or plan["mode"] != ("refresh" if selected else "discovery")
        or (record.get("coverage") is not None and selected)
    ):
        return False
    if manual:
        if (
            not selected
            or len(ideas) != 1
            or plan.get("previews")
            or a["status"] != "manual_review"
            or not all(ideas[0][k] == selected[k] for k in ("route", "legs", "funding"))
            or ideas[0]["preference"] != selected.get("preference", "efficiency")
            or any(ideas[0][k] != value for k, value in summarize(winner).items())
        ):
            return False
        if plan.get("option") and plan["option"]["terms"] != winner["orders"]:
            return False
        groups = [winner["orders"]]
    else:
        expected = (
            "selection_unavailable" if selected else "refresh_required" if ideas else "no_supported_candidate"
        )
        if a["status"] != expected:
            return False
        groups = plan.get("previews", [])
    index = a["same_route_index"]
    if index is not None and not (
        selected
        and not manual
        and integer(index)
        and 0 <= index < len(ideas)
        and ideas[index]["route"] == selected["route"]
    ):
        return False
    return len(groups) == len(ideas) and all(
        aligned(idea, detail, orders, manual) for idea, detail, orders in zip(ideas, details, groups)
    )


def read(record):
    """None denotes legacy. A broken or future contract never falls back to legacy."""
    if "execution_schedule" in record or record.get("modeled_only") or record.get("comparison_only"):
        return {"status": "invalid"}
    if "execution_assessment" not in record and record.get("execution_model", 1) == 1:
        return None
    try:
        if _validate(record):
            return record["execution_assessment"]
    except (KeyError, TypeError, IndexError, ValueError, ArithmeticError, AttributeError):
        pass
    return {"status": "invalid"}


def official(record):
    """Structural gate only. Live identity, clocks and settlement keep their own checks."""
    if not record.get("profitable") or record.get("replay"):
        return False
    assessment = read(record)
    return assessment is None or assessment["status"] == "manual_review"


def fresh(record, now=None):
    """An expired live decision remains evidence for matching already posted orders."""
    if record.get("execution_model") != 2:
        return True
    try:
        oldest, issued = (datetime.fromisoformat(record[k]) for k in ("oldest_utc", "timestamp"))
        clock = time.time() if now is None else now
        return bool(
            record["session"]
            and record["scan_id"] == record["plan"]["previous"] + 1
            and oldest.utcoffset() is not None
            and issued.utcoffset() is not None
            and oldest.timestamp() <= issued.timestamp() <= clock < oldest.timestamp() + QUOTE_TTL
        )
    except (KeyError, ValueError, TypeError, OverflowError, OSError):
        return False


def reports(assessment, clocks):
    """Supply the existing order grid with assessed depth and the original capture times."""
    rows = []
    for detail in assessment["candidates"]:
        terms = detail["terms"]
        depth = detail["depth"]
        rows.append(
            dict(
                legs=terms,
                depth=depth,
                failed=0,
                at=[clocks.get((o["give"], o["take"])) for o in terms],
                inspect_first=[i for i, p in enumerate(depth) if p["needs_best"] or p["rounding_sensitive"]]
                or [0],
            )
        )
    return rows
