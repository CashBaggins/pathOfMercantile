"""Human review of stable Currency pairs with localized fixed count failures.

Only original synchronous slot decisions can authorize a proposal. A saved
review is an Edit. It cannot establish a paired bag, a zero for hidden storage,
a full-wallet timestamp or new funding eligibility.
"""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone

import partial_replay


@dataclass(frozen=True)
class Evidence:
    counts: tuple
    questions: tuple
    repeated: tuple
    # Require the same occupied locations on all three polls. In particular
    # a moving unknown or a changed unreadable print breaks the streak.
    pattern: tuple


def evidence(rows, warnings, layout):
    """Rows are ordered same-frame results before counter projection."""
    if layout not in (1, 2):
        return None
    counts, questions, pattern = [], [], [layout]
    stacks = Counter()
    for location, fixed, name, count, issue, score, stamp in rows:
        if issue:
            if (issue != "digits" or not fixed or name != fixed or count is not None
                    or score is None or not .89 <= score <= 1.00001):
                return None
            counts.append(name)
        elif count is None or count == 0 and stamp is not None:
            if name or not location.startswith("Bag "):
                return None
            # Unnumbered gear is not positive proof of a vacancy.
            questions.append(location[4:])
        elif name and count:
            stacks[name] += 1
        pattern.append((location, fixed, name, count, stamp))
    if not counts or len(counts) != len(warnings):
        return None
    return Evidence(tuple(counts), tuple(questions), tuple(k for k, v in stacks.items() if v > 1),
                    tuple(pattern))


def proposal(reading, saved, prior, manual, stash, bag):
    """Intersect the normal reconciler with positively inspected locked sockets."""
    from currency_tab import FIXED, TIER_SLOTS

    facts = reading.review
    if (not facts or not reading.warnings or reading.unknown or reading.scope_issue()
            or reading.panel != "currency" or len(facts.counts) != len(reading.warnings)):
        return None
    locked = FIXED.keys() | TIER_SLOTS.keys()
    blocked = partial_replay.ownership(dict.fromkeys(locked, "currency"), prior)
    safe = (locked & stash.keys() & bag.keys()) - blocked.keys() - manual - set(facts.repeated)
    # A second stack of the unreadable name makes a single-slot correction
    # ambiguous. Do not add an inferred amount or prefill its visible minimum.
    if any(n not in safe or reading.stash[n] or reading.bag[n] for n in facts.counts):
        return None
    eligible = sorted(safe.difference(facts.counts))
    return dict(enter=list(facts.counts), verify=list(facts.questions),
                visible=eligible, held=sorted(saved.keys() - safe),
                split=sorted(set(facts.repeated) & locked))


def current(audit, saved):
    if not audit or audit.get("before") != saved or audit.get("partial_edit"):
        return None
    return audit.get("review")


def fields(saved, audit):
    """None means explicit entry required. No stale default for a failed count."""
    review = current(audit, saved)
    if not review:
        raise ValueError("Wallet changed. Reopen Currency before reviewing these totals.")
    fields = dict.fromkeys(review["enter"])
    for name in review["visible"]:
        total = audit["stash"][name] + audit["bag"][name]
        if total or name in saved:
            fields[name] = total
    return fields


def approval(saved, audit, entries, verified, coverage, last_read):
    """Validate only the editable scope. Keep hidden holdings byte-for-value."""
    expected = fields(saved, audit)
    review = audit["review"]
    if review["verify"] and not verified:
        raise ValueError("Check the listed bag cells for additional currency first.")
    if entries.keys() != expected.keys():
        raise ValueError("The review scope changed. Reopen Currency.")
    for name, value in entries.items():
        if expected[name] is None:
            if type(value) is not int or not 1 <= value <= 5000:
                raise ValueError(f"Enter the positive whole count shown for {name}.")
        elif expected[name] != value or type(value) is not int:
            raise ValueError("Observed totals changed. Reopen Currency.")
    updated = {**saved, **entries}
    # Keep the last confirmed views intact. An ordinary complete check of
    # the relevant scope clears deferrals through stash_coverage.reconcile.
    changed = {n for n in entries if saved.get(n) != entries[n]}
    deferred = set(coverage.get("deferred", ())) | changed | set(review["enter"]) | set(review["split"])
    result = dict(audit, source="partial_review", partial_edit=True, last_clear=last_read,
                  coverage=dict(coverage, deferred=sorted(deferred)),
                  entered={k: entries[k] for k in review["enter"]},
                  reviewed_at=datetime.now(timezone.utc).isoformat())
    return updated, result
