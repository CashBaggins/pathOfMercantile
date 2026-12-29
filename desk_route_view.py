"""Local view state. Picks remember the books on the clicked row across sorts and tabs."""
from itertools import combinations

import route_history as routes
import desk_sequence
import market_search as search
import scan_planner as planner

MODES = {"Opportunities": ("Last recheck", "Discovery"),
         "Winners": ("Pooled", "Last win", "Verified"), "Completed": ("Completed",)}
REVIEW = ("Routes", "Required", "Optional")


def _names(asset):
    return (asset + " " + planner.label(asset)).casefold()


def _matches(route, query):
    if query.isdecimal():
        return any(int(query) in (a.source.scan, a.check.scan if a.check else None) for a in route.events)
    return not query or any(all(word in _names(n) for word in query.split()) for n in route.key)


def _checked(desk, pairs):
    draft = desk.draft or {}
    pins = draft.get("pinned", ())
    doc = search.document("Route history", [*pairs, *pins], pins,
                          excluded=draft.get("excluded", ()), exclude_pairs=draft.get("exclude_pairs", ()))
    return desk_sequence.checked(doc, desk)


class View:
    """One bounded, on-demand snapshot shared by both history tabs."""
    def __init__(self, tab):
        self.revision = 0
        self.picks = {}
        self.combined = None
        self.required = frozenset()
        self.extras = ()
        self.added = set()
        self.select_tab(tab)

    def select_tab(self, tab):
        self.tab = tab
        self.mode = MODES[tab][0]
        self.section = None
        self.route = None
        self.menu = self.finding = self.only = False
        self.query = ""
        self.sort = "Div / 1M"
        self.offset = self.part = self.index = 0
        self.history = False
        self.revision += 1

    @property
    def size(self):
        return 4 if self.tab == "Opportunities" else 3

    def rows(self, groups):
        result = []
        query = self.query.strip().casefold()
        for group in groups:
            if self.only and group.key not in self.picks or not _matches(group, query):
                continue
            if query.isdecimal() and self.tab != "Opportunities":
                # Keep the selected attempt and its exact books even when other scans used this circuit.
                events = tuple(e for e in group.events if e.result and e.result.scan == int(query))
                group = routes.Route(group.key, events, group.covered)
            if self.tab == "Winners":
                # The row, drill-down and staged example must use the same qualifying attempts.
                group = routes.Route(group.key, group.results(self.mode), group.covered)
            event = group.pick(self.mode)
            if event:
                result.append(routes.Row.make(group, event, self.mode))
        result.sort(key=lambda r: (r.order(self.sort), r.event.at), reverse=True)
        return result

    def page(self, groups):
        if self.route:
            if self.history:
                return self.route.events, (self.index // 4)*4, 4
            return self.route.events, self.index, 1
        if self.section:
            if self.section == "Routes":
                items = list(self.picks.values())
            elif self.section == "Required":
                items = sorted(self.required, key=lambda p: (-self.uses(p), p))
            else:
                items = self.extras
            self.part = min(self.part, max(0, (len(items)-1)//4)*4)
            return items, self.part, 4
        items = self.rows(groups)
        self.offset = min(self.offset, max(0, (len(items)-1)//self.size)*self.size)
        return items, self.offset, self.size

    def uses(self, pair):
        return sum(pair in source.markets for source in self.picks.values())

    def select(self, desk, source=None, extra=None, clear=False):
        # Do not let a bad additional pick invalidate an already good draft.
        picks = {} if clear else self.picks.copy()
        if source:
            if not source.route or not source.markets:
                raise ValueError("No route recorded for this attempt.")
            key = routes.circuit(source.route)
            if key in picks:
                del picks[key]
            else:
                picks[key] = source
        if not picks:
            self.picks.clear()
            self.added.clear()
            self.extras, self.required, self.combined = (), frozenset(), None
            self.section = None
            self.only = False
            return
        markets = set().union(*(i.markets for i in picks.values()))
        doc, _, _ = _checked(desk, markets)
        chosen, marks, _ = planner.draft_pairs(doc)
        required = chosen | marks
        excluded = planner.normalize(doc.get("exclude_pairs", ()))
        # Only cross selected currencies. Funding, mark and pinned currencies
        # never expand the optional universe on their own.
        optional = set()
        for a, b in combinations(picks, 2):
            optional.update(planner.book(x, y) for x in a for y in b if x != y)
        optional -= required | excluded
        added = self.added & optional
        if extra is not None:
            if extra not in optional:
                raise ValueError("Selection changed. Review the markets again.")
            added ^= {extra}
        combined = _checked(desk, required | added)
        self.required, self.extras = required, sorted(optional)
        self.picks, self.added, self.combined = picks, added, combined

    def delta(self, desk, source=None, extra=None):
        try:
            if source:
                pairs = self.required | self.added | source.markets
            else:
                pairs = self.required | (self.added ^ {extra})
            seconds = _checked(desk, pairs)[2]
            return seconds - (self.combined[2] if self.combined else 0)
        except ValueError:
            return None

    def type_filter(self, char, key):
        if not self.finding:
            return False
        if key in ("Return", "Escape"):
            self.finding = False
            if key == "Escape":
                self.query = ""
        elif key == "BackSpace":
            self.query = self.query[:-1]
        elif char and char.isprintable() and len(self.query) < 64:
            self.query += char
        else:
            return False
        self.revision += 1
        self.offset = 0
        return True

    def action(self, desk, key, arg):
        self.revision += 1
        self.finding = key == "find"
        self.menu = not self.menu if key == "menu" else False
        if key == "tab":
            self.select_tab(arg)
        elif key == "mode":
            self.mode = arg
            self.offset = 0
        elif key == "reset":
            self.only, self.query, self.offset = False, "", 0
        elif key == "only":
            self.only, self.offset = not self.only, 0
        elif key == "sort":
            self.sort, self.offset = arg, 0
        elif key == "page":
            if self.route:
                self.index = arg
            elif self.section:
                self.part = arg
            else:
                self.offset = arg
        elif key == "toggle":
            self.select(desk, source=arg)
        elif key == "extra":
            self.select(desk, extra=arg)
        elif key == "inside":
            self.route = arg.route
            self.index = self.route.events.index(arg.event)
            self.history = self.mode == "Pooled" and len(self.route.wins) > 1
        elif key == "history":
            self.history = not self.history
        elif key == "event":
            self.index, self.history = arg, False
        elif key == "return":
            self.route, self.section = None, None
        elif key == "section":
            self.part, self.section = 0, arg
        elif key == "clear":
            self.select(desk, clear=True)
