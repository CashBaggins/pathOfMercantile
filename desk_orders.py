"""At-a-glance quote evidence. Only the engine's focused orders are instructions."""
import desk_assessment
import desk_completion
import desk_feedback
import desk_observer
import desk_review
import desk_route_panel
import desk_decision as decision
from desk_pages import PINK, amounts, duration, quantity
from scan_planner import label
from wallet_panel import AMBER, BLUE, BOLD, GOLD, HEADER, MUTED, SERIF, TEAL, TEXT


def terms(order):
    return f"{order['offered']:,} {label(order['give'])} → " f"{order['requested']:,} {label(order['take'])}"


def risk_line(evidence, index, now):
    reports = evidence.get("reports") or []
    if index is None or index >= len(reports):
        return "Stock unknown. Verify the route before posting.", AMBER
    report = reports[index]
    i = report["inspect_first"][0]
    leg, depth = report["legs"][i], report["depth"][i]
    unit = label(leg["take"])
    n, stock = leg["requested"], depth["stock"]
    age = now - report["at"][i]
    if age < 0 or report.get("failed") is None:
        return "Unverified stock or quote time. Recheck before posting.", AMBER
    if leg.get("assessment") in ("below_limit_needed", "sweep_short"):
        return decision.shortfall(report, i), PINK
    if leg.get("assessment") == "rounding_sensitive":
        return f"Step {i+1}    Rounded price can change coverage. Recheck the order.", AMBER
    spare = depth["margin"]
    coverage = f"{abs(spare):,} short" if spare < 0 else f"{spare:,} spare"
    return (
        f"Step {i+1}   ·   Need {n:,} {unit}, {stock:,} shown   ·   {coverage}"
        f"   ·   {depth['without_top']:,} left without best price   ·   {duration(age)} old",
        PINK if spare < 0 else AMBER,
    )


def alternative(evidence, winner):
    """Only describe a funded, same-stake single change already supplied for comparison."""
    reports = evidence.get("reports")
    if not reports:
        return
    i = reports[0]["inspect_first"][0]
    old = winner["orders"]
    for model in evidence.get("models", []):
        new = model["terms"]
        if (
            len(new) != len(old)
            or new[:i] != old[:i]
            or new[i + 1 :] != old[i + 1 :]
            or any(new[i][k] != old[i][k] for k in ("give", "take", "offered"))
            or model["depth"][i]["stock"] <= reports[0]["depth"][i]["stock"]
            or any(r["margin"] < 0 for r in model["depth"])
        ):
            continue
        difference = winner["profit_benchmark"] - model["profit_div"]
        if difference < 0:
            continue
        gap = f"{difference:.4f} Div"
        a, b = winner.get("surplus", {}), model.get("delta", {})
        if len(a) == 1 and a.keys() == b.keys() and not winner.get("funding_orders"):
            unit = next(iter(a))
            gap = f"{a[unit] - b[unit]:,} {label(unit)}"
        unit = label(new[i]["take"])
        extra = model["depth"][i]["stock"] - reports[0]["depth"][i]["stock"]
        delta = f"{gap} lower quote" if difference else "Same quote"
        return (
            f"Model only    ·    Step {i+1} ask {new[i]['requested']:,} {unit}"
            f"    ·    {delta}    ·    {extra:,} more {unit} in stock"
        )


def observed(view, orders):
    """Display the journal's interpretation, without making a settlement claim."""
    if not view:
        return None
    state = view["status"]
    if state == "review":
        return "Order evidence uncertain. Check the exchange and order activity.", AMBER
    if state == "route_observed":
        return "Receipts observed across a recording gap. Settlement and profit unverified.", AMBER
    if state == "awaiting_wallet":
        return "Open Order activity to check settlement and wallet evidence.", GOLD
    if state == "reconciled":
        total = view["totals"]
        return (
            f"Wallet matched    ·    {amounts(total['net'])}    ·    {total['net_gold']:,} gold spent    ·    Review trade history",
            TEAL,
        )
    last = view["orders"][-1]
    i = last["leg"]
    name = f"Step {i}"
    unit = label(last["give"])
    if state == "partial":
        part = last["last_observed_fill"]
        remaining = last["offered"] - part["spent"]
        return (
            f"{name} partially filled    ·    {part['received']:,} {label(last['take'])} seen"
            f"    ·    {remaining:,} {unit} still listed at last read. Check before reposting.",
            AMBER,
        )
    if state == "listed":
        return f"{name} listed   ·   {terms(last)}   ·   Check fill before using proceeds.", GOLD
    if state == "awaiting_collection":
        return f"{name} ended. Collect in game and check the amounts received.", GOLD
    if last.get("returned"):
        return (
            f"{name}    ·    {last['returned']:,} {unit} returned. Check free balances and reprice.",
            AMBER,
        )
    if state == "cancelled":
        return f"{name} cancelled. Check for returns before placing another order.", AMBER
    if state == "between_legs" and 0 < i < len(orders):
        return f"{name} collected. Verify funds and prices for step {i+1}.", TEAL
    return "Check order activity before continuing.", AMBER


def editor_lines(check, orders):
    if check.get("ambiguous"):
        return "Repeated currency pair. Check the intended step manually.", "", AMBER
    i, actual = check["step"], check["actual"]
    plan = orders[i]
    if check["changed"]:
        caption = (
            f"STOP    ·    Step {i+1} differs    ·    Entered {terms(actual)}    ·    {actual['fee']:,} gold"
        )
        return (
            caption,
            f"Planned {terms(plan)}    ·    {plan['fee']:,} gold",
            PINK,
        )
    if check["above_display"]:
        return f"Step {i+1} matches the plan but asks above the displayed rate. It may not fill.", "", AMBER
    hint = "Market price unreadable" if check["above_display"] is None else "Verify stock in game"
    return f"Step {i+1} fields match    ·    {hint}    ·    Fill unconfirmed", "", MUTED


STATES = {
    "covered": ("Visible stock covers orders", TEAL),
    "short": ("Unsupported order", PINK),
    "stale": ("Stale quote", AMBER),
    "unknown": ("Theoretical quote", AMBER),
    "uncertain": ("Price uncertain", AMBER),
}


def cells(orders, prior):
    same = [(o["give"], o["take"]) for o in orders] == [(o["give"], o["take"]) for o in prior]
    for i, order in enumerate(orders):
        row = []
        for k, unit in (("offered", "give"), ("requested", "take")):
            amount = f"{order[k]:,} {label(order[unit])}"
            if same and order[k] != prior[i][k]:
                amount += f"  (was {prior[i][k]:,})"
            row.append(amount)
        yield row


def previous(d, record):
    if record == d.record and d.evidence.get("change"):
        return d.evidence["change"]
    plan = record.get("plan") or {}
    source = ((plan.get("option") or {}).get("source") or plan.get("recheck")
              or plan.get("discovery_ref") or plan.get("preview_ref") or {})
    if record.get("execution_model") == 2 and plan.get("selected"):
        return dict(plan["selected"], scan=source.get("scan_id", plan.get("previous", "")), prior=[])
    return {}


def mark_line(p, marks, reference):
    target = marks.target(None)
    if target:
        p.button(634, 311, 140, "Undo finish" if marks.finish else "Trade finished", target, not marks.finish)
    at = marks.next_step
    label = "Unmarked" if reference else "Next"
    action = f"{label}   {at+1}" if at is not None else "All marked"
    note = "Your progress    ·    Fills tracked separately"
    if marks.active:
        last = next(reversed(marks.active.values()))
        seconds = last.get("elapsed_seconds")
        note = f"Last mark    Step {last['step']}"
        if seconds is not None and any(m["id"] == last["previous_mark"] for m in marks.active.values()):
            note += "    ·    " + duration(seconds) + " since prior mark"
    if marks.confirmed:
        if marks.finish:
            action, note = "Finished", "You confirmed the trade"
        elif marks.reported_steps or len(marks.active) < marks.count:
            action, note = "Finished", "Your report    ·    Details in Trade history"
        else:
            note = "Trade finished    ·    You marked every step"
    elif marks.reported_steps:
        note = "Your reported steps    ·    Edit in Trade history"
    if marks.saving:
        note = "Saving your marks    ·    Fills tracked separately"
    if not marks.folder:
        note = "No linked plan identity. Progress unavailable."
    count = len(marks.active.keys() | marks.reported_steps)
    p.line(333, [(26, 110, f"Marked   {count}/{marks.count}", TEAL if count else MUTED),
                 (148, 106, action, GOLD, 16), (264, 360, marks.error or note, AMBER if marks.error else MUTED, 14)])


def bind(d, attempt, record, saved=False):
    marks = d.marks
    if marks.bind(d.plans.profile, attempt, record) and (marks.active or marks.reported_steps):
        d.offset = marks.next_step if marks.next_step is not None else marks.count - 1
        if not saved:
            d.leg = d.offset
    return marks.confirmed


def finished_note(d, record):
    result = desk_completion.result(dict(facts=d.marks.facts))
    if result:
        return f"Your report    ·    {result.replace('_', ' ')}    ·    See Trade history for details."
    if desk_feedback.saved_for(d.saved or {}, record):
        if d.saved.get("Status") == "Verified":
            return "Verified amounts in Trade history."
        return "Profit unverified. See Trade history for amounts and fees."
    try:
        if d.paired and d.paired >= desk_feedback.stamp(record["timestamp"]):
            return "Profit unverified. See Trade history for amounts and fees."
    except (KeyError, TypeError, ValueError, OSError, OverflowError):
        pass
    return "Profit unknown. A Currency check after collection can help account for the proceeds."


def grid(p, d, orders, funding, report, now, *, prior=(), mismatch=None, model=False, saved=None, reference=False):
    """Shared rows for actionable and archived terms. Only actual plans get user marks."""
    values = list(cells(orders, prior))
    if model:
        width, columns = 202, (87, 298)
        size = 2 if any(not decision.fits(s, width) for row in values for s in row) else 4
        height = 100 // size
    else:
        marks = d.marks
        width, columns = 174, (85, 268)
        lines = max(len(list(decision.split_lines(v, width))) for pair in values for v in pair)
        size = 4 if lines == 1 else 3 if lines == 2 else 2
        height = 152 // min(size, max(3, len(orders)))
    start = (d.offset // size) * size if d.offset < len(orders) else 0
    if not (model or saved) and 0 <= d.leg < len(orders):
        start = (d.leg // size) * size
    d.offset = start
    fee, stock_x, clock_x = (600, 705, 774) if model else (520, 611, 692)
    end = [(535, 157, "LAST OBSERVED")] if saved else [
        (-stock_x, 84, "AT PRICE"), (-clock_x, clock_x-stock_x-5, "AGE")]
    if not model:
        end.append((710, 66, "MY STEP"))
    p.line(135, [(26, 55, "STEP"), (columns[0], width, "ORIGINAL GIVE" if saved else "GIVE"),
                 (columns[1], width, "ORIGINAL ASK" if saved else "REQUEST"),
                 (-fee, 74, "GOLD FEE"), *end])
    for i in range(start, min(start + size, len(orders))):
        o = orders[i]
        y = 147 + (i - start) * height + height // 2
        p.row(y, i, h=height)
        if i == mismatch or (report and report["depth"][i]["margin"] < 0):
            p.draw.rectangle((21, y - height // 2, 779, y + height // 2 - 1), fill="#392629")
        if not (model or saved):
            p.hits.append(((21, y-height//2, 698, y+height//2-1), ("leg", i)))
        if not model:
            done = i in marks.active or i in marks.reported_steps
            upcoming = not reference and i == marks.next_step
            if upcoming or not saved and d.leg == i:
                p.draw.rectangle((21, y-height//2, 24, y+height//2-1), fill=GOLD if upcoming else BLUE)
            caption = "Undo" if i in marks.active else "Reported" if done else "Done"
            p.button(704, y-16, 70, caption, marks.target(i), upcoming and bool(marks.folder))
        lead = f"{i+1}" + (" prep" if i < funding else "")
        ink = MUTED if model else TEAL if done else GOLD if upcoming else MUTED
        p.line(y, [(28, 52, lead, PINK if i == mismatch else ink),
                   (-fee, 74 if not model else 94, quantity(o["fee"]), GOLD, 15)])
        if saved:
            status, ink = desk_route_panel.progress(saved[2], i, saved[3])
            if marks.confirmed and not saved[2]:
                status = "No order reading"
            p.line(y, [(530, 164, status, ink)])
        else:
            stock, clock, color = "—", "—", MUTED
            if report and (report["at"][i] is None or report["at"][i] <= now):
                if report["at"][i] is not None:
                    clock = duration(now - report["at"][i])
                if not report["legs"][i].get("unknown"):
                    depth = report["depth"][i]
                    stock = quantity(depth["stock"])
                    color = PINK if depth["margin"] < 0 else TEXT
            p.line(y, [(-stock_x, 84, stock, color), (-clock_x, clock_x-stock_x-5, clock, MUTED, 14)])
        for x, value in zip(columns, values[i]):
            parts = list(decision.split_lines(value, width))
            if height >= 50 and not decision.fits(value, width, 15):
                larger = list(decision.split_lines(value, int(width * 12 / 15)))
                if len(larger) <= height // 19:
                    parts = larger
            count = min(len(parts), max(1, height // 19))
            for j in range(count):
                line = parts[j] if j < count-1 else " ".join(parts[j:])
                p.text(x, y + (2*j-count+1)*10, line, 16, TEXT if x == columns[0] else BLUE, BOLD, limit=width)
    p.page(len(orders), start, size, 320 if model else 396)
    if not model:
        mark_line(p, d.marks, reference)


def changes(p, d):
    """All terms, including fee-only changes, and every residual on long routes."""
    w = d.record["best_loop"]
    old = d.evidence.get("change", {}).get("prior", [])
    lines = [("Net if filled", line) for line in decision.net_lines(w.get("surplus"), w["orders"])]
    for i in range(max(len(old), len(w["orders"]))):
        if i < min(len(old), len(w["orders"])) and old[i] == w["orders"][i]:
            lines.append((f"Same   {i+1}", f"{terms(old[i])}    ·    {old[i]['fee']:,} gold"))
            continue
        for name, orders in (("Prior", old), ("Recheck", w["orders"])):
            if i < len(orders):
                o = orders[i]
                line = f"{terms(o)}    ·    {o['fee']:,} gold"
                lines.append((f"{name}   {i+1}", line))
    lines = [(name, part) for name, line in lines for part in decision.split_lines(line, 624)]
    p.text(26, 24, "Holdings and order changes", 21, GOLD, SERIF)
    p.button(640, 9, 134, "Back to quote", ("page", "main"))
    for j, (name, line) in enumerate(lines[d.offset : d.offset + 9]):
        y = 65 + j * 28
        p.row(y, j, h=28)
        p.line(y, [(27, 112, name, MUTED), (148, 624, line, BLUE if name == "Net if filled" else TEXT)])
    p.page(len(lines), d.offset, 9)


def draw(p, d, now, age, expired, warning):
    r, evidence = d.record, d.evidence
    w = r["best_loop"]
    orders = w["orders"]
    report = (evidence.get("reports") or [{}])[0]
    before = previous(d, r)
    assessment = desk_assessment.read(r)
    if assessment:
        if assessment["status"] != "manual_review":
            return
        item = assessment["candidates"][0]
        if expired or not age or not desk_assessment.fresh(r, now) or d.plans.reference_only(d.attempt_key):
            d.rendered_check = None
            desk_route_panel.draw(p, d, now, archive=True)
            return
        if not report:
            report = desk_assessment.reports(assessment, {})[0]
        state = "covered"
    else:
        state, i = decision.status(report, orders, now, expired or not age)
    title, color = STATES[state]
    if assessment:
        title = "Focused check    ·    Review before posting"
    view = desk_observer.activity(d, now)
    activity = observed(view, orders)
    feedback = desk_feedback.current(d, now) if activity else None
    settled = view and view["status"] == "reconciled" and not feedback
    if feedback:
        activity = feedback.summary, AMBER
    elif not activity and desk_feedback.saved_pending(d, r):
        activity = "Trade saved   ·   Check existing orders before repeating a step.", AMBER
    check = d.rendered_check = desk_observer.compare(d, now)
    mismatch = check["step"] if check and check.get("changed") else None
    if settled:
        title, color = "Wallet matched", TEAL
    elif activity:
        title = "Order activity   ·   Original quote" if assessment else "Order activity   ·   " + title
    finished = bind(d, d.attempt_key, r)
    if finished:
        title, color = "Trade finished    ·    Original quote", TEAL
    if mismatch is not None:
        title, color = "Check editor    ·    " + title, PINK
    p.draw.rectangle((0, 0, 799, 100), fill=HEADER)
    p.text(26, 19, title, 21, color, SERIF, limit=550)
    p.text(
        774,
        19,
        age or "Quote time unknown",
        15,
        AMBER if expired or not age else MUTED,
        BOLD,
        right=True,
        limit=190,
    )
    decision.ledger(p, r, before)
    if settled:
        total = view["totals"]
        note = f"Observed net    {amounts(total['net'])}    ·    {total['net_gold']:,} gold spent"
        if not decision.fits(note, 744):
            note = "Wallet matched. See Order activity for the full settlement."
    elif finished:
        note = "You confirmed completion    ·    Original prices and fees shown for comparison"
    elif assessment:
        note = desk_review.exposure(item)
    else:
        note = decision.reason(state, report, i, now)
    risk = assessment and not settled and any(p["needs_best"] or p["rounding_sensitive"] for p in item["depth"])
    p.text(26, 114, note, 16, AMBER if risk else color, BOLD)
    grid(
        p,
        d,
        orders,
        w.get("funding_orders", 0),
        report if state != "unknown" else {},
        now,
        prior=before.get("prior", ()),
        mismatch=mismatch,
        reference=settled or (feedback and feedback.withheld) or desk_feedback.saved_pending(d, r),
    )

    net = desk_review.net(item) if assessment else "     ·     ".join(decision.net_lines(w.get("surplus"), orders))
    if not decision.fits(net, 470, 13):
        net = f"{len(w['surplus'])} currencies    ·    See Changes for all amounts"
    p.line(311, [(26, 118, "FORECAST" if settled else "NET IF FILLED"), (153, 470, net, TEXT, 16)])
    p.rule(347)

    models = evidence.get("models")
    if state == "covered":
        action = f"Check step {d.leg+1} in game. Visible stock can change before you post."
    elif state == "short":
        action = (
            "Do not post as shown. Compare modeled alternatives or recheck."
            if models
            else "Do not post as shown. Return to discovery or recheck the route."
        )
    else:
        action = "Recheck the route before posting."
    if assessment:
        action = desk_review.posting_risk(item, assessment)
    elif models and state in ("covered", "uncertain") and not (d.model or d.tested):
        suggestion = alternative(evidence, w)
        if suggestion and decision.fits(suggestion, 742):
            action = suggestion
    if (
        before.get("prior")
        and [(o["give"], o["take"]) for o in before["prior"]] != [(o["give"], o["take"]) for o in orders]
        and state == "covered"
    ):
        action = "Order sequence changed. Review Changes before using any amounts."
    if d.model:
        action = "Comparison staged. Recheck sizes the original route independently."
    elif d.tested and state not in ("stale", "short"):
        action = d.tested
    if activity:
        action = (
            activity[0] if not settled else "Check settlement in Trade history before starting another trade."
        )
        if not decision.fits(action, 742):
            action = "Check the latest posting and collections in Order activity before continuing."
    if d.marks.next_step is None and not (activity or assessment) and state == "covered":
        action = "All steps marked. Check collections in game. Marks alone cannot verify fills."
    if warning:
        action = d.notice
    elif d.block and not activity:
        action = ("Do not post as shown.    " if state == "short" else "") + d.block
    hint, detail, ink = (
        editor_lines(check, orders)
        if check
        else ("Editor unavailable    ·    Check quantities and fee by hand", "", MUTED)
    )
    if not check:
        if feedback:
            hint = feedback.reason
        elif settled:
            hint = ""
        elif state != "covered" or activity:
            hint = "Editor unavailable    ·    No fields verified"
    if finished and not warning and not detail:
        action = finished_note(d, r)
        hint = ""
        if feedback:
            action, hint = feedback.summary, feedback.reason
        elif activity:
            action = "Fills and receipts are tracked separately. See Order activity for the latest evidence."
            if settled:
                action = "Wallet matched. See Trade history for details."
            elif view and view["status"] in ("partial", "listed", "awaiting_collection", "cancelled"):
                action = "Check open orders and pickups in game. Completion does not release reserved funds."
                hint = finished_note(d, r)
    if detail:
        if not decision.fits(hint, 742):
            hint = f"STOP   {mismatch+1}    Entered {terms(check['actual'])}    ·    {check['actual']['fee']:,} gold"
        # Both sides of an actual mismatch take precedence over the normal prompts.
        p.text(26, 360, hint, 16, ink, BOLD)
        p.text(26, 380, detail, 15, TEXT, BOLD)
    else:
        p.text(26, 360, action, 16, AMBER if warning or d.block or feedback else color, BOLD)
        p.text(26, 380, hint, 14, ink, BOLD)

    step = check.get("step", d.leg) if check else d.leg
    x = 26
    controls = [("Depth", ("page", "depth"), 78), ("Changes", ("page", "changes"), 91)]
    if assessment:
        # Leave x >= 606 to the pager on long routes and wrapped order names.
        controls = [("Summary", ("review", "Summary"), 80), ("Risks", ("review", "Risks"), 55),
                    ("Changes", ("page", "changes"), 74)]
    if models and not settled and not finished:
        controls.append(("Compare", ("page", "sizes"), 80 if assessment else 94))
    if (not settled and not finished) or check:
        position = 0 if mismatch is not None or state == "covered" else len(controls)
        controls.insert(position, (f"Check {step+1} by hand", ("check_entry", step), 124 if assessment else 130))
    controls.append(("Order activity", ("page", "journal"), 113 if assessment else 126))
    for name, target, width in controls:
        p.button(x, 396, width, name, target, target == ("page", "journal") and bool(activity))
        x += width + 8
    if (state == "short" and d.shortlist and d.shortlist.key and x + 92 <= 606
            and not (d.saved or activity or settled or check)):
        p.button(x, 396, 92, "Shortlist", ("shortlist", d.shortlist.key))
        x += 100
    if (getattr(d, "extras", {}) and not (d.saved or activity or settled or check)
            and x + 116 <= (606 if any(box[0] >= 606 and box[1] >= 320 for box, _ in p.hits) else 774)):
        import desk_choice_panel
        key = desk_choice_panel.target(d)
        if key:
            p.button(x, 396, 116, "Size / Backup" if len(d.extras) > 1 else
                     "Same route" if key[2] != "backup" else "Backup route", key)
