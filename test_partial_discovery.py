"""Offline discovery boundaries. No real capture, input or live writes."""
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

import pandas as pd
import archive_sync
import arbitrage_opportunity as arb
import desk_sequence
import discovery_coverage as coverage
import market_evidence
import market_search
import market_validation
import portfolio
import price_history
import replay_exchange
import scan_desk
import scan_planner as planner
import scan_protocol as protocol
import test_scan_planner as fixture
from test_scan_planner import A, C, D, E, V, SESSION


class Discovery(unittest.TestCase):
    setUp = fixture.ManualScanTests.setUp
    poll = fixture.ManualScanTests.poll
    capture = fixture.ManualScanTests.capture
    finish = fixture.ManualScanTests.finish

    def exclude(self, *pairs):
        original = self.reader.read.side_effect

        def injected(image):
            meta = protocol.read(image.with_suffix(".json"))
            if (meta["currency_have"], meta["currency_want"]) in pairs:
                raise ValueError("available_trades row 4: Unexplained compact ratio ink at 84")
            return original(image)

        self.reader.read.side_effect = injected
        return original

    def plan(self, suffix, number=0):
        return planner.path(self.root, SESSION, number).with_suffix("." + suffix + ".json")

    def test_one_bad_cross_then_independent_focus(self):
        self.capture()
        original = self.exclude((E, V))
        result = self.finish()
        report = result["coverage"]
        self.assertEqual((report["status"], report["verified"], report["requested"]), ("partial", 9, 10))
        self.assertEqual(protocol.read(self.plan("coverage")), report)
        self.assertNotIn((E, V), coverage.usable_pairs(report))
        self.assertEqual(self.desk.request["mode"], "refresh")
        self.assertIn("reports", self.desk.evidence)
        self.assertFalse(result["profitable"])
        self.assertIsNone(result["best_loop"])
        self.assertFalse(arb.OPPORTUNITY_LOG_FILE.exists())
        self.assertFalse(arb.ROBUST_RATES_LOG_FILE.exists())
        self.assertFalse(self.plan("prices").exists())
        self.assertNotIn("execution_review", result)
        arb.wealth.record.assert_not_called()
        for idea in result["plan"]["candidates"]:
            self.assertLessEqual(planner.dependencies(idea), coverage.usable_pairs(report))
        self.reader.read.side_effect = original
        self.capture()
        answer = self.finish()
        self.assertEqual(answer["plan"]["mode"], "refresh")
        self.assertTrue(answer["profitable"])
        self.assertEqual(answer["scan_id"], 1)
        self.assertTrue(self.plan("prices", 1).exists())
        self.assertTrue(arb.OPPORTUNITY_LOG_FILE.exists())

    def test_repair_stages_fresh_support_and_does_not_mix_prior_depth(self):
        self.capture()
        original = self.exclude((E, V))
        result = self.finish()
        before = self.plan("coverage").read_bytes()
        draft = market_search.history(self.root)[0]
        self.assertIn("Partial 9/10", draft["title"])
        chosen, marks, _ = planner.draft_pairs(draft)
        self.assertEqual(chosen | marks, planner.normalize(m["pair"] for m in result["coverage"]["markets"]))
        self.assertIsNone(desk_sequence.local_last(self.root, "L", 0))
        self.assertIn(("page", "coverage"), dict(scan_desk.render(self.desk)[1]).values())
        self.desk.action(("page", "coverage"))
        self.assertIn("repair", dict(scan_desk.render(self.desk)[1]).values())
        self.assertIsNone(self.desk.start())
        self.desk.action("repair")
        self.poll()
        request = self.desk.request
        self.assertEqual(request["mode"], "discovery")
        self.assertEqual(planner.normalize(request["pairs"]), {(E, V), (D, V), (D, E)})
        self.assertFalse(self.desk.progress)
        self.assertEqual(protocol.read(self.root / "run_state.json")["last_scan_id"], 0)
        self.reader.read.side_effect = original
        self.prices[D, E] = (340, 350)
        self.capture()
        repaired = self.finish()
        self.assertFalse(repaired["profitable"])
        self.assertNotEqual(result["rates"][E], repaired["rates"][E])
        self.assertEqual(set(repaired["rates"]), {D, E, V})
        self.assertEqual(self.plan("coverage").read_bytes(), before)
        fresh = protocol.read(self.plan("coverage", 1))
        self.assertEqual(fresh["status"], "complete")
        self.assertNotEqual(result["coverage"]["capture_id"], fresh["capture_id"])
        self.assertTrue(all(m["lot_id"].startswith("scan_000001_") for m in fresh["markets"]))

    def test_focused_rejection_cannot_become_partial_or_actionable(self):
        self.capture()
        self.finish()
        self.capture()
        self.exclude(tuple(self.desk.active["pairs"][0]))
        result = self.finish()
        self.assertFalse(result["profitable"])
        self.assertIn("Unconfirmed", result["problem"])
        self.assertNotIn("plan", result)
        self.assertFalse(arb.OPPORTUNITY_LOG_FILE.exists())

    def test_no_stripping_partial_evidence_to_start_a_refresh(self):
        self.capture()
        self.exclude((E, V))
        result = self.finish()
        result.pop("coverage")
        protocol.write(self.alert, result)
        with self.assertRaisesRegex(ValueError, "verification changed"):
            planner.bind(self.root, self.root, SESSION, 1, self.desk.request)

    def test_missing_benchmark_blocks_both_directions_and_funding(self):
        self.capture()
        self.exclude((D, E), (C, V))
        result = self.finish()
        report = result["coverage"]
        self.assertEqual((report["verified"], report["usable"]), (8, 5))
        self.assertEqual(len([m for m in report["markets"] if m["status"] == "blocked"]), 3)
        self.assertNotIn(E, result["rates"])
        self.assertTrue(result["plan"]["candidates"])
        self.assertTrue(all(E not in pair for pair in self.desk.request["pairs"]))
        for pair in self.desk.evidence["market"].depth:
            self.assertNotIn(E, pair)
            self.assertNotEqual(set(pair), {C, V})
        repair = market_search.repair(report)
        self.assertIn([A, V], repair["pairs"])  # direct sale among the affected currencies

    def test_missing_all_marks_preserves_unusable_evidence_without_sizing(self):
        self.capture()
        self.exclude(*[(D, n) for n in (A, E, C, V)])
        with patch.object(arb, "portfolio_result") as sizing:
            result = self.finish()
        self.assertEqual(result["coverage"]["verified"], 6)
        self.assertEqual(result["coverage"]["usable"], 0)
        self.assertFalse(result["plan"]["candidates"])
        self.assertEqual(self.desk.view, "coverage")
        self.assertIn(("offset", 4), dict(scan_desk.render(self.desk)[1]).values())
        self.desk.action(("offset", 4))
        self.assertIn(("offset", 0), dict(scan_desk.render(self.desk)[1]).values())
        self.desk.action("repair")
        self.assertEqual(len(self.desk.request["pairs"]), 10)
        sizing.assert_not_called()
        arb.wealth.record.assert_not_called()

    def test_wrong_depth_and_swapped_metadata_fail_locally(self):
        self.capture()
        folder = self.root / "completed"
        keys = (E, V), (A, V)
        for i, pair in enumerate(self.desk.active["pairs"]):
            if tuple(pair) in keys:
                file = folder / f"scan_000000_{i:03d}.json"
                meta = protocol.read(file)
                if tuple(pair) == keys[0]:
                    meta["visible_levels"] = [1, 2]
                else:
                    meta.update(currency_have=V, currency_want=A)
                protocol.write(file, meta)
        result = self.finish()
        gaps = [m["reason"] for m in result["coverage"]["markets"] if m.get("reason")]
        self.assertCountEqual(gaps, ["Depth count mismatch", "Capture identity mismatch"])
        self.assertTrue(result["plan"]["candidates"])

    def test_corrupt_rows_are_local_but_unknown_lots_are_global(self):
        self.capture()
        df = pd.read_csv(arb.DATA_FILE)
        def first(pair):
            return df[(df.currency_have == pair[0]) & (df.currency_want == pair[1])].index[0]
        df.loc[first((D, E)), "stock"] = 1.5
        df.loc[first((D, V)), "ratio"] = float("nan")
        df.loc[first((C, V)), "row_num"] = 6
        df = pd.concat([df, df.loc[[first((A, V))]]])
        df.to_csv(arb.DATA_FILE, index=False)
        result = self.finish()
        self.assertEqual(result["coverage"]["verified"], 6)
        self.assertTrue(result["plan"]["candidates"])
        df.loc[0, "lot_id"] = "scan_000000_777"
        df.to_csv(arb.DATA_FILE, index=False)
        arb.run_analysis(0)
        self.assertIn("identity", protocol.read(self.alert)["problem"])

    def test_laptop_failed_lot_in_finished_service(self):
        self.capture()
        done = self.root / "ocr_complete.json"
        signal = protocol.read(done)
        state = protocol.read(self.root / "run_state.json")
        n = state["pairs"].index([E, V])
        lot = f"scan_000000_{n:03d}"
        for ext in (".png", ".json"):
            (self.root / "completed" / (lot+ext)).rename(self.root / "failed" / (lot+ext))
        data = pd.read_csv(arb.DATA_FILE)
        data[data.lot_id != lot].to_csv(arb.DATA_FILE, index=False)
        protocol.write(done, dict(signal, status="incomplete", processed=9))
        result = self.finish()
        self.assertEqual(result["coverage"]["verified"], 9)
        self.assertTrue(result["plan"]["candidates"])
        self.assertFalse(result["profitable"])
        for change in (dict(status="recovered"), dict(service="other"), dict(expected=3),
                       dict(processed=10), dict(session="other")):
            protocol.write(done, dict(dict(signal, status="incomplete", processed=9), **change))
            arb.run_analysis(0)
            self.assertIn("problem", protocol.read(self.alert))

    def test_selector_gaps_survive_pause_ocr_and_desk_without_renumbering(self):
        import scan_pause
        from unittest.mock import Mock

        request = self.desk.start()
        config = planner.bind(self.root, self.root, SESSION, 0, request)
        pairs = request["pairs"]
        gaps = [i for i, pair in enumerate(pairs) if V in pair]
        saved = []
        nav = Mock()
        nav._exchange_layout.return_value = None

        def capture(scan, groups, progress):
            self.assertEqual(protocol.pairs(dict(trade_sessions=groups)), pairs[len(progress):])
            while len(progress) < len(pairs):
                i = len(progress)
                if i == gaps[0]:
                    progress.exclude(V)
                if progress.skip():
                    continue
                lot = f"scan_000000_{i:03d}"
                path = self.root / "pending" / lot
                protocol.write(path.with_suffix(".json"), dict(
                    scan_id=scan, session=SESSION, league="L", lot_id=lot,
                    currency_have=pairs[i][0], currency_want=pairs[i][1],
                    timestamp_utc=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")))
                path.with_suffix(".png").write_bytes(b"mock")
                saved.append(i)
                progress.append(pairs[i])
                if i > gaps[0] and nav._exchange_layout.call_count == 0:
                    raise scan_pause.FocusLost("interrupted after first gap")

        with (protocol.capture(self.root, 0, SESSION, config, "L"),
              patch.object(scan_pause, "wait_for_request") as resume, patch.object(scan_pause.time, "sleep")):
            scan_pause.run(self.root, self.root, SESSION, 0, config, request, capture, nav)
            resume.assert_called_once()
            self.assertEqual(resume.call_args.args[2], gaps[0] + 1)
        self.assertEqual(saved, [i for i in range(len(pairs)) if i not in gaps])
        self.queue.poll()
        self.poll()
        signal = protocol.read(self.root / "ocr_complete.json")
        self.assertEqual((signal["status"], signal["processed"], signal["expected"]), ("incomplete", 6, 10))
        result = self.finish()
        report = result["coverage"]
        self.assertEqual((report["status"], report["verified"], report["usable"]), ("partial", 6, 6))
        self.assertTrue(self.desk.partial)
        self.assertFalse(result["profitable"])
        omitted = [m for m in report["markets"] if m["status"] == "excluded"]
        self.assertEqual([m["pair"] for m in omitted], [pairs[i] for i in gaps])
        self.assertEqual([m["reason"] for m in omitted], ["Selector unresolved"] + 3 * ["Selector skipped"])
        self.assertTrue(all(m["material"] == V for m in omitted))
        self.assertEqual(request["pairs"], protocol.read(self.root / "run_state.json")["pairs"])

    def test_missing_or_foreign_selector_notes_never_supply_a_book(self):
        plan = planner.path(self.root, SESSION, 0)
        plan.parent.mkdir(exist_ok=True)
        state = dict(last_scan_id=0, capture_id="local", session=SESSION, league="L",
                     service="ocr", started=0, pairs=[[D, V]])
        done = dict(status="incomplete", processed=0)
        for note in ({"capture_id": "different", "missing": {"0": V}},
                     {"capture_id": "local", "missing": {"0": C}}, None):
            if note:
                protocol.write(self.plan("omissions"), note)
            else:
                self.plan("omissions").write_text("{")
            report, rows = coverage.inspect(None, state, done, self.root, None, None, discovery_plan=plan)
            self.assertIsNone(rows)
            self.assertEqual(report["markets"][0]["reason"], "Capture missing")

    def test_no_partial_backfill_replay_or_scoring_even_after_reader_recovers(self):
        self.capture()
        plan = planner.path(self.root, SESSION, 0)
        self.assertFalse(list(price_history.confirmed_rows(arb.DATA_FILE, "L", self.root)))
        original = self.exclude((E, V))
        result = self.finish()
        self.reader.read.side_effect = original
        self.assertFalse(list(price_history.confirmed_rows(arb.DATA_FILE, "L", self.root)))
        with self.assertRaisesRegex(ValueError, "Partial discovery"):
            market_evidence.evidence(self.root, plan, None, {}, {}, {})
        with self.assertRaisesRegex(ValueError, "Partial discovery"):
            replay_exchange.replay(0, self.root / "completed", self.root)
        with self.assertRaisesRegex(ValueError, "Partial discovery"):
            replay_exchange.record_wealth(0, self.root)
        audit, = market_validation.audit(self.root, self.root)
        self.assertEqual(audit["coverage"]["verified"], 9)
        self.assertEqual(audit["gaps"][0]["pair"], [E, V])
        self.assertEqual(audit["independent_candidates"], result["plan"]["candidates"])
        self.assertIn("unobserved", audit)
        self.assertNotIn("alert", audit)

    def test_archive_rechecks_after_report_arrives_without_csv_change(self):
        self.capture()
        config = dict(league="L", start_utc="2024-01-01T00:00:00+00:00")
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        price_history.initialize(db, "L")
        def sync():
            archive_sync.benchmarks(db, self.root, self.root, config, datetime.now(timezone.utc), {})
            return db.execute("SELECT count(*) FROM scans").fetchone()[0]
        self.assertEqual(sync(), 0)
        self.finish()
        self.assertEqual(sync(), 4)
        data = pd.read_csv(arb.DATA_FILE)
        data.loc[0, "ratio"] += 1
        data.to_csv(arb.DATA_FILE, index=False)
        self.assertFalse(list(price_history.confirmed_rows(arb.DATA_FILE, "L", self.root)))

    def test_warm_reads_never_publish_and_replaced_images_must_pass_again(self):
        self.capture()
        signal = self.root / "ocr_complete.json"
        run = self.root / "run_state.json"
        state, done = protocol.read(run), protocol.read(signal)
        protocol.write(run, dict(state, phase="capturing"))
        protocol.write(signal, dict(latest_complete_scan=-1))
        self.reader.read.reset_mock()
        self.enterContext(patch.object(arb, "_arrivals", coverage.Arrivals()))
        with patch.object(arb, "portfolio_result") as sizing:
            arb.poll_scan()
            self.assertEqual(self.reader.read.call_count, 2)
            sizing.assert_not_called()
        self.assertFalse(self.alert.exists())
        changed = self.reader.read.call_args_list[0].args[0]
        changed.write_bytes(b"replacement")
        self.exclude(tuple(state["pairs"][0]))
        protocol.write(run, state)
        protocol.write(signal, done)
        with patch.object(arb, "portfolio_result", wraps=arb.portfolio_result) as sizing:
            result = self.finish()
            sizing.assert_called_once()
        self.assertEqual(self.reader.read.call_count, 11)  # 2 early and 9 at completion
        self.assertEqual(result["coverage"]["markets"][0]["status"], "excluded")

    def test_unavailable_focused_supporting_price_is_not_a_partial_discovery(self):
        self.capture()
        self.exclude((E, V))
        self.finish()
        self.capture()
        frame = pd.read_csv(arb.DATA_FILE)
        frame.loc[(frame.scan_id == 1) & (frame.currency_have == D), "row_num"] = 6
        frame.to_csv(arb.DATA_FILE, index=False)
        result = self.finish()
        self.assertIn("Unconfirmed", result["problem"])
        self.assertNotIn("plan", result)
        self.assertFalse(arb.OPPORTUNITY_LOG_FILE.exists())
        arb.wealth.record.assert_not_called()

    def test_gold_retry_preserves_partial_and_never_promotes_changed_evidence(self):
        self.capture()
        original = self.exclude((E, V))
        self.gold.side_effect = ValueError(arb.trade_gold.REFRESH)
        result = self.finish()
        self.assertTrue(coverage.partial(result))
        self.gold.side_effect = None
        self.reader.read.side_effect = original
        result = self.finish()
        self.assertIn("changed", result["problem"])
        self.assertFalse(arb.ROBUST_RATES_LOG_FILE.exists())
        arb.wealth.record.assert_not_called()

    def test_unchanged_count_does_not_hide_a_new_quote_at_balance_retry(self):
        self.capture()
        self.exclude((E, V))
        self.gold.side_effect = ValueError(arb.trade_gold.REFRESH)
        self.assertTrue(self.finish()["waiting_balance"])
        data = pd.read_csv(arb.DATA_FILE)
        mask = (data.currency_have == D) & (data.currency_want == E)
        data.loc[mask & data.trade_type.eq("available_trades"), "ratio"] = 245
        data.to_csv(arb.DATA_FILE, index=False)
        self.prices[D, E] = (245, 260)
        self.gold.side_effect = None
        result = self.finish()
        self.assertIn("changed", result["problem"])
        self.assertFalse(arb.OPPORTUNITY_LOG_FILE.exists())


@unittest.skipUnless(os.environ.get("POM_PARTIAL_REPLAY") and os.environ.get("POM_PARTIAL_PROFILE"),
                     "Optional private book and plan controls")
class SavedBooks(unittest.TestCase):
    def verify(self, scan, failed=()):
        from exchange_digits import DigitReader
        shared = Path(os.environ["POM_PARTIAL_REPLAY"])
        profile = Path(os.environ["POM_PARTIAL_PROFILE"])
        file, = (profile / "live" / "plans").glob(f"desk-*-{scan}.json")
        plan = protocol.read(file)
        request = plan["request"]
        ledger = pd.read_csv(shared / "market_data.csv")
        frame = ledger.loc[ledger.scan_id.eq(scan)]
        stamp = pd.to_datetime(frame.timestamp_utc, utc=True).min().timestamp()
        state = dict(last_scan_id=scan, pairs=request["pairs"], session=plan["session"],
                     league=protocol.read(profile / "league.json")["league"], started=stamp-1,
                     service="offline-control")
        original = DigitReader()
        class Reader:
            def read(self, path):
                if int(path.stem.split("_")[-1]) in failed:
                    raise ValueError("Unconfirmed compact ratio")
                return original.read(path)
        report, rows = coverage.inspect(frame, state, dict(processed=frame.lot_id.nunique()),
                                        shared, arb.check_captures, Reader())
        return report, rows, request

    def test_inject_26_regardless_of_future_digit_accuracy(self):
        report, rows, request = self.verify(26, (22,))
        self.assertEqual((report["requested"], report["verified"], len(rows)), (27, 26, 260))
        missing = report["markets"][22]
        self.assertEqual(missing["reason"], "Ratio unconfirmed")
        self.assertEqual(missing["pair"], [E, "Omen of Whittling"])
        rows, _ = arb.validated_books(rows, coverage.usable_pairs(report))
        graph, books, currencies = arb.build_market_and_graph(rows)
        depth = portfolio.levels(books)
        self.assertEqual(len(depth), 52)
        self.assertNotIn(tuple(missing["pair"]), depth)
        self.assertNotIn(tuple(reversed(missing["pair"])), depth)
        paths = arb.candidate_paths(graph, currencies, portfolio_scan=True)
        self.assertTrue(paths)
        self.assertTrue(all((e["have"], e["want"]) in depth for path in paths for e in path))
        # Test-only budget. The rejected scan did not save contemporaneous sizing inputs.
        rates = arb.build_robust_benchmark_rates(books, currencies, D)
        inputs = dict(request=request, coverage=report, wallet={E: 300}, pending=[], gold={"balance": 50000})
        result = arb.portfolio_result(books, rates, arb.load_gold_costs(arb.CURRENCY_GOLD_LOOKUP_FILE),
                                      paths, inputs)
        self.assertFalse(result["profitable"])
        self.assertTrue(result["plan"]["candidates"])
        self.assertTrue(all(planner.dependencies(c) <= planner.normalize(coverage.usable_pairs(report))
                            for c in result["plan"]["candidates"]))
        print("Scan 26 offline control", len(paths), result["search"], len(result["plan"]["candidates"]))

    def test_historical_complete_and_missing_controls(self):
        for scan in (20, 21, 22, 23):
            with self.subTest(scan=scan):
                report, _, _ = self.verify(scan)
                self.assertEqual(report["status"], "complete",
                                 [m for m in report["markets"] if m["status"] != "verified"])
        report, _, _ = self.verify(24)
        self.assertEqual((report["verified"], report["requested"]), (18, 21))


class Dependencies(unittest.TestCase):
    def test_a_lost_direct_sale_would_manufacture_a_profit_on_the_residual(self):
        def pair(bid, ask):
            return dict(available_trades=[(bid, 100)], competing_trades=[(ask, 100)])

        # Ten Alchemy fund ten Divine. The cycle leaves one Exalted behind.
        # Selling Alchemy straight to Exalted beats that apparent surplus.
        books = {D: {E: pair(1, 1.2), C: pair(1, 1), A: pair(1, 1)}, C: {E: pair(1.3, 1.4)}}
        full = {**books, E: {A: pair(.6, .7)}}
        rates = arb.build_robust_benchmark_rates(full, [E, C, D, A], D)
        fees = dict.fromkeys(rates, 1)
        paths = [[dict(have=x, want=y) for x, y in [(D, C), (C, E), (E, D)]]]
        direct = portfolio.Exchange(full, rates, fees, {A: 10}, 200).search(paths)
        self.assertFalse(any(row["orders"][0]["take"] == D for row in direct))
        apparent, = portfolio.Exchange(books, rates, fees, {A: 10}, 200).search(paths)
        self.assertEqual(apparent["surplus"], {A: -10, D: 10, E: 1})
        self.assertGreater(apparent["profit_benchmark"], 0)
        request = dict(policy=planner.POLICY, mode="discovery", previous=8, selected=None,
                       pairs=[[x, y] for x in full for y in full[x]])
        report = dict(status="partial", markets=[
            dict(pair=p, status="excluded" if p == [E, A] else "verified") for p in request["pairs"]])
        inputs = dict(request=request, coverage=report, wallet={A: 10}, gold=dict(balance=200), pending=[])
        result = arb.portfolio_result(books, rates, fees, paths, inputs)
        self.assertEqual(result["search"]["withheld"], 1)
        self.assertFalse(result["plan"]["candidates"])
        with self.assertRaisesRegex(ValueError, "Unverified market"):
            arb.portfolio_result(full, rates, fees, paths, inputs)
        inputs["request"] = dict(request, pairs=request["pairs"][:-1])
        with self.assertRaisesRegex(ValueError, "coverage changed"):
            arb.portfolio_result(books, rates, fees, paths, inputs)

    def test_omitted_comparison_cannot_improve_quote_even_with_pooled_funding(self):
        # Multiple sources pool through a bridge, leaving a potential residual.
        w, bridge = "Omen of Whittling", "Greater Chaos Orb"
        prep = [(E, bridge), (V, bridge), (bridge, C)]
        route = [C, D, w]
        edges = [(C, D), (D, w), (w, C)]
        row = dict(path=[dict(have=x) for x in route], investment=2, gold_cost=1,
                   orders=[dict(give=x, take=y) for x, y in prep + edges],
                   funding_orders=len(prep), profit_benchmark=1, efficiency=1)
        needed = planner.dependencies(planner.summarize(row))
        extra = {(E, w), (V, w), (bridge, w)}
        wanted = needed | extra
        req = dict(pairs=sorted(wanted))
        self.assertEqual(coverage.independent(req, [row], wanted), ([row], 0))
        for p in wanted:
            with self.subTest(p=p):
                self.assertEqual(coverage.independent(req, [row], wanted - {p}), ([], 1))
        # Negative control. Losing an unrelated market can't erase this quote.
        self.assertEqual(coverage.independent(dict(pairs=sorted(wanted | {(A, E)})), [row], wanted),
                         ([row], 0))
