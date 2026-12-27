"""Read-only details for a held Currency visit. Never supply quantities to the editor."""
from dataclasses import dataclass
from datetime import datetime

from inventory_value import receipt_evidence


@dataclass(frozen=True)
class PartialCheck:
    stamp: str
    reason: str
    confirmed: dict  # name -> (bag, stash), from the shared receipt validator
    blocked: int
    visible: dict    # name -> (stash, bag), positive observations only
    examples: tuple

    @property
    def summary(self):
        return f"{len(self.confirmed)} confirmed · {self.blocked} blocked"

    def cells(self, name):
        """Stash, bag and total for display. Absent or ambiguous is never zero."""
        if name in self.confirmed:
            bag, stash = self.confirmed[name]
            return stash, bag, stash + bag
        stash, bag = self.visible.get(name, (None, None))
        return (f"≥{stash}" if stash else None, f"≥{bag}" if bag else None, None)


def partial_check(audit, saved):
    if not isinstance(audit, dict) or audit.get("source") != "currency_partial":
        return None
    scope = audit.get("coverage")
    at = audit.get("at")
    if (audit.get("partial_edit") or audit.get("invalid") or not isinstance(scope, dict)
            or scope.get("panel") != "currency_partial" or not isinstance(at, str)
            or scope.get("partial_at") != at):
        return None
    try:
        stamp = datetime.fromisoformat(at)
        if stamp.tzinfo is None:
            return None
        stamp = stamp.astimezone().strftime("%m/%d %H:%M:%S")
    except (ValueError, OSError, OverflowError):
        return None
    warnings = audit.get("warnings")
    reason = str(warnings[0]) if isinstance(warnings, (list, tuple)) and warnings else "Partial check"
    reason = reason.replace(" (unknown stack)", " · unknown item")
    blocked = audit.get("blocked")
    if not isinstance(blocked, (list, tuple)):
        return None
    confirmed = receipt_evidence(audit, saved)["splits"]
    observed = audit.get("visible")
    visible, examples = {}, []
    if isinstance(observed, dict):
        surfaces = [observed.get(k) for k in ("stash", "bag")]
        surfaces = [v if isinstance(v, dict) else {} for v in surfaces]
        before = audit.get("before")
        if not isinstance(before, dict):
            before = {}
        # Keep wallet order. A surface can show more than the retained total.
        # Never add surfaces, substitute a missing zero or reuse an older visit.
        names = dict.fromkeys([*before, *surfaces[0], *surfaces[1]])
        for name in names:
            if name in confirmed or not isinstance(name, str) or not name.strip():
                continue
            values = tuple(n if type(n) is int and n > 0 else None
                           for n in (v.get(name) for v in surfaces))
            if any(values):
                visible[name] = values
                old = saved.get(name)
                if type(old) is int and old >= 0 and old == before.get(name):
                    for label, count in zip(("Stash", "Bag"), values):
                        if count and count > old:
                            examples.append((name, label, count, old))
                            break
    return PartialCheck(stamp, reason, confirmed, len(blocked), visible, tuple(examples[:2]))
