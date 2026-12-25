"""View a frozen comparison and explicitly stage one new independent check."""
import desk_decision
import desk_pages
import desk_shortlist
import scan_planner as planner
from wallet_panel import AMBER, BLUE, BOLD, GOLD, MUTED, SERIF, TEAL, TEXT


def target(d, key=None):
    if key is None:
        key = d.choice if d.choice in d.extras else "backup"
    if not d.saved and key in d.extras:
        return ("compare_option", d.result, key, d.extras[key]["option"]["revision"])


def active(d):
    if d.variant and target(d, d.variant[2]) == d.variant:
        return d.extras[d.variant[2]]


def action(d, cmd):
    if cmd == "back_option" and d.view == "options":
        d.view = d.return_view
        d.variant = None
        d.staged = False
        d.offset = 0
        d.prepare()
        return True
    if not isinstance(cmd, tuple) or cmd[0] not in ("compare_option", "stage_option"):
        return False
    if d.edit is not None or d.picker is not None or d.saved:
        return True
    if cmd[0] == "compare_option" and cmd == target(d, cmd[2]):
        if d.view != "options":
            d.return_view = d.view
        d.variant, d.view, d.offset, d.staged = cmd, "options", 0, False
    elif (cmd[0] == "stage_option" and d.view == "options" and d.variant == cmd[1]
          and active(d) and not d.block):
        d.staged = True
    else:
        return True
    d.prepare()
    return True


def prepare(d):
    item = active(d)
    if d.staged and item and d.baseline and not d.progress and d.previous == d.result[0]:
        d.request = planner.prepare(d.baseline, d.previous, (), item["candidate"], option=item["option"])


def pair_name(pair):
    return " / ".join(map(planner.label, pair))


def draw(p, d, now):
    item = active(d)
    p.button(26, 318, 104, "Back", "back_option")
    if not item:
        p.text(26, 56, "Waiting for the saved quote. No check staged.", 18, AMBER, BOLD)
        return
    opt, c = item["option"], item["candidate"]
    backup = opt["kind"] == "backup"
    source = opt["source"]
    age = desk_shortlist._age(item["oldest"], now)
    clock = "Quote age unknown" if age == "—" else f"Oldest quote {age} ago"
    p.text(26, 22, "Backup route" if backup else "Same route   /   Different terms", 21, GOLD, SERIF)
    p.text(774, 22, f"Scan {source['scan_id']}   ·   {clock}",
           15, MUTED, BOLD, right=True, limit=344)
    p.text(26, 56, desk_shortlist._route(c), 17, TEXT, BOLD, limit=560)
    other = target(d, d.choice if backup else "backup")
    if other and other != d.variant:
        p.button(605, 39, 169, "Same route" if backup else "Backup route", other)
    p.rule(78)
    if backup:
        risk = item["avoided"]
        p.text(26, 98, f"All original choices rely on {pair_name(risk['pair'])}. This route avoids it.",
               16, TEAL, BOLD, limit=748)
        p.text(26, 124, f"At discovery the next price on that book was {100*risk['drop']:.2f}% worse."
               " Other books can still overlap.", 14, MUTED)
        p.text(26, 155, f"{c['profit']:.5f} Div quoted     ·     {c['gold']:,} gold     ·     "
               f"{len(opt['terms'])} posts     ·     {len(planner.dependencies(c))} markets", 16, BLUE, BOLD)
    else:
        pair = item["pair"]
        p.line(96, [(26, 100, "PLAN"), (-281, 165, "QUOTED DIV"), (-450, 154, "GOLD"),
                    (-572, 115, "POSTS"), (-774, 194, "NEED BEST PRICE")])
        for n, key in enumerate(("original", "alternative")):
            detail = pair[key]["detail"]
            y = 119 + n*24
            p.row(y, n, h=23)
            p.line(y, [(26, 100, ("Original", "Alternative")[n], TEXT),
                       (-281, 165, desk_decision.figure(detail["trading_div"], 6), BLUE),
                       (-450, 154, f"{detail['gross_gold']:,}", GOLD),
                       (-572, 115, str(detail["postings"]), TEXT),
                       (-774, 194, f"{detail['exposed_posts']} of {detail['postings']}", TEXT)])
        diff = pair["change"]
        n = diff["trading_div"]
        change = "Same quote" if not n else f"{abs(n):.6f} Div {'higher' if n > 0 else 'lower'} quote"
        gold = f"{abs(diff['gross_gold']):,} less gold" if diff["gross_gold"] else "Same gold"
        p.text(26, 169, f"{change}     ·     {gold}     ·     Actual fills and earnings unknown",
               14, MUTED, BOLD)
    p.rule(187)
    p.line(202, [(26, 86, "STEP"), (106, 250, "GIVE"), (376, 258, "REQUEST"), (-774, 119, "GOLD")])
    for i, o in enumerate(opt["terms"][d.offset:d.offset+4], d.offset):
        y = 224 + 24*(i-d.offset)
        p.row(y, i, h=23)
        p.line(y, [(26, 69, f"{i+1} prep" if i < c["funding"] else str(i+1), MUTED),
                   (106, 250, f"{o['offered']:,} {planner.label(o['give'])}", TEXT),
                   (376, 258, f"{o['requested']:,} {planner.label(o['take'])}", TEXT),
                   (-774, 119, f"{o['fee']:,}", GOLD)])
    if d.request:
        status = "Ctrl+Shift+F8   ·   Check these exact terms"
    else:
        status = "Estimate only"
    p.text(142, 335, d.block or status, 15, AMBER if d.block else TEAL, BOLD, limit=251 if not d.request else 450)
    if not d.request:
        p.button(391, 318, 204, f"Stage {len(planner.dependencies(c))}-market check",
                 ("stage_option", d.variant) if not d.block else None, True)
    p.page(len(opt["terms"]), d.offset, 4)
