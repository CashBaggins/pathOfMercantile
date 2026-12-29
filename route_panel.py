"""Gold efficiency and individual outcomes on the desk's existing 800 × 366 canvas."""
from desk_pages import duration, quantity, PINK
from desk_route_view import MODES, REVIEW
from wallet_panel import AMBER, BOLD, GOLD, HEADER, MUTED, RULE, SERIF, TEAL, TEXT
import scan_planner as planner

CYAN = "#96d7df"


def _label(asset):
    return (planner.label(asset).removeprefix("Omen of ").replace("Essence of ", "")
            .replace("Orb of Augmentation", "Aug").replace("Orb of Transmutation", "Trans")
            .replace("Simulacrum Splinter", "Sim. Splinter"))


def _route(names):
    return " → ".join(map(_label, names + names[:1]))


def _pair(edge):
    return " / ".join(map(_label, edge))


def _div(v):
    if v is None:
        return "—"
    if v < 0:
        return f"({_div(-v)})"
    return "<0.0001" if 0 < v < .0001 else f"{v:.4f}"


def _rate(v):
    if v is None:
        return "—"
    if v < 0:
        return f"({_rate(-v)})"
    return "<0.01" if 0 < v < .005 else f"{v:.2f}"


def _change(a, b):
    if a is None or b is None:
        return "—", MUTED
    return (f"({_rate(a-b)})", PINK) if b < a else (_rate(b-a), TEAL if b > a else MUTED)


def _net(p, x, y, changes, width):
    if not changes:
        p.text(x, y, "—", 15, MUTED)
    for i, (name, q) in enumerate(sorted(changes, key=lambda z: z[1] < 0)[:3]):
        label = f"{quantity(q)} {_label(name)}"
        if i == 2 and len(changes) > 3:
            label = f"{len(changes)-2} more · see log"
        p.text(x, y+(2*i-min(3, len(changes))+1)*8, label, 13, TEAL if q > 0 else PINK, BOLD, limit=width)


def _number(p, x, y, w, text, note="", color=TEXT, size=15):
    p.text(x, y-7 if note else y, text, size, MUTED if text == "—" else color, BOLD, right=True, limit=w)
    if note:
        p.text(x, y+9, note, 12, MUTED, right=True, limit=w)


def _result(p, x, y, gain):
    if not gain:
        note = ""
    elif gain.basis == "Completed":
        note = gain.confirmed or "Unknown"
    elif gain.basis == "Disputed":
        note = "Disputed"
    elif gain.mark is None:
        note = "Unknown"
    elif gain.rate is None:
        note = "Fee missing"
    else:
        note = "Estimated" if gain.basis == "Reconstructed" else gain.basis
    _number(p, x, y, 74, _rate(gain and gain.rate), note)


def _group(p, left, right, label):
    mid = (left+right)//2
    half = min((right-left)//2, len(label)*4+4)
    for a, b in ((left, mid-half), (mid+half, right)):
        if b > a:
            p.draw.line((a, 96, b, 96), fill=RULE)
    p.text(mid-half+4, 96, label, 12, TEXT, BOLD, limit=2*half-4)


def _checkbox(p, x, y, on):
    p.draw.rounded_rectangle((x, y-8, x+16, y+8), radius=2, outline=TEAL if on else MUTED)
    if on:
        p.draw.line([(x+3, y), (x+7, y+4), (x+14, y-5)], fill=TEAL, width=2)


def _ref(e):
    if e.check:
        return f"{e.quote.scan} → {e.check.scan}"
    return "Scan " + str(e.source.scan)


class Panel:
    def __init__(self, paint, desk):
        self.p = paint
        self.desk = desk
        self.view = desk.catalog.view
        self.shelf = desk.shelf

    def hit(self, box, key, value=None):
        self.p.hits.append((box, ("library", key, self.shelf, self.view.revision, value)))

    def button(self, x, y, w, label, key, value=None, active=False):
        self.p.button(x, y, w, label, ("library", key, self.shelf, self.view.revision, value), active)

    def pager(self, items, start, size):
        if not items:
            return
        end = min(start+size, len(items))
        label = str(start+1) if end == start+1 else f"{start+1}–{end}"
        self.p.text(691, 66, f"{label} / {len(items)}", 13, MUTED, right=True, limit=91)
        if start:
            self.button(703, 50, 33, "‹", "page", start-size)
        if end < len(items):
            self.button(743, 50, 33, "›", "page", end)

    def headings(self):
        p, v = self.p, self.view
        p.text(20, 23, "Discovery", 23, GOLD, SERIF)
        for x, w, tab in ((142, 133, "Opportunities"), (285, 85, "Winners"), (380, 107, "Completed")):
            count = sum(bool(row.listings if tab == "Opportunities" else row.pick(MODES[tab][0]))
                        for row in self.shelf.rows)
            active = v.tab == tab
            p.text(x, 23, f"{tab}  {count}", 15, GOLD if active else MUTED, BOLD, limit=w)
            if active:
                p.draw.rectangle((x, 44, x+w, 46), fill=GOLD)
            self.hit((x-3, 3, x+w, 45), "tab", tab)
        p.draw.rounded_rectangle((498, 8, 680, 38), radius=3, outline=GOLD if v.finding else RULE)
        q = v.query[-19:] + ("|" if v.finding else "")
        p.text(505, 23, q or "Currency or scan", 14, TEXT if q else MUTED, limit=146)
        self.hit((498, 8, 651, 38), "find")
        if v.query:
            p.text(659, 23, "×", 16, MUTED)
            self.hit((652, 8, 680, 38), "reset")
        p.button(694, 7, 83, "Back", ("library", "back"))
        if v.menu:
            choices = ["Div / 1M", "Div", "Recent", "Found" if v.tab == "Opportunities" else "Done"]
            for i, key in enumerate(choices):
                self.button(23+112*i, 50, 104, key, "sort", key, key == v.sort)
            return
        x = 21
        for mode in MODES[v.tab]:
            if mode == "Completed":
                p.text(25, 66, "Finished trades   ·   Latest per route", 14, MUTED)
                break
            w = 120 if mode == "Last recheck" else 102 if mode == "Discovery" else 73
            self.button(x, 50, w, "Latest" if mode == "Last win" else mode, "mode", mode, v.mode == mode)
            x += w+5
        self.button(265, 50, 121, f"Sort · {v.sort}", "menu")
        if v.picks:
            self.button(394, 50, 125, "Selected only", "only", active=v.only)

    def route_list(self, rows, start):
        p, v = self.p, self.view
        opp = v.tab == "Opportunities"
        checked = v.mode == "Last recheck"
        if opp:
            _group(p, 393, 609, "DIV / 1M GOLD")
            _group(p, 633, 756, "AT CHECK" if checked else "AT QUOTE")
            p.line(116, [(54, 228, "ROUTE · SCAN"), (-377, 55, "FOUND"), (-445, 61, "QUOTE"),
                         (-522, 68, "CHECK"), (-607, 76, "RESULT"), (-685, 65, "DIV"), (-756, 65, "GOLD")])
        else:
            title = {"Pooled": "KNOWN RETURNS", "Verified": "VERIFIED GAINS"}.get(v.mode, "LATEST RESULT")
            _group(p, 366, 610, title)
            p.line(116, [(54, 225, "ROUTE · TRADE"), (-344, 55, "DONE"),
                         (-442, 88, "DIV / 1M"), (-522, 73, "DIV"), (-606, 77, "GOLD"),
                         (623, 132, "NET UNITS")])
        if not rows:
            p.text(25, 164, "No matching routes in this view.", 16, TEXT)
            if v.only or v.query:
                self.button(25, 193, 120, "Reset filters", "reset")
            elif checked:
                self.button(25, 193, 159, "All discoveries", "mode", "Discovery")
        h = 40 if opp else 54
        for i, row in enumerate(rows[start:start+v.size]):
            group, e, a = row.route, row.event, row.source
            y = 130+h//2+i*h
            selected = group.key in v.picks
            p.row(y, i, selected=selected, h=h)
            if a.route:
                self.hit((21, y-h//2, 51, y+h//2-1), "toggle", a)
                self.hit((52, y-h//2, 779, y+h//2-1), "inside", row)
                _checkbox(p, 27, y, selected)
                p.text(768, y, "›", 17, MUTED)
            label = _ref(e) if opp else f"Scan {a.scan}"
            if v.mode == "Pooled" and len(group.wins) > 1:
                label = "Latest " + str(a.scan)
            text = f"{label} · {row.at.astimezone():%b %d %H:%M}"
            if a.route and not selected:
                delta = v.delta(self.desk, source=a)
                text += " · " + ("Check access" if delta is None else "Covered" if delta == 0
                                 else duration(delta)+(" more" if v.picks else ""))
            width = 249 if opp else 232
            p.text(54, y-8, _route(a.route) or "Route unknown · Trade history", 15, TEXT, BOLD, limit=width)
            p.text(54, y+9, text, 13, MUTED, limit=width)
            if opp:
                _number(p, 377, y, 61, f"{len(group.listings)}/{group.covered}", color=MUTED)
                _number(p, 445, y, 61, _rate(e.found_rate), size=15 if checked else 18)
                status = e.check and e.check.status
                _number(p, 522, y, 68, "Gone" if status == "Gone" else _rate(e.check_rate),
                        "Unknown" if status == "Unknown" else "", AMBER if status == "Gone" else TEXT,
                        18 if checked else 15)
                _result(p, 607, y, row.gain)
                _number(p, 685, y, 69, _div(row.value), color=CYAN)
                _number(p, 756, y, 66, quantity(row.gold), color=GOLD)
            else:
                g = row.gain
                used = sum(w.gain.rate is not None for w in group.wins)
                count = row.count
                note = f"{used} used" if v.mode == "Pooled" and 0 < used < count else ""
                _number(p, 344, y, 55, str(count), note)
                pooled = v.mode == "Pooled" and count > 1 and used
                source = "Pool" if pooled else a.confirmed or g.basis
                _number(p, 442, y, 93, _rate(row.rate), source, PINK if (row.rate or 0) < 0 else TEXT, 18)
                basis = {"Reported": "Estimate", "Est. pool": "Estimate", "Confirmed": "Wallet"}.get(g.basis, g.basis)
                if g.mark is None and g.basis != "Disputed":
                    basis = {"loss": "Loss", "break_even": "Break-even", "disputed": "Disputed",
                             "profit": "Gain"}.get(a.outcome, "Unknown")
                if pooled and a.confirmed and basis != "Estimate":
                    basis = "Known only"
                _number(p, 522, y, 72, _div(row.value), basis, PINK if (row.value or 0) < 0 else CYAN)
                _number(p, 606, y, 78, quantity(row.gold), color=GOLD)
                if a.declaration and not pooled and g.mark is None:
                    p.text(623, y-7, a.declaration, 13, TEXT, BOLD, limit=135)
                    p.text(623, y+9, "Reported " + a.outcome.replace("_", "-"), 12, MUTED, limit=135)
                else:
                    _net(p, 623, y, g.net, 135)

    def detail(self, events, start):
        p, v = self.p, self.view
        r = v.route
        event = events[v.index]
        a = event.source
        self.button(20, 7, 66, "‹ Back", "return")
        p.text(100, 23, _route(a.route), 19, GOLD, BOLD, limit=518)
        selected = r.key in v.picks
        self.button(635, 7, 143, "Remove route" if selected else "Add route", "toggle", a, not selected)
        self.button(20, 50, 113, "Comparison" if v.history else f"History ({len(events)})", "history")
        checks = f"{sum(bool(c.check_rate) for c in r.checks)}/{len(r.checks)} held" if r.checks else "No linked checks"
        count = len(r.wins) if v.tab == "Winners" else len(r.completed)
        wins = f"{count} done  ·  {r.positive} verified gains"
        p.text(148, 66, f"{len(r.listings)}/{r.covered} found  ·  {checks}  ·  {wins}", 14, MUTED, limit=444)
        if v.history:
            _group(p, 284, 533, "DIV / 1M GOLD")
            _group(p, 573, 754, "AT QUOTE")
            p.line(116, [(26, 110, "SCANS"), (-263, 108, "START"), (-351, 75, "QUOTE"),
                         (-438, 81, "CHECK"), (-535, 90, "RESULT"), (-646, 95, "DIV"), (-755, 100, "GOLD")])
            for i, item in enumerate(events[start:start+4]):
                y = 150 + 40*i
                p.row(y, i, h=40)
                self.hit((21, y-20, 779, y+19), "event", start+i)
                d = item.source
                p.text(27, y-8, _ref(item), 15, TEXT, BOLD, limit=115)
                p.text(27, y+9, f"{d.at.astimezone():%b %d %H:%M}", 12, MUTED)
                _number(p, 263, y, 113, f"{quantity(d.size)} {_label(d.route[0])}")
                _number(p, 351, y, 78, _rate(item.found_rate) if item.quote else "—")
                if item.quote:
                    gone = item.check and item.check.status == "Gone"
                    _number(p, 438, y, 78, "Gone" if gone else _rate(item.check_rate), color=AMBER if gone else TEXT)
                else:
                    _number(p, 438, y, 78, _rate(item.found_rate), "Alert")
                _result(p, 535, y, item.gain)
                _number(p, 646, y, 94, _div(d.quote), color=CYAN)
                _number(p, 755, y, 96, quantity(d.quoted_gold), color=GOLD)
                p.text(768, y, "›", 18, MUTED)
            return

        _group(p, 161, 339, "DIV / 1M GOLD")
        _group(p, 365, 534, "GAIN & COST")
        _group(p, 570, 752, "CURRENCY")
        p.line(116, [(26, 105, "STAGE"), (-230, 73, "RETURN"), (-335, 94, "CHANGE"),
                     (-426, 83, "DIV"), (-528, 95, "GOLD"), (-613, 73, "UNITS"), (638, 127, "START / NET")])

        def stage(i, title, note, rate=None, div=None, gold=None, size=None, prep=None, before=None, message=""):
            y = 157+54*i
            p.row(y, i, selected=i == 2 and div is not None, h=54)
            p.text(27, y-9, title, 15, TEXT, BOLD, limit=123)
            p.text(27, y+10, note, 13, MUTED, limit=123)
            if message:
                p.text(166, y, message, 14, MUTED, limit=585)
                return
            _number(p, 230, y, 75, _rate(rate), size=19)
            diff, color = _change(before, rate)
            _number(p, 335, y, 95, diff, color=color, size=16)
            _number(p, 426, y, 82, _div(div), color=CYAN, size=16)
            fee = f"{prep:,} prep" if prep else ""
            if i == 2 and event.result.refunded:
                fee = f"{event.result.refunded:,} back"
            _number(p, 528, y, 93, quantity(gold), fee, GOLD, 16)
            if i == 2:
                _net(p, 630, y, event.result.net, 144)
            else:
                _number(p, 613, y, 76, quantity(size))
                p.text(638, y, _label(a.route[0]), 14, TEXT, BOLD, limit=132)

        c, w = event.check, event.result
        date = f"{a.at.astimezone():%b %d %H:%M}"
        if event.quote:
            stage(0, f"Discovery {a.scan}", date, event.found_rate, a.quote, a.quoted_gold, a.size, a.prep)
            if event.check_rate is not None:
                stage(1, f"Check {c.scan}", f"{event.at.astimezone():%b %d %H:%M}",
                      event.check_rate, c.quote, c.gold, c.size, c.prep, event.found_rate)
            else:
                stage(1, "Recheck", f"Scan {c.scan}" if c else "",
                      message="Opportunity gone on recheck" if c and c.status == "Gone" else
                      "Recheck incomplete" if c else "No linked focused quote")
        else:
            stage(0, "Quote", "", message="No matching discovery on file.")
            stage(1, f"Alert {a.scan}", date, event.found_rate, a.quote, a.quoted_gold, a.size, a.prep)
        if w and w.mark is not None:
            stage(2, w.confirmed or "Result", w.basis, event.gain.rate, w.mark, w.gold,
                  before=event.check_rate if event.quote else event.found_rate)
        else:
            detail = "No linked trade outcome"
            if w:
                detail = {"loss": "Loss reported", "break_even": "Break-even reported",
                          "profit": "Gain reported", "disputed": "Conflicting results"}.get(w.outcome, "Trade completed")
                if w.declaration:
                    detail += "   ·   " + w.declaration
                if w.basis == "Disputed":
                    detail += "   ·   Different results in Trade history"
                elif w.outcome:
                    detail += "   ·   See Trade history for reported details"
                else:
                    detail += "   ·   Return and fees unverified"
            stage(2, "Result", (w.confirmed or w.basis) if w else "", message=detail)

    def review(self, items, start):
        p, v = self.p, self.view
        self.button(21, 7, 71, "‹ Back", "return")
        p.text(112, 23, "Review search", 22, GOLD, SERIF)
        for i, (section, count) in enumerate(zip(REVIEW, (len(v.picks), len(v.required), len(v.extras)))):
            self.button(350+143*i, 7, 136, f"{section}  {count}", "section", section, v.section == section)
        routes = v.section == "Routes"
        optional = v.section == "Optional"
        p.text(26, 66, "Only checked crosses will be added." if optional else
               "Shared markets are captured once. Supporting markets stay included.", 14, MUTED)
        if routes:
            p.line(111, [(55, 202, "SELECTED ROUTE"), (-509, 143, "TRADING LEGS"),
                         (-661, 140, "SUPPORT"), (-763, 93, "BOOKS")])
        else:
            p.line(111, [(55, 268, "MARKET"), (328, 144, "COVERAGE"), (-624, 140, "USE"),
                         (-766, 128, "EXTRA TIME" if optional else "SCAN REFS")])
        for i, item in enumerate(items[start:start+4]):
            y = 145+41*i
            if routes:
                p.row(y, i, h=40)
                self.hit((21, y-20, 779, y+19), "toggle", item)
                _checkbox(p, 27, y, True)
                books, legs = len(item.markets), len(item.route)
                p.line(y, [(55, 383, _route(item.route), TEXT), (-509, 62, str(legs), TEXT),
                           (-661, 84, str(books-legs), TEXT), (-763, 89, str(books), TEAL)])
                continue
            refs = [a for a in v.picks.values() if item in a.markets]
            added = item in v.added
            p.row(y, i, selected=added or len(refs)>1, h=40)
            if optional:
                self.hit((21, y-20, 779, y+19), "extra", item)
                _checkbox(p, 27, y, added)
                delta = v.delta(self.desk, extra=item)
                cost = duration(abs(delta)) if delta is not None else "Check access"
                use = "Included" if added else "Available"
                coverage = "Optional cross"
            else:
                cost = " · ".join(str(a.scan) for a in refs) if len(refs) <= 4 else f"{len(refs)} routes"
                on_route = sum(item in planner.normalize(zip(a.route, a.route[1:]+a.route[:1])) for a in refs)
                use = "Support" if not on_route else "Trading leg" if on_route == len(refs) else "Leg & support"
                coverage = "Pinned" if not refs else f"{len(refs)} routes" if len(refs)>1 else "Single route"
            p.line(y, [(55, 261, _pair(item), TEXT), (328, 144, coverage, TEXT),
                       (-624, 140, use, TEXT), (-766, 128, cost, MUTED)])

    def footer(self, items):
        p, v, shelf = self.p, self.view, self.shelf
        p.rule(294)
        if shelf.error:
            p.text(26, 314, shelf.error, 15, AMBER, BOLD, limit=621)
            p.text(26, 340, "No change to your search.", 13, MUTED)
            self.button(658, 312, 118, "Dismiss", "dismiss")
        elif v.combined:
            _, count, seconds = v.combined
            n = len(v.picks)
            saved = sum(len(a.markets) for a in v.picks.values()) - len(set().union(*(a.markets for a in v.picks.values())))
            p.line(314, [(25, 73, f"{n} route"+("s" if n!=1 else ""), GOLD, 16),
                         (108, 102, f"{count} markets", TEAL, 16), (219, 115, "Est. "+duration(seconds), TEXT, 16)])
            if saved:
                p.text(340, 314, f"{saved} duplicate{'s' if saved!=1 else ''} removed", 13, MUTED, limit=155)
            if len(v.extras) == 1:
                edge = v.extras[0]
                delta = v.delta(self.desk, extra=edge)
                added = edge in v.added
                _checkbox(p, 26, 341, added)
                more = duration(abs(delta))+" extra" if delta is not None else "Check access"
                p.text(51, 341, ("Included" if added else "Optional")+" · "+_pair(edge), 14, MUTED, limit=349)
                p.text(497, 341, more, 14, GOLD, BOLD, right=True, limit=91)
                self.hit((21, 328, 500, 356), "extra", edge)
            elif v.extras:
                p.text(26, 340, f"Optional crosses    {len(v.added)} of {len(v.extras)} added    ›", 14, GOLD)
                self.hit((21, 328, 485, 356), "section", "Optional")
            else:
                p.text(25, 340, "Covered routes need no additional markets.", 14, MUTED)
            self.button(510, 313, 100, "Clear" if v.section else "Review", "clear" if v.section else "section", "Required")
            self.button(619, 313, 158, f"Stage {count} markets", "combine", v.combined, True)
        elif shelf.summary:
            counts = shelf.summary
            p.text(25, 314, "Select routes for a fresh discovery. Open a row to compare costs.", 15, TEXT, BOLD)
            note = (f"{counts['User']} confirmed by you   ·   {counts['No route']} without a route in Trade history"
                    if counts['No route'] else
                    f"{counts['User']} confirmed by you   ·   {counts['Verified']} verified results   ·   "
                    "Dashes mean unknown. Only paired returns and fees enter the pool.")
            if v.tab == "Winners":
                routes = [v.route] if v.route else [row.route for row in items]
                shown = [e.result for route in routes for e in route.results(v.mode)]
                unknown = sum(w.mark is None and not w.outcome for w in shown)
                verified = sum(w.basis == "Verified" and w.mark is not None for w in shown)
                note = (f"{verified} verified gains   ·   {unknown} with return unknown   ·   "
                        "Losses and break-evens stay in Completed.")
            if counts["Reports unavailable"]:
                note = "User reports unavailable. Reopen history to try again."
            p.text(25, 340, note, 13, MUTED, limit=748)


def render(p, desk):
    panel = Panel(p, desk)
    v = panel.view
    p.draw.rectangle((0, 0, 799, 46), fill=HEADER)
    if panel.shelf.loading or not panel.shelf.rows:
        p.button(693, 7, 83, "Back", ("library", "back"))
        msg = "Loading local history…" if panel.shelf.loading else panel.shelf.error or "No supported history yet."
        p.text(26, 168, msg, 16, MUTED)
        return
    items, start, size = v.page(panel.shelf.rows)
    if v.section:
        panel.review(items, start)
    elif v.route:
        panel.detail(items, start)
    else:
        panel.headings()
        panel.route_list(items, start)
    panel.pager(items, start, size)
    panel.footer(items)
