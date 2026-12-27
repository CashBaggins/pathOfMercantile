"""Advisory, single-snapshot balance comparisons. No posting, persistence or arb ranking."""
from collections import Counter, defaultdict
from functools import lru_cache
from math import isfinite

import execution_options
from execution_planning import postable
import portfolio
from scan_planner import ANCHORS, book, label


def _units(n):
    if not isinstance(n, int) or isinstance(n, bool) or n < 0:
        raise ValueError("Quantities and gold must be nonnegative whole numbers")
    return n


def _pairs(edges):
    return [list(edge) for edge in sorted({book(x, y) for x, y in edges if x != y})]


def _value(units, rates):
    if any(n and not (isfinite(rates.get(k, 0)) and rates.get(k, 0) > 0) for k, n in units.items()):
        return None
    return portfolio.mark(units, rates)


def _cost_key(cost):
    return float("inf") if cost is None else cost


def _rule(rule):
    mode = rule.get("mode", "allow")
    if mode not in ("allow", "if_needed", "exclude") or rule.keys() - {"mode", "floor"}:
        raise ValueError("Check the protection mode and floor")
    return mode, _units(rule.get("floor", 0))


def _balances(goal, wallet, held, pending):
    """Commitments here must still be IN this wallet. Escrow and future pickups are never added."""
    uncertain = goal.get("uncertain", [])
    if not isinstance(uncertain, (list, set, tuple)):
        raise ValueError("Uncertain holdings must be a list of currency names")
    excluded = set(held) | set(uncertain)
    eligible = {k: _units(n) for k, n in wallet.items() if k not in excluded}
    free = portfolio.available(eligible, pending)
    extra = goal.get("committed", {})
    for name, n in extra.items():
        if _units(n) and (n > free.get(name, 0) or eligible[name] != free[name]):
            raise ValueError("Reconcile overlapping commitments before comparing")
        if n:
            free[name] -= n
    reserved = dict(Counter(eligible) - Counter(free))
    return free, reserved, excluded


def _quantities(need, exits, depth, budget, target, fees, gold):
    """Exact small splits. Larger targets also sample affordability and stock breaks."""
    if need <= 48:
        return set(range(1, need + 1))
    samples = {1, need, min(need, gold // fees[target])}
    samples.update(need * i // 16 for i in range(1, 16))
    for src in exits:
        rows = depth[src, target]
        samples.add(postable(rows, budget.get(src, 0), target=need)[1])
        stock = 0
        for _, _, n in rows:
            stock += n
            if stock < need:
                samples.add(stock)
    return {i for v in samples for i in (v, need - v) if 0 < i <= need}


class _Search:
    """Work backwards from the requested whole output, then check the combined ledger."""

    def __init__(self, target, need, budget, depth, rates, fees, gold, direct_only):
        self.direct_only = direct_only
        self.target, self.need = target, need
        self.budget, self.depth, self.rates, self.fees, self.gold = budget, depth, rates, fees, gold
        self.exits = sorted(x for x, y in depth if y == target)
        self.sources = defaultdict(list)
        for x, y in sorted(depth):
            if x != target and budget.get(x, 0):
                self.sources[y].append(x)
        self.price = lru_cache(maxsize=4096)(self._price)
        self.limited = need > 48
        self.fee_blocked = False
        self.surplus = False

    def _price(self, x, y, qty):
        rows = self.depth[x, y]
        # Ample input for any level, still constrained by actual observed output stock.
        ceiling = max((qty * d + n - 1) // n for n, d, _ in rows) + len(rows)
        paid, got = postable(rows, ceiling, target=qty)
        if got != qty:
            return None
        return dict(give=x, take=y, offered=paid, requested=qty, fee=qty * self.fees[y])

    def _fund(self, mid, short):
        """Two sources sharing an exit pay for that exit once. Try either source first."""
        sources = self.sources[mid]
        for x in sources:
            cash = self.budget[x]
            first = self.price(x, mid, short)
            if first and first["offered"] <= cash:
                yield [first]
                continue
            part = postable(self.depth[x, mid], cash, target=short)[1]
            if not 0 < part < short:
                continue
            for y in sources:
                if y != x:
                    second = self.price(y, mid, short - part)
                    if second and second["offered"] <= self.budget[y]:
                        yield [self.price(x, mid, part), second]

    def lines(self, qty):
        for mid in self.exits:
            end = self.price(mid, self.target, qty)
            if not end:
                continue
            cost = end["offered"]
            if postable(self.depth[mid, self.target], cost)[1] > qty:
                # Exact target only. Do not recommend giving away another whole output unit.
                self.surplus = True
                continue
            owned = min(cost, self.budget.get(mid, 0))
            if owned == cost:
                yield [end]
            if self.direct_only:
                continue
            # Acquired units can pass through a protected currency without using its opening stock.
            for short in sorted({cost - owned, cost} - {0}):
                for funding in self._fund(mid, short):
                    if all(funding):
                        yield funding + [end]

    def candidate(self, orders):
        # Same exit is merged upstream. No two independent paths may claim one offer pool.
        edges = {(o["give"], o["take"]) for o in orders}
        if len(edges) != len(orders) or any((b, a) in edges for a, b in edges):
            return None
        paid = portfolio.external(orders)
        if any(n > self.budget.get(k, 0) for k, n in paid.items()):
            return None
        gold = sum(o["fee"] for o in orders)
        if gold > self.gold:
            self.fee_blocked = True
            return None
        net = portfolio.net(orders)
        if any(n > 0 and k != self.target for k, n in net.items()):
            return None
        cost = _value(paid, self.rates)
        return dict(
            orders=orders,
            gold=gold,
            consumed=paid,
            cost_div=cost,
            acquired=net[self.target],
            posts=len(orders),
        )

    def run(self):
        if not self.exits:
            return []
        # Bound joint enumeration. Always assess each individual route before combining.
        sizes = _quantities(self.need, self.exits, self.depth, self.budget, self.target, self.fees, self.gold)
        singles = {}
        picks = {}

        def key(row):
            return (-row["acquired"], _cost_key(row["cost_div"]), row["gold"], row["posts"])

        def offer(row):
            # Keep different funding mechanisms visible, not many nearby sizes of one path.
            signature = tuple((o["give"], o["take"]) for o in row["orders"])
            if signature not in picks or key(row) < key(picks[signature]):
                picks[signature] = row

        count = 0
        for qty in sorted(sizes, reverse=True):
            lines = []
            for orders in self.lines(qty):
                row = self.candidate(orders)
                if row:
                    lines.append(row)
                    offer(row)
                count += 1
                if count >= 6000:
                    self.limited = True
                    break
            lines.sort(key=key)
            if len(lines) > 12:
                self.limited = True
            singles[qty] = lines[:12]
            if count >= 6000:
                break
        # A partial combination also matters when neither source can cover the whole shortfall.
        splits = sorted(
            ((i, j) for i in singles for j in singles if i <= j and i + j <= self.need),
            key=lambda ij: -sum(ij),
        )
        attempts = 0
        best = max((row["acquired"] for row in picks.values()), default=0)
        for i, j in splits:
            if i + j < best:
                break
            for a in singles[i]:
                for b in singles[j]:
                    if attempts >= 5000:
                        self.limited = True
                        return sorted(picks.values(), key=key)
                    attempts += 1
                    if a["orders"][-1]["give"] >= b["orders"][-1]["give"] and i == j:
                        continue
                    combined = self.candidate(a["orders"] + b["orders"])
                    if combined:
                        offer(combined)
                        best = i + j
        return sorted(picks.values(), key=key)


def _detail(row, search, free, spend, clocks, fallback):
    orders, depth = [dict(o) for o in row["orders"]], search.depth
    pairs, warnings, examples = set(), [], {}
    for o, info in zip(orders, execution_options.support(depth, orders)):
        x, y = edge = o["give"], o["take"]
        pairs.add(edge)
        pairs.add((x, search.target))
        n, d, _ = depth[edge][0]
        a, b, _ = depth[y, x][0]
        eligible = info["stock"]
        if eligible < o["requested"] or info["sweep_output"] < o["requested"]:
            raise ValueError("Insufficient posted limit support")
        if info["without_top"] < o["requested"]:
            warnings.append(f"{label(x)} to {label(y)} needs the best level")
        if n * o["offered"] == d * o["requested"]:
            warnings.append(f"{label(x)} to {label(y)} has no price cushion")
        supported = postable(depth[edge], o["offered"])[1]
        if supported > o["requested"]:
            warnings.append(
                f"Same input supports {supported:,} {label(y)} on the saved book. "
                "Only the requested units count toward funding."
            )
        top = sum(s for u, v, s in depth[edge] if u * d == n * v)
        ceiling = max((v * o["requested"] + u - 1) // u for u, v, _ in depth[edge]) + len(depth[edge])
        paid, got = postable(depth[edge], ceiling, used=top, target=o["requested"])
        o.update(
            stock=eligible,
            utc=clocks[edge],
            supported_output=supported,
            without_top=info["without_top"],
            top=top,
            extra_input_without_top=paid - o["offered"] if got == o["requested"] else None,
            spread_pct=100 * (1 - n * a / (d * b)),
            best_cushion_pct=100 * (n * o["offered"] / (d * o["requested"]) - 1),
        )
    # A benchmark sale is an alternative, never a second use of inventory or proceeds.
    for name, amount in row["consumed"].items():
        if name in ANCHORS:
            continue
        quotes = []
        for anchor in ANCHORS:
            rows = depth.get((name, anchor))
            if rows:
                paid, got = postable(rows, amount)
                if got:
                    quotes.append(
                        dict(
                            give=name,
                            offered=paid,
                            take=anchor,
                            requested=got,
                            remaining=amount - paid,
                            fee=got * search.fees[anchor],
                            utc=clocks[name, anchor],
                        )
                    )
                    pairs.add((name, anchor))
        if not quotes:
            warnings.append(f"No whole direct sale for {name}")
        examples[name] = quotes
    short = search.need - row["acquired"]
    after, liquid = None, None
    if not short:
        after = Counter(free)
        after.update(portfolio.net(orders))
        after[search.target] -= spend
        after = dict(after)
        liquid = _value({k: after.get(k, 0) for k in ANCHORS}, search.rates)
    if row["cost_div"] is None:
        warnings.append("Incomplete valuation of inputs")
    if short:
        warnings.append("Partial only. Purchase not funded.")
    if fallback:
        warnings.append("Uses protected funds. Separate approval required.")
    name = " + ".join(label(k) for k in row["consumed"])
    via = [label(o["take"]) for o in orders if o["take"] != search.target]
    if via:
        name += " via " + " / ".join(dict.fromkeys(via))
        if any(o["give"] in row["consumed"] and o["take"] == search.target for o in orders):
            name += " + direct"
    return dict(
        row,
        orders=orders,
        label=name,
        shortfall=short,
        after=after,
        liquid_div=liquid,
        material_sales=examples,
        warnings=warnings,
        pairs=_pairs(pairs),
        oldest_utc=min(clocks[p] for p in pairs if p in clocks),
        fallback=fallback,
        requires_check=True,
    )


def _shortlist(rows):
    """One inexpensive, one simple and one low-fee construction plus distinct alternatives."""
    if not rows:
        return []
    best = [r for r in rows if r["acquired"] == rows[0]["acquired"]]
    chosen = []
    for row in [
        min(best, key=lambda r: r["posts"]),
        best[0],
        min(best, key=lambda r: r["gold"]),
        *(r for r in best if r["posts"] == 1),
        *best,
    ]:
        if any(
            other["posts"] <= row["posts"]
            and other["gold"] <= row["gold"]
            and all(n <= row["consumed"].get(k, 0) for k, n in other["consumed"].items())
            for other in chosen
        ):
            continue
        if row not in chosen:
            chosen.append(row)
        if len(chosen) == 5:
            break
    return chosen


def compare(goal, *, wallet, held, pending, gold, depth, clocks, rates, fees, supported):
    """All books are from ONE verified snapshot. The caller adds its provenance."""
    target = goal["currency"]
    amount, spend = _units(goal["amount"]), _units(goal.get("spend", 0))
    rules = {k: _rule(v) for k, v in goal.get("rules", {}).items()}
    if (
        target not in ANCHORS
        or spend > amount
        or not isinstance(goal.get("fallback", False), bool)
        or not isinstance(goal.get("awaiting_collection", False), bool)
    ):
        raise ValueError("Check the goal, spending amount and fallback preference")
    free, reserved, blocked = _balances(goal, wallet, held, pending)
    owned = None if target in blocked else free.get(target, 0)
    need = None if owned is None else max(0, amount - owned)
    warnings = ["Saved evidence only. Check current balances, outstanding orders and exact exit terms."]
    direct_only = goal.get("direct_only", False)
    if not isinstance(direct_only, bool):
        raise ValueError("Check direct_only")
    floor_gold = _units(goal.get("gold_floor", 0))
    out = dict(
        currency=target,
        amount=amount,
        spend=spend,
        free=owned,
        need=need,
        shortfall=need,
        direct_only=direct_only,
        gold_floor=floor_gold,
        held=sorted(blocked),
        reserved=reserved,
        balances=free,
        rules=goal.get("rules", {}),
        status="unknown",
        gold=gold,
        sunk_gold=_units(goal.get("sunk_gold", 0)),
        warnings=warnings,
        plans=[],
        fallback=[],
        pairs=[],
        missing=[],
        requires_check=True,
        limited=False,
    )
    if owned is None:
        warnings.append("Target holding is unresolved. Confirm it before funding again.")
        return out
    if max(owned, amount) - spend < rules.get(target, ("allow", 0))[1]:
        raise ValueError("The goal must leave the requested target floor after spending")
    if not need:
        out["status"] = "met"
        out["after"] = {**free, target: owned - spend}
        out["liquid_div"] = _value({k: out["after"].get(k, 0) for k in ANCHORS}, rates)
        return out
    if any(o["take"] == target for orders in pending for o in orders) or goal.get("awaiting_collection"):
        out["pending_collection"] = True
        warnings.append(
            "Unsettled order. Confirm collected units and any remaining listing before funding again."
        )
        return out
    if reserved:
        warnings.append("Reserved units excluded. Reconcile any amount already in escrow.")
    allowed = {
        k for k in supported if isinstance(fees.get(k), int) and not isinstance(fees[k], bool) and fees[k] > 0
    }
    usable = {
        (x, y): v
        for (x, y), v in depth.items()
        if x in allowed and y in allowed and v and depth.get((y, x)) and (x, y) in clocks and (y, x) in clocks
    }
    if target not in allowed:
        warnings.append("Missing selector or fee for the target")
        return out

    def budget(soft):
        cash = {}
        for k, n in free.items():
            mode, floor = rules.get(k, ("allow", 0))
            if k != target and k in allowed and (mode == "allow" or (soft and mode == "if_needed")):
                if n > floor:
                    cash[k] = n - floor
        return cash

    strict = budget(False)
    sources = sorted(strict, key=lambda x: (x not in ANCHORS, -strict[x] * rates.get(x, 0), x))
    out["missing"] = _pairs((x, target) for x in sources if (x, target) not in usable)
    out["unsupported"] = sorted(k for k, n in free.items() if n and k not in allowed)
    out["extensions"] = {
        mid: _pairs([(src, target), (src, mid), (mid, target)])
        for src in sources[:1]
        if src in ANCHORS
        for mid in sources
        if mid not in ANCHORS and ((src, mid) not in usable or (mid, target) not in usable)
    }
    if sources:
        out["pairs"] = _pairs([(sources[0], target)])
    if gold is None:
        warnings.append("No confirmed gold. Check the recorder and inventory.")
        return out
    _units(gold)
    if not usable:
        warnings.append("No usable two-sided books in this snapshot")
        return out

    def solve(cash, soft):
        search = _Search(target, need, cash, usable, rates, fees, max(0, gold - floor_gold), direct_only)
        rows = search.run()
        out["limited"] |= search.limited
        if search.surplus:
            warnings.append("Whole-unit offers with excess target output omitted.")
        if search.fee_blocked:
            warnings.append("Some sizes exceed available gold after any requested reserve")
        plans = [_detail(r, search, free, spend, clocks, soft) for r in _shortlist(rows)]
        direct = min((p["gold"] for p in plans if p["posts"] == 1 and not p["shortfall"]), default=None)
        for p in plans:
            p["after_gold"] = gold - p["gold"]
            p["gold_delta"] = p["gold"] - direct if direct is not None else None
            if p["gold_delta"]:
                p["warnings"].insert(0, f'{p["gold_delta"]:,} more gold than direct for the same goal')
        return plans

    plans = out["plans"] = solve(strict, False)
    if plans:
        out["shortfall"] = plans[0]["shortfall"]
        direct = next((p for p in plans if p["posts"] == 1 and not p["shortfall"]), None)
        out["pairs"] = (direct or plans[0])["pairs"]
    out["status"] = "shortfall" if out["shortfall"] else "review"
    if out["shortfall"]:
        warnings.append("No full protected plan in the checked scope. Other markets may help.")
        if goal.get("fallback") and budget(True) != strict:
            out["fallback"] = [p for p in solve(budget(True), True) if p["shortfall"] < out["shortfall"]]
    if out["limited"]:
        warnings.append("Bounded comparison. Some sizes or combinations were not examined.")
    out["warnings"] = list(dict.fromkeys(warnings))
    return out
