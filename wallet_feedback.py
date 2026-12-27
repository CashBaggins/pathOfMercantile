"""Read-only evidence for the wallet. Never supply quantities to the editor."""
from dataclasses import dataclass
from datetime import datetime
import math

from inventory_value import ReceiptTimeline, _capture_time


@dataclass(frozen=True)
class PartialCheck:
    stamp: str
    reason: str
    confirmed: dict  # name -> (bag, stash), from the shared receipt validator
    blocked: int
    visible: dict    # name -> wallet_scope.VisibleMinimum
    examples: tuple
    before: dict     # persisted quantities before the check, independent of review rebasing

    @property
    def summary(self):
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


def partial_check(audit, saved, *, written, after):
    """One persisted visit. Only isolated historical inspection can omit a lower bound."""
    if not isinstance(audit, dict) or audit.get("source") != "currency_partial":
        return None
    scope = audit.get("coverage")
    at = audit.get("at")
    if (audit.get("partial_edit") or audit.get("invalid") or not isinstance(scope, dict)
            or scope.get("panel") != "currency_partial" or not isinstance(at, str)
            or scope.get("partial_at") != at):
        return None
    capture, end, start = map(_capture_time, (at, written, after))
    if (capture is None or end is None or capture > end
            or after is not None and (start is None or capture <= start)):
        return None
    warnings = audit.get("warnings")
    reason = str(warnings[0]) if isinstance(warnings, (list, tuple)) and warnings else "Partial check"
    reason = reason.replace(" (unknown stack)", " · unknown item")
    blocked = audit.get("blocked")
    if not isinstance(blocked, (list, tuple)):
        return None
    confirmed = ReceiptTimeline().observe(end, saved, audit)["splits"]
    import wallet_scope
    minimums = getattr(wallet_scope, "visible_minimums", None)
    visible = minimums(audit, written=written, after=after) if minimums else {}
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
    return PartialCheck(stamp, reason, confirmed, len(blocked), visible, tuple(examples), before)


def current_check(sync, report, started):
    """Bind the reader to the latest wallet receipt, never a price row or file time."""
    if not sync or not sync.pending or not report or not report.receipts:
        return None
    written, counts, receipt = report.receipts[-1]
    audit = sync.audit
    # The live review can rebase "before" after a save. Only display the
    # persisted observations, including the original comparison amounts.
    if (not isinstance(receipt, dict) or not audit or receipt.get("source") != "currency_partial"
            or audit.get("source") != receipt["source"] or audit.get("at") != receipt.get("at")
            or counts != {k: n for k, n in report.wallet.items() if n}):
        return None
    # A standalone reader can establish a new observation during this run,
    # but cannot attach an old one to an unknown gameplay session.
    boundary = report.mark.get("SessionStart")
    if boundary is None:
        boundary = started
    cutoff = _capture_time(boundary)
    if cutoff is None:
        return None
    for stamp in (sync.last_read, receipt.get("last_clear")):
        if stamp is not None:
            t = _capture_time(stamp)
            if t is None:
                return None
            cutoff = max(cutoff, t)
    prior_rows = reversed(report.receipts)
    next(prior_rows)
    for previous_write, _, previous in prior_rows:
        # Edits are boundaries at write time. For observations use capture
        # time, since a legitimate next capture can precede a delayed write.
        if previous and not previous.get("partial_edit"):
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
