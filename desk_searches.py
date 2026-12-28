"""Local discovery drafts. Only plans and library entries, never old quotes or scan authority."""
from dataclasses import dataclass
from itertools import islice
from typing import Iterator, NamedTuple

import market_search as search
import scan_planner as planner
import scan_protocol as files

PAGE = 5
_INVALID = (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError)


class Choice(NamedTuple):
    doc: dict
    count: int
    scan: int | None
    coverage: str
    seconds: int


def _coverage(path, session, scan, pairs):
    """A request alone says nothing about whether its markets were captured."""
    try:
        report = files.read(path.with_suffix(".coverage.json"))
        n = len(pairs)
        if (report["session"] == session and report["scan_id"] == scan
                and report["requested"] == n and [m["pair"] for m in report["markets"]] == pairs):
            if report["status"] == "early_stop":
                at = report["handoff"]["boundary"]
                if type(at) is int and 0 <= at <= n:
                    return f"Stopped at {at}/{n}"
            verified = report["verified"]
            if type(verified) is int and 0 <= verified <= n:
                if report["status"] == "partial":
                    return f"Partial · {verified}/{n} verified"
                if report["status"] == "complete" and verified == n:
                    return f"{n}/{n} verified"
    except _INVALID:
        pass
    return "Plan only"


def recent(profile):
    folder = profile / "live" / "plans"
    plans = []
    for path in folder.glob("desk-*-*.json"):
        session, _, number = path.stem.rpartition("-")
        if number.isdecimal() and planner.planned(session):
            plans.append((int(number), session, path))
    for scan, session, path in sorted(plans, reverse=True):
        try:
            request = planner.snapshot(profile, session, scan)
            if not planner.discovery(request) or request.get("target"):
                continue
            pairs = request["pairs"]
            draft = request.get("draft") or {}
            doc = search.document(
                draft.get("title") or f"Discovery {scan}",
                pairs if request.get("source") else draft.get("pairs", pairs),
                draft.get("pinned", ()),
                excluded=draft.get("excluded", ()), exclude_pairs=draft.get("exclude_pairs", ()),
            )
            chosen, marks, pins = planner.draft_pairs(doc)
            if chosen | marks != planner.normalize(pairs) or len(chosen | marks) != len(pairs):
                continue
            yield Choice(doc, len(pairs), scan, _coverage(path, session, scan, pairs),
                         planner.estimate(planner.ordered_groups(chosen | marks, pins)))
        except _INVALID:
            continue  # One unreadable request must not hide its neighbors.


@dataclass
class Shelf:
    tab: str
    rows: list
    offset: int = 0
    error: str = ""
    remaining: Iterator[Choice] | None = None
    loading: bool = False
    summary: object = None
    checked_only: bool = False
    outcomes: str = "Gains"
    inside: tuple | None = None
    return_offset: int = 0

    @property
    def size(self):
        return {"Opportunities": 4, "Winners": 3}.get(self.tab, PAGE)

    def items(self):
        if self.tab == "Winners":
            if self.outcomes == "Gains":
                return [r for r in self.rows if r.basis != "Completed"]
            return [r for r in self.rows if r.basis == self.outcomes]
        if self.inside:
            return [r for r in self.rows if r.identity[:3] == self.inside]
        return [r for r in self.rows if r.check] if self.checked_only else self.rows

    def visible(self):
        return self.items()[self.offset:self.offset+self.size]

    def page(self, at):
        # Read only through the next page boundary. A long history is never
        # walked again on a repaint, and existing rows cannot move mid-click.
        if self.remaining is not None:
            self.rows.extend(islice(self.remaining, max(0, at + PAGE + 1 - len(self.rows))))
        self.offset = at
        self.error = ""

    @classmethod
    def open(cls, profile, tab):
        shelf = cls(tab, [])
        try:
            if tab == "Recent":
                shelf.remaining = recent(profile)
                shelf.page(0)
            else:
                saved = search.Library(profile).load()
                for key in sorted(saved, key=str.casefold):
                    doc = saved[key]
                    pairs, marks, pins = planner.draft_pairs(doc)
                    shelf.rows.append(Choice(doc, len(pairs | marks), None, "Saved search",
                                             planner.estimate(planner.ordered_groups(pairs | marks, pins))))
        except _INVALID:
            shelf.error = f"Could not read {tab}. Check the local search files."
        return shelf
