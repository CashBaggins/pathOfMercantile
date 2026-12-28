"""Offline scanner, recorder checkpoint and recovery regressions. Never send game input."""
import runpy
import shutil
import sys
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import arbitrage_opportunity as arb
import campaign_gold
import gold_sessions
import ocr_watchdog as ocr
import replay_exchange
import scan_protocol as protocol
import trade_gold
from ascan_settings import PROFILE, PRESETS

D, E, C = "Divine Orb", "Exalted Orb", "Chaos Orb"
CONFIG = dict(trade_sessions=[dict(base_currency=D, target_currencies=[E, C])])


class GoldTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = sqlite3.connect(self.root / "observations.sqlite3")
        self.addCleanup(self.db.close)
        campaign_gold.initialize(self.db)
        self.session = gold_sessions.Session(self.db, 100)
        self.ledger = campaign_gold.Ledger(self.db, self.session.id)
        self.context = SimpleNamespace(code="HideoutShoreline", scene="Hideout", level=1)

    def observe(self, stamp, amount):
        for t in (stamp-0.2, stamp-0.1, stamp):
            confirmed = self.ledger.sample(amount, (self.context.code, self.context.scene, 1),
                                           gold_sessions.iso(t))
            self.session.update(t, "foreground", "visible", self.context, confirmed)

    def tick(self, begin, end, state="hidden", focus="foreground"):
        for t in range(begin, end+1):
            self.session.update(t, focus, state, self.context)

    def test_event_and_checkpoint_precision_match(self):
        # The same instant rounds up in the wallet's microsecond ISO representation.
        self.observe(101.1234569, 40500)
        self.tick(102, 180)
        self.assertEqual(trade_gold.confirmed(self.root, 100, now=180)["balance"], 40500)
        with self.db:
            self.db.execute("UPDATE wallet SET observed_utc=?", (gold_sessions.iso(101.123458),))
        with self.assertRaises(ValueError):
            trade_gold.confirmed(self.root, 100, now=180)

    def test_manual_age_keeps_session_identity_and_valid_read_requirement(self):
        with self.assertRaises(ValueError):
            trade_gold.confirmed(self.root, 100, now=100, manual_age=True)
        self.observe(101, 200001)
        self.tick(102, 380, focus="background")
        self.tick(381, 382)
        reading = trade_gold.confirmed(self.root, 380, now=382, manual_age=True)
        self.assertEqual((reading["balance"], reading["age_seconds"]), (200001, 281))
        for start, now in [(99,382), (380,399)]:
            with self.assertRaises(ValueError):
                trade_gold.confirmed(self.root, start, now=now, manual_age=True)

    def test_confirmed_unchanged_gold_can_outlive_the_event(self):
        for t in range(101, 260):
            self.observe(t, 1200)
        self.tick(260, 330)
        self.assertEqual(self.db.execute("select count(*) from wallet").fetchone()[0], 1)
        self.assertEqual(trade_gold.confirmed(self.root, 245, now=330)["balance"], 1200)
        self.tick(331, 380)
        with self.assertRaisesRegex(ValueError, "inventory"):
            trade_gold.confirmed(self.root, 260, now=380)

    def continuous_read(self):
        ledger = campaign_gold.Ledger(self.db, self.session.id, recorder=self.session)
        sightings = campaign_gold.WalletSightings()
        for t in (100.8, 100.9, 101, 102):
            stamp = gold_sessions.iso(t)
            ok = ledger.sample(45, (self.context.code, self.context.scene, 1), stamp)
            point = sightings.observe("visible", stamp, 45, None, 1, ok, False)
            self.session.update(t, "foreground", "visible", self.context, ok,
                                trace={"gold_v1": point}, sampled=stamp)
        latest = self.db.execute("SELECT start,stop FROM gold_states ORDER BY start DESC LIMIT 1")
        self.assertEqual(latest.fetchone(), (101, 102))

    def test_confirmation_at_end_of_continuous_visible_span(self):
        self.continuous_read()
        self.assertEqual(trade_gold.confirmed(self.root, 100, now=102),
                         dict(session=self.session.id, balance=45, confirmed_utc=gold_sessions.iso(102)))
        self.tick(103, 222)
        self.assertEqual(trade_gold.confirmed(self.root, 100, now=222)["balance"], 45)
        with self.assertRaisesRegex(ValueError, "inventory"):
            trade_gold.confirmed(self.root, 100, now=223)
        self.assertEqual(trade_gold.confirmed(self.root, 100, now=223, manual_age=True)["age_seconds"], 121)

    def test_endpoint_still_requires_visible_foreground_and_no_later_interruption(self):
        self.continuous_read()
        for focus, state in [("background", "visible"), ("foreground", "hidden"),
                             ("unobserved", "unknown"), ("foreground", "unreadable")]:
            with self.subTest(focus=focus, state=state):
                with self.db:
                    self.db.execute("UPDATE gold_states SET focus=?, wallet_state=? WHERE start=101",
                                    (focus, state))
                with self.assertRaisesRegex(ValueError, "inventory"):
                    trade_gold.confirmed(self.root, 100, now=102)
        self.tick(103, 103, "obscured")
        self.tick(104, 104)
        with self.assertRaisesRegex(ValueError, "inventory"):
            trade_gold.confirmed(self.root, 100, now=104)
        self.assertEqual(trade_gold.confirmed(self.root, 100, now=104, manual_age=True)["balance"], 45)

    def test_endpoint_must_be_unique_and_cannot_override_a_transition(self):
        self.continuous_read()
        with self.db:
            self.db.execute("UPDATE gold_states SET stop=102 WHERE start=100.9")
        with self.assertRaisesRegex(ValueError, "inventory"):
            trade_gold.confirmed(self.root, 100, now=102)
        with self.db:
            self.db.execute("UPDATE gold_states SET stop=101 WHERE start=100.9")
        self.tick(102, 102, "hidden")
        with self.assertRaisesRegex(ValueError, "inventory"):
            trade_gold.confirmed(self.root, 100, now=102)

    def test_interruptions_require_confirmation_afterwards(self):
        self.observe(101, 137)
        for t, focus, state in [(102, "background", "unknown"), (105, "foreground", "unreadable"),
                                (108, "unobserved", "unknown"), (111, "foreground", "obscured")]:
            self.ledger.interrupt()
            self.tick(t, t, state, focus)
            self.tick(t+1, t+1)
            with self.assertRaisesRegex(ValueError, "inventory"):
                trade_gold.confirmed(self.root, 100, now=t+1)
            self.observe(t+2, 0)
            # Ledger writes before the recorder's next checkpoint. Never mix the two.
            with self.assertRaises(ValueError):
                trade_gold.confirmed(self.root, 100, now=t+2)
            self.session.update(t+2.5, "foreground", "hidden", self.context)
            self.assertEqual(trade_gold.confirmed(self.root, 100, now=t+2.5)["balance"], 0)
        self.context.code = "Town"
        self.tick(114, 115)
        with self.assertRaises(ValueError):
            trade_gold.confirmed(self.root, 100, now=115)

    def test_stopped_missing_old_future_and_wrong_session(self):
        protocol.write(self.root / "gold.json", {"gold": 9999})
        with self.assertRaises(ValueError):
            trade_gold.confirmed(self.root, 100, now=100)
        self.observe(101, 500)
        self.tick(102, 105)
        for start, now in [(99, 105), (101, 104), (101, 110)]:
            with self.assertRaises(ValueError):
                trade_gold.confirmed(self.root, start, now=now)
        self.session.finish()
        with self.assertRaises(ValueError):
            trade_gold.confirmed(self.root, 101, now=105)
        self.session = gold_sessions.Session(self.db, 106, resume_id=self.session.id)
        self.tick(107, 108)
        with self.assertRaises(ValueError):
            trade_gold.confirmed(self.root, 106, now=108)
        self.session.finish()
        self.session = gold_sessions.Session(self.db, 109)
        self.tick(110, 112)
        with self.assertRaises(ValueError):
            trade_gold.confirmed(self.root, 109, now=112)


class ScanTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pending = self.root / "pending"
        self.archive = self.root / "completed"
        self.failed = self.root / "failed"
        for path in (self.pending, self.archive, self.failed):
            path.mkdir()
        self.signal = self.root / "ocr_complete.json"
        self.state = self.root / "run_state.json"
        self.csv = self.root / "market_data.csv"
        self.pulse = self.root / "ocr_status.json"
        self.alert = self.root / "alert.json"
        protocol.write(self.root / "league.json", dict(league="L", start_utc="2025", end_utc=None))
        protocol.write(self.root / "trade_config.json", CONFIG)
        protocol.write(self.root / "my_currency.json", {D: 1})
        self.enterContext(patch.multiple(arb, SETTINGS=SimpleNamespace(profile=self.root, session="desk"),
                           PROFILE=self.root, SHARED=self.root, ARBITRAGE_ALERT_FILE=self.alert,
                           DATA_FILE=self.csv, OCR_COMPLETE_FILE=self.signal,
                           MY_CURRENCY_FILE=self.root/"my_currency.json",
                           LAST_PROCESSED_FILE=self.root/"last.json",
                           OPPORTUNITY_LOG_FILE=self.root/"opportunities.csv",
                           ROBUST_RATES_LOG_FILE=self.root/"rates.csv"))
        self.enterContext(patch.object(ocr, "wait_for_file_stable", return_value=True))
        self.book = {side: [(rate, 1200)] for side, rate in zip(ocr.SIDES, [20, 21])}
        self.reader = Mock()
        self.reader.read.return_value = self.book
        self.queue = ocr.Queue(self.root, self.reader, "reader")
        self.online()

    def online(self, **changes):
        data = dict(version=protocol.PROTOCOL, ready=True, at=time.time(), league="L", service="reader")
        protocol.write(self.pulse, {**data, **changes})

    def capture(self, config=CONFIG):
        return protocol.capture(self.root, 0, "desk", config, "L")

    def image(self, i, **changes):
        lot = f"scan_000000_{i:03d}"
        data = dict(scan_id=0, lot_id=lot, session="desk", league="L", currency_have=D,
                    currency_want=[E, C][i], timestamp_utc=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
        protocol.write(self.pending / (lot+".json"), {**data, **changes})
        png = self.pending / (lot+".png")
        png.write_bytes(b"original")
        return png

    def test_sharing_violation_after_last_image_preserves_service_and_finishes_once(self):
        with self.capture():
            self.image(0)
            self.image(1)
            self.queue.poll()
        before = self.csv.read_bytes()
        read = protocol.read
        attempts = []

        def locked(path, *args):
            if path.name == "run_state.json":
                attempts.append(read(self.pulse)["ready"])
                if len(attempts) <= 3:
                    raise PermissionError(13, "Sharing violation", str(path))
                if len(attempts) == 5:
                    raise KeyboardInterrupt()
            return read(path, *args)

        with (patch.object(protocol, "read", side_effect=locked),
              patch.object(ocr.time, "sleep"), self.assertRaises(KeyboardInterrupt)):
            ocr.run_service(self.queue)
        self.assertEqual(attempts, [True, True, True, False, True])
        self.assertFalse(read(self.pulse)["ready"])
        self.assertEqual(read(self.signal)["status"], "complete")
        self.assertEqual(read(self.signal)["processed"], 2)
        self.assertEqual(self.csv.read_bytes(), before)
        self.assertEqual(self.reader.read.call_count, 2)

    def test_locked_sidecar_is_retried_in_place(self):
        with self.capture():
            png = self.image(0)
            with patch.object(protocol, "read", side_effect=PermissionError()):
                with self.assertRaises(PermissionError):
                    ocr.process_screenshot_job(png, self.reader)
            self.assertTrue(png.exists())
            self.assertTrue(png.with_suffix(".json").exists())
            self.queue.poll()
            self.assertEqual(self.reader.read.call_count, 1)

    def test_missing_service_stops_before_game_input(self):
        import ascan
        import ascan_settings
        nav, automation = Mock(), Mock()
        settings = SimpleNamespace(profile=self.root, active_share=self.root, session="desk")
        self.pulse.unlink()
        with (patch.dict(sys.modules, game_gui_navigator=nav, pyautogui=automation),
              patch.object(ascan_settings, "get_settings", return_value=settings),
              patch.object(ascan, "check_live"), patch("session.scan_stopping", return_value=False),
              self.assertRaises(SystemExit) as exc):
            runpy.run_module("game_data_get", run_name="__main__")
        self.assertEqual(exc.exception.code, protocol.Offline.exit_code)
        self.assertFalse(nav.mock_calls or automation.mock_calls)
        self.assertFalse(self.state.exists())

    def test_preflight_fails_before_capture_or_counter_change(self):
        now = time.time()
        for changes in [dict(at=now-11), dict(at=now+5), dict(ready=False),
                        dict(version=7), dict(version=8), dict(league="other"), dict(service=""), None]:
            if changes:
                self.online(**changes)
            else:
                self.pulse.unlink()
            with self.assertRaisesRegex(ValueError, "Start laptop"):
                with self.capture():
                    self.fail("must not send input")
        self.assertFalse(self.state.exists())
        self.online()
        self.image(0)
        with self.assertRaisesRegex(ValueError, "pending"):
            with self.capture():
                self.fail("queue not empty")

    def test_paired_child_requires_displayed_request_even_when_laptop_is_ready(self):
        import ascan
        import ascan_settings
        import os
        for session, payload in (("desk-test", ""), ("desk-test", "{}"), ("legacy", '{"policy":"portfolio-v1"}')):
            nav, automation = Mock(), Mock()
            settings = SimpleNamespace(profile=self.root, active_share=self.root, session=session)
            with (patch.dict(sys.modules, game_gui_navigator=nav, pyautogui=automation),
                  patch.dict(os.environ, POM_SCAN_REQUEST=payload),
                  patch.object(ascan_settings, "get_settings", return_value=settings),
                  patch.object(ascan, "check_live"), patch("session.scan_stopping", return_value=False),
                  patch.object(protocol, "ready"), self.assertRaises(SystemExit) as exc):
                runpy.run_module("game_data_get", run_name="__main__")
            self.assertEqual(exc.exception.code, protocol.EXIT_PREFLIGHT)
            self.assertFalse(nav.mock_calls or automation.mock_calls)
            self.assertFalse(self.state.exists())

    def test_timeout_during_inference_and_all_failed(self):
        with self.capture():
            self.image(0)
            self.image(1)
        def fallback(path):
            self.assertFalse(self.signal.exists())
            raise ValueError("invalid OCR")
        self.reader.read.side_effect = fallback
        self.queue.poll()
        self.assertEqual(self.reader.read.call_count, 2)
        self.assertEqual(protocol.read(self.signal)["processed"], 0)
        self.assertEqual(len(list(self.failed.iterdir())), 4)
        self.assertFalse(self.csv.exists())
        arb.poll_scan()
        self.assertIn("Incomplete", protocol.read(self.alert)["problem"])
        self.assertEqual(arb.get_last_processed_scan(), 0)

    def test_aborted_empty_and_orphaned(self):
        with self.assertRaises(SystemExit):
            with self.capture():
                self.queue.poll()
                self.assertFalse(self.signal.exists())
                raise SystemExit()
        self.queue.poll()
        self.assertEqual(protocol.read(self.signal)["status"], "incomplete")
        with protocol.capture(self.root, 1, "desk", CONFIG, "L"):
            (self.pending/"scan_000001_001.json").write_bytes(b"bad")
            (self.pending/"scan_000001_001.png.part").write_bytes(b"partial")
            self.queue.poll()
            self.assertEqual(arb.get_latest_complete_scan(), 0)
            with patch("time.time", return_value=time.time()+181):
                self.queue.poll()
        self.assertEqual(arb.get_latest_complete_scan(), 1)
        self.assertEqual((self.failed/"scan_000001_001.png.part").read_bytes(), b"partial")

    def test_live_scanner_and_ocr_backlog_have_no_total_deadline(self):
        # The first image can finish long before the final image arrives.
        with self.capture():
            state = protocol.read(self.state)
            self.image(0)
            self.queue.poll()
            self.image(1)
            with patch("time.time", return_value=state["started"] + 1800):
                self.online()
                stop = Mock()
                stop.wait.side_effect = [False, True]
                protocol._keep_alive(self.root, state["capture_id"], stop)
                arb.poll_scan()
                self.queue.poll()
                self.assertFalse(self.signal.exists())
                self.assertFalse(self.alert.exists())
                self.assertEqual(protocol.read(self.state), state)
        with patch("time.time", return_value=state["started"] + 3600):
            self.online()
            arb.poll_scan()
            self.assertFalse(self.alert.exists())
            self.queue.poll()
            self.assertEqual(protocol.read(self.signal)["status"], "complete")
            self.assertEqual(self.reader.read.call_count, 2)

    def test_busy_capture_heartbeat_does_not_retire_or_publish(self):
        with self.capture(), patch.object(arb, "set_last_processed_scan") as advance, \
                patch.object(arb, "run_analysis") as analyze, patch("time.sleep") as delay:
            with patch.object(protocol, "orphaned", side_effect=[PermissionError(), False]):
                arb.poll_scan()
                delay.assert_called_once_with(.05)
            with patch.object(protocol, "orphaned", side_effect=PermissionError()) as busy:
                arb.poll_scan()
                self.assertEqual(busy.call_count, 3)
            advance.assert_not_called()
            analyze.assert_not_called()
            self.assertFalse(self.alert.exists())
            with patch.object(protocol, "orphaned", return_value=True):
                arb.poll_scan()
            advance.assert_called_once()
            self.assertIn("stopped reporting", protocol.read(self.alert)["problem"])

    def test_unrelated_or_stale_heartbeat_cannot_keep_dead_scanner_alive(self):
        with self.capture():
            state = protocol.read(self.state)
            pulse = self.root / "capture_status.json"
            now = state["started"] + 600
            with patch("time.time", return_value=now):
                self.online()
                for identity, stamp in (("other", now), (state["capture_id"], now + 600),
                                        (state["capture_id"], now - protocol.ORPHAN_GRACE)):
                    protocol.write(pulse, dict(capture_id=identity, at=stamp))
                    self.assertTrue(protocol.orphaned(self.root, state))
                arb.poll_scan()
                self.assertIn("stopped reporting", protocol.read(self.alert)["problem"])
                self.queue.poll()
                self.assertEqual(protocol.read(self.signal)["status"], "incomplete")

    def test_restart_and_duplicate_delivery(self):
        with self.capture():
            image = self.image(0)
            self.queue.poll()
            self.assertFalse(self.signal.exists())
            self.image(1)
        self.online(service="restart")
        other = ocr.Queue(self.root, self.reader, "restart")
        other.poll()
        self.assertEqual(protocol.read(self.signal)["status"], "recovered")
        self.assertEqual(protocol.read(self.signal)["processed"], 2)
        arb.poll_scan()
        self.assertFalse(protocol.read(self.alert)["profitable"])
        self.assertFalse((self.root/"rates.csv").exists())
        original = self.csv.read_bytes()
        self.image(0).write_bytes(b"duplicate")
        other.poll()
        self.assertEqual(self.csv.read_bytes(), original)
        self.assertEqual(self.reader.read.call_count, 2)
        self.assertEqual((self.archive/image.name).read_bytes(), b"original")
        self.assertEqual((self.failed/image.name).read_bytes(), b"duplicate")

    def test_stop_after_csv_or_first_rename(self):
        with self.capture():
            for i in (0, 1):
                image = self.image(i)
                ocr.transform_and_save_data(self.book, image.name, protocol.read(image.with_suffix(".json")), self.csv)
                if i:
                    image.rename(self.archive/image.name)
        original = self.csv.read_bytes()
        ocr.Queue(self.root, self.reader, "restart").poll()
        self.reader.read.assert_not_called()
        self.assertEqual(self.csv.read_bytes(), original)
        self.assertEqual(len(list(self.archive.iterdir())), 4)
        self.assertEqual(protocol.read(self.signal)["processed"], 2)

    def test_service_dies_during_capture_late_signal_cannot_revive_it(self):
        with self.capture():
            self.image(0)
            self.image(1)
            self.online(ready=False)
            arb.poll_scan()
        rejection = protocol.read(self.alert)
        self.assertIn("Start laptop", rejection["problem"])
        self.online()
        self.queue.poll()
        arb.poll_scan()
        self.assertEqual(protocol.read(self.alert), rejection)

    def test_published_result_repairs_interrupted_cursor_without_repeating_analysis(self):
        with self.capture():
            self.image(0)
            self.image(1)
        self.queue.poll()
        protocol.write(self.alert, dict(session="desk", scan_id=0, profitable=False))
        with patch.object(arb, "run_analysis") as analyse:
            arb.poll_scan()
            analyse.assert_not_called()
        self.assertEqual(arb.get_last_processed_scan(), 0)

    def test_stale_bad_and_partial_lots_never_form_complete_scan(self):
        with self.capture():
            self.image(0)
            self.image(1, session="other")
            (self.pending/"scan_999999_000.png").write_bytes(b"stale")
        self.queue.poll()
        self.assertEqual(protocol.read(self.signal)["processed"], 1)
        self.assertEqual(self.reader.read.call_count, 1)
        self.assertEqual((self.failed/"scan_999999_000.png").read_bytes(), b"stale")
        self.assertEqual(arb.get_latest_complete_scan(), 0)

    def test_legacy_restart_without_a_signal_is_archive_only(self):
        protocol.write(self.state, dict(last_scan_id=0, session="desk"))
        self.image(0)
        self.image(1)
        with patch("time.time", return_value=time.time()+30):
            self.queue.poll()
        self.assertEqual(protocol.read(self.signal)["status"], "recovered")
        arb.poll_scan()
        self.assertIn("recovered", protocol.read(self.alert)["problem"])

    def test_expired_complete_books_skip_live_rates_and_trades(self):
        with self.capture():
            self.image(0)
            self.image(1)
        self.queue.poll()
        self.assertEqual(protocol.read(self.signal)["status"], "complete")
        with patch("time.time", return_value=time.time()+252), patch.object(arb, "check_captures"):
            self.online()
            arb.poll_scan()
        self.assertIn("expired", protocol.read(self.alert)["problem"])
        self.assertFalse((self.root/"rates.csv").exists())

    def test_live_cap_tracks_recorder_and_fails_closed(self):
        config = dict(CONFIG, trade_limits=dict(max_gold=50000, max_divines=1))
        protocol.write(self.root / "trade_config.json", config)
        with self.capture(config):
            self.image(0)
            self.image(1)
        self.queue.poll()
        gold = dict(balance=456, confirmed_utc="now", session="gold")
        with (patch.object(arb, "check_captures"), patch.object(arb.wealth, "record"),
              patch.object(trade_gold, "confirmed", return_value=gold) as check):
            arb.run_analysis(0)
            self.assertEqual(protocol.read(self.alert)["gold_cap"], 456)
            check.side_effect = [gold, dict(gold, balance=123)]
            arb.run_analysis(0)
            self.assertIn("changed", protocol.read(self.alert)["problem"])
            check.side_effect = ValueError(trade_gold.REFRESH)
            arb.run_analysis(0)
            self.assertIn("inventory", protocol.read(self.alert)["problem"])
            protocol.write(self.root / "trade_config.json", CONFIG)
            arb.run_analysis(0)
            self.assertIn("limits changed", protocol.read(self.alert)["problem"])


class ReplayTest(unittest.TestCase):
    def test_both_alchemy_directions_keep_original_wallet_and_limits(self):
        for first, other in [("alchemy", "alchemy-capped"), ("alchemy-capped", "alchemy")]:
            with self.subTest(first=first), tempfile.TemporaryDirectory() as d:
                profile = Path(d)
                for filename in ["league.json", PRESETS[first], PRESETS[other]]:
                    shutil.copyfile(PROFILE/filename, profile/filename)
                league = protocol.read(profile/"league.json")["league"]
                config = protocol.read(profile/PRESETS[first])
                protocol.write(profile/"my_currency.json", {D: 2})
                for i, (have, want) in enumerate(protocol.pairs(config)):
                    lot = f"scan_000005_{i:03d}"
                    protocol.write(profile/(lot+".json"), dict(scan_id=5, league=league, lot_id=lot,
                                   currency_have=have, currency_want=want, timestamp_utc="2025-01-01 00:00:00"))
                    (profile/(lot+".png")).touch()
                with patch.object(replay_exchange, "DigitReader") as reader:
                    reader.return_value.read.return_value = {side: [(1, 1)] for side in ocr.SIDES}
                    result = replay_exchange.replay(5, profile, profile, first)
                    folder = profile/result["output"]
                    original = {p: p.read_bytes() for p in folder.iterdir()}
                    protocol.write(profile/"my_currency.json", {D: 17})
                    compare = replay_exchange.replay(5, profile, profile, other)
                    self.assertTrue(compare["comparison"])
                    self.assertEqual(compare["trade_limits"], protocol.read(profile/PRESETS[other]).get("trade_limits"))
                    self.assertEqual(protocol.read(profile/compare["output"]/"my_currency.json"), {D: 2})
                    self.assertEqual({p: p.read_bytes() for p in original}, original)
                    restored = replay_exchange.replay(5, profile, profile)
                    self.assertEqual(restored["trade_limits"], config.get("trade_limits"))
                    self.assertFalse(restored["comparison"])
