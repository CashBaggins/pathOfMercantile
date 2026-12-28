"""Navigation and local history views on the existing 800 × 366 desk."""
from collections import Counter

from desk_catalog import HISTORY, LOCAL, TABS
from desk_pages import duration, quantity, PINK
from wallet_panel import AMBER, BOLD, GOLD, HEADER, MUTED, SERIF, TEAL, TEXT
import desk_sequence
import scan_planner as planner

CYAN = "#96d7df"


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


def _route(row):
    names = list(map(_short, row.route))
    return " → ".join(names + names[:1])


def _check(p, row, shelf, picked, i, y, height):
    selected = row.identity in picked
    p.row(y, i, selected=selected, h=height)
    left, top, right, bottom = 21, y-height//2, 779, y+height//2-1
    action = ("library", "toggle", shelf, row)
    if shelf.tab == "Opportunities" and not shelf.inside:
        p.hits.append(((left, top, 51, bottom), action))
        left = 164
    p.hits.append(((left, top, right, bottom), action))
    p.draw.rounded_rectangle((28, y-8, 44, y+8), radius=2, outline=TEAL if selected else MUTED)
    if selected:
        p.draw.line([(31, y), (35, y+4), (41, y-4)], fill=TEAL, width=2)


def _div(value):
    return f"{value:.4f}" if value >= 0.0001 else "<0.0001"


def _opportunities(p, shelf, picks):
    p.line(106, [(56, 108, "SCAN · BOOKS"), (170, 280, "HISTORICAL ROUTE"),
                 (-559, 95, "QUOTE (DIV)"), (-768, 190, "FOCUSED CHECK (DIV)")])
    for i, row in enumerate(shelf.visible()):
        y = 140 + 43*i
        if not shelf.inside:
            p.hits.append(((52, y-20, 163, y+20), ("library", "inside", shelf, row)))
        _check(p, row, shelf, picks, i, y, 43)
        check = row.check
        partial = row.verified != row.requested
        p.line(y-9, [(56, 38, str(row.scan), TEXT if shelf.inside else GOLD), (99, 61, f"{row.verified}/{row.requested}",
                      AMBER if partial else MUTED, 14), (170, 301, _route(row), TEXT),
                     (-559, 80, _div(row.quote), CYAN, 16)])
        p.text(56, y+9, row.at.astimezone().strftime("%b %d  %H:%M"), 12, MUTED)
        names = [v for v in row.route if v not in planner.ANCHORS]
        p.text(170, y+9, " · ".join(names) or "Core markets", 13, MUTED, limit=275)
        p.text(559, y+9, f"{row.gold:,} gold", 12, MUTED, right=True, limit=104)
        if not check:
            p.text(768, y, "No linked check", 14, MUTED, right=True)
            continue
        p.text(591, y-9, f"Scan {check.scan}", 14, MUTED, BOLD, limit=75)
        if check.quote is None:
            p.text(768, y-9, check.status, 15, AMBER, BOLD, right=True)
            p.text(768, y+9, "No positive quote" if check.status == "Gone" else "Check incomplete",
                   13, MUTED, right=True)
        else:
            p.text(768, y-9, _div(check.quote), 16, CYAN, BOLD, right=True, limit=99)
            detail = (f"Size {row.size:,} → {check.size:,} {planner.label(row.route[0])}"
                      if row.size != check.size else f"{check.gold:,} gold at recheck")
            p.text(768, y+9, detail, 13, TEXT, right=True, limit=195)


    if shelf.inside and len(shelf.visible()) <= 3:
        checked = next((row for row in shelf.visible() if row.check and row.check.gold is not None), None)
        if checked:
            check = checked.check
            p.text(27, 263, f"Scan {check.scan}    ·    {checked.gold:,} → {check.gold:,} gold quoted", 15, GOLD)
            p.text(771, 263, "Check settlement in Trade history", 14, MUTED, right=True)
        else:
            p.text(27, 263, "No positive focused quote linked to these choices.", 15, MUTED)


def _winners(p, shelf, picks):
    p.line(106, [(56, 221, "ROUTE · ALERT TIME"), (-378, 94, "QUOTE (DIV)"), (-486, 100, "GAIN (DIV)"),
                 (509, 125, "NET UNITS"), (-768, 121, "GOLD SPENT")])
    for i, row in enumerate(shelf.visible()):
        y = 143 + 51*i
        _check(p, row, shelf, picks, i, y, 51)
        gain = _div(row.mark) if row.mark is not None else "—"
        if row.basis == "Reported" and row.mark is not None:
            gain = f"est. {row.mark:g}"
        cost = f"{row.gold:,}" if row.gold is not None else "—"
        p.line(y-10, [(56, 235, _route(row), TEXT), (-378, 78, _div(row.quote), TEXT, 16),
                      (-486, 92, gain, CYAN, 16), (-768, 115, cost, GOLD, 16)])
        p.text(56, y+11, f"Scan {row.scan}   ·   {row.at.astimezone():%b %d  %H:%M}", 13, MUTED, limit=201)
        source = {"Verified": "Verified", "Reported": "Reported win", "Reconstructed": "Reconstructed gain",
                  "Completed": "Completed · profit unknown"}[row.basis]
        p.text(486, y+11, source, 14, TEAL if row.basis == "Verified" else MUTED, BOLD, right=True, limit=220)
        if row.refunded:
            detail = "Partial · " if row.fills.startswith("Partial") else ""
            p.text(768, y+11, f"{detail}{row.refunded:,} back", 12, MUTED, right=True, limit=121)
        elif row.fills:
            p.text(768, y+11, row.fills, 12, MUTED, right=True, limit=121)
        changes = sorted(row.net, key=lambda pair: pair[1] < 0)
        if not changes:
            p.text(509, y-10, "—", 15, MUTED)
        for j, (name, qty) in enumerate(changes[:3]):
            yy = y-10+21*j if len(changes) <= 2 else y-17+16*j
            label = f"{quantity(qty)} {_short(name)}"
            if j == 2 and len(changes) > 3:
                label = f"{len(changes)-2} more in history"
            p.text(509, yy, label, 15 if len(changes) <= 2 else 13, TEAL if qty > 0 else PINK, BOLD, limit=135)
    info = shelf.summary
    if info is not None:
        coverage = ("Ledger unavailable" if info["Ledger unavailable"] else
                    "Some history unavailable" if info["Missing"] else "Coverage incomplete")
        p.text(26, 282, f"{info['Verified']} verified   ·   {info['Reported']} reported   ·   "
               f"{info['Reconstructed']} reconstructed   ·   {coverage}", 13, MUTED, BOLD)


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
    p.draw.rectangle((0, 0, 799, 46), fill=HEADER)
    p.text(25, 22, "Discovery", 23, GOLD, SERIF)
    detail = {"Opportunities": "SAVED QUOTES", "Winners": "VERIFIED TRADES"}.get(tab, "LOCAL SEARCHES")
    if tab == "Winners" and shelf.summary is not None:
        for x, width, mode in ((148, 72, "Gains"), (226, 77, "Verified"), (309, 118, "Completed")):
            label = mode if mode != "Completed" else f"Completed ({shelf.summary['Completed']})"
            p.button(x, 7, width, label, ("library", "outcome", shelf, mode), shelf.outcomes == mode)
    else:
        p.text(155, 24, detail, 12, MUTED, BOLD)
    items = shelf.items()
    start = shelf.offset
    size = shelf.size
    if shelf.inside:
        p.button(295, 7, 132, "Back to list", ("library", "filter", shelf))
    elif tab == "Opportunities" and shelf.rows:
        p.button(295, 7, 132, "All quotes" if shelf.checked_only else "Rechecked only", ("library", "filter", shelf))
    if len(items) > size:
        page = f"{start+1}–{min(start+size,len(items))}"
        if not shelf.remaining:
            page += f" / {len(items)}"
        p.text(506, 22, page, 13, MUTED, right=True, limit=74)
        p.button(517, 7, 74, "Previous", ("library", "page", shelf, start-size) if start else None)
        p.button(600, 7, 72, "Next", ("library", "page", shelf, start+size) if start+size < len(items) else None)
    p.button(696, 7, 78, "Back", ("library", "back"))
    tabs(p, tab, 66)
    picks = d.catalog.picks
    if shelf.loading:
        p.text(26, 167, "Reading local " + tab.lower() + "…", 17, MUTED)
    elif not items:
        message = {"Favorites": "Save a search in Edit search to see it here.",
                   "Recent": "No local discovery plans yet.",
                   "Opportunities": "No supported quotes in this view.",
                   "Winners": "No matching outcomes in this view."}
        p.text(26, 166, "Could not read this view." if shelf.error else message.get(tab, "No searches here."), 17, TEXT)
    if tab == "Opportunities":
        _opportunities(p, shelf, picks)
    elif tab == "Winners":
        _winners(p, shelf, picks)
    else:
        _searches(p, shelf)
    p.rule(293)
    if shelf.error:
        p.text(25, 313, shelf.error, 15, AMBER, BOLD, limit=747)
        p.text(25, 339, "Other searches remain available.", 14, MUTED)
    elif tab in HISTORY and picks:
        _, n, seconds = d.catalog.combined
        total = sum(len(r.markets) for r in picks.values())
        p.line(314, [(26, 89, f"{len(picks)} route" + ("s" if len(picks) != 1 else ""), GOLD, 16),
                     (122, 174, f"{n} unique markets", TEAL, 16), (309, 165, "Est. " + duration(seconds), TEXT, 16)])
        p.text(26, 340, f"{total} before overlap and pins. Only markets carry forward.", 14, MUTED, limit=559)
        p.button(608, 313, 166, f"Stage {n} markets", ("library", "combine", shelf, d.catalog.combined), True)
    else:
        text = {"Recent": "Reopen the full request, including missed markets.",
                "Favorites": "Reuse saved markets, pins and exclusions. Save or rename in Edit search.",
                "Opportunities": "Select routes to combine. Choose a scan number to see all its quotes.",
                "Winners": ("Completed trades with profit unknown. Select to scan these markets again."
                            if shelf.outcomes == "Completed" else
                            "Reported gains are estimates. Other gains use the original alert rates."),
                "Fixed baskets": "Use a fixed set of markets with your current pins and exclusions.",
                "Themes": "Full themes use installed coverage, current pins and exclusions."}
        p.text(26, 314, text[tab], 15, TEXT, BOLD)
        gaps = tab == "Opportunities" and shelf.summary
        note = ("Gold is net of known refunds. A dash means unknown. View orders in Trade history."
                if tab == "Winners" else "Use the selected markets in a fresh scan. Trading stays manual.")
        p.text(26, 340, "Incomplete history. Only supported quotes are shown." if gaps else note, 14, MUTED)
