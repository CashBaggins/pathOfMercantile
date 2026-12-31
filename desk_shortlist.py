"""Optional, read-only progress and retained discovery choices for the manual desk."""
from datetime import datetime
import math

import desk_decision
import desk_pages
import desk_quotes
import scan_planner as planner
from wallet_panel import TEXT, MUTED, TEAL, AMBER, GOLD, BLUE, BOLD, SERIF


def connect(profile, shared, session):
    try:
        from scan_preview import PreviewService, choice_key
        return Feed(session, PreviewService(profile, shared, session), choice_key)
    except Exception as exc:
        print(f"[PREVIEW] Worker unavailable. Keeping original choices only: {exc}")
        return Feed(session)


class Feed:
    """Keep originals separate from the changing assessment and the active trade."""

    def __init__(self, session, service=None, choice_key=None):
        self.session, self.service = session, service
        self.choice_key = choice_key
        self.generation = -1
        self.reason = ""
        self.latest = None
        self.failed = False
        self.preview = self.shelf = None
        self.source = self.key = self.picked = None
        self.choices = []
        self.checked = self.presented = None

    def close(self):
        service, self.service = self.service, None
        if service:
            try:
                service.close()
            except Exception as exc:
                print(f"[PREVIEW] Worker shutdown: {exc}")

    def _snapshot(self, state, record):
        if not self.service:
            return None
        try:
            value = self.service.poll(state, record or None)
            if not value or not state:
                self.latest = None
                return None
            generation = value["generation"]
            if (value["version"] != 1 or value["advisory"] is not True
                    or state["session"] != self.session or value["scan_id"] != state["last_scan_id"]
                    or any(not state.get(k) or value[k] != state[k]
                           for k in ("session", "capture_id", "service", "league"))
                    or type(generation) is not int or not value["revision"]):
                return None
            if generation <= self.generation:
                if self.latest and all(value[k] == self.latest[k] for k in (
                        "session", "scan_id", "capture_id", "service", "league", "kind", "result_timestamp")):
                    return self.latest
                return None
            if len(value["items"]) > 3:
                return None
            requested = planner.normalize(state["pairs"])
            for index, item in enumerate(value["items"]):
                if item["index"] != index or item["status"] not in ("supported", "missing", "unsupported"):
                    return None
                candidate = item.get("candidate")
                if (candidate is not None) != (item["status"] == "supported"):
                    return None
                required = planner.normalize(item["required"])
                for c in (candidate, item.get("original")):
                    if c is not None:
                        if not c["route"] or not c["legs"] or not all(
                                math.isfinite(c[k]) for k in ("profit", "gold", "efficiency")):
                            return None
                        _route(c)
                        if not planner.dependencies(c) <= required:
                            return None
                books = planner.normalize([b["pair"] for b in item["books"]])
                missing = planner.normalize(item["missing"])
                if (not required or not books <= required & requested or missing != required - books
                        or bool(missing) != (item["status"] == "missing")):
                    return None
            self.generation, self.latest = generation, value
            self.failed = False
            return value
        except Exception as exc:
            if not self.failed:
                print(f"[PREVIEW] Advisory update unavailable: {exc}")
            self.failed = True
            return None

    def poll(self, state, record):
        """A worker response cannot replace an official result or stage anything."""
        self.preview = self.shelf = self.key = None
        value = self._snapshot(state, record)
        self.reason = getattr(self.service, "reason", "") if state.get("phase") == "capturing" else ""
        scan = state.get("last_scan_id")
        if state.get("session") != self.session or type(scan) is not int:
            return
        current = record.get("session") == self.session and record.get("scan_id") == scan
        if (state.get("phase") == "capturing" and not current and value
                and value.get("kind") == "discovery" and value.get("source_scan") == scan
                and value.get("requested") == len(state.get("pairs", ()))
                and type(value.get("usable")) is int and 0 < value["usable"] <= value["requested"]
                and value["items"] and all(i["candidate"] for i in value["items"])):
            self.preview = value
        if (not current or state.get("phase") != "finished" or not record.get("timestamp")
                or record.get("problem") or record.get("waiting_balance") or record.get("replay")):
            return
        plan = record.get("plan") or {}
        if plan.get("mode") == "discovery":
            self.choices = plan.get("candidates") or []
            self.source = (scan, record["timestamp"])
            self.picked = None
            return
        if (plan.get("mode") != "refresh" or plan.get("option") or plan.get("recheck") or not plan.get("selected")
                or plan.get("previous") != scan - 1):
            return
        ref = plan.get("discovery_ref") or {}
        expected = ref.get("scan_id", plan["previous"])
        checked = None
        if (value and value.get("kind") == "shelf" and value.get("result_timestamp") == record["timestamp"]
                and type(value.get("source_scan")) is int and value["source_scan"] < scan
                and value.get("source_timestamp") and value["items"]):
            source = (value["source_scan"], value["source_timestamp"])
            originals = [i.get("original") for i in value["items"]]
            indices = [i for i, item in enumerate(value["items"]) if item.get("selected")]
            # On repeated focused scans the same route can have a different size.
            # Only the worker can trace it back through intermediate saved plans.
            if (all(originals) and len(indices) == 1 and indices[0] == ref.get("index", indices[0])
                    and (source[0] == expected or not ref and self.choice_key)
                    and source[1] == ref.get("timestamp", source[1])
                    and (not self.source or self.source[0] != source[0]
                         or (self.source == source and self.choices == originals))
                    and (originals[indices[0]] == plan["selected"] or
                         (not ref and self.choice_key and self.choice_key(originals[indices[0]])
                          == self.choice_key(plan["selected"])))):
                self.source, self.choices = source, originals
                checked = indices[0]
                self.shelf = value
        if checked is None:
            if (not self.source or self.source[0] != expected
                    or self.source[1] != ref.get("timestamp", self.source[1])
                    or plan["selected"] not in self.choices):
                return
            checked = self.choices.index(plan["selected"])
        self.checked = checked
        self.key = (self.session, *self.source, scan, record["timestamp"])
        if self.picked and self.picked[0] != self.key:
            self.picked = None

    def restore_choices(self, state, record, original):
        if (state.get("phase") != "finished" or state.get("session") != self.session
                or record["session"] != self.session or original["session"] != self.session
                or state.get("last_scan_id") != record["scan_id"]):
            return
        self.source = original["scan_id"], original["timestamp"]
        self.choices = original["plan"]["candidates"]
        self.checked = self.shelf = None
        self.key = (self.session, *self.source, record["scan_id"], record["timestamp"])
        if self.picked and self.picked[0] != self.key:
            self.picked = None

    def request(self, baseline, previous):
        if not self.key or not self.picked or self.picked[0] != self.key or self.key[3] != previous:
            return None
        idx = self.picked[1]
        ref = dict(session=self.session, scan_id=self.source[0], timestamp=self.source[1], index=idx)
        return planner.prepare(baseline, previous, (), self.choices[idx], discovery_ref=ref)


def _age(value, now):
    try:
        seconds = now - desk_quotes.stamp(value)
        return desk_pages.duration(seconds) if seconds >= 0 else "—"
    except (ValueError, TypeError, OSError, OverflowError):
        return "—"


def _route(c):
    prep = c["funding"]
    names = " → ".join(map(planner.label, c["route"] + c["route"][:1]))
    return f"{prep} prep   ·   {names}" if prep else names


def _name(p, i, y, candidate, active, width):
    text = _route(candidate)
    color = TEAL if active else TEXT
    p.text(28, y, chr(65 + i), 15, GOLD if active else MUTED, BOLD)
    lines = list(desk_decision.split_lines(text, width))
    if len(lines) == 1:
        p.text(51, y, text, 15, color, BOLD, limit=width)
    else:
        p.text(51, y-8, lines[0], 14, color, BOLD, limit=width)
        p.text(51, y+8, " ".join(lines[1:]), 14, color, BOLD, limit=width)


def progress(p, desk, value, now, waiting=None):
    p.text(26, 98, desk.progress, 17, TEXT, BOLD, limit=486)
    label = "Last preview" if waiting else "Preview"
    p.text(774, 98, f"{label}   ·   {value['usable']}/{value['requested']} usable", 16,
           AMBER if waiting else TEAL, BOLD, right=True, limit=260)
    p.line(130, [(26, 284, "ROUTE"), (-402, 82, "QUOTE · DIV"), (-493, 88, "GOLD"),
                 (-583, 85, "DIV / M"), (-680, 90, "OLDEST"), (-774, 86, "EXIT AGE")])
    for i, item in enumerate(value["items"][:3]):
        c, y = item["candidate"], 163+44*i
        p.row(y, i, h=42)
        _name(p, i, y, c, False, 253)
        p.line(y, [(-402, 87, desk_decision.figure(c["profit"], 5), BLUE),
                   (-493, 85, f"{c['gold']:,}", GOLD),
                   (-583, 84, desk_decision.figure(c["efficiency"], 3), TEXT),
                   (-680, 88, _age(item.get("oldest_utc"), now), MUTED),
                   (-774, 85, _age(item.get("exit_utc"), now), MUTED)])
    p.rule(286)
    if waiting:
        age = _age(value.get("as_of_utc"), now)
        when = "Last estimates" if age == "—" else (
            f"Estimates at {datetime.fromtimestamp(desk_quotes.stamp(value['as_of_utc'])):%H:%M:%S}   ·   {age} ago")
        p.text(26, 311, f"{waiting}   ·   Rechecks unavailable", 16, AMBER, BOLD, limit=748)
        p.text(26, 339, f"{when}   ·   Discovery continues.", 15, MUTED)
        return
    keys = "    ·    ".join(f"F{i+1}  {chr(65+i)}" for i in range(len(value["items"])))
    p.text(26, 311, f"{keys}     /     Stop after this market and recheck the chosen route", 16, TEXT, BOLD)
    p.text(26, 339, "Estimates only. Keep PoE focused. Discovery continues unless you choose.", 15, MUTED)


def _exit_change(desk, index):
    """Compare the original limit to the observed rate. No fill or P&L inference."""
    feed = desk.shortlist
    market = desk.evidence.get("market")
    terms = (feed.shelf["items"][index].get("original_terms") if feed.shelf else
             (desk.evidence.get("change") or {}).get("prior") if index == feed.checked else None)
    if not terms or not market:
        return None
    if not isinstance(terms, list) or not isinstance(terms[-1], dict):
        return None
    order = terms[-1]
    give, take = feed.choices[index]["legs"][-1]
    depth = market.depth.get((give, take))
    if (not depth or (order.get("give"), order.get("take")) != (give, take)
            or not all(type(order.get(k)) is int and order[k] > 0 for k in ("offered", "requested"))):
        return None
    n, d, _ = depth[0]
    limit = order["offered"] / order["requested"]
    return (f"Exit per {planner.label(take)}    ·    Original limit {limit:,.5g}   /   "
            f"Best at check {d/n:,.5g} {planner.label(give)}")


def draw(p, desk, now):
    feed = desk.shortlist
    source, stamp = feed.source
    scan = desk.record["scan_id"]
    staged = desk.request if (desk.request or {}).get("discovery_ref") else None
    selected = staged["discovery_ref"]["index"] if staged else feed.checked
    p.text(26, 24, f"Shortlist    /    Scan {source}", 22, GOLD, SERIF, limit=290)
    p.text(774, 24, desk.block or ("Ctrl+Shift+F8    Recheck route" if staged else "Select a row to recheck"),
           16, AMBER if desk.block else TEAL, BOLD, right=True, limit=412)
    try:
        at = datetime.fromisoformat(stamp).astimezone().strftime("%H:%M")
    except (TypeError, ValueError, OSError, OverflowError):
        at = "—"
    info = "Previous choice unavailable" if not desk.record.get("profitable") else "Check complete"
    p.text(26, 57, f"Scan {scan}    ·    {info}", 16, AMBER if not desk.record.get("profitable") else TEXT,
           BOLD, limit=395)
    p.text(774, 57, f"Original quotes {at}    ·    Checked {_age(desk.record['timestamp'], now)} ago",
           14, MUTED, right=True, limit=350)
    p.rule(78)
    p.line(96, [(26, 277, "ORIGINAL ROUTE"), (-399, 92, "QUOTE · DIV"), (-488, 85, "GOLD"),
                (-568, 76, "BOOKS"), (-774, 190, f"AT CHECK   /   {scan}")])
    for i, c in enumerate(feed.choices):
        y = 130 + i * 44
        p.row(y, i, ("shortlist", feed.key, i), i == selected, 42)
        _name(p, i, y, c, i == selected, 246)
        size = len(planner.dependencies(c))
        status, color, checked = "Unassessed", MUTED, f"—/{size}"
        if feed.shelf:
            item = feed.shelf["items"][i]
            checked = f"{len(item['books'])}/{len(item['required'])}"
            if item["status"] == "supported":
                status = desk_decision.figure(item["candidate"]["profit"], 5) + " Div quoted"
                color = BLUE
            elif item["status"] == "missing":
                status, color = "Missing books", AMBER
            else:
                status = "No viable size"
        p.line(y, [(-399, 92, desk_decision.figure(c["profit"], 5), BLUE),
                   (-488, 84, f"{c['gold']:,}", GOLD), (-568, 70, checked, TEXT), (-774, 198, status, color)])
    p.rule(245)
    item = feed.shelf["items"][selected] if feed.shelf else None
    detail = _exit_change(desk, selected) if selected is not None else None
    if item and item.get("missing"):
        detail = "Missing    ·    " + "     ".join(" / ".join(map(planner.label, pair)) for pair in item["missing"])
    p.text(26, 264, detail or "Original estimates only. A recheck collects every required market again.",
           15, TEXT, BOLD, limit=748)
    if staged:
        groups = planner.effective(staged, desk.baseline)["trade_sessions"]
        action = (f"Recheck {chr(65+selected)}    ·    All {len(staged['pairs'])} markets"
                  f"    ·    ~{desk_pages.duration(planner.estimate(groups))}")
    elif feed.checked is None:
        action = "Separate terms checked    ·    Select an original route to recheck"
    else:
        action = f"Checked {chr(65+feed.checked)}    ·    No recheck staged"
    p.text(26, 294, action, 16, TEAL if staged else MUTED, BOLD)
    if "backup" in getattr(desk, "extras", {}):
        import desk_choice_panel
        pair = desk_choice_panel.pair_name(desk.extras["backup"]["avoided"]["pair"])
        p.button(26, 320, 434, f"Backup route    ·    Avoid {pair}", desk_choice_panel.target(desk, "backup"))
    else:
        p.text(26, 336, "Comparison only    ·    Fresh verification required", 14, MUTED, limit=428)
    p.button(476, 320, 151, "Latest result", "latest_result")
    p.button(638, 320, 136, "Discovery", "discover")
