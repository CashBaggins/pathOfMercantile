"""Read-only evidence for the wallet. Never supply quantities to the editor."""
from dataclasses import dataclass
from datetime import datetime
import math
import re

from inventory_value import ReceiptTimeline, _capture_time


@dataclass(frozen=True)
class PartialCheck:
    stamp: str
    reason: str
    confirmed: dict  # name -> (bag, stash), from the shared receipt validator
    blocked: int | None
    visible: dict    # name -> wallet_scope.VisibleMinimum
    examples: tuple
    before: dict     # persisted quantities before the check, independent of review rebasing

    @property
    def summary(self):
        if self.blocked is None:
            return f"{len(self.visible)} observed minimum" + ("s" if len(self.visible) != 1 else "")
        return f"{len(self.confirmed)} confirmed · {self.blocked} blocked"

    def cells(self, name):
        """The paired column alone distinguishes a confirmed total from a minimum."""
        if name in self.confirmed:
            bag, stash = self.confirmed[name]
            return stash, bag, stash + bag
        seen = self.visible.get(name)
        if seen:
            return seen.stash, seen.bag, f"≥{seen.minimum}"
        return None, None, None


def full_currency(sync):
    """last_read may refer to another tab. Only use it for the current Currency page."""
    if not sync:
        return None
    coverage = getattr(sync, "coverage", {})
    if coverage.get("panel") == "currency":
        return _capture_time(sync.last_read)
    return _capture_time(coverage.get("views", {}).get("currency", {}).get("at"))


_BAG_SLOT = r"Bag R[1-5] C(?:1[0-2]|[1-9])"


def hold_reason(warnings):
    """Summarize one physical slot. A blocked *balance* count is not a slot count."""
    if not isinstance(warnings, (list, tuple)) or not warnings or not isinstance(warnings[0], str):
        return ""
    match = re.fullmatch(rf"({_BAG_SLOT}|Tab|Extra [1-9]\d?) (?:\(([^()\r\n]{{1,120}})\)|obscured)", warnings[0])
    if not match:
        return ""
    place, detail = match.groups()
    name, _, issue = (detail or "").partition(" · ")
    if not detail:
        label = "Slot covered"
    elif name == "unknown stack":
        label = "May be empty" if issue == "unverified vacancy" else "unknown item"
    elif issue in ("unverified unit", "unit calibration", "icon", "highlighted", "unverified vacancy"):
        why = {"unverified unit": "Icon uncertain", "unit calibration": "No icon reference",
               "icon": "Icon unclear", "highlighted": "Highlighted", "unverified vacancy": "Empty slot unclear"}
        item = name + (" slot" if place == "Tab" else "?")
        label = f"{why[issue]} · {item}"
    elif issue in ("digits", "count") or (not issue and place != "Tab"):
        label = f"Count unclear · {name}"
    elif issue.startswith(("over limit ", "abbreviated ", "decimal ")):
        label = f"Check count · {name}"
    else:
        # Legacy fixed slots did not distinguish an icon failure from an unread count.
        label = f"Unclear · {name} slot" if place == "Tab" else f"Unclear · {name}?"
    more = f" · {len(warnings)-1} more" if len(warnings) > 1 else ""
    return f"{place}{more} · {label}"


def checked_hold(sync, reading, caption):
    """Only a successful paired check can report an intentional shared-icon exclusion."""
    if (not caption.endswith(" held") or not caption.startswith(("Saved · ", "Checked · "))
            or reading is None or sync.pending or sync.matches < 3 or reading != sync.handled):
        return None
    if reading.unknown:
        name = reading.unknown[0]
        return dict(text=f"{reading.panel.title()} tab · Slot unclear · {name}", excluded=False)
    if not reading.bag_aliases:
        return None
    name = reading.bag_aliases[0]
    # Only use the location from that same observation, never a prior bag arrangement.
    place = "Bag"
    for diagnostic in reading.diagnostics:
        slot = diagnostic.removesuffix(f" {name} · shared quest artwork")
        if slot != diagnostic and re.fullmatch(_BAG_SLOT, slot):
            place = slot
            break
    return dict(text=f"{place} · {name} · Shared quest icon · No action needed", excluded=True)


def latest_partial(receipts, start, end):
    """Display evidence only. Search persisted visits, including unchanged checks.

    A later failed attempt, edit or different page cannot refresh this clock.
    The live and replay checkpoints also cover full reads without ledger rows.
    """
    start = _capture_time(start)
    if start is None:
        return None
    for written, counts, audit in reversed(receipts):
        if written <= start:
            break
        if written > end or not isinstance(audit, dict) or audit.get("partial_edit") or audit.get("invalid"):
            continue
        scope = audit.get("coverage")
        at = _capture_time(audit.get("at"))
        if not isinstance(scope, dict) or scope.get("invalid") or at is None or not start < at <= written:
            continue
        if (scope.get("panel") == "currency" and audit.get("source", "currency") == "currency"
                and not audit.get("warnings")):
            break
        if audit.get("source") != "currency_partial":
            continue
        check = partial_check(audit, counts, written=written, after=audit.get("last_clear"))
        if check and check.confirmed:
            update = dict(at=at, checked=len(check.confirmed), held=check.blocked)
            if check.blocked and check.reason != "Partial check":
                update["detail"] = check.reason
            return update
    return None


def partial_check(audit, saved, *, written, after):
    """One persisted visit. Only isolated historical inspection can omit a lower bound."""
    if not isinstance(audit, dict) or audit.get("partial_edit") or audit.get("invalid"):
        return None
    scope = audit.get("coverage")
    at = audit.get("at")
    if not isinstance(scope, dict) or not isinstance(at, str):
        return None
    panel = scope.get("panel")
    if panel != audit.get("source", "currency"):
        return None
    if panel == "currency_partial":
        if scope.get("partial_at") != at or not isinstance(audit.get("blocked"), (list, tuple)):
            return None
        blocked = len(audit["blocked"])
        reason = hold_reason(audit.get("warnings")) or "Partial check"
    elif panel in ("currency", "essence", "ritual", "runes") and not audit.get("warnings"):
        blocked, reason = None, panel.title()
    else:
        return None
    capture, end, start = map(_capture_time, (at, written, after))
    if (capture is None or end is None or capture > end
            or after is not None and (start is None or capture <= start)):
        return None
    import wallet_scope
    minimums = getattr(wallet_scope, "visible_minimums", None)
    visible = minimums(audit, written=written, after=after) if minimums else {}
    if blocked is None and not visible:
        return None  # Keep the ordinary clear display when nothing is held.
    confirmed = ReceiptTimeline().observe(end, saved, audit)["splits"]
    before = audit.get("before") if isinstance(audit.get("before"), dict) else {}
    examples = []
    # Preserve wallet order. More detail belongs in Audit balances.
    for name, old in before.items():
        seen = visible.get(name)
        if seen and type(old) is int and 0 <= old < seen.minimum and saved.get(name) == old:
            label = "Seen" if seen.stash and seen.bag else "Stash" if seen.stash else "Bag"
            examples.append((name, label, seen.minimum, old))
            if len(examples) == 2:
                break
    stamp = datetime.fromtimestamp(capture).strftime("%m/%d %H:%M:%S")
    return PartialCheck(stamp, reason, confirmed, blocked, visible, tuple(examples), before)


def current_check(sync, report, started, *, pages=False):
    """Bind the reader to the latest wallet visit, never a price row or file time.

    Page details are requested only from the audit. A quantity-neutral page can
    have a newer checkpoint than the last wallet event, even after a reload.
    """
    if not sync or not report or (not sync.pending and not pages):
        return None
    prior_rows = reversed(report.receipts)
    written, counts, receipt = next(prior_rows, (None, None, None))
    if counts is not None and counts != {k: n for k, n in report.wallet.items() if n}:
        return None
    audit = sync.audit
    if sync.pending:
        # The live review can rebase "before". Keep persisted comparisons.
        if (not isinstance(receipt, dict) or not audit or receipt.get("source") != "currency_partial"
                or audit.get("source") != receipt["source"] or audit.get("at") != receipt.get("at")):
            return None
        boundaries = (sync.last_read, receipt.get("last_clear"))
    else:
        scope = sync.coverage
        panel = scope.get("panel")
        at = scope.get("views", {}).get(panel, {}).get("at")
        if panel not in ("currency", "essence", "ritual", "runes") or not at or not sync.last_read:
            return None
        boundaries = ()
        if not isinstance(receipt, dict) or receipt.get("at") != at:
            prior_rows = reversed(report.receipts)
            # Never stitch the old audit's splits onto a later page visit.
            written = sync.last_read
            receipt = (audit if audit and audit.get("at") == at and audit.get("coverage") == scope
                       else dict(at=at, coverage=scope, source=panel))
        elif receipt.get("coverage") != scope:
            return None
    # A standalone reader can establish a new observation during this run,
    # but cannot attach an old one to an unknown gameplay session.
    boundary = report.mark.get("SessionStart")
    if boundary is None:
        boundary = started
    cutoff = _capture_time(boundary)
    if cutoff is None:
        return None
    for stamp in boundaries:
        if stamp is not None:
            t = _capture_time(stamp)
            if t is None:
                return None
            cutoff = max(cutoff, t)
    for previous_write, _, previous in prior_rows:
        # Edits are boundaries at write time. For observations use capture
        # time, since a legitimate next capture can precede a delayed write.
        if isinstance(previous, dict) and previous and not previous.get("partial_edit"):
            prior = _capture_time(previous.get("at", previous_write))
        else:
            prior = previous_write
        if prior is not None and prior <= previous_write:
            cutoff = max(cutoff, prior)
    return partial_check(receipt, report.wallet, written=written, after=cutoff)


def quote_source(report, name):
    """Effective valuation source only. A missing report is not a refused quote."""
    if not report or "rates" not in report.mark:
        return None
    value = report.mark["rates"].get(name)
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        return "Missing"
    if name == "Divine Orb":
        return "Unit"
    if report.market and name in report.market.rates:
        return report.market.source
    return "Feed"


def quoted_labels(report):
    """Catalog coverage is independent of the held-only count on the wallet."""
    if not report or "rates" not in report.mark:
        return None
    from stack_marks import LIMITS
    from stash_coverage import dedicated_page
    groups = {"Omens": [], "Liquids": [], "Essences": [], "Runes": [], "Idols": [], "Cores": []}
    pages = {"delirium": "Liquids", "essence": "Essences", "runes": "Runes",
             "idols": "Idols", "soulcores": "Cores"}
    for name in LIMITS:
        group = "Omens" if name.startswith("Omen of ") else pages.get(dedicated_page(name))
        if group:
            groups[group].append(name)
    return {k: (sum(quote_source(report, n) != "Missing" for n in names), len(names))
            for k, names in groups.items() if names}
