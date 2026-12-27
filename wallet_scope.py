"""Project independent Currency + bag totals from the guarded reader's existing decisions.

No pixel access or dependence on the experimental observer. Only Reader.read
has checked the panel, layout and both surfaces. Never infer scope from
human-facing warnings or use a zero-filled Counter as a vacancy certificate.
"""
from collections import Counter
from dataclasses import dataclass, replace

from stash_coverage import STORAGE_REVISION, dedicated_page, minimum_only


PANEL = "currency_partial"


@dataclass(frozen=True)
class Evidence:
    warnings: tuple
    blocked: tuple
    unrestricted: bool
    # Keep the distribution too. A stack moving between cells breaks the
    # streak even if quantities happen to cancel in the two Counters.
    positions: tuple


def evidence(rows, warnings, aliases, layout, competition):
    from currency_tab import FIXED, TIER_SLOTS, FLEX, BAG
    import bag_units
    import stack_marks

    locked = [*FIXED, *TIER_SLOTS]
    if layout not in (1, 2) or len(rows) != len(locked) + len(FLEX) + len(BAG):
        return None
    blocked = set(aliases)
    wildcard = False
    positions = []
    issues = 0
    for i, (place, fixed, name, count, issue, score, _) in enumerate(rows):
        j = i - len(locked) - len(FLEX)
        if i < len(locked):
            if fixed != locked[i] or place != "Tab" or name not in (None, fixed):
                return None
        elif fixed or place != (f"Bag R{j//12+1} C{j%12+1}" if j >= 0 else f"Extra {j+len(FLEX)+1}"):
            return None
        if issue == "obscured":
            return None
        if not issue:
            # Same non-stack classification as a clear production pair.
            # None is never a stash vacancy.
            if name:
                if type(count) is not int or count <= 0:
                    return None
            elif not ((type(count) is int and count == 0) or (count is None and j >= 0)):
                return None
        elif issue == bag_units.SHARED and name in aliases and j >= 0:
            pass
        else:
            issues += 1
            if fixed:
                # This is a socket constraint, even when the icon failed.
                blocked.add(fixed)
            elif name and (issue == "digits" or issue.startswith(("over limit ", "abbreviated ", "decimal "))
                           or issue in ("highlighted", "unverified unit", "unit calibration")):
                blocked.add(name)
            elif issue == "icon" and not name:
                # A winning family with an unreadable Roman badge still
                # excludes other families. Never pick a tier or promote a
                # weak leader. Use only this tile's full-catalog result.
                pos = BAG[j] if j >= 0 else FLEX[j]
                candidate = competition.get(pos)
                ranks = candidate[2] if candidate else ()
                if (ranks and ranks[0] in stack_marks.FAMILIES and ranks[1] == score
                        and score >= .89 and score - ranks[2] >= .018):
                    blocked.add(ranks[0])
                    blocked.update(k for k, (base, _) in stack_marks.TIERS.items() if base == ranks[0])
                else:
                    wildcard = True
            else:
                wildcard = True
        if name or issue or count is None:
            positions.append((j, name, count, issue))
    if not issues or issues != len(warnings):
        return None
    return Evidence(tuple(warnings), tuple(sorted(blocked)), wildcard, (layout, *positions))


def project(reading, saved, prior, manual, corrections, at, last_clear):
    """Narrow the normal reconciliation to ordinary, independently complete names."""
    from currency_tab import FIXED, TIER_SLOTS
    from stash_coverage import reconcile

    facts = reading.scope
    if (not facts or reading.panel != "currency" or reading.unknown or reading.scope_issue()
            or not reading.warnings or reading.warnings != facts.warnings):
        return None
    # Reject a stale certificate after filtering, alias removal or rebasing.
    locked = FIXED.keys() | TIER_SLOTS.keys()
    if not locked <= reading.stash.keys() | set(reading.bag_aliases):
        return None
    tab, bag = Counter(), Counter()
    for i, name, n, issue in facts.positions[1:]:
        if name and not issue and name not in reading.bag_aliases:
            (bag if i >= 0 else tab)[name] += n
    if tab != Counter(reading.stash) or bag != Counter(reading.bag):
        return None

    # Apply exactly the clear reader's visible ownership convention. Don't
    # synthesize visits to hidden pages or replace their split with a partial.
    names = (locked | saved.keys() | tab.keys() | bag.keys()) & reading.stash.keys()
    blocked = set(facts.blocked)
    if facts.unrestricted:
        blocked.update(names)
    remote = set(prior.get("portable", ())) | set(prior.get("overlap", ()))
    remote.update(set(prior.get("held", ())) - set(prior.get("bag_aliases", ())))
    remote.update(k for k in names if dedicated_page(k))
    remote.update(k for v in prior.get("views", {}).values() for k in v.get("stacks", {}))
    manual = set(manual)
    safe = names - blocked - remote - manual - corrections
    # The projection is only for this event. Discard synthetic view metadata.
    limited = replace(reading, stash={k: tab[k] for k in sorted(safe)},
                      bag={k: bag[k] for k in sorted(safe)})
    updated, stash, split, _, opening = reconcile(limited, saved, prior, at)
    if opening or stash.keys() != safe or split.keys() != safe:
        return None
    # Names held for ownership outside the observed scope cannot regain
    # eligibility just because some unrelated number is now readable.
    deferred = set(prior.get("deferred", ())) - safe
    deferred.update(blocked | corrections)
    conflicts = {k for k in remote & names if saved.get(k, 0) != tab[k] + bag[k]}
    deferred.update(conflicts)
    held = (set(prior.get("held", ())) - safe) | set(reading.bag_aliases)
    held.update(k for k in remote & names if minimum_only(k) and (saved.get(k) or tab[k] or bag[k]))
    previous = prior.get("unresolved", {})
    unresolved = {k: v for k, v in previous.items() if k not in safe}
    for k in blocked | corrections | conflicts:
        # Never refresh a carried balance. Remember the last independent
        # confirmation, including one obtained during another partial.
        if k in unresolved:
            continue
        if k in corrections:
            stamp = None
        elif prior.get("panel") == PANEL:
            stamp = prior.get("partial_at") if k in prior["confirmed"] else None
        elif (not dedicated_page(k) and k not in remote | held | manual | set(prior.get("deferred", ()))):
            stamp = (last_clear if prior.get("panel") == "currency" else
                     prior.get("views", {}).get("currency", {}).get("at"))
        else:
            stamp = None
        unresolved[k] = stamp
    coverage = dict(prior, panel=PANEL, confirmed=sorted(safe), partial_at=at,
                    unresolved=unresolved, deferred=sorted(deferred), held=sorted(held),
                    manual=sorted(manual), bag_aliases=sorted(reading.bag_aliases),
                    corrections=sorted(corrections))
    # Only name a new split policy if we actually issued splits. A fully
    # blocked receipt retains the previous visit's coverage and no authority.
    if safe:
        coverage["storage_revision"] = STORAGE_REVISION
    coverage.pop("paired_items", None)
    # Keep sparse positive observations even if a free slot defeats every
    # total. These are lower bounds and must never become a bag baseline.
    audit = dict(source=PANEL, at=at, last_clear=last_clear, before=saved, unchanged=updated == saved,
                 stash=stash, bag=split, coverage=coverage, warnings=list(reading.warnings),
                 visible=dict(stash=dict(tab), bag=dict(bag)),
                 blocked=sorted(blocked), ownership_conflicts=sorted(conflicts),
                 unidentified=facts.unrestricted)
    return updated, audit


@dataclass(frozen=True)
class VisibleMinimum:
    """Positive units read on one paired visit. Never a balance or a free amount."""
    at: str
    stash: int | None
    bag: int | None

    @property
    def minimum(self):
        return sum(n for n in (self.stash, self.bag) if n is not None)


def visible_minimums(audit, *, written, after):
    """Read unconfirmed subtotals from one partial receipt or held page visit.

    Use the enclosing write and the later of the session boundary and previous
    visit as clock bounds. Pass after=None for a single historical inspection.
    Replace the entire result on each visit. No carry, delta or inferred zeros.
    Exact splits remain exclusively with inventory_value.ReceiptTimeline.
    """
    from inventory_value import _capture_time

    if not isinstance(audit, dict) or audit.get("partial_edit") or audit.get("invalid"):
        return {}
    scope, at = audit.get("coverage"), audit.get("at")
    if not isinstance(scope, dict) or not isinstance(at, str) or scope.get("invalid"):
        return {}
    capture, end, start = map(_capture_time, (at, written, after))
    if (capture is None or end is None or capture > end
            or after is not None and (start is None or capture <= start)):
        return {}

    panel = scope.get("panel")
    if panel == PANEL:
        visible = audit.get("visible")
        if (audit.get("source") != PANEL or scope.get("partial_at") != at
                or not isinstance(visible, dict) or "confirmed" not in scope):
            return {}
        stash, bag = visible.get("stash"), visible.get("bag")
        allowed = None
    else:
        # A clean check can still withhold a total for hidden storage.
        # Never read a cached sibling page or treat its absence as a zero.
        views = scope.get("views")
        if (panel not in ("currency", "essence", "ritual", "runes")
                or audit.get("source", "currency") != panel or audit.get("warnings")
                or "partial_at" in scope or "unidentified" in audit or not isinstance(views, dict)):
            return {}
        view = views.get(panel)
        if not isinstance(view, dict) or view.get("at") != at:
            return {}
        held = scope.get("held")
        if not isinstance(held, (list, tuple)) or any(not isinstance(k, str) for k in held):
            return {}
        allowed = set(held)
        stash, bag = view.get("stacks"), view.get("bag")
    if not isinstance(stash, dict) or not isinstance(bag, dict):
        return {}
    # A known identity with an unreadable count may have other intact stacks.
    # An alias or manual correction calls the attribution itself into question.
    excluded = (scope.get("confirmed", ()), scope.get("paired_items", ()), scope.get("bag_aliases", ()),
                scope.get("manual", ()), scope.get("corrections", ()))
    if any(not isinstance(group, (tuple, list)) or
           any(not isinstance(k, str) for k in group) for group in excluded):
        return {}
    result = {}
    for k in (stash.keys() | bag.keys()).difference(*excluded):
        if (isinstance(k, str) and k.strip() and (allowed is None or k in allowed)
                and all(type(v[k]) is int and v[k] > 0 for v in (stash, bag) if k in v)):
            result[k] = VisibleMinimum(at, stash.get(k), bag.get(k))
    return result
