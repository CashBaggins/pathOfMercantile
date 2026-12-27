"""Offline settled choices use real whole-order calculations and temporary desk receipts."""
from copy import deepcopy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import arbitrage_opportunity as engine
import desk_assessment
import desk_choices as choices
import desk_choice_panel as panel
import desk_shortlist
import execution_planning
import scan_desk
import scan_planner as planner
import scan_protocol as protocol
import test_market_backup as backup
import test_route_alternative as same
from test_portfolio import D, C, E, V, route


def save(root, req, record, report):
    f = planner.path(root, record["session"], record["scan_id"])
    f.parent.mkdir(parents=True, exist_ok=True)
    protocol.write(f, dict(session=record["session"], scan_id=record["scan_id"], request=req))
    protocol.write(f.with_suffix(".result.json"), record)
    protocol.write(f.with_suffix(".coverage.json"), report)
    return f


def stage(previous, entry):
    return planner.prepare({}, previous, (), entry["candidate"], option=entry["option"])


def subset(books, req):
    selected = {}
    for x, y in req["pairs"]:
        selected.setdefault(x, {})[y] = books[x][y]
    return selected


def report(req, number):
    data = backup.discovery()[-1]
    data.update(scan_id=number, usable=len(req["pairs"]), capture_id=f"run{number}")
    data["markets"] = [dict(data["markets"][0], pair=pair, lot_id=f"scan_{number:06d}_{i:03d}")
                       for i, pair in enumerate(req["pairs"])]
    data["ocr"].update(latest_complete_scan=number, processed=len(req["pairs"]))
    return data


def simulate(books, inputs, rates, req, **changes):
    args = dict(inputs, request=req, **changes)
    return engine.portfolio_result(subset(books, req), rates, args["fees"], [], args)


class Settled(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        with patch.object(execution_planning, "PostedExchange", wraps=execution_planning.PostedExchange) as ctor:
            req, _, _, market, evidence = backup.discovery()
        self.books = ctor.call_args.args[0]
        self.inputs = dict(request=req, wallet=market.wallet, gold={"balance": market.gold},
                           fees=market.fees, pending=[], execution_model=2)
        self.rates = market.rates
        self.evidence = evidence
        self.req = req
        self.args = (self.books, self.rates, market.fees,
                     [route(D, C, backup.X), route(C, backup.X, D), route(backup.X, D, C),
                      route(D, E, backup.Y)], self.inputs)
        pool = {}
        record = engine.portfolio_result(*self.args, discovery_pool=pool)
        self.ordinary = deepcopy(record)
        self.session = evidence["session"]
        record.update(session=self.session, scan_id=5, timestamp="2026-01-01T12:04:00+00:00")
        self.pool = pool
        choices.attach(self.books, self.inputs, record, evidence, pool)
        self.file = save(self.root, req, record, evidence)
        self.record = protocol.read(self.file.with_suffix(".result.json"))
        self.extra = choices.options(self.root, self.record)["backup"]

    def test_three_intact_and_no_fabricated_index(self):
        self.assertEqual(engine.portfolio_result(*self.args), self.ordinary)
        self.assertEqual(self.record["plan"], self.ordinary["plan"])
        self.assertEqual(len(self.record["plan"]["candidates"]), 3)
        q = stage(5, self.extra)
        self.assertNotIn("index", q["option"]["source"])
        self.assertNotIn("discovery_ref", q)
        self.assertNotIn(q["selected"], self.record["plan"]["candidates"])
        self.assertNotIn((D, backup.X), planner.normalize(q["pairs"]))
        self.assertEqual(planner.normalize(q["pairs"]), planner.dependencies(q["selected"]))
        choices.validate(self.root, self.session, q, self.record)
        fresh = simulate(self.books, self.inputs, self.rates, q)
        self.assertTrue(desk_assessment.official(fresh))
        self.assertEqual(fresh["best_loop"]["orders"], q["option"]["terms"])

    def test_partial_keeps_independent_only_and_tamper_rejected(self):
        report = deepcopy(self.evidence)
        report.update(status="partial")
        report["ocr"]["status"] = "incomplete"
        req = dict(self.req, pairs=self.req["pairs"] + [[D, V]])
        report["markets"].append(dict(pair=[D, V], status="excluded"))
        record = dict(self.record, coverage=report)
        record["plan"] = dict(record["plan"], count=len(req["pairs"]))
        record.pop("market_backup")
        choices.attach(self.books, dict(self.inputs, request=req, coverage=report), record, report, self.pool)
        save(self.root, req, record, report)
        self.assertIn("backup", choices.options(self.root, record))
        report["markets"][-2]["status"] = "unvisited"
        save(self.root, req, record, report)
        self.assertNotIn("backup", choices.options(self.root, record))

    def test_unavailable_producers_preserve_result(self):
        result = deepcopy(self.ordinary)
        with patch.dict(sys.modules, market_backup=None, route_alternative=None):
            choices.attach(self.books, self.inputs, result, self.evidence, self.pool)
            self.assertEqual(choices.options(self.root, self.record), {})
        self.assertEqual(result, self.ordinary)

    def failed(self):
        selected = self.record["plan"]["candidates"][0]
        q = planner.prepare({}, 5, (), selected)
        result = simulate(self.books, self.inputs, self.rates, q, gold={"balance": 0})
        result.update(session=self.session, scan_id=6, timestamp="2026-01-01T12:08:00+00:00")
        self.assertFalse(result["profitable"])
        save(self.root, q, result, report(q, 6))
        return result

    def test_failed_check_to_backup_and_explicit_new_bind(self):
        record = self.failed()
        desk = scan_desk.Desk()
        desk.previous, desk.baseline, desk.block = 6, {"number_of_cycles": 1}, ""
        desk.record, desk.result = record, (6, record["timestamp"])
        desk.shortlist = feed = desk_shortlist.Feed(self.session)
        feed.source = (5, self.record["timestamp"])
        feed.choices = self.record["plan"]["candidates"]
        feed.poll(dict(phase="finished", last_scan_id=6, session=self.session), record)
        desk.view = "shortlist"
        desk.extras = choices.options(self.root, record)
        self.assertIsNotNone(feed.key)
        image, hits = scan_desk.render(desk)
        command = panel.target(desk, "backup")
        self.assertIn(command, [action for _, action in hits])
        desk.action(command)
        self.assertIsNone(desk.start())
        self.assertEqual(scan_desk.render(desk)[0].size, image.size)
        desk.action(("stage_option", command))
        q = desk.start()
        self.assertEqual(q["option"]["source"]["scan_id"], 5)
        self.assertEqual(q["previous"], 6)
        self.assertEqual(q["option"], self.extra["option"])
        state = dict(phase="finished", last_scan_id=6, session=self.session,
                     capture_id="run6", service="ocr", league="league")
        protocol.write(self.root/"run_state.json", state)
        protocol.write(self.root/"live"/"last_processed.json", {"last_processed_id": 6})
        protocol.write(self.root/"trade_config.json", desk.baseline)
        protocol.write(self.root/"arbitrage_alert.json", record)
        with patch.object(planner, "supported", return_value=set(self.rates)):
            config = planner.bind(self.root, self.root, self.session, 7, q)
            self.assertEqual(protocol.pairs(config), q["pairs"])
            current = dict(state, last_scan_id=7, phase="capturing")
            self.assertEqual(planner.resolve(self.root, self.root, current), (config, q))
            protocol.write(self.root/"arbitrage_alert.json", dict(record, timestamp="newer"))
            with self.assertRaises(ValueError):
                planner.bind(self.root, self.root, self.session, 7, q)
            self.record["market_backup"]["terms"][0]["requested"] += 1
            protocol.write(self.file.with_suffix(".result.json"), self.record)
            with self.assertRaises(ValueError):
                planner.resolve(self.root, self.root, current)

    def test_optional_check_preserves_originals_without_an_index(self):
        q = stage(5, self.extra)
        result = simulate(self.books, self.inputs, self.rates, q, gold={"balance": 0})
        result.update(session=self.session, scan_id=6, timestamp="2026-01-01T12:08:00+00:00")
        save(self.root, q, result, report(q, 6))
        original = {}
        choices.options(self.root, result, restore=original)
        self.assertEqual(original, self.record)
        feed = desk_shortlist.Feed(self.session)
        state = dict(phase="finished", session=self.session, last_scan_id=6)
        feed.poll(state, result)
        self.assertIsNone(feed.key)
        feed.restore_choices(state, result, original)
        self.assertIsNone(feed.checked)
        self.assertEqual(feed.choices, self.record["plan"]["candidates"])
        desk = scan_desk.Desk()
        desk.shortlist, desk.record, desk.view = feed, result, "shortlist"
        scan_desk.render(desk)
        self.assertIsNone(feed.request({}, 6))
        feed.picked = feed.key, 1
        request = feed.request({}, 6)
        planner._verify_shortlist(self.root, self.session, request, result)
        self.assertEqual(request["selected"], feed.choices[1])
        result["plan"]["option"]["terms"][0]["offered"] += 1
        with self.assertRaises(ValueError):
            planner._verify_shortlist(self.root, self.session, request, result)

    def test_poll_preserves_staged_terms_across_alert_gap_but_blocks_input(self):
        (self.root / "pending").mkdir()
        d = scan_desk.Desk()
        d.shortlist = desk_shortlist.Feed(self.session)
        for path, value in (
            ("my_currency.json", self.inputs["wallet"]),
            ("trade_config.json", {"number_of_cycles": 1}),
            ("league.json", {"league": "league"}),
            ("run_state.json", dict(phase="finished", last_scan_id=5, session=self.session)),
            ("ocr_complete.json", self.evidence["ocr"]),
            ("live/last_processed.json", dict(last_processed_id=5)),
        ):
            protocol.write(self.root / path, value)

        def poll(record):
            with patch.object(protocol, "service_id", return_value="ocr"):
                d.poll(self.root, self.root, record, None, False, False)

        poll(self.record)
        cmd = panel.target(d, "backup")
        d.action(cmd)
        self.assertIsNone(d.start())
        d.action(("stage_option", cmd))
        expected = planner.prepare(d.baseline, 5, (), self.extra["candidate"], option=self.extra["option"])
        self.assertEqual(d.request, expected)
        poll({})
        self.assertIsNone(d.start())
        poll(self.record)
        self.assertEqual(d.request, expected)
        poll(dict(self.record, timestamp="2026-01-01T12:05:00+00:00"))
        self.assertFalse(d.staged)
        self.assertNotIn("option", d.request or {})

    def test_interrupted_and_unrelated_refresh_are_not_a_link(self):
        result = self.failed()
        for updates in ({"problem": "unconfirmed"}, {"waiting_balance": 1}, {"replay": True},
                        {"session": "desk-wrong"}, {"handoff": {"boundary": 3}}):
            self.assertFalse(choices.options(self.root, dict(result, **updates)))
        changed = dict(result, plan=dict(result["plan"], selected=self.extra["candidate"]))
        self.assertFalse(choices.options(self.root, changed))

    def test_incomplete_refresh_cannot_link_to_saved_backup_as_complete(self):
        result = self.failed()
        evidence = report(planner.snapshot(self.root, self.session, 6), 6)
        evidence["markets"][0]["status"] = "unvisited"
        base = planner.path(self.root, self.session, 6)
        for count in (len(evidence["markets"]), len(evidence["markets"]) - 1):
            evidence["usable"] = count
            protocol.write(base.with_suffix(".coverage.json"), evidence)
            self.assertFalse(choices.options(self.root, result))

    def test_wrong_source_and_changed_revision_fail_at_binding(self):
        q = stage(5, self.extra)
        for key, value in [("revision", "other"), ("source", dict(q["option"]["source"], scan_id=3)),
                           ("terms", [])]:
            with self.assertRaises(ValueError):
                choices.validate(self.root, self.session, dict(q, option=dict(q["option"], **{key:value})))
        with self.assertRaises(ValueError):
            choices.validate(self.root, self.session, dict(q, pairs=q["pairs"][:-1]))


class ExactCheck(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def source(self, fixture=same.discovery):
        b, i, result = fixture()
        result["timestamp"] = "2026-01-01T12:04:00+00:00"
        evidence = report(i["request"], 1)
        choices.attach(b, i, result, evidence, {})
        save(self.root, i["request"], result, evidence)
        option = choices.options(self.root, result)[0]
        q = stage(1, option)
        choices.validate(self.root, result["session"], q, result)
        return b, i, result, q

    def test_exact_concession_and_reduced_funding(self):
        for fixture in (same.discovery, same.funded, lambda: same.funded(True)):
            b, i, result, q = self.source(fixture)
            fresh = simulate(b, i, result["rates"], q)
            self.assertTrue(desk_assessment.official(fresh))
            self.assertEqual(fresh["best_loop"]["orders"], q["option"]["terms"])
            self.assertEqual(fresh["plan"]["selected"], q["selected"])
            self.assertNotEqual(q["option"]["terms"], result["route_options"][0]["original"]["terms"])

    def test_fee_change_keeps_replacement_estimate_out_of_orders(self):
        books, i, result, q = self.source()
        fees = dict(i["fees"])
        fees[D] += 1
        changed = simulate(books, i, result["rates"], q, fees=fees)
        self.assertIsNone(changed["best_loop"])
        self.assertTrue(changed["plan"]["candidates"])
        self.assertIn("fee changed", changed["plan"]["option_change"])
        self.assertFalse(desk_assessment.official(changed))
        self.assertEqual(desk_assessment.read(changed)["status"], "selection_unavailable")

    def test_changed_wallet_gold_and_depth(self):
        b, i, r, q = self.source()
        for changes in (dict(wallet={}), dict(gold={"balance": 0}),
                        dict(pending=[q["option"]["terms"]])):
            self.assertFalse(simulate(b,i,r["rates"],q,**changes)["profitable"])
        b[D][V]["available_trades"] = [(10, 1)]
        self.assertFalse(simulate(b,i,r["rates"],q)["profitable"])
        with self.assertRaises(ValueError):
            engine.portfolio_result({}, r["rates"], i["fees"], [], dict(i,request=q))

    def test_stale_selection_is_not_an_authority(self):
        b, i, r, q = self.source()
        r["route_options"][0]["alternative"]["terms"][0]["offered"] += 1
        self.assertFalse(choices.options(self.root, r))
        self.assertNotIn("option", i["request"])
        q["option"]["terms"][0]["offered"] += 1
        with self.assertRaises(ValueError):
            choices.validate(self.root, r["session"], q)
