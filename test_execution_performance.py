"""Isolated measurement, ingestion and restore checks. No live profile or share needed."""
from contextlib import closing
from copy import deepcopy
from datetime import datetime
from fractions import Fraction
import json
import os
from pathlib import Path
import sqlite3
from unittest import TestCase, skipUnless
from unittest.mock import patch

import execution_inputs as inputs
import execution_performance as model
from execution_archive import backup, cache_books, restore_check
from execution_lifecycle import interpret
import test_execution_shadow as fixtures
from test_execution_replay import find, t
from test_order_editor import view as editor_view
from order_cards.editor_feed import path_for


def evaluate(r, seconds=31):
    r["forecast"]["rates"] = {"A": 1, "B": 0.25}
    view = interpret(r, t(seconds))
    prediction = model.decision(r["forecast"])
    rows = [e for e in r["evidence"] if e["at"] <= t(seconds)]
    p = model.summarize(view, prediction, model.observations(view, rows, prediction))
    view["performance"] = p
    return view


class Measurement(TestCase):
    def test_variance_and_extra_costs(self):
        v = evaluate(fixtures.complete())
        p = v["performance"]
        self.assertEqual(p["category"], "settled")
        self.assertEqual(p["decision"]["required"], {"A": 10})
        self.assertEqual(p["decision"]["portfolio_div"], 1.25)
        self.assertEqual(p["actual"]["marked_div"], 2.5)
        self.assertAlmostEqual(p["actual"]["div_per_million"], 2.5e6 / 82)
        self.assertEqual(p["actual"]["net_gold_change"], 7)
        self.assertEqual(p["actual"]["observed_draw"]["outside_units"], {"A": 10, "B": 15})
        self.assertEqual(p["effort"]["extra_posts"], 2)
        self.assertEqual(p["effort"]["cancelled_gross"], 9)
        self.assertEqual(p["effort"]["relist_gross"], 18)
        self.assertIsNone(p["effort"]["active_seconds"])
        self.assertGreater(p["effort"]["context_s"]["exchange_visible"], 0)
        self.assertEqual(p["commitments"][0]["first_fill_seen"], t(7))
        self.assertEqual(p["commitments"][0]["available_again"], [t(5.7), t(10)])
        for item in p["actual"]["allocation"]:
            self.assertEqual(
                item["received_change"],
                sum(Fraction(item[k]) for k in ("fill_vs_post", "post_vs_forecast", "volume_effect")),
            )
        self.assertTrue(model.receipt(v)["requires_review"])

    def test_negative_and_unknown_are_distinct(self):
        v = evaluate(fixtures.complete())
        forecast = v["performance"]["decision"]
        totals = dict(v["totals"], net={"A": -3, "B": 1})
        negative = model.economics(forecast, v["orders"], totals)
        self.assertLess(negative["marked_div"], 0)
        self.assertLess(negative["variance_div"], 0)
        self.assertIsNone(model.economics(dict(forecast, rates={}), v["orders"], totals)["marked_div"])
        self.assertIsNone(model.per_million(2, 0))
        self.assertIsNone(model.mark({"A": 1}, {"A": float("nan")}))
        self.assertEqual(model.mark({"A": 0}, {}), 0)

    def test_unassigned_changed_terms_are_not_a_decline_or_settlement(self):
        r = fixtures.complete()
        find(r, 6, "card")["facts"].update(offered=5)
        r["evidence"].append(
            dict(at=t(5), id="skip", source="desk", kind="decision", facts=dict(decision="skip"))
        )
        v = evaluate(r, 6)
        self.assertEqual(v["performance"]["category"], "ambiguous_post")
        self.assertIsNone(v["performance"]["actual"])
        with self.assertRaises(ValueError):
            model.receipt(v)

    def test_decline_unresolved_abandoned_and_interrupted(self):
        r = fixtures.complete()
        r["evidence"].append(
            dict(at=t(5), id="skip", source="desk", kind="decision", facts=dict(decision="skip"))
        )
        self.assertEqual(evaluate(r, 5)["performance"]["category"], "declined")
        self.assertEqual(
            evaluate(fixtures.complete(), 5)["performance"]["category"], "no_verified_attempt"
        )
        r = fixtures.complete()
        self.assertEqual(evaluate(r, 7)["performance"]["category"], "attempt_unresolved")
        r["evidence"].append(
            dict(at=t(7), id="ab", source="desk", kind="decision", facts=dict(decision="abandon"))
        )
        self.assertEqual(evaluate(r, 7)["performance"]["category"], "abandoned")
        v = evaluate(fixtures.interrupted())
        self.assertIsNone(v["performance"]["actual"])
        self.assertIsNotNone(v["performance"]["interrupted"])
        with self.assertRaises(ValueError):
            model.receipt(v)

    def test_cohort_keeps_denominator_and_overlapping_opportunities(self):
        v = evaluate(fixtures.complete())
        b = deepcopy(v)
        b.update(attempt_id="b", alert_utc=t(8))
        b["performance"]["actual"].update(marked_div=-1, net_gold=200)
        c = evaluate(fixtures.complete(), 7)
        c.update(attempt_id="c", alert_utc=t(99))
        cohort = model.cohort(dict(a=v, b=b, c=c))
        self.assertEqual(cohort["counts"], dict(settled=2, attempt_unresolved=1))
        self.assertAlmostEqual(cohort["settled_div_per_million"], 1.5e6 / 282)
        self.assertEqual([o["later"] for o in cohort["opportunities"][0]["overlaps"]], ["b"])
        self.assertEqual(cohort["opportunities"][0]["overlaps"][0]["required_same_asset"], 10)
        self.assertIsNone(cohort["opportunities"][2]["net_gold"])

    @skipUnless(os.getenv("EXECUTION_REPLAY_CASE"), "private historical cohort")
    def test_historical_price_and_recovery_math(self):
        path = Path(os.environ["EXECUTION_REPLAY_CASE"]).parent
        r = json.loads((path / "raw-report.json").read_bytes())
        v = interpret(r, max(x["at"] for x in r["evidence"]))
        pred = model.decision(r["forecast"], books=[x for x in r["evidence"] if x["kind"] == "book"])
        p = model.summarize(v, pred, model.observations(v, r["evidence"], pred))
        self.assertGreater(p["actual"]["variance_div"], 0)
        self.assertGreater(p["actual"]["net_gold_change"], 0)
        self.assertGreater(p["actual"]["efficiency_change"], 0)
        self.assertGreater(p["effort"]["extra_posts"], 0)
        self.assertGreater(p["effort"]["relist_credits_seen"], 0)
        self.assertIsNone(p["effort"]["active_seconds"])
        self.assertGreater(max(o["collection_delay_s"][0] for o in v["orders"]), 600)
        self.assertGreater(max(o["market_wait_s"][0] for o in v["orders"]), 1200)


class Bridge(TestCase):
    def setUp(self):
        f = self.f = fixtures.PrivateSession()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.root = f.profile
        self.local = self.root / "sync"
        self.remote = self.root / "test-share"

    def test_frozen_choices_and_market_orientation(self):
        f = self.f
        f.plan.update(
            oldest_utc=t(2),
            plan=dict(mode="refresh", previous=0, selected={"terms": "preview"}),
            execution_review=dict(modeled_only=True, alternatives=[{"term": "alternative"}]),
        )
        f.plan_path.write_text(json.dumps(f.plan))
        origin = dict(
            session="desk",
            scan_id=0,
            timestamp=t(1),
            plan=dict(mode="discovery", candidates=[{"terms": "preview"}]),
        )
        (f.plans / "desk-0.result.json").write_text(json.dumps(origin))
        file = f.plans / "desk-1.input.json"
        file.write_text(json.dumps(dict(request=f.plan["plan"], wallet={"A": 10})))
        f.packets(0, 25)
        with f.worker() as worker:
            v = next(iter(worker.tick(t(25)).values()))
            p = v["performance"]["decision"]
            self.assertIsNone(p["quotes"][0])
            self.assertEqual(p["discovery"], origin)
            self.assertEqual(p["execution_review"], f.plan["execution_review"])
        file.write_text("{}")
        books = self.root / "market_data.csv"
        books.write_text(
            "scan_id,lot_id,timestamp_utc,currency_want,currency_have,trade_type,row_num,ratio,stock\n"
            + f"1,a,{t(2)},A,B,competing_trades,1,0.4,12\n"
        )
        cache_books(self.root, self.root, f"{books.stat().st_mtime_ns}/{books.stat().st_size}")
        with f.worker() as worker:
            updated = next(iter(worker.tick(t(200)).values()))
            d = updated["performance"]["decision"]
            self.assertEqual(d["inputs"]["wallet"], {"A": 10})
            quote = d["quotes"][0]
            self.assertEqual(quote["age_at_alert_s"], 2)
            self.assertEqual(quote["available"][0], dict(rate=2.5, stock=12, unit="B", level=1))
            self.assertEqual(updated["totals"], v["totals"])
            self.assertTrue((worker.root / "cohort.json").is_file())
            self.assertEqual(worker.j.db.execute("SELECT COUNT(*) FROM claims").fetchone()[0], 0)

    def test_editor_stable_is_diagnostic_only(self):
        f = self.f
        path = path_for(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        gold = f.live / "merchant"
        gold.mkdir()
        (gold / "health.json").write_text(json.dumps({"gold": "g"}))
        original = f.plan["best_loop"]["orders"][0]
        data = dict(
            editor_view(dict(original, offered=9), "4:2"),
            at=t(5),
            confirmed_since=t(4.4),
            session="g",
            gap=None,
            digest="crop",
            schema="exchange-editor/1",
            ready=True,
        )
        data["state"] = "stable"
        path.write_text(json.dumps(data))
        self.assertIsNone(inputs.editor_sample(self.root, "other", datetime.fromisoformat(t(5))))
        self.assertIsNone(inputs.editor_sample(self.root, "g", datetime.fromisoformat(t(6))))
        with f.worker() as worker:
            worker.editor.poll(datetime.fromisoformat(t(5.1)))
            worker.editor.poll(datetime.fromisoformat(t(5.2)))
            self.assertEqual(worker.editor.accepted, 1)
            self.assertFalse(next(iter(worker.tick(t(5)).values()))["orders"])
        f.packets(0, 25)
        with f.worker() as worker:
            v = next(iter(worker.tick(t(25)).values()))
            obs = v["performance"]["commitments"][0]["editor_near_debit"]
            self.assertEqual(len(obs), 1)
            self.assertFalse(obs[0]["matches_post"])
            self.assertEqual(obs[0]["differs_from_recommendation"], ["offered"])
            self.assertEqual(v["orders"][0]["offered"], 10)
            self.assertEqual(v["status"], "reconciled")
        with patch(
            "order_cards.editor_feed.latest", side_effect=[data, data, dict(data, digest="changed")]
        ):
            self.assertIsNone(inputs.editor_sample(self.root, "g", datetime.fromisoformat(t(5))))

    def test_verified_wal_backup_restore_retry_and_close(self):
        f = self.f
        self.assertEqual(backup(self.root, self.remote, self.local)["state"], "not started")
        f.packets(0, 7)
        with f.worker() as worker:
            worker.tick(t(7))
            db = worker.root / "journal.sqlite3"
            self.assertTrue(Path(str(db) + "-wal").is_file())
            result = backup(self.root, self.remote, self.local)
            self.assertEqual(result["state"], "verified")
            archive = Path(result["folder"]) / result["file"]
            restored = self.root / "copy.db"
            restore_check(archive, restored, result["sha256"])
            with closing(sqlite3.connect(restored)) as c:
                self.assertEqual(
                    json.loads(c.execute("SELECT result FROM latest").fetchone()[0])["status"], "partial"
                )
            self.assertEqual(backup(self.root, self.remote, self.local)["state"], "unchanged")
            f.packets(7, 25)
            worker.tick(t(25))
            self.assertEqual(
                backup(self.root, self.remote, self.local)["state"], "next interval or close"
            )
            worker.tick(t(26), final=True)
            with patch("execution_archive.restore_check", side_effect=ValueError("verification failed")):
                with self.assertRaises(ValueError):
                    backup(self.root, self.remote, self.local)
            last = backup(self.root, self.remote, self.local)
            self.assertEqual(last["state"], "verified")
            self.assertNotEqual(result["file"], last["file"])
            self.assertTrue(archive.exists())
            with self.assertRaises(FileExistsError):
                restore_check(archive, db, result["sha256"])
            self.assertTrue(worker.j.db.execute("SELECT count(*) FROM decisions").fetchone()[0])
