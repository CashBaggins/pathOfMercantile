"""Read-only descriptions of the tracker's evidence. Never link cards or assign proceeds."""
from typing import NamedTuple

import desk_journal
from desk_quotes import stamp
from execution_lifecycle import review_evidence


class Feedback(NamedTuple):
    summary: str
    reason: str
    cards: tuple = ()  # (observed card, display trace), never an order or a pickup
    complete: bool = False
    withheld: bool = False


def _unavailable(reason):
    return Feedback("Settlement and profit unverified", reason, withheld=True)


def pending(view):
    """Only the journal can say whether missing evidence affects this attempt."""
    return bool(view and (view.get("confidence") == "pending"
                          or (view.get("order_receipts") or {}).get("withheld") is True))


def _pending(view, snapshot):
    issues = view.get("issues", ())
    receipt = ("order receipt unconfirmed" in issues or
               ("source catch-up pending" not in issues and (view.get("order_receipts") or {}).get("withheld")))
    subject = "Order receipt" if receipt else "Journal evidence"
    summary = subject + (" unconfirmed" if snapshot else " pending") + "   ·   Settlement and profit unverified"
    collection = view.get("collection") or {}
    facts = "Pickups recorded. " if collection.get("withdrawals") else "Orders recorded. " if view.get("orders") else ""
    source = "Last read only. " if snapshot else ""
    return Feedback(summary, source + facts + "Check orders in game before repeating a step.", withheld=True)


def _reason(view, window):
    issues = set(view.get("issues", ())) | set(window.get("issues", ()))
    if "stale sizing wallet" in issues:
        if window:
            return "Wallet check saved. The opening balance was stale, so the trade cannot be isolated."
        return "The opening balance was stale. A later check cannot restore it."
    if "conflicting partial balances" in issues or "trading across an intermediate balance check" in issues:
        return "Partial balances conflict across orders. The wallet change cannot isolate this trade."
    if "unproven opening zero" in issues or "unmeasured intermediate balance" in issues:
        return "An opening or intermediate balance is unknown. The wallet change cannot isolate this trade."
    if "other activity" in issues or "travel" in issues:
        return "Other activity overlaps these orders. The wallet change cannot isolate this trade."
    if issues.intersection(("gold continuity broken", "unobserved gold change", "first movement spans gap")):
        return "A gap in gold readings prevents matching fees. Check your charges and returns in game."
    if "matching card predates alert" in issues:
        return "A matching card was visible before the quote. Check existing listings."
    if "capture coverage expired" in issues:
        return "Order evidence expired before the link could be verified. Check the exchange."
    if "unexpected route order" in issues or "possible replacement" in issues:
        return "Orders differ from the original sequence. Check remaining listings before posting again."
    if "ambiguous or unrelated bag pickup" in issues:
        return "A pickup could not be linked to this order. Check outstanding items in the exchange."
    if view.get("unassigned_cards") or "missing or ambiguous card near debit" in issues:
        return "The order displays could not be tied to the quote. Check existing listings before reposting."
    if window or view.get("support"):
        return "Wallet and order evidence cannot isolate the proceeds. No automatic settlement."
    return "No verified link between all orders and pickups. Check outstanding items in the exchange."


def _displays(view, window, sequence, session, now):
    """Accept the journal's grouping as a whole. No guess from pair names or underlying frames."""
    wallet, progress = window["wallet"], window["progress"]
    if (window.get("disputed") is not False or not progress["session"]
            or session and progress["session"] != session
            or not wallet.get("closing_id") or not stamp(view["alert_utc"]) <= stamp(wallet["end"]) <= now
            or sequence != (wallet.get("display_only") is True)):
        raise ValueError
    cards = tuple(zip(window["cards"], progress["orders"], strict=True))
    legs = view["route"]["legs"]
    seen = set()
    for card, trace in cards:
        i = card["leg"]
        if (type(i) is not int or not 1 <= i <= len(legs) or trace["leg"] != i
                or not card["first_id"] or card["first_id"] in seen or card["first_id"] != trace["card_id"]
                or any(card[k] and card[k] != legs[i - 1]["terms"][k] for k in ("give", "take"))
                or any(card[k] is not None and (type(card[k]) is not int or card[k] <= 0)
                       for k in ("offered", "requested"))
                or sequence and (not card.get("terminal_id") or not card.get("terminal")
                                 or not card.get("offered") or not card.get("requested")
                                 or not card.get("give") or not card.get("take"))):
            raise ValueError
        seen.add(card["first_id"])
    if not cards:
        raise ValueError
    return cards


def describe(desk, view, now, original=None):
    """Describe independent observations while retaining the ordinary strict order path."""
    if not view or view.get("status") in ("no_verified_post", "awaiting_post", "skipped"):
        return None
    key, health = view.get("attempt_id"), desk.health
    status = view.get("status")
    if original is None:
        original = desk.plans.rows.get(key, (None,))[0]
        if not original and key == desk.attempt_key:
            original = desk.record
    session = ((original or {}).get("gold_read") or {}).get("session")
    window = review_evidence(view)
    if (original and (desk.saved or {}).get("Status") in ("Matched", "Confirmed", "Verified")
            and saved_for(desk.saved, original)):
        return Feedback("Settlement saved in Trade history",
                        "These order observations are separate from saved totals.", withheld=True)
    if (view.get("confidence") in ("conflict", "uncertain") or (window or {}).get("disputed")
            or (view.get("collection") or {}).get("disputed")):
        if "source catch-up pending" in view.get("issues", ()) and view.get("confidence") != "conflict":
            return _unavailable("An earlier reading was incomplete. No verified settlement was published.")
        if view.get("confidence") == "uncertain" and set(view.get("issues", ())).intersection(
            ("matching card predates alert", "capture coverage expired")
        ):
            return _unavailable(_reason(view, {}))
        return _unavailable("Conflicting evidence. Check open orders and collections before posting again.")
    recorder = health.get("recorder") or {}
    ended = isinstance(recorder, dict) and recorder.get("state") == "ended"
    incomplete = health.get("backlog") or key in (health.get("retry_attempts") or ())
    snapshot = (desk.plans.problem or not desk_journal.current(health, now, session)
                or health.get("state", "active") != "active")
    waiting = _pending(view, snapshot or incomplete) if pending(view) else None
    if waiting and (not window or incomplete or snapshot):
        return waiting
    if (status == "awaiting_wallet" and (view.get("collection") or {}).get("withdrawals")
            and (snapshot or incomplete)):
        return Feedback("Pickups recorded   ·   Settlement and profit unverified",
                        "Journal snapshot only. No confirmed closing wallet match.", withheld=True)
    if incomplete:
        return _unavailable("Journal incomplete. Check outstanding orders in the exchange.")
    if snapshot:
        if status == "reconciled" and view.get("totals") and view.get("confidence") == "corroborated":
            return Feedback("Wallet matched at last read", "Journal snapshot only. See Trade history for saved totals.",
                            withheld=True)
        if ended:
            return _unavailable("Session ended. " + _reason(view, {}) if view.get("issues")
                                else "Session ended. Only the last journal snapshot is available.")
        return _unavailable("Journal snapshot only. Check the exchange for changes.")
    if status == "reconciled":
        return None
    if window:
        # The plan and activity snapshots are read separately. Never mix two revisions.
        matches = [v for v in desk.journal if v.get("attempt_id") == key]
        plan = desk.plans.rows.get(key)
        if not key or len(matches) > 1 or (matches and matches[0] != view) or (plan and plan[1] != view):
            return _unavailable("Journal readings disagree. Check open orders and collections.")
        sessions = view.get("sessions") or []
        observer = health["observer"].get("session")
        sources = {s for s in (session, observer, recorder.get("session"), *sessions) if s}
        if len(sources) != 1 or len(sessions) > 1:
            return _unavailable("Order identity or session differs. Check the exchange for changes.")
        sequence = window is view.get("observed_sequence")
        try:
            if original and (original["scan_id"] != view["scan"]
                             or stamp(original["timestamp"]) != stamp(view["alert_utc"])):
                return _unavailable("Order identity differs. Check the exchange for changes.")
            decoding = health.get("decode_pending_utc")
            if (decoding and (not health.get("decode_session") or health["decode_session"] in sources)
                    and stamp(decoding) <= stamp(window["wallet"]["end"])):
                return waiting or _unavailable("Order readings incomplete for this trade. Check open orders in game.")
            cards = _displays(view, window, sequence, sources.pop(), now)
        except (KeyError, IndexError, ValueError, TypeError, AttributeError, OSError, OverflowError):
            return _unavailable("Order display history incomplete. Check the exchange for changes.")
        if waiting:
            return waiting._replace(cards=cards, complete=sequence)
        check = window.get("route_check") or {}
        if isinstance(check, dict) and check.get("settled") is False:
            if check.get("status") == "historical_comparison":
                return Feedback("Historical comparison only   ·   Settlement and profit unverified",
                                _reason(view, window), cards, sequence)
            if check.get("status") == "wallet_corroborated" and window is view.get("review_window"):
                from desk_pages import amounts, quantity
                gold, delta = check.get("net_gold_spent"), check.get("wallet_delta")
                retries = check.get("replacements")
                if (type(gold) is int and isinstance(delta, dict) and delta
                        and all(isinstance(k, str) and type(n) is int for k, n in delta.items())
                        and isinstance(retries, list)):
                    detail = f"Wallet change    {amounts(delta)}    ·    {quantity(gold)} gold spent"
                    relists = f"   ·   {len(retries)} relist" + ("s" if len(retries) != 1 else "") if retries else ""
                    return Feedback("Route corroborated" + relists + "   ·   Individual fills unverified",
                                    detail + "    ·    Settlement unverified", cards)
        count = len(cards)
        if sequence:
            shown = "1 card shown complete" if count == 1 else f"{count} cards shown complete"
            summary = shown + "   ·   Collection unverified   ·   Settlement and profit unverified"
        else:
            shown = "1 card display" if count == 1 else f"{count} card displays"
            summary = shown + "   ·   Wallet check saved   ·   Settlement and profit unverified"
        return Feedback(summary, _reason(view, window), cards, sequence)
    if status == "review" or view.get("unassigned_cards"):
        return Feedback("Order links incomplete   ·   Settlement and profit unverified", _reason(view, {}))
    if status == "route_observed":
        prefix = "Collections observed" if (view.get("collection") or {}).get("complete") else "Exchange receipts observed"
        return Feedback(prefix + "   ·   Settlement and profit unverified",
                        "The receipts alone cannot establish the full wallet change.")
    if status == "awaiting_wallet":
        last = (view.get("orders") or [{}])[-1].get("last_pickup")
        if last and desk.paired:
            try:
                if stamp(last) <= desk.paired <= now:
                    return Feedback("Wallet check saved   ·   Settlement and profit unverified",
                                    "The journal has not matched this check to the pickups.")
            except (ValueError, TypeError, OSError, OverflowError):
                pass
    return None


def saved_for(row, record):
    """Match the ledger key before attaching a message to a forecast."""
    return (row.get("ScanID"), row.get("Session"), row.get("AlertUTC")) == (
        str(record.get("scan_id")), record.get("session"), record.get("timestamp")
    )


def saved_pending(desk, record):
    return (desk.saved or {}).get("Status") == "Pending" and saved_for(desk.saved, record)


def current(desk, now):
    if not desk.attempt_key:
        return None
    matches = [v for v in desk.journal if v.get("attempt_id") == desk.attempt_key]
    if len(matches) > 1:
        return _unavailable("Conflicting order records. Check open orders and collections.")
    if matches:
        return describe(desk, matches[0], now, desk.record)
