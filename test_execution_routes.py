"""Synthetic offline route histories. No launches, saved player data or screen access."""
from copy import deepcopy
import csv
import gzip
import json
import os
from unittest import TestCase, skipUnless

import execution_performance as performance
from execution_lifecycle import conflicts, interpret
from execution_replay import _boundaries, reconstruct
from execution_sources import import_wallet, posting_hints
from execution_evidence import Journal
from execution_shadow import Shadow
from test_execution_replay import t, find
import test_execution_shadow as fixtures


def event(report, sec, kind, source, **facts):
    row = dict(id=f"{kind}/{len(report['evidence'])}", at=t(sec), source=source, kind=kind, facts=facts)
    report["evidence"].append(row)
    return row


def choose(report, sec, decision="select"):
    return event(report, sec, "decision", "desk", decision=decision)


def delayed():
    r = fixtures.complete()
    # Only the alert and sizing row precede a long wait.
    r["forecast"].update(timestamp=t(-3600), scan_timestamp=t(-3601))
    find(r, 3, "ledger")["at"] = t(-3601)
    for e in r["evidence"]:
        if e["kind"] == "inventory":
            row = e["facts"]["row"]
            row["BalanceRead"] = json.dumps(dict(json.loads(row["BalanceRead"]), beforeAt=t(-3602)))
    choose(r, -3599)
    return r


def triangle():
    """Variant labels, an omitted flat column and multiple pickups."""
    terms = [
        dict(give=x, take=y, offered=m, requested=n, fee=n * f)
        for x, y, m, n, f in [
            ("A", "B", 3, 6, 2),
            ("B", "Superior A", 9, 3, 5),
            ("Superior A", "A", 3, 5, 4),
        ]
    ]
    r = dict(
        attempt_id="demo",
        forecast=dict(
            session="desk",
            scan_id=9,
            timestamp=t(3),
            scan_timestamp=t(2),
            gold_read=dict(session="run", balance=200),
            best_loop=dict(orders=terms),
        ),
        evidence=[],
        recorder_sessions=True,
    )

    def inventory(sec, a, b):
        audit = dict(
            at=t(sec),
            beforeAt=t(1),
            before={"A": 3, "B": 3},
            warnings=[],
            coverage=dict(panel="currency", views=dict(currency=dict(at=t(sec)))),
            bag={"A": 0, "B": 0, "Superior A": 0},
            stash={"A": a, "B": b, "Superior A": 0},
        )
        return event(
            r,
            sec,
            "inventory",
            "wealth_log",
            baseline_join=False,
            row=dict(A=a, B=b, ScanID=9, Event="Inventory", BalanceRead=json.dumps(audit)),
        )

    inventory(1, 3, 3)
    event(
        r,
        2,
        "ledger",
        "wealth_log",
        baseline_join=True,
        sizing_matches=True,
        row=dict(A=3, B=3, ScanID=9, Event="Scan"),
    )
    choose(r, 4)

    def bag(sec, a=0, b=0, c=0):
        event(
            r,
            sec,
            "context",
            "gold_states",
            session="run",
            start=t(sec),
            stop=t(sec + 0.1),
            focus="foreground",
            panel="exchange",
            bag=dict(counts={"A": a, "B": b, "Superior A": c}),
        )

    balance = 200
    for sec, leg in zip([6, 10, 14], terms):
        balance -= leg["fee"]
        event(
            r,
            sec,
            "gold",
            "wallet",
            segment="run",
            net=-leg["fee"],
            balance=balance,
            previous_utc=t(sec - 0.2),
            context="hideout",
            visibility="visible",
            crossed_areas=[],
        )
        event(
            r,
            sec + 0.3,
            "card",
            "order_cards",
            session="run",
            label="completed",
            buy_badge=leg["requested"],
            sell_badge=0,
            **leg,
        )
    bag(5)
    bag(7, b=4)
    bag(8, b=6)
    bag(10.2)
    bag(11, c=3)
    bag(14.2)
    bag(15, a=5)
    inventory(17, 5, 0)
    r["evidence"].sort(key=lambda x: x["at"])
    return r


class Durable(TestCase):
    def test_silent_selection_and_renewal(self):
        r = delayed()
        early = interpret(r, t(0))
        self.assertEqual(early["status"], "selected")
        self.assertTrue(early["route"]["open"])
        self.assertFalse(early["orders"])
        self.assertEqual(performance.outcome(early), "selected_unposted")
        # A later exact pair cannot revive intent on the strength of amounts alone.
        stale = interpret(r, t(31))
        self.assertEqual(stale["status"], "review")
        self.assertFalse(stale["orders"])
        self.assertTrue(stale["route"]["open"])
        choose(r, 5, "resume")
        fresh = interpret(r, t(31))
        self.assertEqual(fresh["status"], "reconciled", fresh["issues"])
        self.assertEqual(early["route"]["plan_id"], fresh["route"]["plan_id"])
        self.assertFalse(fresh["route"]["watch"])
        self.assertEqual(fresh["orders"][0]["alert_to_post_s"][1], 3606)
        self.assertTrue(posting_hints(r))
        self.assertEqual(fresh["orders"][1]["planned_post_id"], fresh["orders"][0]["planned_post_id"])
        self.assertNotEqual(fresh["orders"][1]["order_id"], fresh["orders"][0]["order_id"])

    def test_delayed_first_post_can_use_stable_editor_or_covered_visit(self):
        r = delayed()
        leg = r["forecast"]["best_loop"]["orders"][0]
        edit = event(
            r, 5.5, "editor", "editor_feed", session="run", ready=True, state="stable", observed=leg
        )
        self.assertFalse(interpret(r, t(30))["orders"])
        edit["facts"]["session"] = "g"
        self.assertEqual(interpret(r, t(30))["status"], "reconciled")
        edit["facts"]["ready"] = False
        event(
            r,
            5.8,
            "context",
            "gold_states",
            session="g",
            panel="exchange",
            focus="foreground",
            start=t(-3599),
            stop=t(5.8),
        )
        self.assertEqual(interpret(r, t(30))["status"], "reconciled")
        event(r, 1, "ledger", "wealth_log", baseline_join=False, row=dict(Event="Scan", ScanID=10))
        self.assertFalse(interpret(r, t(30))["orders"])

    def test_pass_does_not_cancel_posted_order_or_manufacture_relist(self):
        for action in ("pass", "abandon", "skip"):
            r = fixtures.complete()
            choose(r, 5)
            choose(r, 7.1, action)
            v = interpret(r, t(7.5))
            self.assertFalse(v["route"]["open"])
            oid = v["orders"][0]["order_id"]
            self.assertEqual(v["route"]["outstanding"], [oid])
            self.assertEqual(v["orders"][0]["progress"], "partial")
            self.assertTrue(v["route"]["watch"])
            after = interpret(r, t(10))
            self.assertFalse(after["route"]["outstanding"])
            self.assertEqual(after["orders"][0]["withdrawn"], dict(received=13, returned=4))
            self.assertEqual(after["orders"][0]["order_id"], oid)
            later = interpret(r, t(31))
            self.assertEqual(len(later["orders"]), 1)
            self.assertIsNone(later["totals"])

    def test_missing_credit_cannot_erase_confirmed_pickup(self):
        r = fixtures.complete()
        r["evidence"].remove(find(r, 9, "gold"))
        v = interpret(r, t(10))
        self.assertEqual(v["status"], "review")
        self.assertIn("missing collection credit", v["issues"])
        self.assertEqual(v["orders"][0]["progress"], "collected")
        self.assertEqual(v["orders"][0]["returned"], 4)
        self.assertNotIn("net_fee", v["orders"][0])
        self.assertIsNone(v["totals"])

    def test_abandon_before_post(self):
        r = triangle()
        choose(r, 5, "abandon")
        v = interpret(r, t(18))
        self.assertFalse(v["route"]["open"])
        self.assertFalse(v["orders"])
        self.assertFalse(v["route"]["watch"])
        self.assertEqual(performance.outcome(v), "abandoned_unposted")

    def test_collect_after_pass_in_different_session_and_bound_time(self):
        r = fixtures.interrupted()
        choose(r, 5)
        choose(r, 7.2, "pass")
        r["evidence"] = [x for x in r["evidence"] if x["at"] <= t(10)]
        from datetime import datetime, timedelta

        for e in r["evidence"]:
            if e["at"] >= t(8):
                for obj, k in [(e, "at")] + [
                    (e["facts"], k) for k in ("previous_utc", "start", "stop") if k in e["facts"]
                ]:
                    obj[k] = (datetime.fromisoformat(obj[k]) + timedelta(days=1)).isoformat(
                        timespec="microseconds"
                    )
        v = interpret(r, t(86420))
        order = v["orders"][0]
        self.assertEqual(v["route"]["disposition"], "passed")
        self.assertEqual(v["route"]["outstanding"], [])
        self.assertEqual(order["terminal_bounds"], [t(7), t(86408)])
        self.assertEqual(order["progress"], "collected")
        self.assertEqual(order["credit"], 16)
        self.assertIsNone(v["totals"])

    def test_sparse_wallet_and_partial_collection(self):
        r = triangle()
        v = interpret(r, t(7.2))
        o = v["orders"][0]
        self.assertEqual(o["progress"], "awaiting_collection")
        self.assertEqual(o["uncollected"]["received"], 2)
        self.assertNotIn("spent", o)
        v = interpret(r, t(18))
        self.assertEqual(v["status"], "reconciled", v["issues"])
        self.assertEqual(v["totals"]["net"], {"A": 2, "B": -3, "Superior A": 0})
        self.assertEqual(v["totals"]["gross"], 47)
        self.assertEqual(v["bounds"]["sparse_paired_zeros"], ["Superior A"])
        self.assertEqual(len(v["orders"][0]["pickups"]), 2)
        self.assertEqual(v["route"]["disposition"], "completed")
        for when in (1, 17):
            for field in ("bag", "stash", "coverage"):
                damaged = deepcopy(r)
                row = find(damaged, when, "inventory")["facts"]["row"]
                audit = json.loads(row["BalanceRead"])
                if field == "coverage":
                    audit[field]["deferred"] = ["Superior A"]
                else:
                    del audit[field]["Superior A"]
                row["BalanceRead"] = json.dumps(audit)
                self.assertIsNone(interpret(damaged, t(18))["totals"])
        r["evidence"].remove(find(r, 1, "inventory"))
        self.assertIn("missing prior audit", reconstruct(r)["issues"][0])

    def test_variant_confusion_and_mixed_debit_are_not_receipts(self):
        r = triangle()
        for e in r["evidence"]:
            if e["kind"] == "card":
                f = e["facts"]
                for field in ("give", "take"):
                    if f[field] == "Superior A":
                        f[field] = "A"
        r["evidence"] = [e for e in r["evidence"] if e["kind"] != "gold"]
        event(r, 14, "gold", "wallet", segment="run", net=-47, visibility="interrupted", context="map")
        v = interpret(r, t(18))
        self.assertEqual(v["status"], "review")
        self.assertEqual(len(v["unassigned_cards"]), 3)
        self.assertFalse(v["orders"])
        self.assertIsNone(v["totals"])
        self.assertTrue(v["route"]["watch"])
        r["evidence"] = [e for e in triangle()["evidence"] if e["kind"] != "gold"]
        v = interpret(r, t(18))
        self.assertEqual([x["possible_legs"] for x in v["unassigned_cards"]], [[1], [2], [3]])
        self.assertFalse(v["orders"])

    def test_delivery_and_overlap(self):
        r = triangle()
        v = interpret(r, t(20))
        r["evidence"] += deepcopy(r["evidence"])
        self.assertEqual(v, interpret(r, t(20)))
        second = interpret(dict(r, attempt_id="other"), t(20))
        both = {v["attempt_id"]: v, "other": second}
        self.assertEqual(len(conflicts(both)), 2)
        for view in both.values():
            self.assertEqual(view["confidence"], "conflict")
            self.assertTrue(view["route"]["open"])
            self.assertIsNone(view["totals"])
        r["evidence"][-1]["facts"]["row"]["A"] = 6
        self.assertEqual(interpret(r, t(20))["confidence"], "conflict")

    def test_no_manufactured_pickup_during_map_gap(self):
        r = triangle()
        find(r, 7, "context")["facts"]["session"] = "next"
        v = interpret(r, t(18))
        self.assertIsNone(v["totals"])
        self.assertTrue(v["bag_gaps"])
        self.assertFalse(v["orders"][0]["pickups"])
        self.assertIn(v["orders"][0]["order_id"], v["route"]["outstanding"])

    def test_native_identity_and_reused_terms(self):
        r = fixtures.complete()
        find(r, 6, "card")["facts"]["native_id"] = "alpha"
        find(r, 8, "card")["facts"]["native_id"] = "beta"
        v = interpret(r, t(8))
        self.assertEqual(v["status"], "review")
        self.assertEqual(v["orders"][0]["progress"], "partial")
        self.assertIsNone(v["orders"][0]["first_terminal"])
        self.assertIsNone(v["totals"])


class Restore(TestCase):
    setUp = fixtures.PrivateSession.setUp
    packets = fixtures.PrivateSession.packets
    worker = fixtures.PrivateSession.worker

    def test_catalog_expansion_preserves_absent_column(self):
        r = triangle()
        csvfile = self.live / "sizing.csv"
        with Journal(":memory:") as j:
            aid = j.start("test", r["forecast"])

            def ingest(extra):
                fields = ["Timestamp", "ScanID", "Event", "BalanceRead", "A", "B", *extra]
                with csvfile.open("w", newline="") as f:
                    writer = csv.DictWriter(f, fields)
                    writer.writeheader()
                    for row in r["evidence"]:
                        if row["source"] == "wealth_log":
                            writer.writerow(dict(row["facts"]["row"], Timestamp=row["at"], **extra))
                import_wallet(j, aid, csvfile, t(18))

            ingest({})
            before = j.db.execute("select body from readings order by id").fetchall()
            ingest({"Superior A": 0})
            self.assertEqual(before, j.db.execute("select body from readings order by id").fetchall())
            with self.assertRaises(ValueError):
                ingest({"Superior A": 1})

    def test_selection_keeps_cursor_live_after_overnight_idle(self):
        self.choice(4.5, "select")
        # No screens, fees or wallets after selection until the following day.
        from datetime import datetime
        import sqlite3
        from contextlib import closing

        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute(
                "UPDATE wallet SET observed_utc=?,previous_utc=? WHERE net=-42", (t(86406), t(86405.7))
            )
            db.execute("DELETE FROM wallet WHERE net!=-42")
            db.execute("DELETE FROM gold_states")
            start = datetime.fromisoformat(t(86405)).timestamp()
            db.execute(
                "INSERT INTO gold_states VALUES(?,?,?,?,?,?,?,?,?)",
                ("g", start, start + 0.4, "foreground", "visible", "home", "home", "exchange", None),
            )
        (self.live / "wealth_log.csv").write_text(
            "Timestamp,ScanID,Event,A,B\n" + t(3) + ",1,Scan,10,0\n"
        )
        with self.worker() as s:
            aid = next(iter(s.tick(t(5))))
            s.tick(t(2000))
            self.assertEqual(s.tick(t(86400), final=True)[aid]["status"], "selected")
        self.choice(86404, "resume", "back")
        card = find(self.report, 6, "card")
        card["at"] = t(86406)
        self.packets(86405, 86407)
        with Shadow(self.profile, now=t(86402), stream=self.spool) as s:
            view = s.tick(t(86407))[aid]
            self.assertEqual(view["status"], "listed", (view["issues"], s.errors))
            self.assertEqual(len(view["route"]["decisions"]), 2)
            self.assertEqual(len(view["route"]["outstanding"]), 1)

    def choice(self, when, action, identifier="chosen", **extra):
        path = self.plans / "desk-1.intent"
        path.mkdir(exist_ok=True)
        item = dict(
            id=identifier, version=1, session="desk", scan_id=1, alert=t(4), at=t(when), decision=action
        )
        (path / f"{identifier}.json").write_text(json.dumps({**item, **extra}))

    def test_restart_before_and_after_post_and_repeated_delivery(self):
        self.choice(4.5, "select")
        with self.worker() as s:
            first = s.tick(t(5), final=True)
            aid = next(iter(first))
            self.assertEqual(first[aid]["status"], "selected", s.errors)
        self.packets(0, 7)
        self.packets(0, 7)
        with Shadow(self.profile, now=t(5.5), stream=self.spool) as s:
            v = s.tick(t(7), final=True)[aid]
            self.assertEqual(len(v["route"]["decisions"]), 1, s.errors)
            self.assertEqual(len(v["orders"][0]["partials"]), 1)
            self.assertEqual(v["route"]["plan_id"], first[aid]["route"]["plan_id"])
            oid = v["orders"][0]["order_id"]
        self.choice(7.2, "pass", "stop")
        self.packets(7, 10)
        with Shadow(self.profile, now=t(8), stream=self.spool) as s:
            result = s.tick(t(10), final=True)[aid]
            self.assertEqual(result["route"]["disposition"], "passed", s.errors)
            self.assertEqual(result["orders"][0]["order_id"], oid)
            self.assertEqual(result["orders"][0]["progress"], "collected")
            self.assertEqual(result["observed_credits"], 16)
            self.assertEqual(s.j.db.execute("select count(*) from claims").fetchone()[0], 0)
        self.assertEqual(
            self.original,
            [p.read_bytes() for p in (self.source, self.ledger, self.live / "wealth_log.csv")],
        )

    def test_older_than_installation_restored_and_legacy_hidden_row_migrates(self):
        # Earlier plan and old projection, restored with no foreground input.
        self.choice(4.5, "select")
        self.packets(0, 7)
        with Shadow(self.profile, now=t(86400), stream=self.spool) as s:
            first = s.tick(t(86400), final=True)
            aid = next(iter(first))
            view = first[aid]
            self.assertEqual(view["route"]["disposition"], "selected")
            self.assertEqual(view["orders"][0]["progress"], "partial")
            view.pop("route")
            view.update(orders=[], status="no_verified_post")
            with s.j.db:
                s.j.db.execute("UPDATE latest SET result=? WHERE attempt=?", (json.dumps(view), aid))
        self.packets(7, 24)
        with Shadow(self.profile, now=t(172800), stream=self.spool) as s:
            view = s.tick(t(172800), final=True)[aid]
            self.assertEqual(view["status"], "reconciled", view["issues"])
            self.assertFalse(view["route"]["watch"])

    def test_wrong_alert_and_changed_event_do_not_overwrite_selection(self):
        self.choice(4.5, "select")
        with self.worker() as s:
            aid = next(iter(s.tick(t(5))))
            self.choice(4.5, "pass", alert=t(3))
            self.assertEqual(s.tick(t(5.1))[aid]["status"], "review")
            self.assertTrue(s.errors)
            self.choice(4.5, "pass")
            self.assertEqual(s.tick(t(5.2))[aid]["route"]["disposition"], "selected")
            self.assertTrue(s.errors)
            self.packets(0, 25)
            result = s.tick(t(25))[aid]
            self.assertEqual(result["confidence"], "conflict")
            self.assertIsNone(result["totals"])
            self.assertIsNone(result["performance"]["actual"])
            self.assertTrue(result["route"]["open"])


@skipUnless(os.environ.get("EXECUTION_ROUTE_CASE"), "Optional private paired variant fixture")
class VariantEvidence(TestCase):
    def test_original_and_independent_card_replay_without_fees(self):
        with gzip.open(os.environ["EXECUTION_ROUTE_CASE"], "rt", encoding="utf-8") as f:
            fixture = json.load(f)
        r = fixture["original"]
        expected = fixture["expected"]
        corrected = dict(
            r,
            evidence=[e for e in r["evidence"] if e["source"] != "order_cards"]
            + fixture["replacement_order_cards"],
        )
        for sample in (r, corrected):
            v = interpret(sample, fixture["through"])
            self.assertEqual(_boundaries(sample, set(expected["wallet"]))["delta"], expected["wallet"])
            self.assertEqual(v["status"], "review", v["issues"])
            self.assertFalse(v["orders"])
            self.assertIsNone(v["totals"])
            self.assertTrue(v["unassigned_cards"])
            self.assertEqual(v["unassigned_wallet"]["delta"], expected["wallet"])
        self.assertEqual(len(v["unassigned_cards"]), expected["corrected_card_groups"])
        self.assertTrue(all(len(group["possible_legs"]) == 1 for group in v["unassigned_cards"]))
