"""Isolated checks for the scheduled archive. No live sockets, task registration or NAS writes."""
import gzip
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import requests
import archive_export
import archive_sync as bridge
import automation
import price_history
import wealth
from archive_wire import digest, pack, read, record, save
from ascan_settings import WALLET_CATEGORIES
from nas.automation import collector, maintenance


class ArchiveJobs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.jobs = self.root / "automation"
        for name in ("desktop", "prices", "results", "backups"):
            (self.jobs / name).mkdir(parents=True)
        self.prices = self.jobs / "prices"
        self.results = self.jobs / "results"
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.at = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)
        self.profile = dict(league="Test", start_utc="2026-12-11T19:00:00Z", end_utc=None)
        self.config = dict(**self.profile, profile=self.profile, categories=["Currency"], names=["Chaos Orb"])
        self.snap = dict(**self.profile, checked_utc=self.at.isoformat(), producer="nas", league_day=8,
                         sources=dict.fromkeys(WALLET_CATEGORIES, {}),
                         divine_per_unit={"Divine Orb": 1, "Chaos Orb": .05, "Exalted Orb": .005})
        self.row = record("Test", "reference", self.at.isoformat(), self.at.isoformat(), self.snap)

    def response(self, details=False):
        reply = Mock(status_code=200, url="https://example.invalid", headers={})
        item = dict(id="chaos", detailsId="chaos-orb", name="Chaos Orb")
        data = dict(core=dict(primary="divine", rates={"exalted": 200}))
        if details:
            data.update(item=item, pairs=[dict(id="divine", history=[
                dict(timestamp="2026-12-10T00:00:00Z", rate=7),
                dict(timestamp="2026-12-11T00:00:00Z", rate=.04, volumePrimaryValue=40)])])
        else:
            data.update(items=[item], lines=[dict(id="chaos", primaryValue=.05)])
        reply.json.return_value = data
        return reply

    def tick(self, *replies):
        session = Mock()
        session.get.side_effect = replies
        collector.tick(self.prices, self.config, session, lambda: self.at, lambda _: None)
        return read(self.prices / "collector.json")

    def test_rollover_current_and_daily_cadences_are_independent(self):
        state = self.tick(self.response(), self.response(True))
        self.assertEqual(state["complete_day"], "2026-12-19")
        packets = list(self.prices.glob("*.csv.gz"))
        self.assertEqual(len(packets), 2)
        raw = b"".join(maintenance.unpack(file, "Test")[1] for file in packets)
        self.assertNotIn(b"2026-12-10", raw)
        self.assertIn(b"2026-12-11", raw)
        self.at += timedelta(minutes=29)
        self.assertIsNone(self.tick()["error"])
        self.at += timedelta(minutes=1)
        self.assertIsNone(self.tick(self.response())["error"])
        self.assertEqual(len(list(self.prices.glob("*.csv.gz"))), 3)
        self.at += timedelta(days=3)
        state = self.tick(self.response(), self.response(True))
        self.assertEqual(state["complete_day"], "2026-12-22")
        self.assertEqual(len(list(self.prices.glob("*.csv.gz"))), 5)

    def test_rate_limit_and_partial_overview_survive_restart(self):
        self.config["categories"].append("Abyss")
        failure = requests.HTTPError("limited", response=Mock(status_code=429, headers={"Retry-After": "600"}))
        state = self.tick(self.response(), failure)
        self.assertEqual(state["error"], "limited")
        self.assertFalse(list(self.prices.glob("*.csv.gz")))
        self.at += timedelta(minutes=9)
        self.assertEqual(self.tick()["retry_at"], state["retry_at"])
        self.at += timedelta(minutes=1)
        self.assertIsNone(self.tick(self.response(), self.response(), self.response(True))["error"])

    def test_missing_history_does_not_stall_current_or_other_names(self):
        self.config["names"].append("A")
        response = self.response()
        response.json.return_value["items"].append(dict(id="a", detailsId="a", name="A"))
        state = self.tick(response, Mock(status_code=404), self.response(True))
        self.assertIn("A", state["missing"])
        self.assertIn("Chaos Orb", state["done"])
        self.at += timedelta(minutes=31)
        self.assertEqual(self.tick(response)["current"], self.at.isoformat())

    def test_queue_atomicity_and_failed_import_no_receipt(self):
        bridge.initialize(self.db)
        def interrupted():
            yield self.row
            raise ValueError("interrupted")
        with self.assertRaises(ValueError):
            bridge.enqueue(self.db, interrupted())
        self.assertEqual(bridge.enqueue(self.db, [self.row]), 1)
        self.assertEqual(bridge.enqueue(self.db, [self.row]), 0)
        self.assertEqual(bridge.deliver(self.db, self.jobs), 0)
        file = next((self.jobs / "desktop").glob("*.csv.gz"))
        with patch.object(maintenance, "run", side_effect=RuntimeError("rolled back")):
            with self.assertRaises(RuntimeError):
                maintenance.ingest(file, self.results, "Test", "COMMIT;")
        self.assertTrue(file.exists())
        self.assertFalse((self.results / "acks").exists())
        file.unlink()  # lost transmission, no receipt
        self.assertEqual(bridge.deliver(self.db, self.jobs), 0)
        with patch.object(maintenance, "run") as psql:
            maintenance.ingest(file, self.results, "Test", "COMMIT;")
            self.assertIn(b"Chaos Orb", psql.call_args.kwargs["data"])
        self.assertEqual(bridge.deliver(self.db, self.jobs), 1)
        self.assertEqual(bridge.deliver(self.db, self.jobs), 0)
        self.assertEqual(bridge.enqueue(self.db, [self.row], True), 1)

    def test_packet_integrity_and_price_queue_restrictions(self):
        packet = pack([record("Test", "wallet", 3, self.at.isoformat(), {})])
        path = self.prices / (digest(packet) + ".csv.gz")
        path.write_bytes(packet)
        with self.assertRaisesRegex(ValueError, "Unexpected source"):
            maintenance.unpack(path, "Test")
        path.write_bytes(b"truncated")
        with self.assertRaisesRegex(ValueError, "checksum"):
            maintenance.unpack(path, "Test")

    def test_reference_is_an_idempotent_price_event_and_keeps_quantities(self):
        save(self.root / "league.json", self.profile)
        wallet = self.root / "my_currency.json"
        save(wallet, {"Chaos Orb": 3})
        for _ in range(2):
            bridge.reference(self.root, self.snap, self.at)
        self.assertEqual(read(wallet), {"Chaos Orb": 3})
        events = list(archive_export.rows(wealth.ledger(self.root)))
        self.assertEqual([r["Event"] for r in events], ["Refresh"])
        self.assertAlmostEqual(float(events[0]["TotalDiv"]), .15)
        self.assertEqual(len(list(archive_export.wallet_records(self.root, "Test"))), 2)
        with self.assertRaises(ValueError):
            bridge.reference(self.root, dict(self.snap, league="Other"), self.at)
        with self.assertRaises(ValueError):
            bridge.reference(self.root, self.snap, self.at - timedelta(minutes=1))

    def test_collector_upgrade_accepts_complete_previous_release_only(self):
        save(self.root / "league.json", self.profile)
        save(self.root / "my_currency.json", {"Chaos Orb": 3})
        legacy = dict.fromkeys(("Currency", "Abyss", "Forgemarks", "Ritual", "Verisium"), {})
        bridge.reference(self.root, dict(self.snap, sources=legacy), self.at)
        for incomplete in (legacy | {"Breach": {}}, dict.fromkeys(WALLET_CATEGORIES[:-1], {})):
            with self.assertRaisesRegex(ValueError, "mismatched NAS"):
                bridge.reference(self.root, dict(self.snap, sources=incomplete), self.at)

    def test_history_never_overwrites_a_newer_local_observation(self):
        price_history.initialize(self.db, "Test")
        self.db.execute("INSERT INTO daily VALUES ('Chaos Orb','2026-12-12','divine',.03,7,?)",
                        (self.at.isoformat(),))
        row = dict(item="Chaos Orb", day="2026-12-12", quote="divine", rate=.02,
                   volume_primary=None, fetched_utc="2026-12-15T00:00:00+00:00")
        raw = gzip.compress(json.dumps(dict(league="Test", daily=[row], fetches=[])).encode())
        save(self.results / "daily.json", dict(league="Test", digest=digest(raw)))
        (self.results / "daily.json.gz").write_bytes(raw)
        bridge.history(self.db, self.results, self.profile)
        self.assertEqual(self.db.execute("SELECT rate FROM daily").fetchone()[0], .03)

    def test_scratch_only_is_dropped_after_failed_restore(self):
        dest = self.jobs / "backups" / "auto-test.dump"
        dest.write_bytes(b"dump")
        save(dest.with_suffix(".json"), dict(digest=digest(b"dump"), counts="1"))
        with patch.object(maintenance, "run", side_effect=["", RuntimeError("failed"), ""]) as run:
            with self.assertRaises(RuntimeError):
                maintenance.restore_check(dest)
        scratch = run.call_args_list[0].args[-1]
        self.assertTrue(scratch.startswith("mercantile_probe_"))
        self.assertEqual(run.call_args_list[-1].args, ("dropdb", scratch))
        self.assertTrue(dest.exists())

    def test_daily_dump_and_weekly_restore(self):
        with (patch.object(maintenance, "publish"), patch.object(maintenance, "restore_check") as verify,
              patch.object(maintenance, "sql", return_value="1"), patch.object(maintenance, "run") as run):
            def pg(*args):
                if args[0] == "pg_dump":
                    Path(args[-1]).write_bytes(b"dump")
            run.side_effect = pg
            for days in [0, 0, 1, 6, 7]:
                maintenance.tick(self.jobs, self.config, "", self.at + timedelta(days=days))
            self.assertEqual(verify.call_count, 2)
            self.assertEqual(len(list((self.jobs / "backups").glob("*.dump"))), 4)

    def test_release_is_immutable_and_contains_no_private_files(self):
        archive_export.check_scripts(self.root, install=True)
        files = automation.release(self.config)
        self.assertNotIn(".env", files)
        self.assertNotIn("my_currency.json", files)
        key = automation.stage(self.root, files)
        self.assertEqual(automation.stage(self.root, files), key)
        (self.jobs / "releases" / key / "install.sh").write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            automation.stage(self.root, files)

    def test_corrupt_new_dump_preserves_previous_desktop_copy(self):
        def stage_dump(day, valid=True):
            path = self.jobs / "backups" / f"auto-2026-12-{day}.dump"
            path.write_bytes(b"real" if valid else b"corrupt")
            save(path.with_suffix(".json"), {"digest": digest(b"real")})
            save(self.results / "maintenance.json", {"backup": path.name,
                                                     "verified_dump": "auto-2026-12-11.dump"})
            bridge.recovery_copy(self.jobs, self.root)
        stage_dump(11)
        stage_dump(12)
        folder = self.root / "recovery"
        with self.assertRaises(ValueError):
            stage_dump(13, False)
        self.assertEqual(read(folder / "index.json")["latest"], "auto-2026-12-12.dump")
        stage_dump(13)
        self.assertEqual(sorted(f.name for f in folder.glob("*.dump")),
                         ["auto-2026-12-11.dump", "auto-2026-12-13.dump"])

    def test_disconnected_desktop_queues_and_bad_daily_feed_cannot_block_upload(self):
        folder = self.root / "profile"
        local = self.root / "sync"
        save(folder / "league.json", self.profile)
        save(folder / "my_currency.json", {"Chaos Orb": 1})
        with closing(sqlite3.connect(folder / "observations.sqlite3")) as db:
            db.execute("CREATE TABLE wallet(id INTEGER, observed_utc TEXT)")
        wealth.record(folder, {"Chaos Orb": 1}, "Reference", when=self.at)
        def attempt():
            return bridge.sync(folder, local, self.jobs, self.root / "offline")
        first = attempt()
        self.assertIn("connection", first["errors"])
        self.assertGreater(first["pending"], 0, first)
        save(self.jobs / "active.json", self.config)
        save(self.results / "daily.json", dict(league="Test", digest="bad"))
        (self.results / "daily.json.gz").write_bytes(b"damaged")
        second = attempt()
        self.assertIn("daily", second["errors"])
        self.assertEqual(second["new"], 0)
        self.assertTrue(list((self.jobs / "desktop").glob("*.csv.gz")))
