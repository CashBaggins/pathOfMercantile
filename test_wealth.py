"""Exercise the same league wallet code as the console, watcher and overlay, offline."""
import csv
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import arbitrage_opportunity as arb
import ascan
import wealth
import wallet_panel


D, E, C = "Divine Orb", "Exalted Orb", "Chaos Orb"
RIB = "Gnawed Rib"


class WealthTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.live = self.root / "live"
        self.live.mkdir()
        self.shared = self.root / "shared"
        self.shared.mkdir()
        self.league = dict(league="Test", start_utc="2025-01-01T00:00:00Z", end_utc=None)
        self.wallet = {D:1, E:5, C:4, RIB:1}
        self.prices = {D:1, E:0.01, C:0.1, RIB:0.2}
        self.write("league.json", self.league)
        self.write("shared/league.json", self.league)
        self.write("my_currency.json", self.wallet)
        self.write("gold.json", {"gold":50})
        self.write("snapshots/20250102T100000Z.json", dict(self.league, checked_utc="2025-01-02T10:00:00Z",
                                              divine_per_unit=self.prices))

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(data))

    def rows(self):
        with wealth.ledger(self.root).open(newline="") as file:
            return list(csv.DictReader(file))

    def test_desktop_reference_guards_only_held_uncovered_prices(self):
        with patch.object(ascan, "prices", return_value=(self.prices, {})):
            ascan.snapshot(self.root)
        fewer = self.prices.copy()
        del fewer[RIB]
        with patch.object(ascan, "prices", return_value=(fewer, {})):
            with self.assertRaisesRegex(ValueError, RIB):
                ascan.snapshot(self.root)
            self.assertEqual(len(self.rows()), 1)
            self.write("my_currency.json", {**self.wallet, RIB: 0})
            ascan.snapshot(self.root)
        self.assertEqual(wealth.report(self.root).mark["missing"], [])

    def test_scan_prices_replace_overlapping_quotes_and_preserve_bones(self):
        mark = wealth.value_wallet(self.wallet, self.prices, {D:1, E:0.005, C:0.05})
        self.assertEqual((mark["ScanPriced"], mark["Priced"], mark["Held"]), (3,4,4))
        self.assertAlmostEqual(mark["ScanDiv"], 1.225)
        self.assertAlmostEqual(mark["TotalDiv"], 1.425)
        self.assertAlmostEqual(mark["TotalEx"], 285)
        self.assertEqual(wealth.value_wallet({RIB:1}, {}, {})["TotalDiv"], None)
        with self.assertRaises(ValueError):
            wealth.value_wallet({C:-1}, self.prices, {})

    def test_quote_omens_and_renamed_forgemarks_by_current_display_name(self):
        items = {"Currency": ("exalted", E), "Abyss": ("gnawed-rib", RIB),
                 "Forgemarks": ("crimson-silver", "Sanguar Oil"),
                 "Ritual": ("omen-of-bartering", "Omen of Bartering"),
                 "Verisium": ("verisium", "Verisium"),
                 "Breach": ("breach-splinter", "Breach Splinter"),
                 "Idols": ("cat-idol", "Cat Idol")}
        for category in ascan.WALLET_CATEGORIES:
            items.setdefault(category, (category.lower(), category + " example"))
        def reply(url, params, timeout):
            key, name = items[params["type"]]
            response = Mock(url=url, headers={})
            response.json.return_value = dict(core=dict(primary="divine", rates={"exalted":200}),
                items=[dict(id=key, name=name)], lines=[dict(id=key, primaryValue=.1)])
            return response
        with patch.object(ascan.requests, "get", side_effect=reply):
            rates, sources = ascan.prices("Test")
        self.assertEqual(set(sources), set(items))
        self.assertEqual(rates[E], .005)
        self.assertEqual(rates["Sanguar Oil"], .1)
        self.assertEqual(rates["Omen of Bartering"], .1)
        self.assertEqual(rates["Verisium"], .1)
        self.assertAlmostEqual(wealth.value_wallet({"Breach Splinter": 11, "Cat Idol": 1},
                                                  rates, {})["TotalDiv"], 1.2)

    def test_reference_history_gold_and_new_wallet_column(self):
        with sqlite3.connect(self.root / "observations.sqlite3") as db:
            db.execute("CREATE TABLE wallet(balance,observed_utc)")
            db.execute("INSERT INTO wallet VALUES(100,'2025-01-02T11:00:00Z')")
        db.close()
        self.assertEqual(wealth.gold_balance(self.root)[0], 100)
        when = datetime(2025, 1, 2, 11, tzinfo=timezone.utc)
        self.assertTrue(wealth.record(self.root, self.wallet, "Reference", when=when))
        self.assertFalse(wealth.record(self.root, self.wallet, "Reference", when=when))
        changed = {**self.wallet, "Gnawed Jawbone":1, C:2}
        self.write("my_currency.json", changed)
        wealth.record(self.root, changed, "Edit")
        history = self.rows()
        self.assertEqual(len(history), 2)
        self.assertEqual(history[1]["Gnawed Jawbone"], "1")
        self.assertAlmostEqual(float(history[0]["TotalDiv"]), 1.65)
        self.assertAlmostEqual(float(history[1]["TotalDiv"]), 1.45)
        lines = wealth.display_lines(self.root, details=True)
        self.assertIn("4/5 priced  |  1 excluded", lines)
        self.assertTrue(any("Gold 100" in line for line in lines))
        self.assertTrue(any("1.4500*" in line for line in lines))

    def test_later_reference_never_used_in_earlier_replay(self):
        market = wealth.Market("Replay", 2, "2025-01-01T12:00:00+00:00", {D:1, E:.01})
        self.assertTrue(wealth.record(self.root, self.wallet, "Replay", market=market))
        self.assertFalse(wealth.record(self.root, self.wallet, "Replay", market=market))
        row, = self.rows()
        self.assertEqual(row["ReferenceUTC"], "")
        self.assertEqual(row["Priced"], "2")
        self.assertAlmostEqual(float(row["TotalDiv"]), 1.05)

    @unittest.skipUnless(sys.platform == "win32", "Windows overlay")
    def test_overlay_and_terminal_share_the_same_view(self):
        import gui
        import time
        window = Mock(valuation_timer=None, report=None, valuation_failed=False)
        window.valuations = gui.WalletRefresh(self.root)
        self.addCleanup(window.valuations.close)
        window.poll_valuations.side_effect = lambda: gui.WealthTrackerWindow.poll_valuations(window)
        with patch.multiple(gui, SETTINGS=SimpleNamespace(profile=self.root), PROFILE=self.root):
            gui.WealthTrackerWindow.update_wealth_display(window)
            deadline = time.monotonic() + 5
            while window.valuations.busy:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.005)
                window.poll_valuations()
        view = wealth.report(self.root)
        displayed = window.draw_wallet.call_args.args[0]
        self.assertEqual(displayed.history, view.history)
        self.assertEqual(displayed.wallet, view.wallet)
        self.assertEqual({k: displayed.mark[k] for k in view.mark}, view.mark)
        self.assertEqual(wealth.display_lines(self.root)[0],
                         f"{view.mark['TotalDiv']:.4f} Div  |  {view.mark['TotalEx']:.2f} Ex")
        self.assertEqual([s[2] for s in view.sources()], [1, 3])
        self.assertAlmostEqual(sum(s[3] for s in view.sources()), 1.65)
        self.assertFalse(wealth.ledger(self.root).exists())

    def test_history_denominations_reprice_without_changing_recorded_totals(self):
        when = datetime(2025, 1, 2, 11, tzinfo=timezone.utc)
        wealth.record(self.root, self.wallet, "Reference", when=when)
        self.write("snapshots/20250102T120000Z.json",
                   dict(self.league, checked_utc="2025-01-02T12:00:00Z",
                        divine_per_unit={D: 1, E: .005, C: .05, RIB: .2}))
        old, = wealth.report(self.root).history
        self.assertEqual(old.amounts(), ("1.6500", "1.4250"))
        self.assertEqual(old.amounts("Ex"), ("165.00", "285.00"))
        self.assertEqual(old.label, "Starting prices")
        self.assertEqual(len(self.rows()), 1)

    def test_session_reprices_held_units_across_midnight_and_beyond_display_history(self):
        start = datetime(2025, 1, 2, 23, 30, tzinfo=timezone.utc)
        with sqlite3.connect(self.root / "observations.sqlite3") as db:
            db.execute("CREATE TABLE wallet(balance,observed_utc)")
            db.execute("CREATE TABLE gold_sessions(id,start,ended)")
            db.execute("INSERT INTO gold_sessions VALUES ('session1',?,NULL)", (start.timestamp(),))
            # An unchanged check starts measurement before the two increases.
            db.execute("CREATE TABLE currency_checks(first_utc,bag)")
            db.execute("INSERT INTO currency_checks VALUES (?, '{}')", (start.isoformat(),))
        db.close()
        wealth.record(self.root, self.wallet, "Reference", when=start.replace(hour=18))
        moved = dict(self.wallet, **{E:9})
        wealth.record(self.root, moved, "Inventory", when=start.replace(minute=50))
        new = dict(moved, **{C:5})
        self.write("my_currency.json", new)
        stamp = start.replace(day=3,hour=0)
        wealth.record(self.root, new, "Edit", when=stamp)
        for i in range(26):
            # A replay or an unchanged edit cannot displace the opening or last change.
            wealth.record(self.root, new, "Edit", when=stamp.replace(second=i+1))
        self.write("snapshots/20250103T010000Z.json",
                   dict(self.league, checked_utc="2025-01-03T01:00:00Z",
                        divine_per_unit={D:1, E:.005, C:.025, RIB:.1}))
        wealth.record(self.root, new, "Refresh")
        view = wealth.report(self.root)
        self.assertEqual(len(view.history), 23)
        self.assertEqual(view.mark["SessionID"], "session1")
        self.assertAlmostEqual(view.mark["SessionEx"], 9)
        self.assertAlmostEqual(view.mark["ChangeEx"], 5)
        self.assertEqual(view.mark["ChangedAt"], stamp.timestamp())

    def test_net_ex_by_period_uses_confirmed_units_at_one_price(self):
        now = datetime(2026, 12, 19, 1, 30)
        changes = wealth._Changes(None, now)
        def record(minutes_ago, n, kind="Inventory"):
            t = datetime.fromtimestamp(now.timestamp()-60*minutes_ago, timezone.utc)
            changes.observe(dict(Timestamp=t.isoformat(), Event=kind, **{C:str(n)}))
        record(150, 4, "Reference")
        record(100, 6)
        record(75, 9)
        record(45, 7)
        record(30, 10)
        for kind in ("Scan", "Replay", "Refresh"):
            record(3, 999, kind)
        periods = changes.totals({C:10}, self.prices)["PeriodEx"]
        self.assertAlmostEqual(periods["30 min"], 30)
        self.assertAlmostEqual(periods["1 hour"], 10)
        self.assertAlmostEqual(periods["Today"], 40)
        self.assertAlmostEqual(periods["2 hours"], 60)
        self.assertAlmostEqual(periods["League"], 60)
        self.assertNotIn("Lifetime", periods)
        self.assertIsNone(changes.totals({C:10}, {E:.01})["PeriodEx"]["1 hour"])
        self.assertAlmostEqual(changes.totals({C:10}, {E:.01,C:.02})["PeriodEx"]["1 hour"], 2)

    def test_change_ignores_replays_and_hides_unpriced_movements(self):
        diff = wealth._Changes(("s", 1, None))
        def record(kind, n, other):
            diff.observe(dict(Timestamp="2025-01-03T00:00:00Z", Event=kind,
                              Other=str(other), **{E:str(n)}))
        record("Inventory", 4, 1)
        record("Replay", 400, 10)
        record("Scan", 401, 20)
        self.assertIsNone(diff.totals({E:4, "Other":1}, self.prices)["ChangeEx"])
        record("Inventory", 6, 1)
        self.assertAlmostEqual(diff.totals({E:6, "Other":1}, self.prices)["SessionEx"], 2)
        record("Inventory", 1, 2)
        self.assertIsNone(diff.totals({E:1, "Other":2}, self.prices)["ChangeEx"])

    def test_history_scrolling_and_switch(self):
        self.assertEqual(wallet_panel.history_range(0, 0, wallet_panel.HEIGHT), (0, 0))
        self.assertEqual(wallet_panel.history_range(23, -1, wallet_panel.HEIGHT), (0, 5))
        self.assertEqual(wallet_panel.history_range(23, 500, wallet_panel.HEIGHT), (18, 23))
        self.assertEqual(wallet_panel.history_range(23, 8, wallet_panel.MIN_HEIGHT), (8, 9))
        self.assertEqual(wallet_panel.unit_at(680, 38), "Div")
        self.assertEqual(wallet_panel.unit_at(750, 38), "Ex")
        self.assertIsNone(wallet_panel.unit_at(750, 307))

    @unittest.skipUnless(sys.platform == "win32", "Uses Windows fonts")
    def test_render_empty_partial_and_long_history_without_opening_windows(self):
        from PIL import ImageChops
        self.write("my_currency.json", {"Unpriced": 1})
        blank = wealth.report(self.root)
        self.assertIsNone(blank.mark["TotalDiv"])
        self.assertEqual(wallet_panel.render(blank).size, (800, 330))
        self.write("my_currency.json", {D: 125684, "Unpriced": 1})
        for _ in range(6):
            wealth.record(self.root, self.wallet, "Edit")
        view = wealth.report(self.root)
        div = wallet_panel.render(view, first=5, height=wallet_panel.MIN_HEIGHT)
        ex = wallet_panel.render(view, unit="Ex", first=5, height=wallet_panel.MIN_HEIGHT)
        self.assertEqual(div.size, (800, wallet_panel.MIN_HEIGHT))
        # The headline and history both switch, but timestamps stay fixed.
        diff = ImageChops.difference(div, ex)
        self.assertIsNone(diff.crop((0, 50, 250, 155)).getbbox())
        self.assertIsNotNone(diff.crop((190, 0, 540, 48)).getbbox())
        self.assertIsNotNone(diff.crop((390, 124, 800, 158)).getbbox())
        blocked = wallet_panel.render(view, first=5, height=wallet_panel.MIN_HEIGHT, status="Move cursor")
        self.assertIsNotNone(ImageChops.difference(div, blocked).crop((170, 158, 390, 194)).getbbox())

    def test_only_complete_live_batches_advance_wealth_even_without_trades(self):
        self.write("shared/trade_config.json", {"trade_sessions":[
            {"base_currency":D,"target_currencies":[E,C]}]})
        import scan_protocol as protocol
        now = datetime.now(timezone.utc)
        config = json.loads((self.shared/"trade_config.json").read_text())
        def complete(scan):
            self.write("shared/run_state.json", dict(session="a", last_scan_id=scan, league="Test",
                       started=now.timestamp()-10, pairs=protocol.pairs(config), service="ocr", phase="finished"))
            self.write("shared/ocr_complete.json", dict(session="a", latest_complete_scan=scan,
                       service="ocr", status="complete", processed=2, expected=2))
            self.write("shared/ocr_status.json", dict(league="Test", service="ocr", ready=True,
                       version=protocol.PROTOCOL, at=now.timestamp()))
        complete(4)
        # Two pairs with no profitable cycle. Both produce valid benchmarks.
        frame = arb.pd.DataFrame([
            dict(scan_id=4,currency_have=D,currency_want=item,lot_id=item,trade_type=side,
                 row_num=1,ratio=rate,stock=200,timestamp_utc=now.isoformat())
            for item,price in [(E,200),(C,20)]
            for side,rate in [("available_trades",price-1),("competing_trades",price)]])
        data = self.shared / "market_data.csv"
        frame.to_csv(data,index=False)
        with patch.multiple(arb, check_captures=Mock(), SETTINGS=SimpleNamespace(profile=self.root,session="a"),
                            PROFILE=self.root, SHARED=self.shared, DATA_FILE=data,
                            MY_CURRENCY_FILE=self.root/"my_currency.json",
                            ARBITRAGE_ALERT_FILE=self.shared/"alert.json",
                            OPPORTUNITY_LOG_FILE=self.live/"opportunities.csv",
                            ROBUST_RATES_LOG_FILE=self.live/"robust_rates_log.csv"):
            arb.run_analysis(4)
            self.assertFalse((self.live/"opportunities.csv").exists())
            self.assertEqual(len(self.rows()), 1)
            complete(5)
            frame.iloc[:-1].assign(scan_id=5).to_csv(data,index=False)
            arb.run_analysis(5)
            self.assertIn("problem", json.loads((self.shared/"alert.json").read_text()))
            self.assertEqual(len(self.rows()), 1)
        lines = wealth.display_lines(self.root)
        self.assertEqual(lines[0], "1.4250 Div  |  285.00 Ex")
        self.assertTrue(any("Scan 4" in line for line in lines))
        sources = list(wealth.report(self.root).sources())
        self.assertEqual([(s[0], s[2]) for s in sources], [("Scan 4", 3), ("poe.ninja", 1)])
        self.assertAlmostEqual(sum(s[3] for s in sources), 1.425)
        # A reference refresh and a manual edit reuse the same price precedence.
        with patch.object(ascan, "prices", return_value=(self.prices, {})):
            result = json.loads(ascan.snapshot(self.root).read_text())
        self.assertAlmostEqual(result["priced_exalted"], 165)
        self.assertAlmostEqual(float(self.rows()[-1]["TotalEx"]), 285)
        self.assertEqual(wealth.display_lines(self.root)[0], lines[0])
        wealth.record(self.root, self.wallet, "Edit")
        self.assertEqual([r["Event"] for r in self.rows()], ["Scan","Refresh","Edit"])
        self.assertEqual(len({r["TotalDiv"] for r in self.rows()}), 1)
        self.assertTrue(any("1.4250" in line for line in wealth.display_lines(self.root)))
        # A valid-looking but truncated later batch must not displace scan 4.
        with (self.live / "robust_rates_log.csv").open("a") as out:
            out.write("2026-12-18T20:00:00Z,6,Divine Orb,1,Divine Orb\n")
        market = wealth.Market("Scan", 6, datetime.now(timezone.utc).isoformat(),
                               {D:1, E:.004, C:.04})
        wealth.record(self.root, self.wallet, "Scan", market=market)
        self.assertEqual(wealth.recent(self.root)[1].scan_id, 4)
