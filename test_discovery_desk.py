"""Offline Discovery desk exercises. No live profile, keyboard or display."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import desk_history as history
import desk_sequence
import market_search
import scan_desk
import scan_planner as planner
import scan_protocol as files
import trade_log
from test_desk_integration import replay
from test_scan_planner import A, BASE, C, D, E, SESSION, V


def bid(route, profit=.4):
    return dict(route=route, legs=[list(p) for p in zip(route, route[1:] + route[:1])],
                profit=profit, investment=10, gold=3000, funding=0)


def receipt():
    orders = [
        dict(give=A, take=E, offered=12, spent=10, requested=26, received=20, fee=260,
             refund=60, leg=1, status="Partial"),
        dict(give=E, take=C, offered=14, spent=14, requested=1, received=1, fee=300,
             refund=0, leg=2, status="Filled"),
        dict(give=C, take=A, offered=1, spent=0, requested=13, received=0, fee=130,
             refund=0, leg=3, status="Cancelled"),
        dict(give=C, take=A, offered=1, spent=1, requested=9, received=9, fee=90,
             refund=0, leg=3, status="Filled"),
    ]
    forecast = dict(orders=[{k: o[k] for k in ("give", "take", "fee", "offered", "requested")}
                            for o in orders[:3]],
                    path=[dict(have=name) for name in (A, E, C)], profit_benchmark=.1)
    stamp = "2026-01-01T01:23:45+00:00"
    alert = dict(session=SESSION, timestamp=stamp, scan_id=7, best_loop=forecast,
                 rates={A: .01, E: .01, C: .12}, profitable=True)
    evidence = dict(gold=[dict(segment="test", observed_utc=str(i), net=gold)
                          for i, gold in enumerate([-260, 60, -300, -130, -90])])
    return dict(ScanID="7", Session=SESSION, AlertUTC=stamp, Prediction=json.dumps(alert),
                ActualOrders=json.dumps(orders), ActualNet=json.dumps({A: -1, E: 6, C: 0}),
                Charged="780", Refunded="60", ActualGold="720", Status="Verified",
                ProfitBenchmark="0.1", MarkDiv="0.05", Evidence=json.dumps(evidence))


class VerifiedResults(TestCase):
    def results(self, *rows):
        with patch.object(trade_log, "history", return_value=rows):
            return history.winners(Path("."))

    def test_resolved_partial_and_replacement_one_net_attempt(self):
        row = receipt()
        winners, _ = self.results(row, deepcopy(row))
        self.assertEqual(len(winners), 1)
        win = winners[0]
        self.assertEqual((win.route, win.gold, win.refunded), ((A, E, C), 720, 60))
        self.assertAlmostEqual(win.mark, .05)
        self.assertEqual(dict(win.net), {A: -1, E: 6})
        self.assertEqual(win.markets, planner.dependencies(bid([A, E, C])))

    def test_ambiguous_attempts_and_receipts(self):
        base = receipt()
        self.assertFalse(self.results(base, dict(base, Status="Review"))[0])
        self.assertFalse(self.results(base, dict(base, ScanID="11", Status="Matched"))[0])
        other = dict(base, ScanID="11", Evidence="{}", Status="Matched")
        winners, counts = self.results(base, other)
        self.assertEqual((len(winners), counts["Matched"]), (1, 1))

    def test_gains_require_all_legs_exact_amounts_identity_and_frozen_value(self):
        base = receipt()
        for key, value in [("ActualGold", "780"), ("Charged", "781"), ("Refunded", "61"),
                           ("Session", "different"), ("AlertUTC", ""), ("ScanID", "44"),
                           ("Status", "Matched"), ("Status", "Confirmed"), ("Status", "Review"),
                           ("Status", "Pending"), ("ActualNet", "{}"), ("Prediction", "{"),
                           ("MarkDiv", "NaN"), ("MarkDiv", "0.11")]:
            with self.subTest(key=key, value=value):
                self.assertFalse(self.results(dict(base, **{key: value}))[0])
        for value in (None, -1, float("nan"), False):
            prediction = json.loads(base["Prediction"])
            prediction["rates"][A] = value
            self.assertFalse(self.results(dict(base, Prediction=json.dumps(prediction)))[0])
        orders = json.loads(base["ActualOrders"])
        for changed in [orders[:-1], [dict(orders[0], take=C), *orders[1:]],
                        [dict(orders[0], refund=0), *orders[1:]]]:
            amended = dict(base, ActualOrders=json.dumps(changed), Evidence="{}")
            net, paid, refunded = trade_log.totals(changed, actual=True)
            amended.update(ActualNet=json.dumps(net), MarkDiv=str(sum(net.values())*.01),
                           Charged=str(paid), Refunded=str(refunded), ActualGold=str(paid-refunded))
            self.assertFalse(self.results(amended)[0])

    def test_two_distinct_trades_same_route_and_nonpositive_mark(self):
        one = receipt()
        prediction = json.loads(one["Prediction"])
        prediction["scan_id"] = 8
        two = dict(one, ScanID="8", Prediction=json.dumps(prediction), Evidence="{}")
        self.assertEqual(len(self.results(one, two)[0]), 2)
        prediction["rates"][A] = .06
        two.update(Prediction=json.dumps(prediction), MarkDiv="0")
        self.assertEqual(len(self.results(one, two)[0]), 1)


class Discovery(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        (self.root / "live" / "plans").mkdir(parents=True)
        files.write(self.root / "league.json", dict(league="test"))
        self.d = scan_desk.Desk()
        self.d.baseline, self.d.previous = BASE, 9
        self.d.sequence = desk_sequence.Feed(self.root, SimpleNamespace(session=SESSION))
        self.addCleanup(self.d.catalog.reader.close)

    def save(self, scan, items, selected=None, missed=(), ref=None, result=None):
        markets = set().union(*(planner.dependencies(i) for i in items), missed)
        req = planner.prepare(BASE, scan-1, (), selected, discovery_ref=ref,
                              draft=None if selected else market_search.document("Sample", markets))
        path = planner.path(self.root, SESSION, scan)
        identity = dict(session=SESSION, scan_id=scan)
        files.write(path, dict(**identity, request=req))
        rows = [dict(pair=pair, status="excluded" if tuple(pair) in missed else "verified") for pair in req["pairs"]]
        coverage = dict(**identity, status="partial" if missed else "complete", league="test",
                        verified=len(rows)-len(missed), requested=len(rows), markets=rows)
        files.write(path.with_suffix(".coverage.json"), coverage)
        when = datetime(2026, 1, 1, 1, scan, tzinfo=timezone.utc).isoformat()
        payload = dict(result or {}, **identity, timestamp=when, coverage=coverage)
        payload.update(policy=planner.POLICY, plan=dict(mode=req["mode"], candidates=items, count=len(rows),
                                                        selected=selected, previous=scan-1))
        files.write(path.with_suffix(".result.json"), payload)
        return path, payload

    def actions(self, key):
        image, hits = scan_desk.render(self.d)
        self.assertEqual(image.size, (800, 366))
        for j, (box, _) in enumerate(hits):
            self.assertTrue(min(box) >= 0 and box[2] < 800 and box[3] < 366)
            for other, _ in hits[:j]:
                self.assertTrue(any(box[x+2] < other[x] or other[x+2] < box[x] for x in (0, 1)), (box, other))
        return [t for _, t in hits if isinstance(t, tuple) and t[:2] == ("library", key)]

    def click(self, key, i=0):
        action = self.actions(key)[i]
        self.d.action(action)
        reader = self.d.catalog.reader
        while self.d.catalog.pending:
            reader.answers.put(reader.answers.get(timeout=5))
            self.d.catalog.poll(self.d)
        return action

    def test_coverage_is_per_quote_including_funding_and_comparisons(self):
        ok = bid([C, D, E])
        bad = dict(ok, comparisons=[[E, V]])
        funding = dict(ok, legs=[[V, C], *ok["legs"]], funding=1)
        self.save(2, [ok, ok, bad, funding, dict(ok, profit=-.1)], missed={(D, V)})
        self.save(3, [ok], missed={(D, E)})
        path, item = self.save(4, [ok])
        files.write(path.with_suffix(".result.json"), dict(item, session="desk-elsewhere"))
        rows, skipped = history.opportunities(self.root)
        self.assertEqual([r.scan for r in rows], [2])
        self.assertGreater(skipped, 0)
        self.assertLess(rows[0].verified, rows[0].requested)

    def test_actual_planner_repricing_and_no_guess_from_similar_route(self):
        after, _, _, before = replay()
        ideas = before["plan"]["candidates"]
        selected = after["plan"]["selected"]
        self.save(1, ideas, result=before)
        self.save(2, after["plan"]["candidates"], selected, result=after)
        rows, _ = history.opportunities(self.root)
        self.assertEqual(rows[0].check.quote, after["plan"]["candidates"][0]["profit"])
        self.save(2, after["plan"]["candidates"], dict(selected, investment=101), result=after)
        self.assertFalse(any(row.check for row in history.opportunities(self.root)[0]))

    def test_later_reference_requires_source_identity_and_verified_data(self):
        idea = bid([C, D, V])
        _, source = self.save(3, [idea])
        ref = dict(session=SESSION, scan_id=3, timestamp=source["timestamp"], index=0)
        self.save(7, [idea], idea, ref=dict(ref, index=1), result=dict(profitable=True))
        self.assertIsNone(history.opportunities(self.root)[0][0].check)
        self.save(7, [idea], idea, ref=ref, result=dict(profitable=True))
        self.assertEqual(history.opportunities(self.root)[0][0].check.scan, 7)
        self.save(7, [idea], idea, ref=ref, result=dict(profitable=True, execution_model=99))
        self.assertEqual(history.opportunities(self.root)[0][0].check.status, "Unknown")

    def test_combine_exact_books_across_tabs_no_trade_authority(self):
        self.d.block = "Check shared files"
        ideas = [bid([D, E, V]), bid([D, C, E])]
        self.save(4, ideas)
        with patch.object(trade_log, "history", return_value=[receipt()]):
            self.click("Opportunities")
        self.click("mode", 1)
        self.click("inside")
        self.click("toggle")
        self.click("return")
        self.click("toggle", 1)
        old = self.actions("combine")[0]
        self.click("tab", 1)
        self.click("toggle")
        self.d.action(old)
        self.assertIsNone(self.d.start())
        self.assertIsNone(self.d.active)
        self.click("combine")
        expected = set.union(*(planner.dependencies(v) for v in [*ideas, bid([A, E, C])]))
        self.assertEqual(planner.normalize(self.d.request["pairs"]), expected)
        self.assertEqual(self.d.request["mode"], "discovery")
        self.assertIsNone(self.d.request["selected"])
        self.assertFalse(set(self.d.request["draft"]) & {"profit", "rates", "gold", "orders"})
        self.assertIsNone(self.d.start())
        self.d.block = ""
        self.assertEqual(self.d.start()["mode"], "discovery")

    def test_filters_stale_buttons_missing_selector_and_pages(self):
        self.d.use_search(market_search.document("Pinned", [(C, E)], [(C, E)], excluded=[A]))
        # Five distinct loops keep the paging test meaningful after collapsing rotations.
        for n, loop in enumerate(([D, C, V], [D, E, V], [D, V, E], [D, V, C], [D, C, A]), 1):
            self.save(n, [bid(loop, n/10)])
        self.click("Opportunities")
        self.click("mode", 1)
        self.click("toggle")
        self.assertIn("Excluded", self.d.shelf.error)
        self.assertIsNone(self.d.catalog.combined)
        stale = self.actions("toggle")[0]
        self.click("page")
        self.d.action(stale)
        self.assertIsNone(self.d.catalog.combined)
        self.click("toggle")
        self.assertIn([C, E], self.d.catalog.combined[0]["pinned"])
        with patch.object(planner, "coverage", return_value=({D, E, C}, {D, E, C})):
            self.click("combine")
        self.assertIn("selector", self.d.shelf.error)
        self.assertEqual(self.d.draft["title"], "Pinned")

    def test_themes_and_fixed_are_offline_and_do_not_replace_startup(self):
        self.assertEqual(self.d.sequence.mode, "Intelligent")
        self.click("Themes")
        self.assertIsNotNone(self.d.shelf.rows[0].doc)
        self.assertTrue(self.d.shelf.rows[0].seconds)
        self.click("stage")
        self.assertEqual(self.d.draft["title"], "Crafting")
        self.click("Fixed baskets")
        self.click("stage")
        self.assertEqual(self.d.draft["title"], "Starter")
        self.assertEqual(self.d.sequence.mode, "Intelligent")
        self.assertFalse(self.d.sequence.path.exists())
        self.assertIsNone(self.d.active)

    def evidence(self, scan, basis, **kw):
        idea = bid([C, E, D])
        _, result = self.save(scan, [idea], selected=idea,
                              result=dict(profitable=True, rates={C: .2, E: .02, D: 1}))
        return dict(scan=scan, session=SESSION, alert_utc=result["timestamp"],
                    source="review", route=idea["route"], basis=basis, **kw)

    def annotate(self, rows):
        meta = dict(league="test", start_utc="2025-12-24T00:00:00+00:00")
        files.write(self.root / "league.json", meta)
        files.write(self.root / "live" / "discovery-outcomes.json", dict(**meta, version=1, rows=rows))

    def test_reports_and_independent_reconstructions_are_never_booked(self):
        spoken = self.evidence(1, "Reported", estimate_div=.11)
        incomplete = self.evidence(2, "Completed")
        reconstructed = self.evidence(3, "Reconstructed", net={C: 2, E: -15}, gold=340)
        self.annotate([spoken, dict(spoken), incomplete, reconstructed, self.evidence(4, "Reported")])
        with patch.object(trade_log, "store", side_effect=AssertionError("unexpected write")):
            self.click("Winners")
            self.assertEqual(self.d.shelf.summary["Reported"], 2)
            self.assertEqual(self.d.shelf.summary["Verified"], 0)
            view = self.d.catalog.view
            self.assertEqual(len(view.rows(self.d.shelf.rows)), 1)
            group = view.rows(self.d.shelf.rows)[0].route
            rows = [event.result for event in group.wins]
            self.assertEqual([i.scan for i in rows], [4, 3, 1])
            self.assertIsNone(rows[0].mark)
            self.assertIsNone(rows[0].gold)
            self.assertAlmostEqual(rows[1].mark, .1)
            self.assertEqual(rows[2].mark, .11)
            self.assertEqual(group.pooled.mark, rows[1].mark)
            self.click("mode", 2)
            self.assertEqual(view.rows(self.d.shelf.rows), [])
            self.click("tab", 2)
            # An explicit reviewed report can be the latest completion for the same path.
            # Select the older unknown outcome by its own scan to check its terms.
            view.query = "2"
            self.assertEqual([i.source.scan for i in view.rows(self.d.shelf.rows)], [2])
            self.assertIsNone(view.rows(self.d.shelf.rows)[0].source.mark)
            self.click("toggle")
            self.click("combine")
        self.assertEqual(self.d.request["mode"], "discovery")
        self.assertIsNone(self.d.request["selected"])
        self.assertIsNone(self.d.active)
        self.assertFalse(trade_log.ledger(self.root).exists())

    def test_cross_league_mismatch_conflicting_reports_and_source_isolation(self):
        clean = self.evidence(1, "Reported")
        wrong = self.evidence(2, "Completed")
        conflicting = self.evidence(3, "Reported")
        self.annotate([clean, dict(wrong, session="desk-wrong"), conflicting,
                       dict(conflicting, basis="Completed"), self.evidence(4, "Reconstructed", net={D: -1}),
                       dict(self.evidence(5, "Reported"), route=[C, D, E]),
                       dict(self.evidence(6, "Reported"), alert_utc=clean["alert_utc"])])
        with patch.object(trade_log, "history", side_effect=OSError):
            rows, counts = history.winners(self.root)
            self.assertEqual([r.scan for r in rows], [1])
            self.assertEqual(counts["Missing"], 5)
        files.write(self.root / "league.json", dict(league="test", start_utc="other"))
        with patch.object(trade_log, "history", return_value=[receipt()]):
            rows, counts = history.winners(self.root)
            self.assertEqual([r.scan for r in rows], [7])
            self.assertEqual(counts["Missing"], 1)

    def test_ledger_supersedes_statement_with_exact_attempt_key(self):
        statement = self.evidence(7, "Reported")
        self.annotate([statement])
        row = receipt()
        prediction = json.loads(row["Prediction"])
        row["AlertUTC"] = prediction["timestamp"] = statement["alert_utc"]
        row["Prediction"] = json.dumps(prediction)
        with patch.object(trade_log, "history", return_value=[row]):
            rows, counts = history.winners(self.root)
            self.assertEqual([r.basis for r in rows], ["Verified"])
            self.assertEqual(counts["Reported"], 0)

    def test_native_rate_sort_filter_and_review_optional_market(self):
        small = dict(bid([D, E, V], .2), gold=2000)
        large = dict(bid([D, E, A], .8), gold=40000)
        self.save(1, [large, small])
        self.click("Opportunities")
        self.click("mode", 1)
        view = self.d.catalog.view
        self.assertEqual(view.rows(self.d.shelf.rows)[0].rate, 100)
        self.click("toggle")
        stale = self.actions("combine")[0]
        self.click("menu")
        self.click("sort", 1)
        self.assertEqual(view.rows(self.d.shelf.rows)[0].rate, 20)
        self.d.action(stale)
        self.assertIsNotNone(self.d.shelf)
        self.click("find")
        for c in "Alch":
            view.type_filter(c, c)
        self.assertEqual(len(self.actions("toggle")), 1)
        self.click("toggle")
        self.click("reset")
        self.assertEqual(view.combined[1:], (5, 59))
        self.click("section")
        self.assertEqual(view.section, "Required")
        self.click("section", 2)
        self.assertEqual(view.section, "Optional")
        self.click("extra")
        self.assertEqual(view.combined[1:], (6, 69))
        self.click("combine")
        self.assertEqual(len(self.d.request["pairs"]), 6)
        self.assertEqual(self.d.request["mode"], "discovery")
        self.assertIsNone(self.d.active)

    def test_recheck_outcome_and_second_size_have_independent_costs(self):
        low = dict(bid([C, E, D], .2), gold=2000, funding_gold=600)
        high = dict(low, profit=.8, gold=40000, investment=100)
        self.save(1, [low, high])
        updated = dict(high, profit=.9, gold=60000)
        _, result = self.save(2, [updated], high, result=dict(profitable=True))
        row = dict(scan=2, session=SESSION, alert_utc=result["timestamp"], source="review",
                   basis="Reported", estimate_div=.96, gold=48000, route=high["route"])
        self.annotate([row])
        self.click("Opportunities")
        view = self.d.catalog.view
        r, = view.rows(self.d.shelf.rows)
        self.assertEqual((r.event.found_rate, r.rate, r.gain.rate), (20, 15, 20))
        self.click("inside")
        self.click("history")
        self.assertEqual(len(self.actions("event")), 2)
        self.click("event", 1)
        self.click("return")
        self.click("mode", 1)
        other, = view.rows(self.d.shelf.rows)
        self.assertEqual(other.rate, 100)
        self.assertIsNone(other.event.check)
        self.assertIsNone(other.gain)
        self.click("toggle")
        self.click("tab", 1)
        self.click("toggle")
        self.assertIsNone(view.combined)
        self.assertFalse(view.picks)

    def test_history_in_flight_does_not_hold_editor_or_retarget_a_click(self):
        release, started = Event(), Event()
        self.addCleanup(release.set)

        def wait(_, **kwargs):
            started.set()
            release.wait(3)
            return [], 0

        with patch.object(history, "opportunities", side_effect=wait) as slow:
            self.d.action(("library", "Opportunities"))
            self.assertTrue(started.wait(1))
            self.d.action(("library", "Recent"))
            self.d.action(("library", "Opportunities"))
            self.d.action(("library", "Favorites"))
            self.assertEqual(slow.call_count, 1)
            self.d.action(("library", "back"))
            self.d.use_search(market_search.document("My choice", [(E, C)]))
            release.set()
            reader = self.d.catalog.reader
            reader.answers.put(reader.answers.get(timeout=2))
            self.d.catalog.poll(self.d)
        self.assertIsNone(self.d.shelf)
        self.assertEqual(self.d.draft["title"], "My choice")
        self.assertIsNone(self.d.active)
