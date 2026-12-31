"""Pure whole-unit exchange planning. No capture, file access or order submission."""
from collections import Counter
from fractions import Fraction
from functools import lru_cache
from math import fsum, isfinite, log


def levels(books):
    """Each direction draws on a different offer pool. Stock is in output units."""
    result = {}
    for x, targets in books.items():
        for y, data in targets.items():
            for reverse, side in enumerate(("available_trades", "competing_trades")):
                rows = []
                for price, units in data.get(side, ())[:5]:
                    ratio = Fraction(str(price))
                    rate = (1 / ratio if reverse else ratio).limit_denominator(10**7)
                    if rate <= 0 or int(units) != units or units <= 0:
                        raise ValueError("Invalid exchange depth")
                    rows.append((rate.numerator, rate.denominator, int(units)))
                if rows:
                    edge = (y, x) if reverse else (x, y)
                    if edge in result:
                        raise ValueError("Duplicate market direction")
                    result[edge] = tuple(rows)
    return result


def fill(rows, available, used=0, target=None):
    """Return (spent, received), rounding once per crossed level, never past depth."""
    paid = got = 0
    for num, den, stock in rows:
        if used >= stock:
            used -= stock
            continue
        amount = min(stock - used, (available - paid) * num // den)
        used = 0
        if target is not None:
            amount = min(amount, target - got)
        if amount <= 0:
            break
        paid += (amount * den + num - 1) // num
        got += amount
        if paid == available or got == target:
            break
    return paid, got


def net(orders):
    # This runs twice per sized funding variant. Avoid constructing Counter
    # objects in the inner loop while retaining the same first-seen order.
    change = {}
    for o in orders:
        x, y = o["give"], o["take"]
        change[x] = change.get(x, 0) - o["offered"]
        change[y] = change.get(y, 0) + o["requested"]
    return {k: v for k, v in change.items() if v}


def mark(delta, rates):
    return fsum(n * rates[k] for k, n in delta.items() if n)


def external(orders):
    """Peak outside inputs if preceding orders are filled and collected."""
    flow, reserved = Counter(), Counter()
    for order in orders:
        x, y = order["give"], order["take"]
        flow[x] -= order["offered"]
        reserved[x] = max(reserved[x], -flow[x])
        flow[y] += order["requested"]
    return dict(+reserved)


def available(wallet, pending):
    """Reserve peak external inputs of saved attempts. Never count their future proceeds."""
    cash = Counter(wallet)
    for orders in pending:
        cash.subtract(external(orders))
    return dict(+cash)


class Exchange:
    # Alternative sizing models share wallet, funding and fee accounting. Keep
    # the original sweep for historical forecasts and the direct-sale benchmark.
    fill = staticmethod(fill)

    def __init__(self, books, rates, fees, wallet, gold):
        if type(gold) is not int or gold < 0 or any(type(n) is not int or n < 0 for n in wallet.values()):
            raise ValueError("Check gold and wallet quantities")
        self.depth = levels(books)
        self.buy_edges = {(x, y) for x, markets in books.items() for y in markets}
        self.currencies = sorted({k for edge in self.depth for k in edge})
        for k in self.currencies:
            if type(fees.get(k)) is not int or fees[k] <= 0:
                raise ValueError(f"Missing exchange fee for {k}")
            if not isfinite(rates.get(k, 0)) or rates.get(k, 0) <= 0:
                raise ValueError(f"Missing Divine benchmark for {k}")
        self.rates, self.fees = rates, fees
        self.wallet, self.gold = wallet, gold
        self.stats = dict(routes=0, sizes=0, funded=0, over_budget=False)
        # Caches are per snapshot. Reuse a funding curve across route rotations.
        self.funding = lru_cache(maxsize=8192)(self._funding)
        # Direct-sale comparisons sweep the original book, even for posted orders.
        self._sale_fill = lru_cache(maxsize=8192)(fill)
        self.sources = lru_cache(maxsize=None)(self._sources)
        self.bridges = lru_cache(maxsize=None)(self._bridges)

    def order(self, x, y, out):
        return dict(give=x, take=y, offered=out[0], requested=out[1], fee=out[1] * self.fees[y])

    def conversions(self, x, y):
        if (x, y) in self.depth:
            yield (x, y)
        for mid in self.currencies:
            if mid not in (x, y) and (x, mid) in self.depth and (mid, y) in self.depth:
                yield (x, mid, y)

    def convert(self, route, amount, used, target=None):
        """Work backwards from desired output so a bridge doesn't consume excess inventory."""
        x, y = route[:2]
        a = (x, y)
        first = self.fill(self.depth[a], amount, used.get(a, 0), target if len(route) == 2 else None)
        if not first[1]:
            return []
        if len(route) == 2:
            return [self.order(x, y, first)]
        z = route[2]
        second = self.fill(self.depth[y, z], first[1], used.get((y, z), 0), target)
        if not second[1]:
            return []
        first = self.fill(self.depth[a], amount, used.get(a, 0), second[0])
        return [self.order(x, y, first), self.order(y, z, second)]

    def _sources(self, start):
        options = []
        for x in self.currencies:
            if x == start or not self.wallet.get(x):
                continue
            for route in self.conversions(x, start):
                orders = self.convert(route, self.wallet[x], {})
                if orders:
                    amount = orders[-1]["requested"]
                    price = orders[0]["offered"] * self.rates[x] / amount
                    fee = sum(o["fee"] for o in orders) / amount
                    options.append((route, amount, price, fee))
        return sorted(options, key=lambda p: (p[2], p[3], p[0]))

    def _bridges(self, start):
        """Pool small lots *before* rounding the final conversion to a whole unit."""
        groups = []
        for mid in self.currencies:
            if (mid, start) not in self.depth:
                continue
            suppliers = [p for p in self.sources(mid) if len(p[0]) == 2 and p[0][0] != start]
            own = self.wallet.get(mid, 0)
            if not suppliers or not own and len(suppliers) == 1:
                continue
            maximum = own + sum(s[1] for s in suppliers)
            limit = self.fill(self.depth[mid, start], maximum)[1]
            if limit:
                groups.append((mid, maximum, limit, suppliers))
        return groups

    def pooled(self, start, missing, preferred=()):
        for mid, maximum, limit, suppliers in self.bridges(start):
            if missing > limit:
                continue
            pay = self.fill(self.depth[mid, start], maximum, target=missing)
            gap = pay[0] - self.wallet.get(mid, 0)
            if gap <= 0:
                continue
            sequences = [[first] + [s for s in suppliers if s != first] for first in suppliers]
            if preferred and preferred[-1] == (mid, start):
                by_edge = {s[0]: s for s in suppliers}
                prefix = preferred[:-1]
                if len(set(prefix)) == len(prefix) and all(edge in by_edge for edge in prefix):
                    sequences.append([by_edge[edge] for edge in prefix])
            for sequence in sequences:
                need, used, orders = gap, Counter(), []
                for route, *_ in sequence:
                    step = self.convert(route, self.wallet[route[0]], used, need)[0]
                    orders.append(step)
                    used[route] += step["requested"]
                    need -= step["requested"]
                    if not need:
                        break
                if not need:
                    orders.append(self.order(mid, start, pay))
                    used[mid, start] += pay[1]
                    yield orders, used

    @staticmethod
    def _selected_sources(sources, start, preferred):
        """Rebuild the requested direct and bridged sales from today's supply curves."""
        by_route = {s[0]: s for s in sources}
        sequence, route = [], ()
        for x, y in preferred:
            if route and route[-1] != x:
                return []
            route = (*route, y) if route else (x, y)
            if y == start:
                if route not in by_route:
                    return []
                sequence.append(by_route[route])
                route = ()
        return [] if route else sequence

    def _funding(self, start, missing, preferred=()):
        """Compare each source first, then combine by cost, fees or fewest steps."""
        if missing <= 0:
            return [([], {})]
        if missing * self.fees[start] > self.gold:
            self.stats["over_budget"] = True
            return []
        sources = self.sources(start)
        solutions = {}
        sequences = [[first] + [s for s in sources if s != first] for first in sources]
        sequences.extend(
            [sorted(sources, key=lambda p: p[3]), sorted(sources, key=lambda p: (len(p[0]), -p[1]))]
        )
        if preferred:
            sequences.append(self._selected_sources(sources, start, preferred))
        for seq in sequences:
            need, gold = missing, self.gold
            cash, used, orders = self.wallet.copy(), Counter(), []
            for route, capacity, _, _ in seq:
                x = route[0]
                if not cash[x]:
                    continue
                steps = self.convert(route, cash[x], used, min(need, capacity))
                if not steps:
                    continue
                cost = sum(o["fee"] for o in steps)
                if cost > gold:
                    self.stats["over_budget"] = True
                    continue
                gold -= cost
                orders.extend(steps)
                for o in steps:
                    used[o["give"], o["take"]] += o["requested"]
                cash[x] -= steps[0]["offered"]
                need -= steps[-1]["requested"]
                if not need:
                    key = tuple((o["give"], o["take"], o["requested"]) for o in orders)
                    solutions[key] = orders, used
                    break
        for orders, used in self.pooled(start, missing, preferred):
            key = tuple((o["give"], o["take"], o["requested"]) for o in orders)
            solutions[key] = orders, used
        return list(solutions.values())

    def consolidation(self, source, target):
        """Comparable, mutually exclusive sales. The entire proceeds are portfolio transfers."""
        options = []
        for route in self.conversions(source, target):
            balance = self.wallet.get(source, 0)
            lo, hi = 0, balance
            while lo < hi:
                mid = (lo + hi + 1) // 2
                sale = self.convert(route, mid, {})
                if sum(o["fee"] for o in sale) <= self.gold:
                    lo = mid
                else:
                    hi = mid - 1
            orders = self.convert(route, lo, {})
            if orders:
                paid, got = orders[0]["offered"], orders[-1]["requested"]
                options.append(
                    dict(
                        route=list(route),
                        orders=orders,
                        spent=paid,
                        received=got,
                        remaining=balance - paid,
                        gold=sum(o["fee"] for o in orders),
                        mark_change=mark(net(orders), self.rates),
                    )
                )
        return sorted(options, key=lambda d: (-d["received"], d["spent"], d["gold"], len(d["route"])))

    def stakes(self, start, second):
        """Enumerate distinct first fills. Inputs giving the same fill are equivalent."""
        held = self.wallet.get(start, 0)
        # This is an upper bound only. The funding ledger validates inventory and depth.
        capacity = max(
            sum(p[1] for p in self.sources(start)), max((p[2] for p in self.bridges(start)), default=0)
        )
        upper = held + min(self.gold // self.fees[start], capacity)
        depth = self.depth[start, second]
        max_cost, quantity = self.fill(depth, upper)
        fee_units = self.gold // self.fees[second]
        if quantity > fee_units:
            self.stats["over_budget"] = True
        if not quantity or not fee_units:
            return
        max_cost = min(max_cost, self.fill(depth, upper, 0, fee_units)[0])
        prev = 0
        distinct_outputs = min(quantity, fee_units)
        for n in range(1, min(max_cost, distinct_outputs) + 1):
            # On a sub-unit first book, step by output quantity instead of inputs.
            if max_cost > distinct_outputs:
                paid, _ = self.fill(depth, upper, 0, n)
            else:
                paid, _ = self.fill(depth, n)
            if paid > prev:
                prev = paid
                yield paid

    def cycle(self, edges, stake, used, closing_credit=0):
        """Close the directed cycle once, optionally counting a prepaid last leg."""
        money, orders = stake, []
        for i, (x, y) in enumerate(edges):
            target = None
            if closing_credit and i == len(edges) - 1:
                target = stake - closing_credit
                if not target:
                    break
            out = self.fill(self.depth[x, y], money, used.get((x, y), 0), target)
            if not out[1] or (not i and out[0] != stake):
                return []
            orders.append(self.order(x, y, out))
            money = out[1]
        return orders

    def direct_premium(self, delta):
        """Separate sale premium from arbitrage. Counterfactual uses its own book."""
        premium = 0.0
        for source, n in delta.items():
            if n >= 0:
                continue
            value = -n * self.rates[source]
            for target, gain in delta.items():
                if gain > 0 and (source, target) in self.depth:
                    spent, got = self._sale_fill(self.depth[source, target], -n)
                    value = max(value, got * self.rates[target] + (-n - spent) * self.rates[source])
            premium += value + n * self.rates[source]
        return premium

    def evaluate(self, path, edges, stake, funding, cycle, gross):
        orders = funding + cycle
        cost = sum(o["fee"] for o in orders)
        if cost > self.gold:
            self.stats["over_budget"] = True
            return
        # A favorable mark on an inventory conversion is not trading income.
        # Limit attribution to the same stand-alone cycle and charge real funding losses.
        funding_change = mark(net(funding), self.rates)
        bound = gross + min(0, funding_change)
        if bound <= 1e-12:
            return
        change = net(orders)
        marked = mark(change, self.rates)
        # Direct premium is nonnegative, so neither upper bound can improve.
        if marked <= 1e-12:
            return
        premium = self.direct_premium(change)
        profit = min(marked - premium, bound)
        if profit <= 1e-12:
            return
        start = edges[0][0]
        label = " → ".join([x for x, y in edges] + [start])
        return dict(
            path=path,
            path_string=label,
            investment=stake,
            start_currency=start,
            investment_benchmark=stake * self.rates[start],
            gold_cost=cost,
            funding_orders=len(funding),
            funding_gold=sum(o["fee"] for o in funding),
            funding_change=funding_change,
            trading_surplus=gross,
            portfolio_change=marked,
            sale_premium=premium,
            composition_change=marked - profit,
            profit_benchmark=profit,
            efficiency=profit * 1e6 / cost,
            surplus=change,
            orders=orders,
            scale=None,
        )

    def _refresh_paths(self, paths, route):
        """Test the chosen rotation even when the focused basket has a different finder."""
        if len(route) < 3 or len(set(route)) != len(route):
            raise ValueError("Invalid refresh route")
        edges = list(zip(route, route[1:] + route[:1]))
        others = [path for path in paths if [(e["have"], e["want"]) for e in path] != edges]
        chosen = []
        for x, y in edges:
            if (x, y) not in self.depth:
                return others
            num, den, _ = self.depth[x, y][0]
            side = "buy" if (x, y) in self.buy_edges else "sell"
            chosen.append(dict(have=x, want=y, type=side, weight=log(den / num)))
        if fsum(e["weight"] for e in chosen) >= -1e-12:
            return others
        return [chosen, *others]

    def candidates(self, paths, progress=lambda *_: None, *, selected=None):
        """Yield sized, funded plans before reducing them to per-shape leaders."""
        if selected:
            paths = self._refresh_paths(paths, selected["route"])
        for i, path in enumerate(paths, 1):
            self.stats["routes"] = i
            edges = [(e["have"], e["want"]) for e in path]
            start, second = edges[0]
            preferred = ()
            if selected and [x for x, _ in edges] == selected["route"]:
                preferred = tuple(map(tuple, selected["legs"][:selected.get("funding", 0)]))
            held = self.wallet.get(start, 0)
            progress(i, len(paths), self.stats["sizes"])
            for q in self.stakes(start, second):
                self.stats["sizes"] += 1
                if self.stats["sizes"] % 256 == 0:
                    progress(i, len(paths), self.stats["sizes"])
                clean = self.cycle(edges, q, {})
                if not clean:
                    continue
                gross = mark(net(clean), self.rates)
                if gross <= 1e-12:
                    continue
                for funding, used in self.funding(start, max(0, q - held), preferred):
                    if funding:
                        self.stats["funded"] += 1
                    # When the exit also funded the start, compare netting it against
                    # the original stake with leaving the resulting inventory as is.
                    credit = used.get(edges[-1], 0)
                    offsets = {0, credit, q} if credit else (0,)
                    for offset in sorted(offsets):
                        loop = self.cycle(edges, q, used, offset) if funding else clean
                        if not loop:
                            continue
                        result = self.evaluate(path, edges, q, funding, loop, gross)
                        if result:
                            yield result

    def search(self, paths, progress=lambda *_: None, *, selected=None):
        """Keep both efficient and absolute-profit alternatives per directed order shape."""
        best = {}
        for result in self.candidates(paths, progress, selected=selected):
            shape = (
                tuple((e["have"], e["want"]) for e in result["path"]),
                result["funding_orders"],
                tuple((o["give"], o["take"]) for o in result["orders"]),
            )
            for key in ("efficiency", "profit_benchmark"):
                old = best.get((shape, key))
                if not old or (result[key], -result["gold_cost"]) > (old[key], -old["gold_cost"]):
                    best[shape, key] = result
        unique = {id(loop): loop for loop in best.values()}
        return sorted(unique.values(), key=lambda d: (-d["efficiency"], len(d["orders"]), d["gold_cost"]))
