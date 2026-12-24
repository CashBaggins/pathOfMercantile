"""Offline checks for league-specific history, forecasts and deployment."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import requests

import automation
import market_discovery
import market_study as study
from archive_wire import read, save
from market_signals import CHAOS, DIV, EX, gaps, metrics, project
from market_store import FIELDS, HOUR, interval, load, observation, save_once, series, stamp
from nas.automation import maintenance, markets

T = 1797015600
CFG = dict(league="Test", start_utc=stamp(T), end_utc=None)
X = "Metadata/Items/Other"


def pair(a, b, v, w):
    return dict(league="Test", market_id=a + "|" + b, market_pair=[a, b],
                **{f: {a: v, b: w} for f in FIELDS})


def page(t):
    return dict(next_change_id=t + HOUR, markets=[
        pair(DIV, EX, 10, 3000), pair(CHAOS, DIV, 200, 10),
        pair(EX, CHAOS, 3000, 200), pair(EX, X, 4500, 100), pair(X, CHAOS, 100, 200)])


class MarketTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = series(self.root, CFG)
        self.state = self.folder / "status.json"
        self.at = datetime.fromtimestamp(T + 26 * HOUR + 300, timezone.utc)
        self.session = Mock()
        self.session.get.side_effect = self.reply
        save(self.folder / "catalog.json", {X: "Example", DIV: "Divine Orb"})
        save(self.state, dict(catalog_retry=(self.at + timedelta(days=1)).isoformat()))

    def reply(self, url, **_):
        response = Mock(status_code=200)
        response.json.return_value = page(int(url.split("/")[-1]))
        return response

    def tick(self, **kwargs):
        markets.tick(self.root, CFG, self.session, lambda: self.at, lambda _: None, **kwargs)
        return read(self.state)

    def test_cursor_and_empty_league(self):
        self.assertIsNone(observation(CFG, T, dict(next_change_id=T), self.at))
        other = dict(CFG, league="Other")
        self.assertNotEqual(series(self.root, other), self.folder)
        self.assertEqual(observation(other, T, page(T), self.at)["pairs"], [])
        obj = page(T)
        obj["markets"].append(pair(EX, DIV, 1, 1))
        for bad in (obj, dict(page(T), markets=[]), page(T + HOUR),
                    dict(page(T), markets=[pair(EX, DIV, 1, 0)])):
            with self.assertRaises(ValueError):
                observation(CFG, T, bad, self.at)
        self.assertEqual(len(interval(dict(CFG, end_utc=stamp(T + 3700)), self.at)), 2)
        self.assertEqual(len(interval(dict(CFG, end_utc=stamp(T + 3600)), self.at)), 1)
        self.assertEqual(len(interval(CFG, self.at)), 26)

    def test_crash_resume_holes_immutable_forecasts_and_rollover(self):
        first = self.tick(batch=3)
        self.assertEqual((first["downloaded"], first["missing"]), (3, 23))
        self.assertNotIn("forecast", first)
        second = self.tick(batch=24)
        self.assertEqual(second["downloaded"], 26)
        forecast = self.folder / "forecasts" / f"{second['forecast']}.json.gz"
        records = load(forecast)
        self.assertEqual(records["seen"], self.at.isoformat())
        example = next(r for r in records["rows"] if r["item"] == X)
        self.assertAlmostEqual(example["gap24"], 0.4054651)
        self.assertEqual(example["flow"], 10)
        self.assertNotIn("share_ratio", example)
        with self.assertRaises(ValueError):
            save_once(self.folder, dict(records, rows=[]))
        self.tick()
        self.assertEqual(self.session.get.call_count, 26)
        (self.folder / "hours" / f"{T}.json.gz").unlink()
        self.at += timedelta(hours=1)
        third = self.tick()
        self.assertEqual((third["downloaded"], self.session.get.call_count), (27, 28))
        self.assertEqual(len(list((self.folder / "forecasts").glob("*.gz"))), 2)
        self.assertEqual(load(forecast), records)

    def test_retry_after_and_unpublished_cursor(self):
        response = requests.Response()
        response.status_code = 429
        response.headers["Retry-After"] = "900"
        self.session.get.side_effect = [response]
        self.assertTrue(self.tick()["error"])
        self.at += timedelta(minutes=14)
        self.tick()
        self.assertEqual(self.session.get.call_count, 1)
        self.at += timedelta(minutes=1)
        end = T + 25 * HOUR
        latest = self.reply(str(end))
        latest.json.return_value["next_change_id"] = end
        self.session.get.side_effect = [latest, self.reply(str(end - HOUR))]
        state = self.tick(batch=2)
        self.assertEqual(state["downloaded"], 1)
        self.assertIsNone(state["latest"])
        self.assertEqual(state["deferred"][str(end)]["retry"], stamp(end + 2 * HOUR))

    def test_bad_history_does_not_block_current_hours(self):
        bad = self.reply(str(T))
        bad.status_code = 410
        self.session.get.side_effect = [bad]
        first = self.tick()
        self.assertEqual(first["deferred"][str(T + 25 * HOUR)]["retry"],
                         (self.at + timedelta(days=1)).isoformat())
        self.session.get.side_effect = self.reply
        self.at += timedelta(hours=1)
        state = self.tick(batch=28)
        self.assertEqual(state["missing"], 1)
        self.assertEqual(state["latest"], stamp(T + 27 * HOUR))
        self.assertNotIn("forecast", state)
        self.assertEqual(state["partial"]["observed_hours"], 23)

    def test_history_retry_respects_age_and_http_date(self):
        fresh = T + 25 * HOUR
        response = self.reply(str(fresh))
        response.status_code, response.headers = 404, {}
        old = markets.unavailable(response, T, {}, self.at)
        self.assertEqual(old["retry"], (self.at + timedelta(days=1)).isoformat())
        hourly = markets.unavailable(response, fresh, dict(attempts=3), self.at)
        self.assertEqual(hourly["retry"], (self.at + timedelta(hours=1)).isoformat())
        later = self.at + timedelta(hours=2)
        response.headers["Retry-After"] = later.strftime("%a, %d %b %Y %H:%M:%S GMT")
        self.assertEqual(markets.unavailable(response, fresh, {}, self.at)["retry"], later.isoformat())

    def test_transient_not_found_retries_and_promotes_partial_without_overwriting(self):
        gap = T + 25 * HOUR
        bad = self.reply(str(gap))
        bad.status_code, bad.headers = 404, {}
        self.session.get.side_effect = [bad]
        first = self.tick()
        error = first["deferred"][str(gap)]
        self.assertEqual(error["status"], 404)
        self.assertEqual(error["retry"], (self.at + timedelta(minutes=5)).isoformat())
        self.assertNotIn("partial", first)  # Latest hour is essential.
        self.at += timedelta(minutes=1)
        self.session.get.side_effect = self.reply
        self.tick(batch=26)
        self.assertNotIn("partial", read(self.state))
        self.at += timedelta(hours=1)
        self.session.get.side_effect = [self.reply(str(gap + HOUR)), bad]
        state = self.tick()
        self.assertEqual(state["deferred"][str(gap)]["attempts"], 2)
        self.assertEqual(state["partial"]["missing_hours"], [gap])
        with self.assertRaises(ValueError):
            market_discovery.research(self.folder, CFG, self.at)
        warnings = []
        partial = market_discovery.research(self.folder, CFG, self.at, notices=warnings)
        self.assertIn("23/24", warnings[0])
        self.assertEqual(partial["kind"], "partial")
        self.assertEqual(partial["rows"][0]["hours"], 23)
        self.assertEqual(partial["rows"][0]["recent_hours"], 5)
        self.assertNotIn("share_ratio", partial["rows"][0])
        vectors = [p for a, b, paths in partial["network"]["via"] for p in paths.values()]
        self.assertTrue(vectors and all(p[-2] is None and p[-1] for p in vectors))
        self.assertFalse((self.folder / "forecasts").exists())
        self.at += timedelta(minutes=15)
        self.session.get.side_effect = self.reply
        state = self.tick()
        self.assertNotIn("partial", state)
        self.assertFalse(state["deferred"])
        self.assertEqual(state["missing"], 0)
        full = market_discovery.research(self.folder, CFG, self.at)
        self.assertEqual(full["rows"][0]["hours"], 24)
        self.assertEqual(load(self.folder / "partial" / f"{full['slot']}.json.gz"), partial)

    def test_retry_hint_multiple_gaps_and_out_of_band_recovery(self):
        self.tick(batch=26)
        gaps = (T + 21 * HOUR, T + 22 * HOUR)
        for t in gaps:
            (self.folder / "hours" / f"{t}.json.gz").unlink()
        self.at += timedelta(hours=1)
        bad = self.reply(str(gaps[-1]))
        bad.status_code, bad.headers = 404, {"Retry-After": "3600"}
        self.session.get.side_effect = [self.reply(str(T + 26 * HOUR)), bad]
        state = self.tick()
        self.assertEqual(state["deferred"][str(gaps[-1])]["retry"], (self.at + timedelta(hours=1)).isoformat())
        self.assertNotIn("partial", state)
        save_once(self.folder, observation(CFG, gaps[-1], page(gaps[-1]), self.at))
        self.session.get.side_effect = self.reply
        self.assertFalse(self.tick()["deferred"])

    def test_direction_scale_and_missing_data(self):
        links = project(observation(CFG, T, page(T), self.at)["pairs"])
        self.assertAlmostEqual(dict(gaps(links))[X, EX, CHAOS][0], 0.4054651)
        self.assertEqual(metrics([(0.1, 8)] * 18 + [(-0.1, 9)] * 6)["priority"], 0)
        self.assertEqual(metrics([(0.1, 8)] * 23 + [None])["priority"], 0)
        self.assertIsNone(metrics([(2, 4.9)] * 24))
        self.assertEqual(project([[DIV, EX, 0, 0]]), {})

    def test_database_receipt_prevents_resending(self):
        self.tick(batch=1)
        with patch.object(maintenance, "series", return_value=self.folder), patch.object(
                maintenance, "sql", return_value="[]") as sql, patch.object(maintenance, "run") as run:
            self.assertEqual(maintenance.ingest_research(self.root, CFG)["hours"], 1)
            run.assert_called_once()
            sql.return_value = f'[["Test",{T},"hours",{T + 25 * HOUR}]]'
            maintenance.ingest_research(self.root, CFG)
            self.assertEqual(run.call_count, 1)

    def test_late_data_never_enters_a_prior_forecast(self):
        self.tick(batch=30)
        cutoff = self.at.timestamp()
        self.assertIsNone(study.vintage(self.folder, cutoff))
        self.assertIsNotNone(study.vintage(self.folder, cutoff + 1))
        self.assertIsNone(study.vintage(self.folder, cutoff + 2 * HOUR))
        self.assertIsNone(study.reconstruct(self.folder, T + HOUR, {}))

    def test_out_of_sample_friction_uses_previous_hours_only(self):
        rows = []
        for step in (0, 1):
            for item, gap, drag in [("Big", .2, .25), ("Small", .1, .01)]:
                rows.append(dict(item=item, direction=item, anchors="EC", refresh=False,
                                 hour=stamp(T + HOUR * step), scan=step, flow=1,
                                 priority=gap, gap=gap, friction=drag if not step else -1))
        rows.insert(2, dict(rows[0], scan=99, friction=-1))
        rows.insert(0, dict(rows[0], scan=98, refresh=True))
        kept = list(study.windows(rows))
        self.assertEqual(len(kept), 4)
        first, second = list(study.selection(kept))
        self.assertEqual(first[2]["adjusted"]["adjusted"], 0)
        self.assertEqual(second[2]["adjusted"]["item"], "Small")
        self.assertEqual(second[2]["priority"]["item"], "Big")

    def test_integer_units_and_gold_can_block_a_positive_quote(self):
        order = ["I", "J", "K"]
        edges = list(zip(order, order[1:] + order[:1]))
        graph = {x: {y: dict(have=x, want=y, type="buy")} for x, y in edges}
        books = {x: {y: dict(available_trades=[(rate, 20)])}
                 for (x, y), rate in zip(edges, (1.9, 1, 1))}
        def check(stock, gold):
            return study.evaluate(order, graph, books, {"I": stock}, dict.fromkeys(order, 1),
                                  dict.fromkeys(order, 1), limits=(1, gold))
        self.assertEqual(check(1, 100)["gain"], 0)
        self.assertEqual(check(2, 8)["gain"], 0)
        self.assertEqual(check(2, 9)["gain"], 1)

    def test_backup_with_research_checks_extra_count(self):
        dest = self.root / "backup.dump"
        dest.write_bytes(b"example")
        save(dest.with_suffix(".json"), dict(digest=maintenance.checksum(dest), counts="2", research_count="12"))
        with patch.object(maintenance, "run"), patch.object(maintenance, "sql", side_effect=["2", "11"]):
            with self.assertRaisesRegex(ValueError, "market history"):
                maintenance.restore_check(dest)

    def test_scoped_install(self):
        config = dict(CFG, profile=CFG)
        files = automation.release(config)
        for file in ("market_store.py", "market_signals.py", "markets.py", "005_markets.sql"):
            self.assertIn(file, files)
        with patch.object(automation, "get_settings", return_value=Mock(archive_share=self.root)), \
                patch.object(automation, "configuration", return_value=config), \
                patch.object(automation, "stage", return_value="release"), \
                patch.object(automation, "scheduler") as scheduler, patch.object(automation.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                automation.main(["markets"])
            save(self.root / "automation" / "active.json", config)
            self.assertEqual(automation.main(["markets"]), 0)
            run.assert_called_once_with(automation.remote_command("release", "markets"), check=True)
            scheduler.assert_not_called()
