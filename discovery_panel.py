"""Navigation and local history views on the existing 800 × 366 desk."""
from collections import Counter

from desk_catalog import HISTORY, LOCAL, TABS
from desk_pages import duration
from wallet_panel import AMBER, BOLD, GOLD, HEADER, MUTED, SERIF, TEAL, TEXT
import desk_sequence
import route_panel
import scan_planner as planner



def tabs(p, active="Intelligent", y=88):
    p.rule(y + 15)
    for x, width, name in zip((25, 134, 225, 304, 413, 549, 660), (87, 71, 62, 83, 118, 83, 114), TABS):
        selected = name == active
        p.text(x, y, name, 15, GOLD if selected else MUTED, BOLD, limit=width)
        if selected:
            p.draw.rectangle((x, y+14, x+width-6, y+16), fill=GOLD)
        if not selected or active != "Intelligent":
            p.hits.append(((x-5, y-14, x+width, y+14), ("library", name)))


def _short(asset):
    return (planner.label(asset).removeprefix("Omen of ").replace("Essence of ", "")
            .replace("Orb of Augmentation", "Aug").replace("Orb of Transmutation", "Trans")
            .replace("Simulacrum Splinter", "Sim. Splinter"))


def _searches(p, shelf):
    if shelf.tab in LOCAL:
        recent = shelf.tab == "Recent"
        p.line(106, [(28, 57, "SCAN" if recent else ""), (88, 126, "SEARCH"), (225, 179, "INCLUDES"),
                     (-539, 123, "LAST RESULT" if recent else "PINS"),
                     (-618, 74, "MARKETS"), (-706, 78, "EST. TIME")])
        visible = shelf.visible()
        scopes = [set().union(*row.doc["pairs"]).difference(planner.ANCHORS) for row in visible]
        # Repeated Open catalog titles are common. Show examples that set these drafts apart.
        frequency = Counter(name for scope in scopes for name in scope)
        for i, (row, names) in enumerate(zip(visible, scopes)):
            y = 137 + i*34
            p.row(y, i, ("library", "stage", shelf, row), h=34)
            status = AMBER if recent and not row.coverage[0].isdigit() else TEAL if recent else TEXT
            coverage = (row.coverage.removeprefix("Partial · ").replace("Stopped at", "Stopped")
                        if recent else str(len(row.doc["pinned"])))
            samples = sorted(names, key=lambda n: (frequency[n], len(_short(n)), n))[:2]
            sample = ", ".join(map(_short, samples)) or "Core markets"
            p.text(225, y, sample, 14, MUTED, limit=177)
            p.line(y, [(28, 52, str(row.scan) if recent else "Saved", MUTED, 14),
                       (88, 130, desk_sequence.selected_title(row.doc), TEXT, 15),
                       (-539, 127, coverage, status, 14), (-618, 65, str(row.count), TEXT),
                       (-706, 78, duration(row.seconds), TEXT), (-768, 54, "Use", GOLD)])
        return
    themed = shelf.tab == "Themes"
    p.line(106, [(28, 170, "THEME" if themed else "FIXED BASKET"),
                 (217, 190, "INCLUDES"), (-529, 97, "AVAILABLE" if themed else ""),
                 (-616, 77, "MARKETS"), (-706, 78, "EST. TIME")])
    for i, row in enumerate(shelf.visible()):
        y = 137 + i*34
        p.row(y, i, ("library", "stage", shelf, row) if row.doc else None, h=34)
        p.text(28, y, row.title, 16, TEXT, BOLD, limit=181)
        if row.problem:
            p.text(217, y, row.problem, 14, AMBER, limit=550)
            continue
        names = row.names or sorted(set().union(*row.doc["pairs"]))
        examples = sorted(map(_short, names), key=lambda name: (len(name), name))
        sample = ", ".join(examples[:2] if themed else examples)
        p.text(217, y, sample, 14, MUTED, limit=207 if themed else 301)
        if themed:
            n = len(names)
            p.text(529, y, f"{n} / {n+row.unavailable}", 15, AMBER if row.unavailable else TEXT,
                   BOLD, right=True, limit=92)
        p.line(y, [(-616, 66, str(row.count), TEXT), (-706, 78, duration(row.seconds), TEXT), (-768, 53, "Use", GOLD)])


def library(p, d):
    shelf = d.shelf
    tab = shelf.tab
    if tab in HISTORY:
        route_panel.render(p, d)
        return
    p.draw.rectangle((0, 0, 799, 46), fill=HEADER)
    p.text(25, 22, "Discovery", 23, GOLD, SERIF)
    p.text(155, 24, "LOCAL SEARCHES", 12, MUTED, BOLD)
    items = shelf.items()
    start = shelf.offset
    size = shelf.size
    if len(items) > size:
        page = f"{start+1}–{min(start+size,len(items))}"
        if not shelf.remaining:
            page += f" / {len(items)}"
        p.text(506, 22, page, 13, MUTED, right=True, limit=74)
        p.button(517, 7, 74, "Previous", ("library", "page", shelf, start-size) if start else None)
        p.button(600, 7, 72, "Next", ("library", "page", shelf, start+size) if start+size < len(items) else None)
    p.button(696, 7, 78, "Back", ("library", "back"))
    tabs(p, tab, 66)
    if shelf.loading:
        p.text(26, 167, "Reading local " + tab.lower() + "…", 17, MUTED)
    elif not items:
        message = {"Favorites": "Save a search in Edit search to see it here.",
                   "Recent": "No local discovery plans yet.",
                   "Themes": "No local themes available."}
        p.text(26, 166, "Could not read this view." if shelf.error else message.get(tab, "No searches here."), 17, TEXT)
    else:
        _searches(p, shelf)
    p.rule(293)
    if shelf.error:
        p.text(25, 313, shelf.error, 15, AMBER, BOLD, limit=747)
        p.text(25, 339, "Other searches remain available.", 14, MUTED)
    else:
        text = {"Recent": "Reopen the full request, including missed markets.",
                "Favorites": "Reuse saved markets, pins and exclusions. Save or rename in Edit search.",
                "Fixed baskets": "Use a fixed set of markets with your current pins and exclusions.",
                "Themes": "Full themes use installed coverage, current pins and exclusions."}
        p.text(26, 314, text[tab], 15, TEXT, BOLD)
        p.text(26, 340, "Use the selected markets in a fresh scan. Trading stays manual.", 14, MUTED)
