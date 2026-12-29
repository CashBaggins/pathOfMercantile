"""Route-level controls for the read-only history comparison."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase

from desk_history import Check, Idea
from desk_route_view import View
import route_history as history
import scan_planner as planner

D, E, C, A, V = planner.DIV, planner.EX, planner.CHAOS, planner.ALCH, planner.VAAL
START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def stamp(n):
    return START + timedelta(seconds=n)


def idea(n, route=(D, E, V), *, div=1.0, gold=50000):
    markets = planner.dependencies(dict(route=route, legs=[]))
    return Idea(("desk-test", n, stamp(n).isoformat(), "terms"), n, stamp(n), route, frozenset(markets),
                div, gold, size=3, quoted_gold=gold)


def win(n, **kwargs):
    a = idea(n, **kwargs)
    return replace(a, identity=(str(n), "desk-test", stamp(n).isoformat(), "revision"),
                   mark=a.quote, net=((D, 1),))


def check(n, div=1.0, gold=50000):
    return Check(n, "Rechecked", div, 3, gold, stamp(n).isoformat())


def desk():
    return SimpleNamespace(draft=None, selectors={D, E, C, A, V}, fees={D, E, C, A, V})


class Comparisons(TestCase):
    def test_rotation_keeps_direction_and_counts_complete_coverage_once(self):
        a = idea(1)
        b = idea(1, (E, V, D), div=1.5)
        c = idea(3, (D, V, E))
        groups = history.assemble([a, b, c], [], {1: a.markets, 2: {(E, V)}, 3: c.markets})
        self.assertEqual(len(groups), 2)
        self.assertEqual((len(groups[0].events), len(groups[0].listings), groups[0].covered), (2, 1, 2))
        self.assertEqual(groups[0].discovery.quote, b)
        self.assertNotEqual(groups[0].key, groups[1].key)

    def test_expensive_growth_lowers_rate_and_distinct_sizes_never_share_a_result(self):
        base = idea(1, div=2, gold=200000)
        recost = check(2, 2.4, 600000)
        q = replace(base, check=recost)
        alt = replace(base, quote=3.5, gold=250000, quoted_gold=250000)
        w = replace(win(2, div=2.4, gold=600000), mark=2.2, gold=550000)
        group, = history.assemble([q, alt], [w], {})
        a = group.pick("Last recheck")
        self.assertEqual((a.found_rate, a.check_rate, a.gain.rate), (10, 4, 4))
        self.assertIsNone(group.discovery.result)
        self.assertEqual(len(group.events), 2)
        for other in (replace(w, identity=("2", "desk-other", w.identity[2], "revision")),
                      replace(w, identity=("2", "desk-test", stamp(9).isoformat(), "revision")),
                      replace(w, size=4), replace(w, quote=.8), replace(w, quoted_gold=125),
                      replace(w, route=(E, V, D))):
            g, = history.assemble([q], [other], {})
            self.assertIsNone(g.pick("Last recheck").result)
            self.assertEqual(len(g.wins), 1)

    def test_repeat_rechecks_keep_earlier_win_without_reviving_quote_after_loss(self):
        q = replace(idea(1), earlier=(check(2),), check=Check(3, "Gone", stamp=stamp(3).isoformat()))
        g, = history.assemble([q], [win(2)], {})
        self.assertIsNone(g.pick("Last recheck").check_rate)
        self.assertEqual(g.pick("Last recheck").check.status, "Gone")
        self.assertEqual(len(g.listings), 1)
        self.assertEqual(len(g.checks), 2)
        self.assertEqual(len(g.wins), 1)
        self.assertEqual(g.wins[0].check.scan, 2)

    def test_pool_uses_only_paired_results_and_costs_including_refunds(self):
        a = replace(win(1), gold=40000, refunded=10000)
        b = replace(win(2), gold=160000, net=((E, 10),), basis="Reconstructed")
        c = replace(win(3), gold=None, mark=6, basis="Reported")
        unpriced = replace(win(4), mark=None, basis="Completed")
        g, = history.assemble([], [a, b, c, unpriced], {})
        self.assertEqual(len(g.wins), 3)
        self.assertEqual((g.pooled.mark, g.pooled.gold, g.pooled.rate), (2, 200000, 10))
        self.assertEqual(dict(g.pooled.net), {D: 1, E: 10})
        self.assertIsNone(g.pick("Last win").gain.rate)
        self.assertEqual(g.pick("Verified").gain.rate, 25)
        self.assertEqual(g.pick("Completed").result, unpriced)
        self.assertIsNone(history.efficiency(.1, 0))

    def test_current_source_and_marginal_time_survive_view_changes(self):
        view = View("Opportunities")
        d = desk()
        a, b = idea(1), idea(2, (D, E, A))
        view.select(d, a)
        self.assertEqual(view.delta(d, source=idea(3, (V, D, E))), 0)
        view.select_tab("Winners")
        more = view.delta(d, source=b)
        before = view.combined[2]
        view.select(d, b)
        self.assertEqual(view.combined[1:], (5, 59))
        self.assertEqual(before + more, 59)
        self.assertEqual(view.extras, [planner.book(V, A)])
        view.select(d, extra=view.extras[0])
        self.assertEqual(view.combined[1:], (6, 69))
        view.select(d, idea(4, (V, D, E)))
        self.assertEqual(view.combined[1], 3)
        self.assertFalse(view.added)
        self.assertFalse(view.extras)
        self.assertEqual(view.combined[0]["title"], "Route history")

    def test_optional_cross_respects_exclusions_and_cannot_replace_required_books(self):
        view = View("Opportunities")
        d = desk()
        d.draft = dict(exclude_pairs=[(A, V)])
        view.select(d, idea(1))
        view.select(d, idea(2, (D, E, A)))
        before = view.combined
        self.assertFalse(view.extras)
        with self.assertRaises(ValueError):
            view.select(d, extra=planner.book(A, V))
        self.assertIs(view.combined, before)

    def test_mixed_route_counts_rates_latest_sort_and_scan_filter(self):
        gain = replace(win(1), confirmed="Trade finished")
        unknown = replace(win(2), mark=None, gold=None, net=(), basis="Completed", confirmed="All steps")
        flat = replace(win(3), mark=0, confirmed="Your report")
        loss = replace(win(4), mark=-1, confirmed="Your report", outcome="loss")
        disputed = replace(win(5), mark=None, confirmed="Your report", basis="Disputed", outcome="profit")
        other = [win(n, route=(E, D, A)) for n in (6, 7, 8)]
        groups = history.assemble([], [gain, unknown, flat, loss, disputed, *other], {})
        winners = View("Winners")
        winners.sort = "Done"
        high, low = winners.rows(groups)
        self.assertEqual((high.count, low.count), (3, 2))
        self.assertEqual((low.source.scan, low.value, low.gold, low.rate), (2, 1, 50000, 20))
        self.assertEqual(low.route.positive, 1)
        winners.mode = "Last win"
        self.assertIsNone(winners.rows(groups)[1].rate)
        winners.mode = "Verified"
        self.assertEqual(winners.rows(groups)[1].count, 1)
        self.assertEqual(winners.rows(groups)[1].source.scan, 1)
        done = View("Completed")
        done.sort = "Done"
        first, second = done.rows(groups)
        self.assertEqual((first.source.scan, first.count, second.count), (5, 5, 3))
        for scan in ("3", "4", "5"):
            done.query = winners.query = scan
            self.assertEqual(done.rows(groups)[0].source.scan, int(scan))
            for mode in ("Pooled", "Last win", "Verified"):
                winners.mode = mode
                self.assertFalse(winners.rows(groups))

    def test_recent_is_not_best_ever_and_missing_never_becomes_zero(self):
        a, b, c = idea(1, div=4), idea(2, div=.3), idea(3, (D, E, A), div=2)
        groups = history.assemble([a, b, c], [], {})
        view = View("Opportunities")
        view.mode = "Discovery"
        self.assertEqual([r.source.scan for r in view.rows(groups)], [3, 2])
        self.assertFalse(view.type_filter("v", "v"))
        view.finding = True
        view.type_filter("V", "V")
        view.type_filter("a", "a")
        self.assertEqual([r.source.scan for r in view.rows(groups)], [2])
        view.type_filter("", "Escape")
        self.assertFalse(view.query)
