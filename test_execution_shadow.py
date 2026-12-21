"""Synthetic, isolated recorder and launcher fixtures. No local profiles or desktop input."""
import csv
from contextlib import closing
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import patch

from execution_lifecycle import interpret, conflicts
from execution_replay import verify_case
from execution_shadow import Shadow, Supervisor, folder
from test_execution_replay import t, example, find
from trade_log import wallet_id


def complete():
    r = example()
    find(r, 12, "card")["facts"].update(buy_badge=7, sell_badge=1)
    for e in r["evidence"]:
        if e["kind"] == "card":
            e["facts"]["session"] = "g"
    return r


def interrupted():
    r = complete()
    r["recorder_sessions"] = True
    for e in r["evidence"]:
        if e["at"] >= t(8):
            if e["kind"] in ("card", "context"):
                e["facts"]["session"] = "returned"
            if e["kind"] == "gold":
                e["facts"]["segment"] = "returned"
    r["evidence"] += [
        dict(id="off", kind="gap", at=t(7.5), source="exchange_spool", facts=dict(reason="away")),
        dict(
            id="map",
            kind="gold",
            at=t(7.6),
            source="wallet",
            facts=dict(context="map", net=715, segment="g"),
        ),
        dict(
            id="newbag",
            kind="context",
            at=t(8.5),
            source="gold_states",
            facts=dict(
                session="returned",
                start=t(8.25),
                stop=t(8.5),
                panel="exchange",
                focus="foreground",
                bag={"counts": {}},
            ),
        ),
    ]
    return r


class LifecycleTests(TestCase):
    def test_evidence_prefix_and_times(self):
        r = complete()
        stages = [
            (5, "awaiting_post"),
            (6, "listed"),
            (7, "partial"),
            (8, "awaiting_collection"),
            (10, "recovery"),
            (14, "recovery"),
            (17, "cancelled"),
            (22, "awaiting_wallet"),
            (23, "reconciled"),
            (31, "reconciled"),
        ]
        for at, status in stages:
            with self.subTest(at=at):
                v = interpret(r, t(at))
                self.assertEqual(v["status"], status, v["issues"])
                if at < 23:
                    self.assertIsNone(v["totals"])
        self.assertEqual(v["totals"]["net"], {"A": 2, "B": 2})
        first, second, cancelled, replacement = v["orders"]
        self.assertEqual(first["market_wait_s"], [1, 2.3])
        self.assertEqual(first["collection_delay_s"], [0, 3])
        self.assertEqual(first["first_pickup_bounds"], [t(7), t(10)])
        self.assertEqual(second["recovery_to_post_s"], [0.7, 1])
        self.assertEqual(second["relisted_from"], first["order_id"])
        self.assertEqual(replacement["replaces"], cancelled["order_id"])
        self.assertEqual(cancelled["fee_evidence"], "cancelled_no_credit_seen")
        self.assertTrue(v["requires_review"])
        self.assertGreater(first["fill_rate"], first["posted_rate"])

    def test_long_absence_is_an_interval(self):
        r = complete()
        for e in r["evidence"]:
            if e["at"] >= t(8) and e["kind"] == "card":
                e["at"] = t(86408)
        r["evidence"] = [e for e in r["evidence"] if e["at"] < t(8)] + [
            dict(find(complete(), 8, "card"), at=t(86408))
        ]
        before = interpret(r, t(80000))
        after = interpret(r, t(86410))
        self.assertEqual(before["status"], "partial")
        self.assertEqual(before["orders"][0]["market_wait_s"], [1, None])
        order = after["orders"][0]
        self.assertEqual(order["order_id"], before["orders"][0]["order_id"])
        self.assertEqual(order["market_wait_s"], [1, 86402.3])
        self.assertIsNone(order["collection_delay_s"])
        self.assertIsNone(after["totals"])

    def test_interrupted_corroboration_excludes_map_loot_and_later_scan(self):
        r = interrupted()
        ledger = deepcopy(find(r, 3, "ledger"))
        ledger.update(id="later", at=t(15))
        ledger["facts"]["baseline_join"] = False
        ledger["facts"]["row"]["ScanID"] = 2
        r["evidence"].append(ledger)
        find(r, 23, "inventory")["facts"]["row"].update(Loot=1000, ScanID=2)
        v = interpret(r, t(31))
        self.assertEqual(v["status"], "route_observed", v["issues"])
        self.assertEqual(
            v["exchange_only"], dict(net={"A": 2, "B": 2}, gross=102, credits=20, net_gold=82)
        )
        self.assertIn("map", v["excluded_gold_ids"])
        self.assertIsNone(v["totals"])
        find(r, 23, "inventory")["facts"]["row"]["A"] = 25
        self.assertNotIn("exchange_only", interpret(r, t(31)))

    def test_charge_and_first_card_must_share_producer_identity(self):
        r = complete()
        r["recorder_sessions"] = True
        self.assertEqual(interpret(r, t(31))["status"], "reconciled")
        find(r, 6, "card")["facts"]["session"] = "other"
        v = interpret(r, t(31))
        self.assertEqual(v["status"], "review")
        self.assertIsNone(v["totals"])
        self.assertIn("card and transaction recorder sessions disagree", v["issues"])

    def test_ambiguous_and_missing_evidence(self):
        for k in ("prior", "gap", "duplicate", "late_charge", "merchant", "craft", "wrong_session"):
            with self.subTest(k=k):
                r = interrupted()
                if k == "prior":
                    r["evidence"].append(dict(find(r, 6, "card"), id="prior", at=t(3.5)))
                if k == "gap":
                    find(r, 7.5, "gap")["facts"]["reason"] = "expired"
                if k == "duplicate":
                    r["evidence"].append(dict(find(r, 7, "card"), id="second"))
                if k == "late_charge":
                    find(r, 6, "gold")["at"] = t(360)
                if k == "merchant":
                    find(r, 7.6, "gold")["facts"]["context"] = "hideout"
                if k == "craft":
                    find(r, 10, "context")["facts"]["panel"] = "stash"
                if k == "wrong_session":
                    find(r, 12, "card")["facts"]["session"] = "different"
                v = interpret(r, t(400))
                self.assertIsNone(v["totals"])
                self.assertNotIn("exchange_only", v)

    def test_interim_wallet_must_match_posted_and_collected_capital(self):
        r = interrupted()
        row = deepcopy(find(r, 23, "inventory"))
        row.update(id="interim", at=t(7.75))
        row["facts"]["row"].update(
            A=0,
            B=0,
            BalanceRead=json.dumps(
                dict(
                    at=t(7.75),
                    beforeAt=t(1),
                    before={"A": 10},
                    bag={"A": 0, "B": 0},
                    stash={"A": 0, "B": 0},
                )
            ),
        )
        closing = find(r, 23, "inventory")["facts"]["row"]
        closing["BalanceRead"] = json.dumps(
            dict(json.loads(closing["BalanceRead"]), before={}, beforeAt=t(7.75))
        )
        r["evidence"].append(row)
        v = interpret(r, t(31))
        self.assertEqual(v["status"], "route_observed", v["issues"])
        self.assertEqual(v["bounds"]["interim_ids"], ["interim"])
        self.assertEqual(v["exchange_only"]["net"], {"A": 2, "B": 2})
        row["facts"]["row"]["B"] = 1
        audit = json.loads(row["facts"]["row"]["BalanceRead"])
        audit["stash"]["B"] = 1
        row["facts"]["row"]["BalanceRead"] = json.dumps(audit)
        self.assertNotIn("exchange_only", interpret(r, t(31)))

    def test_disappearance_skip_and_nonexecution(self):
        r = complete()
        r["evidence"] = [e for e in r["evidence"] if e["at"] < t(8)]
        r["evidence"].append(
            dict(
                id="empty",
                at=t(10),
                kind="panel",
                source="order_cards",
                facts=dict(cards=[], empty_counter=True),
            )
        )
        self.assertEqual(interpret(r, t(50000))["status"], "partial")
        r["evidence"] = []
        self.assertEqual(interpret(r, t(50000))["status"], "no_verified_post")
        r["evidence"] = [
            dict(id="skip", at=t(5), kind="decision", source="desk", facts=dict(decision="skip"))
        ]
        self.assertEqual(interpret(r, t(6))["status"], "skipped")

    def test_collision_revokes_both_views(self):
        a = interpret(complete(), t(30))
        b = interpret(interrupted(), t(30))
        conflicts({"one": a, "two": b})
        for v in (a, b):
            self.assertEqual(v["confidence"], "conflict")
            self.assertIsNone(v["totals"])
            self.assertNotIn("exchange_only", v)

    def test_partial_manual_cancellation_requires_both_badges(self):
        r = complete()
        find(r, 8, "card")["facts"]["label"] = "cancelled"
        r["evidence"] = [e for e in r["evidence"] if not (e["kind"] == "gold" and e["at"] == t(9))]
        for e in r["evidence"]:
            if e["kind"] == "gold" and e["at"] > t(9):
                e["facts"]["balance"] -= 16
        v = interpret(r, t(30))
        self.assertEqual(v["status"], "reconciled", v["issues"])
        self.assertEqual(v["orders"][0]["received"], 13)
        self.assertEqual(v["orders"][0]["credit"], 0)
        find(r, 8, "card")["facts"]["sell_badge"] = None
        self.assertIsNone(interpret(r, t(30))["totals"])

    def test_actual_credit_not_presumed_for_a_cancelled_order(self):
        r = complete()
        for e in r["evidence"]:
            if e["kind"] == "gold" and e["at"] >= t(18):
                e["facts"]["balance"] += 9
        credit = deepcopy(find(r, 18, "gold"))
        credit.update(id="refund", at=t(17.5))
        credit["facts"].update(
            net=9, previous_utc=t(17), balance=find(r, 15, "gold")["facts"]["balance"] + 9
        )
        r["evidence"].append(credit)
        self.assertIsNone(interpret(r, t(30))["totals"])
        credit.update(at=t(20))
        credit["facts"].update(previous_utc=t(19.5), balance=find(r, 18, "gold")["facts"]["balance"])
        find(r, 18, "gold")["facts"]["balance"] -= 9
        v = interpret(r, t(30))
        self.assertEqual(v["totals"]["net_gold"], 73)
        self.assertEqual(v["orders"][2]["fee_evidence"], "cancellation_credit_at_pickup")

    def test_cancelled_last_post_with_matching_wallet_is_not_a_closed_route(self):
        r = complete()
        r["evidence"] = [e for e in r["evidence"] if e["at"] < t(18) or e["kind"] == "inventory"]
        returned = deepcopy(find(r, 16, "context"))
        returned.update(id="return", at=t(18))
        returned["facts"].update(start=t(18), stop=t(18.25), bag=dict(counts={"A": 1, "B": 20}))
        r["evidence"].append(returned)
        close = find(r, 23, "inventory")["facts"]["row"]
        close.update(
            A=1,
            B=20,
            BalanceRead=json.dumps(dict(json.loads(close["BalanceRead"]), stash={"A": 1, "B": 20})),
        )
        v = interpret(r, t(25))
        self.assertEqual(v["status"], "cancelled", v["issues"])
        self.assertEqual(v["orders"][-1]["returned"], 17)
        self.assertIsNone(v["totals"])
        self.assertNotIn("exchange_only", v)

    def test_later_conflict_preserves_prior_sightings(self):
        r = complete()
        r["evidence"].remove(find(r, 8, "card"))
        result = interpret(r, t(31))
        self.assertEqual(result["status"], "review")
        self.assertEqual(result["orders"][0]["last_observed_fill"]["received"], 3)
        self.assertIsNone(result["totals"])


class PrivateSession(TestCase):
    def setUp(self):
        self.profile = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.live = self.profile / "live"
        self.plans = self.live / "plans"
        self.plans.mkdir(parents=True)
        self.source = self.profile / "observations.sqlite3"
        self.spool = self.profile / "feed.sqlite3"
        self.feed = self.enterContext(closing(sqlite3.connect(self.spool)))
        self.feed.execute(
            "CREATE TABLE events(seq INTEGER PRIMARY KEY,session TEXT,at TEXT,kind TEXT,body TEXT)"
        )
        r = complete()
        self.report = r
        self.plan = r["forecast"]
        self.plan.update(profitable=True, sizing_wallet_id=wallet_id({"A": 10}))
        self.plan_path = self.plans / "desk-1.result.json"
        self.plan_path.write_text(json.dumps(self.plan))
        with closing(sqlite3.connect(self.source)) as db, db:
            db.executescript(
                """
            CREATE TABLE wallet(id TEXT,segment TEXT,observed_utc TEXT,previous_utc TEXT,net INT,
              balance INT,context TEXT,visibility TEXT,crossed_areas TEXT);
            CREATE TABLE currency_checks(confirmed_utc TEXT);
            CREATE TABLE gold_states(session TEXT,start REAL,stop REAL,focus TEXT,wallet_state TEXT,
              area TEXT,scene TEXT,panel TEXT,bag TEXT);
            """
            )
            with (self.live / "wealth_log.csv").open("w", newline="") as f:
                w = csv.DictWriter(f, ["Timestamp", "ScanID", "Event", "BalanceRead", "A", "B"])
                w.writeheader()
                from datetime import datetime

                for e in r["evidence"]:
                    facts = e["facts"]
                    if e["source"] == "wealth_log":
                        w.writerow(dict(facts["row"], Timestamp=e["at"]))
                    if e["kind"] == "gold":
                        db.execute(
                            "INSERT INTO wallet VALUES(?,?,?,?,?,?,?,?,?)",
                            (
                                e["id"],
                                "g",
                                e["at"],
                                facts["previous_utc"],
                                facts["net"],
                                facts["balance"],
                                "hideout",
                                "visible",
                                "[]",
                            ),
                        )
                    if e["kind"] == "context":
                        db.execute(
                            "INSERT INTO gold_states VALUES(?,?,?,?,?,?,?,?,?)",
                            (
                                "g",
                                datetime.fromisoformat(facts["start"]).timestamp(),
                                datetime.fromisoformat(facts["stop"]).timestamp(),
                                "foreground",
                                "visible",
                                "home",
                                "home",
                                "exchange",
                                json.dumps(facts["bag"]),
                            ),
                        )
        self.ledger = self.live / "executed_trades.csv"
        self.ledger.write_bytes(b"existing private data")
        self.original = [
            p.read_bytes() for p in (self.source, self.ledger, self.live / "wealth_log.csv")
        ]

    def packets(self, lo, hi):
        for e in self.report["evidence"]:
            if e["kind"] == "card" and t(lo) < e["at"] <= t(hi):
                card = dict(e["facts"], layout="inventory", frame_digest=e["id"])
                packet = dict(
                    schema="order-card/1",
                    layout="inventory",
                    at=e["at"],
                    digest=e["id"],
                    session="g",
                    cards=[card],
                    gaps=[],
                )
                self.feed.execute(
                    "INSERT INTO events(session,at,kind,body) VALUES(?,?,?,?)",
                    ("g", e["at"], "panel", json.dumps(packet)),
                )
        self.feed.commit()

    def worker(self):
        return Shadow(self.profile, now=t(4), stream=self.spool)

    def test_reopen_drain_and_read_only_sources(self):
        self.packets(0, 7)
        with self.worker() as s:
            first = s.tick(t(7), final=True)
            aid = next(iter(first))
            self.assertEqual(first[aid]["status"], "partial", s.errors)
        self.packets(7, 25)
        with self.worker() as s:
            result = s.tick(t(25))[aid]
            self.assertEqual(result["status"], "reconciled", (result, s.errors))
            self.assertEqual(result["orders"][0]["order_id"], first[aid]["orders"][0]["order_id"])
            self.assertEqual(s.j.db.execute("SELECT COUNT(*) FROM claims").fetchone()[0], 0)

            def counts():
                return s.j.db.execute("SELECT COUNT(*) FROM readings").fetchone()[0]

            count = counts()
            self.assertEqual(s.tick(t(25))[aid], result)
            self.assertEqual(counts(), count)
            self.assertEqual(s.health["last_sequence"], 8)
            self.assertTrue((s.root / "Journal.md").exists())
            self.assertEqual(len(s.j.export(aid)["attributions"]), 0)
        self.assertEqual(
            self.original,
            [p.read_bytes() for p in (self.source, self.ledger, self.live / "wealth_log.csv")],
        )

    def test_commit_before_cursor_and_pending_producer(self):
        self.packets(0, 7)
        self.feed.execute("INSERT INTO events(session,at,kind) VALUES('g',?,'panel')", (t(8),))
        self.feed.commit()
        with self.worker() as s:
            with patch("execution_shadow.import_panel", side_effect=RuntimeError("interrupted")):
                s.tick(t(9))
                self.assertTrue(s.errors)
                self.assertIsNone(s.j.db.execute("SELECT cursor FROM consumer").fetchone()[0])
        with self.worker() as s:
            view = next(iter(s.tick(t(9)).values()))
            self.assertEqual(view["status"], "partial")
            self.assertEqual(s.health["last_sequence"], 2)
            self.feed.execute(
                "UPDATE events SET kind='gap',body=? WHERE seq=3",
                (json.dumps(dict(start=t(7), stop=t(8), reason="away")),),
            )
            self.feed.commit()
            s.tick(t(10))
            self.assertEqual(s.health["last_sequence"], 3)
            self.assertTrue(
                any(r["source"] == "exchange_spool" for r in s.j.export(view["attempt_id"])["evidence"])
            )

    def test_no_preview_and_no_required_manual_click(self):
        self.plan_path.write_text(json.dumps(dict(self.plan, profitable=False)))
        with self.worker() as s:
            self.packets(0, 7)
            self.assertEqual(s.tick(t(7)), {})
            self.plan_path.write_text(json.dumps(self.plan))
            s.seen.clear()
            result = next(iter(s.tick(t(8)).values()))
            self.assertEqual(result["status"], "partial")

    def test_panel_gap_and_partial_field_are_not_the_same(self):
        self.packets(0, 7)
        row = json.loads(self.feed.execute("SELECT body FROM events WHERE seq=2").fetchone()[0])
        row["gaps"] = [{"reason": "away"}, {"reason": "partial_card"}]
        self.feed.execute("UPDATE events SET body=? WHERE seq=2", (json.dumps(row),))
        self.feed.commit()
        with self.worker() as s:
            v = next(iter(s.tick(t(8)).values()))
            self.assertEqual(v["status"], "partial")
            self.assertEqual(v["gap_reasons"], {"away": 1})
            self.assertEqual(v["partial_card_readings"], 1)

    def test_expired_sequence_is_not_silently_reconciled(self):
        self.packets(0, 25)
        self.feed.execute("DELETE FROM events WHERE seq=2")
        self.feed.commit()
        with self.worker() as s:
            v = next(iter(s.tick(t(25)).values()))
            self.assertEqual(v["status"], "review", v)
            self.assertIsNone(v["totals"])

    def test_graceful_launcher_shutdown(self):
        self.plan_path.unlink()
        with patch("order_cards.archive.spool_path", return_value=self.spool):
            runner = Supervisor(self.profile)
            runner.close()
        self.assertFalse(runner.worker.is_alive())
        self.assertTrue(json.loads((folder(self.profile) / "health.json").read_bytes())["stopped"])


@skipUnless(os.getenv("EXECUTION_REPLAY_CASE"), "optional historical evidence")
class PrivateCase(TestCase):
    def test_closed_and_intermediate_phases(self):
        path = Path(os.environ["EXECUTION_REPLAY_CASE"])
        truth = verify_case(path)
        r = json.loads((path.parent / "raw-report.json").read_bytes())
        orders = truth["orders"]
        checkpoints = [o["first_terminal"] for o in orders]
        for i, at in enumerate(checkpoints):
            view = interpret(r, max(orders[i]["charge_bounds"][1], at))
            self.assertEqual(len(view["orders"]), i + 1, view["issues"])
            self.assertEqual(view["orders"][-1]["order_id"], orders[i]["order_id"])
            self.assertIsNone(view["totals"])
        final = interpret(r, max(x["at"] for x in r["evidence"]))
        self.assertEqual(final["totals"], truth["totals"])
        self.assertEqual(final["bounds"]["end"], truth["bounds"]["end"])
