"""Private journal recovery tests. Only disposable profiles and opt-in offline fixtures."""
from contextlib import closing
from copy import deepcopy
import csv
from datetime import datetime
import gzip
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

from execution_health import owner, read_health
from execution_lifecycle import conflicts, interpret
import execution_performance as measured
from execution_shadow import folder, Shadow, shifted
from test_execution_replay import t, find
from test_execution_routes import triangle, event, choose
import test_execution_shadow as fixtures


def interrupted():
    r = triangle()
    for sec in (6, 10, 14):
        event(
            r,
            sec - 0.1,
            "panel",
            "order_cards",
            session="run",
            cards=[],
            visible_count=0,
            empty_counter=True,
        )
    find(r, 6, "gold")["facts"].update(
        context="mixed", previous_utc=t(-500), net=-881, visibility="interrupted"
    )
    find(r, 6.3, "card")["facts"].update(sell_badge=None, ambiguous=True, reasons=["sell_badge"])
    return r


def project(r):
    return interpret(r, t(9999))


def retime_balance(pair):
    row = pair["facts"]["row"]
    audit = json.loads(row["BalanceRead"])
    audit["at"] = audit["coverage"]["views"]["currency"]["at"] = pair["at"]
    row["BalanceRead"] = json.dumps(audit)


class Evidence(TestCase):
    def test_distinct_fee_receipt_requires_direct_link_and_stable_balances(self):
        r = interrupted()
        find(r, 6, "gold")["facts"].update(
            context="hideout", previous_utc=t(5.8), net=-12, visibility="visible"
        )
        event(
            r,
            4,
            "gold",
            "wallet",
            net=None,
            visibility="initial",
            segment="run",
            balance=200,
            context="hideout",
            crossed_areas=[],
        )
        v = project(r)
        receipt = v["support"]["fee_receipt"]
        self.assertEqual(receipt["net_gold"], 47)
        self.assertEqual([step["amount"] for step in receipt["debits"]], [12, 15, 20])
        self.assertIsNone(v["totals"])
        prediction = measured.decision(r["forecast"])
        v["performance"] = measured.summarize(
            v, prediction, measured.observations(v, r["evidence"], prediction)
        )
        self.assertIsNone(v["performance"]["actual"])
        self.assertIsNone(v["performance"]["supported_result"]["wallet_mark_div"])
        self.assertEqual(measured.cohort({"a": v})["priced_settlements"], 0)
        # The third confirmation can arrive after the order appears. A first
        # print before the empty panel invalidates the fee link independently.
        early = deepcopy(r)
        event(
            early, 6, "gold_sighting", "gold_v1", session="run", value=188, first=t(5.85), at=t(6), n=3
        )
        self.assertEqual(project(early)["support"]["conversions"], "supported_conversions")
        self.assertIsNone(project(early)["support"]["verified_net_gold"])
        self.assertEqual(project(dict(r, evidence=r["evidence"] * 2))["support"]["fee_receipt"], receipt)
        for case in ("reset", "unrelated", "non_overlap", "other_reader", "missing", "credit", "gap"):
            with self.subTest(case=case):
                altered = deepcopy(r)
                if case == "reset":
                    find(altered, 10, "gold")["facts"]["balance"] += 1
                elif case == "unrelated":
                    event(altered, 9, "gold", "wallet", net=-12, segment="run", context="mixed")
                elif case == "non_overlap":
                    find(altered, 10, "gold")["at"] = t(9.8)
                elif case == "other_reader":
                    find(altered, 4, "gold")["facts"]["segment"] = "elsewhere"
                elif case == "missing":
                    altered["evidence"].remove(find(altered, 10, "gold"))
                elif case == "credit":
                    event(altered, 12, "gold", "wallet", net=15, segment="run", context="mixed")
                else:
                    event(altered, 9.9, "gap", "order_cards", reason="sampling_gap")
                self.assertIsNone(project(altered)["support"]["verified_net_gold"])
        other = deepcopy(v)
        other["attempt_id"] = "other"
        conflicts({"a": v, "b": other})
        for item in (v, other):
            self.assertIsNone(item["support"]["verified_net_gold"])
            self.assertIsNone(item["performance"]["supported_result"])
            self.assertEqual(len(item["support"]["personal_orders"]), 3)

    def test_explicit_held_route_assets_do_not_prove_coverage(self):
        for when in (1, 17):
            for field in ("held", "overlap", "deferred"):
                r = interrupted()
                row = find(r, when, "inventory")["facts"]["row"]
                audit = json.loads(row["BalanceRead"])
                audit["coverage"][field] = ["A"]
                row["BalanceRead"] = json.dumps(audit)
                self.assertNotIn("support", project(r))
                audit["coverage"][field] = ["unrelated"]
                row["BalanceRead"] = json.dumps(audit)
                self.assertEqual(project(r)["support"]["conversions"], "supported_conversions")

    def test_waiting_to_check_inventory_does_not_expire_card_evidence(self):
        r = interrupted()
        pair = find(r, 17, "inventory")
        pair["at"] = t(1600)
        retime_balance(pair)
        self.assertEqual(project(r)["support"]["conversions"], "supported_conversions")
        event(r, 750, "context", "gold_states", area="MapA", session="run", panel=None)
        self.assertEqual(project(r)["support"]["conversions"], "unresolved")

    def test_delayed_matching_terms_do_not_impersonate_earlier_offer(self):
        r = interrupted()
        for e in r["evidence"]:
            if e["kind"] in ("panel", "gold", "card", "inventory", "context") and e["at"] > t(5):
                e["at"] = shifted(e["at"], 900)
                f = e["facts"]
                if f.get("context") == "hideout":
                    f["previous_utc"] = shifted(f["previous_utc"], 900)
                if e["kind"] == "inventory":
                    retime_balance(e)
        self.assertEqual(project(r)["support"]["conversions"], "unresolved")
        choose(r, 904, "resume")
        self.assertEqual(project(r)["support"]["conversions"], "supported_conversions")

    def test_separate_receipts(self):
        r = interrupted()
        v = project(r)
        s = v["support"]
        self.assertEqual(s["conversions"], "supported_conversions", s)
        self.assertEqual(v["status"], "review")
        self.assertIsNone(v["totals"])
        self.assertEqual(s["candidate_debits"], 35)
        self.assertEqual(s["missing_fees"], [1])
        self.assertEqual(s["unassigned_gold_ids"], [find(r, 6, "gold")["id"]])
        self.assertEqual(sum(bool(c["full_badges_id"]) for c in s["personal_orders"]), 2)
        self.assertIsNone(s["verified_net_gold"])
        self.assertIsNone(s["realized_profit"])
        prediction = measured.decision(r["forecast"])
        v["performance"] = measured.summarize(
            v, prediction, measured.observations(v, r["evidence"], prediction)
        )
        self.assertIsNone(v["performance"]["actual"])
        self.assertEqual(v["performance"]["category"], "supported_conversions")
        self.assertEqual(project(dict(r, evidence=r["evidence"] * 2))["support"], s)

    def test_later_pass_only_closes_remaining_route(self):
        r = interrupted()
        before = project(r)
        choose(r, 999, "pass")
        after = project(r)
        self.assertEqual(after["route"]["disposition"], "passed")
        self.assertEqual(measured.outcome(after), "supported_conversions")
        self.assertEqual(after["support"], before["support"])

    def test_unrelated_opening_balance_and_later_activity(self):
        r = interrupted()
        expected = project(r)["support"]
        event(r, 900, "gold", "wallet", net=None, segment="other")
        event(
            r, 901, "gold", "wallet", net=-12, segment="other", visibility="visible", context="hideout"
        )
        event(
            r,
            902,
            "card",
            "order_cards",
            session="other",
            label="completed",
            **r["forecast"]["best_loop"]["orders"][0],
        )
        v = project(r)
        self.assertEqual(v["support"], expected)
        prediction = measured.decision(r["forecast"])
        self.assertFalse(measured.observations(v, r["evidence"], prediction)["unassigned_signals"])
        self.assertFalse(
            measured._uncertain_posts(
                [e for e in r["evidence"] if e["kind"] == "gold"], prediction, t(0)
            )
        )

    def test_wallet_without_personal_orders_is_not_a_trade(self):
        r = interrupted()
        r["evidence"] = [e for e in r["evidence"] if e["source"] != "order_cards"]
        v = project(r)
        self.assertEqual(v["support"]["conversions"], "consistent_unconfirmed")
        self.assertFalse(v["orders"])
        self.assertFalse(v["support"]["claims"])
        r["evidence"] = [e for e in r["evidence"] if e["kind"] != "gold"]
        self.assertEqual(project(r)["support"]["conversions"], "unresolved")

    def test_overlap_revokes_attribution_but_keeps_facts(self):
        a = project(interrupted())
        b = deepcopy(a)
        b["attempt_id"] = "other"
        self.assertEqual(len(conflicts({"left": a, "right": b})), 2)
        for v in (a, b):
            self.assertEqual(v["support"]["conversions"], "disputed")
            self.assertTrue(v["support"]["wallet_exact"])
            self.assertIsNone(v["totals"])
            self.assertNotEqual(measured.outcome(v), "supported_conversions")

    def test_bad_controls(self):
        for k in (
            "pass",
            "expired",
            "late",
            "wrong_identity",
            "counter",
            "unreadable",
            "cancel",
            "partial",
            "relist",
            "residual",
            "occluded",
            "duplicate",
            "mixed",
            "merchant",
            "other_session",
            "stale",
            "debit",
            "two",
            "prior",
            "better",
            "manual",
            "no_anchor",
            "wallet",
        ):
            with self.subTest(k=k):
                r = interrupted()
                c = find(r, 10.3, "card")["facts"]
                if k == "pass":
                    choose(r, 5, "pass")
                if k == "expired":
                    event(r, 7, "gap", "exchange_spool", reason="expired")
                if k == "late":
                    r["forecast"].update(timestamp=t(-800), scan_timestamp=t(-801))
                if k == "wrong_identity":
                    c["take"] = "Lesser A"
                if k == "counter":
                    c.update(reasons=["counter_conflict"])
                if k == "unreadable":
                    c["field_visibility"] = {"give": "unreadable"}
                if k == "cancel":
                    c["label"] = "cancelled"
                if k == "partial":
                    c["label"] = "listed"
                if k == "relist":
                    event(
                        r,
                        11.5,
                        "panel",
                        "order_cards",
                        session="run",
                        empty_counter=True,
                        visible_count=0,
                        cards=[],
                    )
                    event(r, 12, "card", "order_cards", **c)
                if k == "residual":
                    c["sell_badge"] = 1
                if k == "occluded":
                    c["occluded"] = True
                if k == "duplicate":
                    event(r, 10.3, "card", "order_cards", **c)
                if k == "mixed":
                    event(r, 11, "gold", "wallet", net=13, visibility="interrupted")
                if k == "merchant":
                    find(r, 10.2, "context")["facts"]["panel"] = "merchant"
                if k == "other_session":
                    c["session"] = "other"
                if k == "stale":
                    audit = find(r, 17, "inventory")["facts"]["row"]
                    audit["BalanceRead"] = json.dumps(
                        dict(json.loads(audit["BalanceRead"]), beforeAt=t(-2000))
                    )
                if k == "debit":
                    event(r, 10.1, "gold", "wallet", **find(r, 10, "gold")["facts"])
                if k == "two":
                    event(r, 10.3, "panel", "order_cards", session="run", visible_count=2, cards=[c, c])
                if k == "prior":
                    event(r, 1, "card", "order_cards", **c)
                if k == "better":
                    c["buy_badge"] += 1
                if k == "manual":
                    event(r, 11, "ledger", "wealth_log", baseline_join=False, row=dict(Event="Edit"))
                if k == "no_anchor":
                    find(r, 9.9, "panel")["facts"]["empty_counter"] = False
                if k == "wallet":
                    find(r, 17, "inventory")["facts"]["row"]["A"] = 7
                v = project(r)
                self.assertNotEqual((v.get("support") or {}).get("conversions"), "supported_conversions")
                self.assertIsNone(v["totals"])


class Continuity(TestCase):
    setUp = fixtures.PrivateSession.setUp
    packets = fixtures.PrivateSession.packets
    worker = fixtures.PrivateSession.worker

    def test_new_wallet_tip_wakes_idle_consumer_without_busy_polling(self):
        self.packets(0, 25)
        with closing(sqlite3.connect(self.source)) as db, self.worker() as worker:
            with db:
                db.execute("DROP TABLE currency_checks")
                db.execute("CREATE TABLE saved AS SELECT * FROM wallet WHERE observed_utc>?", (t(7),))
                db.execute("DELETE FROM wallet WHERE observed_utc>?", (t(7),))
            with patch.object(worker, "_inputs", wraps=worker._inputs) as collect:
                aid, initial = next(iter(worker.tick(t(25)).items()))
                self.assertIsNone(initial["totals"])
                self.assertFalse(worker.errors)
                self.assertEqual(collect.call_count, 1)
                worker.tick(t(30))
                self.assertEqual(collect.call_count, 1)
                with db:
                    db.execute("INSERT INTO wallet SELECT * FROM saved")
                self.assertEqual(worker.tick(t(35))[aid]["status"], "reconciled")
                self.assertEqual(collect.call_count, 2)
                worker.tick(t(40))
                self.assertEqual(collect.call_count, 2)
                worker.tick(t(65))
                self.assertEqual(collect.call_count, 3)
                worker.tick(t(66), final=True)
                self.assertEqual(collect.call_count, 4)

    def test_report_and_exclusive_owner(self):
        root = folder(self.profile)
        self.assertEqual(read_health(self.profile)["state"], "absent")
        with owner(root):
            with self.assertRaises(sqlite3.OperationalError), owner(root):
                self.fail("duplicate owner")
        with owner(root), self.worker() as s:
            path = self.profile / "observations.sqlite3.health.json"
            path.write_text(
                json.dumps(
                    dict(
                        v=1,
                        session="g",
                        at=datetime.fromisoformat(t(-2)).timestamp(),
                        state="buffering",
                        queued=8,
                    )
                )
            )
            s.tick(t(9))
            info = read_health(self.profile, now=t(10), session="g")
            self.assertTrue(info["recorder_matches"])
            self.assertEqual(info["report"]["recorder"]["queued"], 8)
            self.assertFalse(read_health(self.profile, now=t(10), session="other")["recorder_matches"])
            self.assertEqual(read_health(self.profile, now=t(60))["state"], "stale")
            s.tick(t(62), final=True)
            self.assertEqual(read_health(self.profile, now=t(63))["state"], "stopped")
            (root / "health.json").write_text("[")
            self.assertEqual(read_health(self.profile)["state"], "unreadable")

    def test_optional_measurement_failure_does_not_requeue_receipt(self):
        self.packets(0, 25)
        with self.worker() as s:
            with patch(
                "execution_shadow.measured.observations", side_effect=TypeError("optional")
            ) as broken:
                v = next(iter(s.tick(t(25)).values()))
                self.assertEqual(v["status"], "reconciled")
                self.assertEqual(s.health["measurement_errors"][v["attempt_id"]], "optional")
                self.assertFalse(s.health["retry_attempts"])
                s.tick(t(26))
                self.assertEqual(broken.call_count, 1)
            self.assertEqual(s.tick(t(90))[v["attempt_id"]]["performance"]["category"], "settled")

    def test_recorder_late_beyond_old_lookback_and_reopened(self):
        self.packets(0, 25)
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("CREATE TABLE saved AS SELECT * FROM wallet WHERE observed_utc>?", (t(7),))
            db.execute("DELETE FROM wallet WHERE observed_utc>?", (t(7),))
            db.execute(
                "CREATE TABLE intervals AS SELECT * FROM gold_states WHERE stop>?",
                (datetime.fromisoformat(t(7)).timestamp(),),
            )
            db.execute(
                "DELETE FROM gold_states WHERE stop>?", (datetime.fromisoformat(t(7)).timestamp(),)
            )
        with self.worker() as s:
            view = next(iter(s.tick(t(2000), final=True).values()))
            self.assertFalse(s.errors)
            self.assertIsNone(view["totals"])
            self.assertEqual(s.health["last_sequence"], 8)
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("INSERT INTO wallet SELECT * FROM saved")
            db.execute("INSERT INTO gold_states SELECT * FROM intervals")
        with self.worker() as s:
            aid = view["attempt_id"]
            view = s.tick(t(2100))[aid]
            self.assertEqual(view["status"], "reconciled", (s.errors, view["issues"]))
            self.assertEqual(s.tick(t(2200))[aid]["totals"], view["totals"])
        self.assertEqual(self.ledger.read_bytes(), b"existing private data")

    def test_card_import_survives_busy_recorder(self):
        self.packets(0, 25)
        with self.worker() as s:
            with patch(
                "execution_shadow.import_telemetry", side_effect=sqlite3.OperationalError("busy")
            ):
                v = next(iter(s.tick(t(25)).values()))
                self.assertTrue(v.get("unassigned_cards"))
                self.assertTrue(s.health["retry_attempts"])
                self.assertEqual(s.health["state"], "degraded")
            self.assertEqual(s.tick(t(26))[v["attempt_id"]]["status"], "reconciled")

    def test_recorder_released_before_journal_writes(self):
        with self.worker() as s:
            initial = s.j.observe
            writes = []

            def check(*args, **kw):
                if args[1] == "gold":
                    with closing(sqlite3.connect(self.source, timeout=0)) as db, db:
                        db.execute("BEGIN EXCLUSIVE")
                        writes.append(args[1])
                return initial(*args, **kw)

            with patch.object(s.j, "observe", check):
                s.tick(t(25))
            self.assertTrue(writes)
            self.assertFalse(s.errors)

    def test_pending_decode_blocks_receipt_until_processed(self):
        self.packets(0, 25)
        self.feed.execute("INSERT INTO events(session,at,kind) VALUES('g',?,'gap')", (t(22),))
        self.feed.commit()
        with self.worker() as s:
            v = next(iter(s.tick(t(25)).values()))
            self.assertEqual(s.health["decode_pending_utc"], t(22))
            self.assertIsNone(v["totals"])
            self.assertTrue(v["orders"])
            self.feed.execute(
                "UPDATE events SET body=? WHERE body IS NULL",
                (json.dumps(dict(reason="sampling_gap", start=t(21), stop=t(22))),),
            )
            self.feed.commit()
            self.assertEqual(s.tick(t(26))[v["attempt_id"]]["status"], "reconciled")

    def test_scanner_restart_uses_new_attempt_and_disputes_shared_cards(self):
        self.packets(0, 25)
        with self.worker() as s:
            original = next(iter(s.tick(t(25)).values()))
            self.assertEqual(original["status"], "reconciled")
            (self.plans / "restart-1.result.json").write_text(
                json.dumps(dict(self.plan, session="restart"))
            )
            views = s.tick(t(26))
            self.assertEqual(len(views), 2)
            for v in views.values():
                self.assertEqual(v["confidence"], "conflict")
                self.assertIsNone(v["totals"])
                self.assertIsNone(v["performance"]["actual"])

    def test_delayed_transition_is_scoped_and_independent_of_heartbeat(self):
        self.packets(0, 25)
        with self.worker() as s:
            path = self.profile / "observations.sqlite3.health.json"
            session = self.plan["gold_read"]["session"]
            transition = dict(
                v=1,
                state="buffering",
                session=session,
                queued=4,
                at=datetime.fromisoformat(t(21)).timestamp(),
            )
            path.write_text(json.dumps(transition))
            with patch("execution_shadow.import_telemetry") as recorder:
                from execution_sources import import_telemetry

                def lag(*args):
                    import_telemetry(*args)
                    return t(18)

                recorder.side_effect = lag
                v = next(iter(s.tick(t(25)).values()))
                self.assertIsNone(v["totals"])
                self.assertTrue(s.health["retry_attempts"])
                path.write_text(json.dumps(dict(transition, session="old")))
                self.assertEqual(s.tick(t(26))[v["attempt_id"]]["status"], "reconciled")


class History(TestCase):
    @skipUnless(os.getenv("EXECUTION_RECOVERY_CASE"), "optional private recovery slice")
    def test_restart_from_bounded_source_slice(self):
        with gzip.open(os.environ["EXECUTION_RECOVERY_CASE"], "rt", encoding="utf8") as f:
            fixture = json.load(f)
        r = fixture["original"]
        profile = Path(self.enterContext(tempfile.TemporaryDirectory()))
        plans = profile / "live" / "plans"
        plans.mkdir(parents=True)
        stream = profile / "spool.sqlite3"
        stop = fixture["through"]
        events = fixture["events"]
        # Fixture starts at a retained sequence boundary, not at spool creation.
        with closing(sqlite3.connect(stream)) as db, db:
            db.execute(
                "CREATE TABLE events(seq INTEGER PRIMARY KEY,session TEXT,at TEXT,kind TEXT,body TEXT)"
            )
        with Shadow(profile, now=shifted(stop, -3600), stream=stream) as worker:
            with worker.j.db:
                worker.j.db.execute(
                    "INSERT INTO settings VALUES('sequence',?)", (str(events[0]["seq"] - 1),)
                )
        for name, data in fixture["plans"].items():
            self.assertEqual(Path(name).name, name)
            (plans / name).write_text(json.dumps(data), encoding="utf8")
        data = [e["facts"]["row"] for e in r["evidence"] if e["source"] == "wealth_log"]
        with (profile / "live" / "wealth_log.csv").open("w", encoding="utf8", newline="") as f:
            writer = csv.DictWriter(f, sorted(set().union(*(row.keys() for row in data))))
            writer.writeheader()
            writer.writerows(data)
        with closing(sqlite3.connect(profile / "observations.sqlite3")) as db, db:
            db.executescript(
                """
                CREATE TABLE wallet(id,segment,observed_utc,previous_utc,net,balance,context,visibility,crossed_areas);
                CREATE TABLE currency_checks(confirmed_utc);
                CREATE TABLE gold_states(session,start,stop,focus,wallet_state,area,scene,panel,bag);
            """
            )
            for row in r["evidence"]:
                f = row["facts"]
                if row["kind"] == "gold":
                    db.execute(
                        "INSERT INTO wallet VALUES(:id,:segment,:observed_utc,:previous_utc,:net,:balance,:context,:visibility,:areas)",
                        dict(f, areas=json.dumps(f["crossed_areas"])),
                    )
                if row["kind"] == "context":
                    db.execute(
                        "INSERT INTO gold_states VALUES(:session,:a,:b,:focus,:wallet_state,:area,:scene,:panel,:counts)",
                        dict(
                            f,
                            a=datetime.fromisoformat(f["start"]).timestamp(),
                            b=datetime.fromisoformat(f["stop"]).timestamp(),
                            counts=json.dumps(f["bag"]),
                        ),
                    )
        with closing(sqlite3.connect(stream)) as db, db:
            db.executemany(
                "INSERT INTO events VALUES(?,?,?,?,?)",
                [(e["seq"], e["session"], e["at"], e["kind"], json.dumps(e["packet"])) for e in events],
            )
        for seconds in (1800, 2100):
            now = shifted(stop, seconds)
            with Shadow(profile, now=now, stream=stream) as worker:
                views = worker.tick(now, final=True)
                self.assertFalse(worker.errors)
                self.assertEqual(len(views), 1)
                v = next(iter(views.values()))
                self.assertEqual(v["performance"]["category"], "supported_conversions", v["issues"])
                self.assertEqual(worker.health["last_sequence"], events[-1]["seq"])
                self.assertEqual(worker.health["supported_conversions"], 1)
                self.assertIsNone(v["performance"]["actual"])
                self.assertEqual(worker.j.db.execute("SELECT count(*) FROM changes").fetchone()[0], 1)
                self.assertFalse((profile / "live" / "executed_trades.csv").exists())

    @skipUnless(os.getenv("EXECUTION_RECOVERY_CASE"), "optional private multi-leg execution")
    def test_native_evidence_without_commentary(self):
        with gzip.open(os.environ["EXECUTION_RECOVERY_CASE"], "rt", encoding="utf8") as f:
            fixture = json.load(f)
        r = fixture["original"]
        v = interpret(r, fixture["through"])
        s = v["support"]
        self.assertEqual(s["conversions"], "supported_conversions", s["issues"])
        self.assertEqual(len(s["personal_orders"]), len(r["forecast"]["best_loop"]["orders"]))
        self.assertEqual(s["wallet"]["delta"], fixture["classic"]["net"])
        self.assertEqual(s["missing_fees"], [1, len(s["personal_orders"])])
        self.assertEqual(
            s["candidate_debits"], sum(leg["fee"] for leg in r["forecast"]["best_loop"]["orders"][1:-1])
        )
        self.assertIsNone(v["totals"])

    @skipUnless(os.getenv("EXECUTION_ROUTE_CASE"), "optional private variant replay")
    def test_mislabeled_and_corrected(self):
        with gzip.open(os.environ["EXECUTION_ROUTE_CASE"], "rt", encoding="utf8") as f:
            fixture = json.load(f)
        r = fixture["original"]
        corrected = dict(
            r,
            evidence=[e for e in r["evidence"] if e["source"] != "order_cards"]
            + fixture["replacement_order_cards"],
        )
        original = interpret(r, fixture["through"])
        self.assertEqual(original["support"]["conversions"], "unresolved")
        updated = interpret(corrected, fixture["through"])
        self.assertEqual(updated["support"]["conversions"], "supported_conversions")
        self.assertFalse(updated["support"]["fee_candidates"])
        self.assertFalse(updated["totals"])
