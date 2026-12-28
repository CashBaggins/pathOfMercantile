"""Offline discovery, comparison and shadow receipt checks. No capture or ledger writes."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

import pandas as pd

import arbitrage_opportunity as arb
import desk_journal as journal
import desk_quotes as quotes
import entry_check
import execution_shadow
import market_search as library
import scan_desk
import scan_planner as planner
import scan_protocol
from test_portfolio import D, E, C, V, FEES, pair, route


AT = "2026-01-01T00:01:00+00:00"
CLOCK = "2026-01-01T00:00:50+00:00"
T = quotes.stamp(AT)


def replay():
    # Reverse-book stocks in requested units. Only one level clears the higher ask.
    books = {
        D: {V: pair([(68, 1088), (62, 2200)], [(71, 100)]), E: pair([(296, 1000)], [(300, 357), (301, 33)])},
        E: {V: pair([(1 / 5.5, 350)], [(1 / 5.1, 357), (1 / 5, 1625)])},
    }
    pairs = [[D, V], [D, E], [E, V]]
    req = dict(mode="discovery", pairs=pairs, previous=0, policy=planner.POLICY, selected=None)
    inputs = dict(
        wallet={D: 2},
        gold=dict(balance=170000, confirmed_utc=CLOCK),
        pending=[],
        held=[],
        request=req,
        fees=FEES,
        execution_review_version=1,
    )

    def run(b, i):
        result = arb.portfolio_result(b, {D: 1, E: 1 / 300, V: 1 / 60}, FEES, [route(D, V, E)], inputs)
        return dict(result, session="desk-synthetic", scan_id=i, timestamp=AT, oldest_utc=CLOCK)

    old = copy.deepcopy(books)
    old[D][V] = pair([(70, 1400)], [(71, 100)])
    old[E][V] = pair([(1 / 6, 400)], [(1 / 5.18, 370), (1 / 5, 2000)])
    old[D][E] = pair([(296, 1000)], [(297, 100)])
    previous = run(old, 1)
    req.update(mode="refresh", previous=1, selected=previous["plan"]["candidates"][0])
    result = run(books, 2)
    rows = pd.DataFrame([dict(currency_have=x, currency_want=y, timestamp_utc=CLOCK[:-6]) for x, y in pairs])
    return result, quotes.snapshot(result, books, rows), inputs, previous


class DeskIntegration(unittest.TestCase):
    def setUp(self):
        self.r, self.books, self.inputs, self.discovery = replay()
        self.ctx = quotes.analyze(self.r, self.books, self.inputs, self.discovery)
        self.d = scan_desk.Desk()
        self.d.record = self.r
        self.d.result = (2, AT)
        self.d.previous = 2
        self.d.ideas = self.r["plan"]["candidates"]
        self.d.choice = 0
        self.d.evidence = self.ctx
        self.d.block = ""

    def test_depth_tradeoff_and_shock_do_not_change_engine_selection(self):
        self.assertEqual(self.ctx["change"]["failed"], 3)
        self.assertIn("terms changed", self.ctx["change"]["label"])
        report = self.ctx["reports"][0]
        self.assertEqual(report["inspect_first"][0], 1)
        self.assertEqual((report["depth"][1]["stock"], report["depth"][1]["margin"]), (357, 11))
        self.assertEqual(report["depth"][1]["without_top"], 0)
        self.assertEqual(self.ctx["shocks"][1]["requested"], 340)
        lower = self.ctx["models"][0]
        self.assertEqual((lower["terms"][1]["requested"], lower["depth"][1]["stock"]), (340, 1982))
        self.assertEqual(lower["delta"], {E: 40})
        self.assertEqual(self.r["best_loop"]["surplus"], {E: 46})
        self.assertEqual(len(self.r["execution_review"]["alternatives"]), 2)
        self.assertEqual(self.ctx["models"][-1]["delta"], {E: 80})

    def test_favorable_unfavorable_missing_ambiguous_and_disappeared(self):
        prior = copy.deepcopy(self.discovery)
        prior["plan"]["previews"][0] = copy.deepcopy(self.r["best_loop"]["orders"])

        def compare():
            return quotes.comparison(self.r, prior, self.ctx["market"], self.ctx["clocks"])

        self.assertEqual(compare()["failed"], 0)
        self.assertIn("unchanged", compare()["label"])
        prior["plan"]["previews"][0][1]["requested"] = 330
        self.assertEqual(compare()["failed"], 0)
        self.assertIn("changed", compare()["label"])
        prior["plan"]["previews"][0][1]["requested"] = 5000
        self.assertEqual(compare()["failed"], 1)
        self.r["best_loop"] = None
        self.assertIn("no longer", compare()["label"])
        prior["session"] = "other"
        self.assertFalse(compare())
        prior["session"] = self.r["session"]
        prior["plan"]["candidates"] *= 2
        self.assertFalse(compare())
        self.assertIsNone(
            quotes.inspect([self.ctx["models"][0]["terms"][1]], self.ctx["market"], {}, T)["failed"]
        )

    def test_identity_and_clock_bound_sidecar(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            f = planner.path(base, self.r["session"], 2)
            f.parent.mkdir(parents=True)
            self.assertFalse(quotes.load(base, self.r))
            scan_protocol.write(f.with_suffix(".desk.json"), self.books)
            scan_protocol.write(f.with_suffix(".input.json"), self.inputs)
            self.assertFalse(quotes.load(base, self.r)["change"])
            scan_protocol.write(
                planner.path(base, self.r["session"], 1).with_suffix(".result.json"), self.discovery
            )
            self.assertEqual(quotes.load(base, self.r)["change"]["failed"], 3)
            for bad in (
                dict(self.books, scan=1),
                dict(self.books, session="old"),
                dict(self.books, books=[]),
            ):
                with self.assertRaises(ValueError):
                    quotes.analyze(self.r, bad, self.inputs)
            self.books["books"][0]["utc"] = "2026-01-01T00:00:00Z"
            self.d.observations(base, True)
            self.assertTrue(self.d.evidence)
            scan_protocol.write(f.with_suffix(".desk.json"), self.books)
            self.d.observations(base, True)
            self.assertFalse(self.d.evidence)

    def test_comparison_cannot_start_or_publish_an_alternative(self):
        from test_scan_planner import BASE

        d = self.d
        d.baseline = BASE
        d.prepare()
        active = copy.deepcopy(d.request)
        record = copy.deepcopy(d.record)
        for name in ("journal", "posting", "exits", "sizes"):
            d.action(("page", name))
            self.assertIsNone(d.start())
        d.action(("model", 0))
        self.assertIsNone(d.start())
        d.action("recheck")
        self.assertEqual(d.request, active)
        self.assertEqual(d.record, record)
        self.assertIsNone(d.active)
        self.assertEqual(d.start(), active)
        self.assertEqual(active["mode"], "refresh")
        self.assertNotIn("terms", active)
        d.action("discover")
        self.assertEqual(d.request, active)
        fresh = dict(self.r, plan=dict(self.r["plan"], previous=2))
        self.assertIn("Only engine", quotes.verify_model(d.model, fresh, self.ctx))
        self.ctx["market"].gold = 0
        self.assertIn("no longer funded", quotes.verify_model(d.model, fresh, self.ctx))
        self.assertIn("fresh", quotes.verify_model(d.model, self.r, self.ctx))

    def test_pages_and_cancel_only_interrupted_view(self):
        d = self.d
        for name in ("main", "depth", "journal", "sizes", "model"):
            d.view = name
            im, hits = scan_desk.render(d, T)
            self.assertEqual(im.size, (800, 440 if name == "main" else 366))
            for j, ((l, t, r, b), target) in enumerate(hits):
                self.assertTrue(0 <= l < r < 800 and 0 <= t < b < im.height, target)
                for (x, y, x1, y1), other in hits[:j]:
                    self.assertTrue(x1 < l or y1 < t or x > r or y > b, (target, other))
        d.pause = True
        d.progress = "Paused"
        self.assertEqual([target for _, target in scan_desk.render(d, T)[1]], ["cancel_capture"])
        self.assertIsNone(d.start())
        d.pause = False
        d.progress = "Capturing"
        self.assertEqual(scan_desk.render(d, T)[1], [])
        d.progress = ""
        d.view = "depth"
        d.evidence = {}
        scan_desk.render(d, T + 300)
        d.view = "main"
        scan_desk.render(d, T + 300)

    def test_prepost_quantity_direction_price_and_cost(self):
        expected = self.r["best_loop"]["orders"][2]
        check = entry_check.compare
        bad = check(expected, E, D, "294", "4", "3,200")
        self.assertIn("requested 4 instead of 1", bad[0])
        self.assertIn("fee 3200 instead of 800", bad[0])
        self.assertIn("4 entered", check(expected, E, D, "294", "4", "")[0])
        self.assertIn("give", check(expected, D, E, "300", "1", "800")[0])
        self.assertIn("may rest", check(expected, E, D, "300", "1", "800", "0.003")[0])
        self.assertIn("match", check(expected, E, D, "300", "1", "800")[0])
        self.assertNotIn("match", check(expected, E, D, "300", "1", "80,0")[0])

    def test_craft_rotation_and_draft_persistence(self):
        items = {
            D,
            E,
            C,
            V,
            "Orb of Annulment",
            "Perfect Exalted Orb",
            "Perfect Chaos Orb",
            "Liquid Disgust",
            "Omen of Light",
        }
        first, *rest = library.rotations(items, [])
        self.assertEqual(len(first["pairs"]), 8)
        self.assertIn("Annulment", first["title"])
        self.assertEqual(library.rotations(items, [first])[0], rest[0])
        self.assertTrue(any("Light" in row["title"] for row in rest))
        self.assertTrue(any("Disgust" in row["title"] for row in rest))
        prefs = dict(pin_pairs=[[C, E]], excluded=["Orb of Annulment"], exclude_pairs=[[V, E]])
        doc = library.adapt(first, prefs)
        self.assertEqual(doc["pinned"], [[C, E]])
        self.assertNotIn([E, V], doc["pairs"])
        self.assertNotIn("Orb of Annulment", {c for p in doc["pairs"] for c in p})
        with tempfile.TemporaryDirectory() as tmp:
            lib = library.Library(tmp)
            lib.path.parent.mkdir(exist_ok=True, parents=True)
            lib.save(doc)
            self.assertEqual(lib.load()[doc["title"]], doc)
        with self.assertRaises(ValueError):
            library.document("X", [[E, V]], exclude_pairs=[[D, V]])
        self.assertIn("selector", next(library.issues([(D, "Essence")], items, items | {"Essence"})))

    def test_journal_reader_is_passive_and_orders_remain_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertEqual(journal.read(folder), ([], {}))
            self.assertFalse(execution_shadow.folder(folder).exists())
            shadow = execution_shadow.Shadow(folder, now=AT)
            with shadow.j.db as db:
                db.execute("INSERT INTO attempts VALUES('A','local','{}')")
                view = dict(
                    schema="execution-shadow/v1",
                    requires_review=True,
                    status="partial",
                    orders=[],
                    attempt_id="A",
                    scan=1,
                )
                db.execute("INSERT INTO latest VALUES(?,?)", ("A", json.dumps(view)))
            self.assertEqual(journal.read(folder), ([view], {}))
            self.assertEqual(db.execute("SELECT count(*) FROM claims").fetchone()[0], 0)
            shadow.j.db.close()
            self.assertEqual(journal.read(folder), ([view], {}))
        health = dict(at=AT, capture="available", observer_reported=T, observer=dict(status="away"))
        self.assertTrue(journal.current(health, T + 5))
        self.assertFalse(journal.current(health, T + 16))
        self.assertFalse(journal.current(dict(health, backlog=True), T))
        self.assertFalse(journal.current(dict(health, observer=dict(status="degraded")), T))
        self.assertFalse(journal.current(dict(health, observer_reported=T - 90), T))

    def test_recovery_requires_pickup_and_new_verified_funds_and_prices(self):
        o = dict(
            give=V,
            take=E,
            spent=45,
            received=233,
            returned=23,
            offered=68,
            requested=346,
            net_fee=27960,
            last_pickup="2026-01-01T00:00:35+00:00",
        )
        v = dict(status="partial", confidence="observed", orders=[o])
        self.ctx["wallet"] = self.ctx["market"].wallet = {V: 23}

        def compare(paired=T - 20, wallet=None):
            return journal.choices(v, self.ctx, paired, self.r, wallet or {V: 23})[1]

        for state in ("partial", "awaiting_collection", "review"):
            v["status"] = state
            self.assertFalse(compare())
        v["status"] = "recovery"
        self.assertFalse(compare(paired=T - 40))
        self.assertFalse(compare(wallet={V: 3}))
        rows = compare()
        self.assertTrue(rows)
        v["status"] = "cancelled"
        self.assertTrue(compare())
        self.assertFalse(journal.returned(dict(v, orders=[dict(o, last_pickup=None)])))
        self.assertTrue(any(not r["covered"] for r in rows))
        self.assertTrue(any(r["covered"] and r["terms"] for r in rows))
        for r in rows:
            self.assertEqual(r["total_gold"], 27960 + r["additional_gold"])
        self.ctx["market"].wallet = {V: 10}
        self.assertFalse(compare())
        o["last_pickup"] = AT
        self.assertFalse(compare(paired=T + 5))
