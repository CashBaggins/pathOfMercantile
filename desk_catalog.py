"""Local Discovery tabs. Market history is a source of names, never of scan authority."""
from dataclasses import dataclass

import desk_history
import desk_poll
import desk_searches
import desk_sequence
import market_search as search
import scan_planner as planner


TABS = ("Intelligent", "Themes", "Recent", "Favorites", "Opportunities", "Winners", "Fixed baskets")
HISTORY = ("Opportunities", "Winners")
LOCAL = ("Recent", "Favorites")


@dataclass(frozen=True)
class Preset:
    title: str
    doc: dict | None
    count: int = 0
    seconds: int = 0
    names: tuple = ()
    unavailable: int = 0
    problem: str = ""


def _filters(draft):
    doc = draft or {}
    return {key: doc.get(key, ()) for key in ("pinned", "excluded", "exclude_pairs")}


def _draft(title, markets, draft):
    filters = _filters(draft)
    return search.document(title, [*markets, *filters["pinned"]], **filters)


def _preset(title, doc, names=(), missing=0):
    chosen, marks, pins = planner.draft_pairs(doc)
    books = chosen | marks
    return Preset(title, doc, len(books), planner.estimate(planner.ordered_groups(books, pins)),
                  tuple(names), missing)


def _fixed(draft):
    rows = []
    for title, count in reversed(planner.OPTIONS.items()):
        try:
            doc = _draft(title, planner.CROSSES[:count], draft)
            rows.append(_preset(title, doc))
        except ValueError as exc:
            rows.append(Preset(title, None, problem=str(exc)))
    return rows


def _themes(draft):
    # Expand full themes from installed coverage only. Hourly research is optional.
    import market_themes as themes

    catalog = themes.read_json(themes.ROOT / "currency_extras.json")
    fees = themes.read_json(themes.ROOT / "currency_gold_lookup.json")
    selectors, _ = planner.coverage()
    first = {"craft": "Crafting", "omens": "Omens", "perfect": "Perfect orbs",
             "emotions": "Liquid Emotions", "essences": "Essences"}
    base = _draft("Theme", (), draft)
    rows = []
    for key in dict.fromkeys([*first, *themes.THEMES]):
        if key == "explore":  # The competing open catalog is on Intelligent.
            continue
        title = first.get(key, key.replace("_", " ").title())
        try:
            report = themes.build(key, catalog=catalog, selectors=selectors, fees=fees, base=base)
            if not report["draft"]:
                rows.append(Preset(title, None, problem="No additions available with these filters and selectors"))
                continue
            doc = dict(report["draft"], title=title)
            rows.append(_preset(title, doc, [s["item"] for s in report["steps"]], len(report["research_only"])))
        except desk_history.INVALID as exc:
            rows.append(Preset(title, None, problem=str(exc)))
    return rows


def _load(reader, profile, tab, draft):
    reader.stage("local discovery library")
    if tab == "Themes":
        return _themes(draft), None
    if tab == "Opportunities":
        return desk_history.opportunities(profile)
    return desk_history.winners(profile)


class Browser:
    """One read at a time, and only while browsing. No Tk access by the worker."""
    def __init__(self):
        self.reader = desk_poll.Reader("Discovery library", _load)
        self.pending = None
        self.reset()

    def reset(self):
        self.pages = {}
        self.picks = {}
        self.combined = None

    def open(self, desk, tab):
        if desk.shelf is None:
            self.reset()
        if tab in LOCAL:
            desk.shelf = desk_searches.Shelf.open(desk.sequence.profile, tab)
        elif tab == "Fixed baskets":
            desk.shelf = desk_searches.Shelf(tab, _fixed(desk.draft))
        else:
            if tab not in self.pages or (self.pages[tab].error and not self.pages[tab].rows):
                self.pages[tab] = desk_searches.Shelf(tab, [], loading=True)
            desk.shelf = self.pages[tab]
            self.poll(desk)

    def poll(self, desk):
        changed = False
        if self.pending is not None:
            reply = self.reader.take()
            if reply is None:
                return False
            dest, self.pending = self.pending, None
            dest.loading = False
            if reply.error:
                dest.error = "Local data unavailable. Select the tab again to retry."
            else:
                dest.rows, dest.summary = reply.value
            changed = desk.shelf is dest
        shelf = desk.shelf
        if shelf and shelf.loading and self.reader.request(desk.sequence.profile, shelf.tab, desk.draft):
            self.pending = shelf
        return changed

    def toggle(self, desk, item):
        shelf = desk.shelf
        chosen = dict(self.picks)
        if item.identity in chosen:
            del chosen[item.identity]
        else:
            chosen[item.identity] = item
        combined = None
        if chosen:
            pairs = set().union(*(i.markets for i in chosen.values()))
            doc = _draft("Route history", pairs, desk.draft)
            combined = desk_sequence.checked(doc, desk)
        self.combined = combined
        self.picks = chosen
        shelf.error = ""

    def action(self, desk, target):
        feed = desk.sequence
        if not feed or desk.progress or desk.edit is not None or desk.picker is not None:
            return
        feed.touch()
        key = target[1]
        shelf = desk.shelf
        if key in ("Intelligent", "back"):
            desk.shelf = None
            self.reset()
            return
        if key in TABS:
            self.open(desk, key)
            return
        if not shelf or target[2] is not shelf:
            return
        if key == "page":
            if 0 <= target[3] < len(shelf.items()):
                shelf.page(target[3])
            return
        if key == "outcome":
            shelf.outcomes = target[3]
            shelf.page(0)
            return
        if key == "filter":
            if shelf.inside:
                shelf.inside = None
                shelf.page(shelf.return_offset)
            else:
                shelf.checked_only = not shelf.checked_only
                shelf.page(0)
            return
        try:
            if key == "combine":
                if not self.combined or self.combined is not target[3]:
                    return
                doc = self.combined[0]
                recalled = None
            else:
                row = target[3]
                if not any(i is row for i in shelf.visible()):
                    return
                if key == "inside":
                    shelf.inside = row.identity[:3]
                    shelf.return_offset = shelf.offset
                    shelf.page(0)
                    return
                if key == "toggle":
                    self.toggle(desk, row)
                    return
                if key != "stage" or not row.doc:
                    return
                doc = row.doc
                recalled = row if shelf.tab in LOCAL else None
            desk.refresh_coverage()
            desk.use_search(desk_sequence.checked(doc, desk)[0])
            desk.recalled = recalled
            desk.shelf = None
            feed.note = ""
            feed.invalidate()
            self.reset()
        except desk_history.INVALID as exc:
            shelf.error = str(exc)
