"""Classify evidence from the area log separately from any economic action."""
import math
import re
from collections import defaultdict
from dataclasses import dataclass


def map_scene(scene):
    """An Act screen can cover a town or a field area without changing the underlying zone."""
    return bool(re.fullmatch(r"Act [1-9]\d*", scene or ""))


def activity(code):
    # Match specific observed IDs before general families. No guesses from scene text.
    if not code:
        return "unknown"
    if code.lower().endswith("_town"):
        return "town"
    for prefix, label in (
        ("MapHideout", "hideout claim"), ("Hideout", "hideout"),
        ("Conquerors_", "conquerors"), ("ExpeditionLogBook_", "expedition logbook"),
        ("Abyss_Depths", "abyss depths"), ("Abyss_Hub", "abyss hub"),
        ("Abyss_Intro", "abyss introduction"), ("IncursionHub", "temple hub"),
        ("IncursionTemple", "temple"), ("Sanctum_", "trial area"),
        ("BreachDomain_", "breach domain"), ("RitualLeagueBoss", "ritual boss"),
        ("Delirium_", "delirium area"), ("MapLostTowers", "tower"),
        ("MapUnique", "unique map"),
    ):
        if code.startswith(prefix):
            return label
    if re.match(r"^Map[A-Z]", code):
        return "map"
    if re.match(r"^G\d+_\d", code):
        return "campaign area"
    if re.match(r"^P\d+_\d", code):
        return "legacy interlude"
    return "other area"


def stage(code, level):
    """Report content bands, never a character's permanent progression."""
    if match := re.match(r"^G(\d+)_", code or ""):
        return f"Act {match[1]}"
    if code == "G_Endgame_Town":
        return "endgame hub"
    if activity(code) in {"map", "unique map", "tower"}:
        if level is None or level < 65:
            return "map (unbanded)"
        if level < 70:
            return "early maps 65-69"
        if level < 80:
            return "mid maps 70-79"
        return "late maps 80+"
    return "unspecified"


def report(db):
    """Count each nonzero interval once. A gap can hide offsetting actions."""
    columns = {row[1] for row in db.execute("PRAGMA table_info(wallet)")}
    field = "area_level" if "area_level" in columns else "NULL"
    table = "gold_events" if db.execute("SELECT 1 FROM sqlite_master WHERE name='gold_events'").fetchone() else "wallet"
    totals = defaultdict(lambda: [0, 0, 0])
    for code, scene, level, context, visibility, net in db.execute(
            f"SELECT area,scene,{field},context,visibility,net FROM {table} WHERE net <> 0"):
        if context == "mixed":
            key = ("mixed", "multiple contexts", "unassigned")
        else:
            key = (stage(code, level), activity(code), scene or code or "unknown")
        row = totals[key]
        row[0] += 1
        row[1] += visibility in ("gap","interrupted")
        row[2] += net
    return dict(totals)


def show(db):
    print("Wallet changes by location | gaps may combine multiple actions")
    for key, (changes, gaps, net) in sorted(report(db).items()):
        print(" / ".join(key), f"| {changes} changes, {gaps} gaps | {net:+,} gold")
    print("Excluded opening balances and unchanged readings. No sale or pickup inferred.")


@dataclass(frozen=True)
class VendorBatch:
    """One matched lot. Value all costs at the time of acquisition or use."""
    league: str
    patch: str
    item: str
    units: int
    source: str
    sale_gold: int
    fee_gold: int
    input_ex: float
    omens: int
    omen_total_ex: float
    seconds: float

    def __post_init__(self):
        if not all(s.strip() for s in (self.league, self.patch, self.item, self.source)):
            raise ValueError("Missing lot identity")
        if any(type(n) is not int or n < 0 for n in (self.units, self.sale_gold, self.fee_gold, self.omens)):
            raise ValueError("Use nonnegative whole quantities")
        if not self.units or any(not math.isfinite(n) or n < 0 for n in
                                 (self.input_ex, self.omen_total_ex, self.seconds)) or not self.seconds:
            raise ValueError("Invalid lot size, cost or time")
        if not self.omens and self.omen_total_ex:
            raise ValueError("Omen cost without a consumed Omen")

    @property
    def gold(self):
        return self.sale_gold - self.fee_gold

    @property
    def ex(self):
        return self.input_ex + self.omen_total_ex

    def cost_div_per_million(self, *, divine_per_ex):
        """Divine cost per million usable gold at the comparison's benchmark rate."""
        if self.gold <= 0:
            return None
        _check_rate(divine_per_ex)
        return self.ex * divine_per_ex / self.gold * 1_000_000


def _check_rate(divine_per_ex):
    if divine_per_ex is None or not math.isfinite(divine_per_ex) or divine_per_ex <= 0:
        raise ValueError("Supply a positive Divine-per-Exalted benchmark")


def compare_bartering(plain, enhanced, *, value_div_per_million, divine_per_ex, gold_per_hour=0):
    """Break-even for one observed pair, never a guaranteed multiplier."""
    fields = ("league", "patch", "item", "units", "source")
    if any(getattr(plain, f) != getattr(enhanced, f) for f in fields):
        raise ValueError("Compare matched lots only")
    if plain.omens or enhanced.omens < 1:
        raise ValueError("Compare a plain sale with confirmed Omen use")
    _check_rate(divine_per_ex)
    if any(not math.isfinite(n) or n < 0 for n in (value_div_per_million, gold_per_hour)):
        raise ValueError("Invalid alternatives")
    extra = enhanced.gold - plain.gold
    time_cost = (enhanced.seconds - plain.seconds) * gold_per_hour / 3600
    extra_value_div = (extra - time_cost) * value_div_per_million / 1_000_000
    budget_div = extra_value_div - (enhanced.input_ex - plain.input_ex) * divine_per_ex
    return {"extra_net_gold": extra,
            "break_even_ex_per_omen": budget_div / divine_per_ex / enhanced.omens,
            "advantage_div": budget_div - enhanced.omen_total_ex * divine_per_ex}
