from copy import deepcopy
import json
import unittest

import execution_planning as execution
import market_backup as backup
import scan_planner as planner
from test_portfolio import C, D, E, pair, route

X, Y = "Craft", "Catalyst"


def discovery():
    books = {
        D: {
            C: pair([(20, 200), (19, 100)], [(21, 200)]),
            E: pair([(100, 800), (99, 100)], [(101, 50)]),
            X: pair([(8, 100)], [(10, 8), (20, 8)]),
            Y: pair([(20, 200)], [(21, 10), (23, 12)]),
        },
        C: {X: pair([(0.6, 80), (0.59, 90)], [(0.7, 100)])},
        E: {Y: pair([(0.22, 120), (0.21, 50)], [(0.25, 100)])},
    }
    rates = {D: 1, C: 0.05, E: 0.01, X: 0.1, Y: 0.05}
    market = execution.PostedExchange(books, rates, {k: 10 for k in rates}, {D: 3, C: 7, E: 14}, 100000)
    pairs = [[a, b] for a in books for b in books[a]]
    request = dict(mode="discovery", pairs=pairs, previous=4, selected=None, policy=planner.POLICY)
    ranked = market.search([route(D, C, X), route(C, X, D), route(X, D, C), route(D, E, Y)])
    _, plan = planner.decision(request, ranked)
    record = dict(
        scan_id=5,
        session="desk-test",
        execution_model=execution.VERSION,
        rates=dict(rates),
        gold_cap=market.gold,
        timestamp="2026-01-01T12:04:00+00:00",
        plan=plan,
    )
    evidence = dict(
        scan_id=5,
        session=record["session"],
        capture_id="capture",
        service="ocr",
        league="league",
        status="complete",
        started=1767268800,
        usable=len(pairs),
        ocr=dict(
            status="complete",
            latest_complete_scan=5,
            session=record["session"],
            service="ocr",
            processed=len(pairs),
        ),
        markets=[
            dict(
                pair=p,
                status="verified",
                lot_id=f"scan_000005_{i:03d}",
                depth=str(i),
                utc=f"2026-01-01 12:00:{i:02d}",
            )
            for i, p in enumerate(pairs)
        ],
    )
    return request, record, ranked, market, evidence


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.request, self.record, self.ranked, self.market, self.evidence = discovery()

    def retain(self):
        return backup.retain(self.request, self.record, self.ranked, self.market, self.evidence)

    def resolve(self, record):
        return backup.original_choice(self.request, record, self.evidence)

    def test_preserves_actual_shortlist_and_sized_terms(self):
        before = deepcopy((self.request, self.record, self.ranked, self.evidence))
        side = self.retain()
        self.assertEqual(before, (self.request, self.record, self.ranked, self.evidence))
        self.assertEqual(len(self.record["plan"]["candidates"]), 3)
        self.assertEqual(side["status"], "retained")
        self.assertTrue(side["advisory"])
        self.assertNotIn("profitable", side)
        self.assertEqual(side["avoided"]["pair"], [D, X])
        self.assertEqual(side["avoided"]["drop"], 0.5)
        self.assertEqual(side["avoided"]["shortfall"], 2)
        self.assertEqual(side["capital"], {D: 2})
        self.assertEqual(side["candidate"]["route"], [D, E, Y])
        self.assertEqual(planner.normalize(side["required"]), {(D, E), (E, Y), (D, Y)})
        self.assertEqual(side["terms"], self.ranked[-2]["orders"])
        # Identical fresh prices reproduce the efficiency size. A different size
        # must not be silently substituted into the saved discovery record.
        fresh = dict(self.request, mode="refresh", selected=side["candidate"])
        quoted, _ = planner.decision(fresh, self.ranked)
        self.assertEqual(quoted["orders"], side["terms"])
        self.ranked[-2]["orders"][0]["offered"] += 1
        self.assertNotEqual(quoted["orders"], side["terms"])

    def test_original_only_and_change_detection(self):
        saved = json.loads(json.dumps(dict(self.record, market_backup=self.retain())))
        choice = self.resolve(saved)
        self.assertEqual(choice, saved["market_backup"]["candidate"])
        choice["legs"].clear()
        self.assertEqual(len(self.resolve(saved)["legs"]), 3)
        for key, value in (
            ("replay", True),
            ("problem", "failed"),
            ("waiting_balance", True),
            ("scan_id", 6),
            ("timestamp", "2026-01-01T12:04:01Z"),
            ("session", "desk-other"),
        ):
            self.assertIsNone(self.resolve(dict(saved, **{key: value})))
        for field in ("terms", "candidate", "required"):
            copy = deepcopy(saved)
            copy["market_backup"][field].clear()
            self.assertIsNone(self.resolve(copy))
        self.evidence["markets"][-1]["depth"] = "replaced"
        self.assertIsNone(self.resolve(saved))

    def test_no_recycled_circuits_or_funding_variants(self):
        self.ranked = self.ranked[:-2]
        self.assertEqual(self.retain()["reason"], "no_distinct_route")
        self.assertIsNone(self.resolve(self.record))

    def test_unvisited_market_is_neither_required_nor_negative(self):
        # Original ordinal zero was never visited. Nothing shifts and no
        # failure is inferred. First a preview, then an intentional early end.
        self.request["pairs"].insert(0, [D, "Unvisited"])
        self.record["plan"]["count"] += 1
        ev = self.evidence
        ev["markets"].insert(0, dict(pair=[D, "Unvisited"], status="not_visited"))
        for i, m in enumerate(ev["markets"]):
            m["lot_id"] = f"scan_000005_{i:03d}"
        receipt = ev["ocr"]
        ev.update(status="partial", ocr=None)
        self.record["coverage"] = ev
        preview = self.retain()
        self.assertEqual(preview["status"], "preview")
        self.assertIsNone(self.resolve(dict(self.record, market_backup=preview)))
        ev["ocr"] = dict(receipt, status="incomplete", expected=7)
        self.assertIsNone(self.resolve(dict(self.record, market_backup=preview)))
        side = self.retain()
        self.assertEqual(side["status"], "retained")
        self.assertEqual(self.resolve(dict(self.record, market_backup=side)), side["candidate"])
        self.assertTrue(all("Unvisited" not in b["pair"] for b in side["books"]))
        self.assertNotIn("failures", side)

    def test_missing_valuation_or_comparison_is_not_eligible(self):
        self.evidence["markets"][3]["status"] = "blocked"
        self.evidence.update(usable=5, status="partial")
        self.record["coverage"] = self.evidence
        self.assertEqual(self.retain()["status"], "unavailable")
        q, r, k, m, ev = discovery()
        # A requested direct-sale comparison for a funded route is missing.
        row = deepcopy(k[-2])
        row["orders"].insert(0, m.order(C, D, (20, 1)))
        row["funding_orders"] = 1
        present = planner.normalize(q["pairs"])
        self.assertIsNone(backup._alternative([row], r["plan"], present | {(C, E)}, present, (D, X)))
        # The funding leg itself may not reuse the vulnerable book.
        row["orders"][0] = m.order(X, D, (10, 1))
        self.assertIsNone(backup._alternative([row], r["plan"], present, present, (D, X)))

    def test_explain_funding_versus_marks_and_comparisons(self):
        c = dict(route=[E, Y, C], legs=[[D, E], [E, Y], [Y, C], [C, E]], funding=1, comparisons=[[X, E]])
        roles = backup._roles(c)
        self.assertEqual(roles[D, E], ["funding", "valuation"])
        self.assertEqual(roles[D, Y], ["valuation"])
        self.assertEqual(roles[E, X], ["comparison"])
        self.assertEqual(roles[C, E], ["order"])

    def test_invalid_books_and_receipts_are_unavailable(self):
        for field, value in (
            ("status", "excluded"),
            ("lot_id", "scan_000004_005"),
            ("utc", "2026-01-01 11:59:59"),
            ("utc", "2026-01-01 12:04:01"),
            ("depth", None),
        ):
            _, _, _, _, self.evidence = discovery()
            self.evidence["markets"][-1][field] = value
            self.assertEqual(self.retain()["status"], "unavailable")
        for field, value in (
            ("session", "desk-other"),
            ("service", "other"),
            ("latest_complete_scan", 4),
            ("status", "recovered"),
        ):
            _, _, _, _, self.evidence = discovery()
            self.evidence["ocr"][field] = value
            self.assertEqual(self.retain()["status"], "unavailable")

    def test_missing_price_step_is_unknown(self):
        for edge in self.market.depth:
            self.market.depth[edge] = self.market.depth[edge][:1]
        self.assertEqual(self.retain()["reason"], "no_measured_shared_leg")

    def test_lost_depth_or_capital_does_not_break_default(self):
        before = deepcopy(self.record)
        self.market.gold = 1
        self.assertEqual(self.retain()["status"], "unavailable")
        self.assertEqual(before, self.record)
        self.market.gold = 100000
        self.market.wallet.clear()
        self.assertEqual(self.retain()["status"], "unavailable")
        self.market.wallet[D] = 3
        del self.market.depth[E, Y]
        self.assertEqual(self.retain()["status"], "unavailable")
        self.assertEqual(before, self.record)

    def test_stale_marks_different_pool_or_foreign_discovery(self):
        self.record["rates"][Y] *= 2
        self.assertEqual(self.retain()["status"], "unavailable")
        self.record["rates"][Y] /= 2
        self.ranked.reverse()
        self.assertEqual(self.retain()["reason"], "different_leader")
        self.ranked.reverse()
        self.record["plan"]["previous"] = 3
        self.assertEqual(self.retain()["status"], "unavailable")

    def test_missing_inputs_do_not_displace_the_current_three(self):
        self.assertEqual(self.retain()["avoided"]["book"]["pair"], [D, X])
        self.evidence["markets"][0]["status"] = "not_visited"
        self.assertEqual(self.retain()["status"], "unavailable")
        self.assertEqual(len(self.record["plan"]["candidates"]), 3)

    def test_distinct_route_already_on_shelf_is_not_a_backup(self):
        other = self.ranked[-2]
        self.record["plan"]["candidates"][2] = planner.summarize(other)
        self.record["plan"]["previews"][2] = other["orders"]
        self.assertEqual(self.retain()["reason"], "no_measured_shared_leg")

    def test_added_book_can_change_the_alternative_without_mutating_prior_preview(self):
        # Both shapes escape the vulnerable exit. The earlier one trades
        # on the same entry. The later one avoids all shared orders.
        row = deepcopy(self.ranked[-2])
        row["path"] = route(D, C, Y)
        row["orders"] = [
            self.market.order(D, C, (1, 20)),
            self.market.order(C, Y, (20, 21)),
            self.market.order(Y, D, (21, 1)),
        ]
        present = planner.normalize(self.request["pairs"]) | {(C, Y)}

        def choose(pool):
            return backup._alternative(pool, self.record["plan"], present, present, (D, X))

        early, _ = choose([row])
        late, _ = choose([row, self.ranked[-2]])
        self.assertEqual(early["route"], [D, C, Y])
        self.assertEqual(late["route"], [D, E, Y])
