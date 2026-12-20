"""Display and select one manual request in the existing desktop alert."""
from datetime import datetime
import time

from PIL import Image, ImageDraw

import alert_panel
import scan_planner as planner
import scan_protocol as protocol
import trade_gold
from ascan_settings import expected_pairs, read_json
from wallet_panel import WIDTH, BG, HEADER, TEXT, MUTED, RULE, TEAL, AMBER, GOLD, BLUE, SANS, BOLD, SERIF, font


HEIGHT = 366


def names(items):
    return " → ".join(planner.SHORT[c] for c in items)


def compact(pairs):
    return "   ".join(" / ".join(planner.SHORT[c] for c in p) for p in pairs)


def scope(crosses):
    for label, n in planner.OPTIONS.items():
        if set(crosses) == set(planner.CROSSES[:n]):
            return label
    return "Custom"


def saved_crosses(config):
    pairs = expected_pairs(config)
    crosses = pairs.intersection(planner.CROSSES)
    return crosses if crosses and planner.markets(crosses) == pairs else None


class Desk:
    def __init__(self):
        self.crosses = set(planner.CROSSES)
        self.edit = None
        self.choice = None
        self.result = None
        self.record = {}
        self.ideas = []
        self.saved = self.request = self.active = None
        self.baseline = {}
        self.previous = -1
        self.wallet = {}
        self.note = self.progress = self.gold = ""
        self.block = "Checking laptop OCR"
        self.notice = ""
        self.notice_until = 0

    def warn(self, message):
        self.notice, self.notice_until = message, time.monotonic() + 10

    def poll(self, profile, shared, record, saved, dismissed, capturing):
        """Read only. A service recovery, new alert or click never starts capture."""
        self.saved = None if dismissed else saved
        self.record = {} if dismissed else record
        key = (self.record.get("scan_id"), self.record.get("timestamp"))
        self.ideas = self.record.get("plan", {}).get("candidates", []) if not saved else []
        if key != self.result:
            self.result = key
            self.edit = None
            self.choice = 0 if self.ideas else None
        if not self.ideas:
            self.choice = None
        self.progress = self.block = self.note = self.gold = ""
        self.request = None
        try:
            self.wallet = read_json(profile / "my_currency.json")
            config = read_json(shared / "trade_config.json")
            saved_set = saved_crosses(config)
            if self.baseline and config != self.baseline:
                self.edit = self.choice = None
                if saved_set:
                    self.crosses = saved_set
                self.warn("Checklist changed. Check markets and limits.")
            self.baseline = config
            state = protocol.read(shared / "run_state.json", {})
            done = protocol.read(shared / "ocr_complete.json", {})
            self.previous = state.get("last_scan_id", -1)
            last = protocol.read(profile / "live" / "last_processed.json", {}).get("last_processed_id", -1)
            complete = done.get("latest_complete_scan", -1) == self.previous
            if done.get("status") in ("recovered", "incomplete") and complete:
                self.note = (f"Scan {self.previous}   ·   {done['status'].capitalize()} "
                             f"{done.get('processed', 0)}/{done.get('expected', 0)}   ·   History only")
            elif self.previous >= 0:
                self.note = f"Last scan   {self.previous}"
            try:
                protocol.service_id(shared, read_json(profile / "league.json")["league"])
            except protocol.Offline:
                self.block = "OCR offline  ·  Check laptop watchdog"
            if complete and not self.block and any((shared / "pending").glob("scan_*")):
                self.block = "Check pending laptop captures"
            if capturing or not complete or last != self.previous:
                self.progress = "Preparing capture"
                if not complete:
                    size = len(state.get("pairs", ()))
                    prefix = f"scan_{self.previous:06d}_*.png"
                    processed = len(list((shared / "completed").glob(prefix)))
                    captured = processed + sum(len(list((shared / d).glob(prefix))) for d in ("pending", "failed"))
                    self.progress = (f"Scan {self.previous}    ·    Captured {min(captured, size)}/{size}"
                                     f"    ·    OCR {processed}/{size}")
                elif last != self.previous:
                    self.progress = f"Scan {self.previous}    ·    Checking books and ranking routes"
                return
            self.active = None
            if self.record and self.record.get("scan_id") != self.previous:
                self.record, self.ideas, self.choice = {}, [], None
                self.block = "Updating scan result"
            if saved and saved.get("Status") == "Pending" and not dismissed:
                self.block = "Review the pending trade or press Done"
            if self.baseline.get("trade_limits"):
                try:
                    balance = trade_gold.confirmed(profile, time.time())["balance"]
                    self.gold = f"{balance:,} gold confirmed"
                except ValueError:
                    self.gold = "Show inventory in hideout for fresh gold"
            self.prepare()
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
            self.block = "Check shared files  ·  Run ascan --check"
            self.request = None

    def prepare(self):
        self.request = None
        if self.progress or not self.baseline or self.edit is not None:
            return
        selected = self.ideas[self.choice] if self.choice is not None else None
        self.request = planner.prepare(self.baseline, self.previous, self.crosses, selected)

    def action(self, target):
        if self.progress:
            return
        if target == "markets":
            self.edit = self.crosses.copy()
        elif target == "cancel":
            self.edit = None
        elif target == "apply" and self.edit:
            self.crosses, self.edit, self.choice = self.edit, None, None
        elif target == "discover":
            self.choice = None
        elif target == "shared" and self.edit is not None:
            self.edit = saved_crosses(self.baseline) or self.edit
        elif target in planner.OPTIONS:
            self.edit = set(planner.CROSSES[:planner.OPTIONS[target]])
        elif isinstance(target, tuple) and self.edit is not None:
            self.edit.symmetric_difference_update([target])
        elif type(target) is int and target < len(self.ideas):
            self.choice = target
        self.prepare()

    def start(self):
        if self.block or self.progress or not self.request or self.edit is not None:
            return None
        self.notice_until = 0
        self.active = self.request
        self.progress = "Preparing capture"
        return self.active


def render(desk, now=None):
    """Return the panel and its actual hit regions in unscaled design coordinates."""
    image = Image.new("RGB", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(image)
    hits = []

    def text(x, y, content, size=15, color=TEXT, face=SANS, *, right=False, limit=742):
        while size > 11 and draw.textlength(content, font=font(face, size)) > limit:
            size -= 1
        if draw.textlength(content, font=font(face, size)) > limit:
            while content and draw.textlength(content+"…", font=font(face, size)) > limit:
                content = content[:-1]
            content += "…"
        draw.text((x, y), content, font=font(face, size), fill=color, anchor="rm" if right else "lm")

    def button(x, y, w, title, action, active=False):
        box = (x, y, x+w, y+32)
        draw.rounded_rectangle(box, radius=4, fill="#343023" if active else HEADER,
                               outline=GOLD if active else RULE)
        draw.text((x+w/2, y+15), title, font=font(BOLD, 14),
                  fill=GOLD if active else TEXT if action is not None else MUTED, anchor="mm")
        if action is not None:
            hits.append((box, action))

    def rule(y):
        draw.line((26, y, 774, y), fill=RULE)

    def market_label(groups):
        n = len(protocol.pairs(dict(trade_sessions=groups)))
        return f"{n} markets   ·   ~{planner.estimate(groups)}s"

    if desk.edit is not None:
        text(26, 27, "Discovery markets", 23, GOLD, SERIF)
        if desk.edit:
            groups = planner.sessions(planner.markets(desk.edit))
            text(774, 27, market_label(groups), 18, TEAL, BOLD, right=True)
        for i, (name, n) in enumerate(planner.OPTIONS.items()):
            button(26+i*130, 56, 119, f"{name}  ·  {len(planner.markets(planner.CROSSES[:n]))}",
                   name, name == scope(desk.edit))
        if desk.baseline and (saved_set := saved_crosses(desk.baseline)):
            button(655, 56, 119, f"Shared  ·  {len(planner.markets(saved_set))}", "shared")
        text(26, 113, "CROSS MARKETS    /    BOTH DIRECTIONS", 13, MUTED, BOLD)
        for i, pair in enumerate(planner.CROSSES):
            x, y = 26 + 251*(i%3), 132 + 44*(i//3)
            checked = pair in desk.edit
            button(x, y, 236, compact([pair]), pair, checked)
            if checked:
                draw.line([(x+16, y+16), (x+21, y+21), (x+30, y+11)], fill=GOLD, width=2)
        rule(228)
        text(26, 250, "DIVINE BENCHMARKS    /    INCLUDED AUTOMATICALLY", 13, MUTED, BOLD)
        marks = [c for c in planner.SHORT if any(c in edge for edge in desk.edit)]
        text(26, 277, "     ".join(planner.SHORT[c] for c in marks) or "Select a cross market.", 18)
        text(26, 332, "Applies to this session. Keeps your trading limits.", 15, MUTED)
        button(525, 317, 94, "Cancel", "cancel")
        button(632, 317, 142, "Use selection", "apply" if desk.edit else None, bool(desk.edit))
        return image, hits

    plan = desk.active if desk.progress else desk.request
    title = "Focused refresh" if plan and plan["selected"] else scope(desk.crosses)+" discovery"
    draw.rectangle((0, 0, WIDTH, 72), fill=HEADER)
    text(26, 24, title if desk.progress else "Next  ·  " + title, 22, GOLD, SERIF, limit=248)
    if plan:
        text(285, 25, market_label(planner.effective(plan, plan["baseline"])["trade_sessions"]),
             16, TEXT, BOLD)
    status = desk.block or ("Scanning" if desk.progress else "OCR ready")
    text(774, 25, status, 15, AMBER if desk.block else TEAL, BOLD, right=True, limit=318)
    limits = desk.baseline.get("trade_limits")
    caps = (f"Limits    {limits['max_gold']:,} gold    ·    {limits['max_divines']} Div"
            if limits else "No preset caps" if desk.baseline else "Limits unavailable")
    text(26, 55, caps, 15, MUTED)
    warning = time.monotonic() < desk.notice_until
    text(774, 55, desk.notice if warning else desk.gold, 14, AMBER if warning else MUTED,
         right=True, limit=433)
    record = desk.record
    result = record.get("plan", {})
    selected = result.get("selected")
    number = record.get("scan_id")
    if desk.progress:
        text(26, 128, desk.progress, 22, TEXT, BOLD)
        text(26, 173, "Keep PoE 2 focused and the controls clear until capture ends.", 17, MUTED)
        if plan:
            text(26, 223, compact(plan["pairs"]), 16, BLUE)
        text(26, 323, "Waiting for a complete, validated set of order books.", 16, MUTED)
        return image, hits

    expired = False
    if record.get("oldest_utc"):
        oldest = datetime.fromisoformat(record["oldest_utc"]).timestamp()
        expired = (now if now is not None else time.time()) - oldest >= protocol.QUOTE_TTL
    if desk.saved or (record.get("profitable") and not expired and desk.choice is not None):
        image.paste(alert_panel.render(record, desk.saved), (0, 76))
        if selected and not desk.saved:
            fresh = desk.ideas[0]
            text(26, 343, f"Scan {result['previous']} → {number}     "
                 f"{selected['investment']:,} → {fresh['investment']:,} {planner.SHORT[fresh['route'][0]]}     "
                 f"{selected['profit']:.4f} → {fresh['profit']:.4f} Div     "
                 f"{selected['gold']:,} → {fresh['gold']:,} gold", 16, TEAL, BOLD)
        elif desk.saved:
            text(26, 343, "Trade history keeps the forecast and observed changes.", 15, MUTED)
        return image, hits

    if desk.ideas:
        label = ("Discovery next    ·    Select a route to switch back to refresh" if desk.choice is None else
                 "Quotes expired    ·    Refresh before trading" if expired else
                 "Selected route lost    ·    Refresh an alternative" if selected else
                 "Discovery only    ·    Select a route to refresh")
        text(26, 98, f"Scan {number}    /    {label}", 17, AMBER if expired or selected else TEAL, BOLD)
        for x, label in ((26, "ROUTE"), (456, "START"), (563, "PROFIT (DIV)"), (666, "GOLD"), (770, "DIV / 1M")):
            text(x, 136, label, 13, MUTED, BOLD, right=x > 26)
        rule(151)
        for i, c in enumerate(desk.ideas):
            y = 175+i*42
            box = (20, y-19, 780, y+19)
            active = desk.choice == i
            draw.rectangle(box, fill="#20312e" if active else HEADER)
            hits.append((box, i))
            route = c["route"]
            text(29, y, ("●    " if active else "○    ")+names(route + route[:1]), 17,
                 TEAL if active else TEXT, BOLD, limit=325)
            for x, v, color in ((456, f"{c['investment']:,} {planner.SHORT[route[0]]}", TEXT),
                                (563, f"{c['profit']:.4f}", BLUE), (666, f"{c['gold']:,.0f}", GOLD),
                                (770, f"{c['efficiency']:.3f}", TEXT)):
                text(x, y, v, 16, color, BOLD, right=True, limit=93)
        rule(290)
        text(26, 311, "NEXT    /    " + ("ROUTE, FUNDING AND DIVINE MARKS" if desk.choice is not None
                                       else "DISCOVERY MARKETS"), 13, MUTED, BOLD)
        if plan:
            text(26, 340, compact(plan["pairs"]), 16)
    elif plan:
        if record.get("problem") and "History only" not in desk.note:
            note = f"Scan {number} skipped    ·    {record['problem']}"
        elif result:
            note = f"Scan {number}    ·    " + ("Selected route no longer pays" if selected else
                    "No profitable route within limits" if record.get("over_budget") else "No profitable route")
        else:
            note = desk.note or "Ready for your first discovery"
        text(26, 99, note, 17, AMBER if record.get("problem") or result else TEXT, BOLD)
        for x, s in ((26, "HAVE"), (255, "WALLET"), (300, "WANT"), (771, "MARKETS")):
            text(x, 137, s, 13, MUTED, BOLD, right=x in (255, 771))
        rule(152)
        for i, group in enumerate(planner.effective(plan, desk.baseline)["trade_sessions"]):
            have, targets = group["base_currency"], group["target_currencies"]
            y = 172 + i*33
            text(26, y, have, 16, TEXT, BOLD)
            text(255, y, f"{desk.wallet.get(have, 0):,}", 16, BLUE, BOLD, right=True)
            text(300, y, "      ".join(planner.SHORT[t] for t in targets), 16)
            text(771, y, str(len(targets)), 16, MUTED, right=True)
        rule(297)
        text(26, 319, "Each market covers both directions. Rank by Divine profit per million gold.", 15, MUTED)
        text(26, 345, "Discovery prepares a shortlist. Refresh a route separately to see orders.", 15, TEAL)
    else:
        text(26, 123, "No scan prepared. Check the desktop and laptop connection.", 18, MUTED)
    return image, hits
