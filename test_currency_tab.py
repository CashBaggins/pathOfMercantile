"""Offline tests using synthetic arrangements of the calibrated game glyphs."""
import csv
import contextlib
import io
import json
from hashlib import blake2b
import sqlite3
from datetime import datetime, timezone
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

import ascan
import bag_units
import currency_catalog
import stack_marks
import stack_stencils
import arbitrage_opportunity as arb
from ascan_settings import PROFILE, expected_pairs, read_json
from balance_audit import audit_rows
from currency_tab import (ANCHORS, BAG, FIXED, FLEX, PACK, TAB, VACANCIES, WALLET_FRAME, BagTracker,
                          BalanceSync, Reader, Reading, ScreenSource, TIER_SLOTS, crop, empty_features)
import wealth


D, E, C, A = "Divine Orb", "Exalted Orb", "Chaos Orb", "Orb of Alchemy"


class PresetTests(unittest.TestCase):
    def test_scan_five_excludes_a_profitable_mark_with_missing_alchemy(self):
        books = {C: {A: {"available_trades": [(9.33,3892)]},
                     E: {"competing_trades": [(14.2,85)]}},
                 E: {A: {"competing_trades": [(1/1.64,72), (1/1.5,480)]}}}
        fees = {A:200, E:120, C:160}
        route = [dict(have=A, want=E, type="sell"), dict(have=E, want=C, type="sell"),
                 dict(have=C, want=A, type="buy")]
        result, cost, log = arb.simulate_path(route, books, 16, fees)
        self.assertEqual((dict(result), cost), ({A:9, E:11, C:0}, 5080))
        self.assertIsNone(arb.recover_principal(result, A, 16, 0, books, fees, log))
        result, cost, log = arb.simulate_path(route[2:] + route[:2], books, 5, fees)
        self.assertEqual((dict(result), cost), ({C:5, A:0, E:4}, 19000))
        self.assertEqual(arb.recover_principal(result, C, 5, 0, books, fees, log), 0)

    def test_funding_requires_buyback_depth_and_charges_only_restored_divines(self):
        path = [dict(have=A, want=E), dict(have=E, want=C), dict(have=C, want=A)]
        self.assertIn((1, 16, 0), list(arb.funding_sizes(path, 16, 2)))
        self.assertIn((1, 16, 2), list(arb.funding_sizes(path, 16, 2)))
        direct = path + [dict(have=D, want=A)]
        self.assertTrue(all(funding == 0 for _,_,funding in arb.funding_sizes(direct, 16, 2)))
        result = {A:520, E:3, D:1}
        prices = [(250,1)]
        books = {D:{A:{"competing_trades":prices}}}
        self.assertIsNone(arb.recover_principal(result, A, 16, 3, books, {D:800}, []))
        self.assertEqual(result, {A:520, E:3, D:1})
        prices.append((254,10))
        self.assertEqual(arb.recover_principal(result, A, 16, 3, books, {D:800}, []), 1600)
        self.assertEqual(result, {A:16, E:3, D:3})

    def test_alchemy_config_and_revert_preserve_timing(self):
        with tempfile.TemporaryDirectory() as root, patch.object(ascan, "check_live"):
            path = Path(root)
            live = path / "live"
            live.mkdir()
            shared = path / "shared"
            shared.mkdir()
            (shared / "pending").mkdir()
            for suffix in (".json", ".alchemy.json", ".alchemy-capped.json", ".vaal.json"):
                name = "trade_config" + suffix
                (path / name).write_bytes((PROFILE / name).read_bytes())
            original = read_json(path / "trade_config.json")
            original["cycle_wait_seconds"] = 97
            active = shared / "trade_config.json"
            active.write_text(json.dumps(original))
            ascan.set_preset("alchemy", path, shared)
            self.assertEqual(expected_pairs(read_json(active)),
                             {(D, C), (D, E), (C, E), (D, A), (C, A), (E, A)})
            self.assertEqual(read_json(active)["cycle_wait_seconds"], 97)
            old = expected_pairs(read_json(active))
            ascan.set_preset("vaal", path, shared)
            expanded = read_json(active)
            self.assertEqual(expected_pairs(expanded), old | {(k, "Vaal Orb") for k in (D,C,E)})
            self.assertEqual(expanded["trade_limits"], {"max_gold": 50000, "max_divines": 1})
            self.assertEqual(expanded["cycle_wait_seconds"], 97)
            ascan.set_preset("alchemy-capped", path, shared)
            limited = read_json(active)
            self.assertEqual(expected_pairs(limited), old)
            self.assertEqual(limited["trade_limits"], expanded["trade_limits"])
            self.assertEqual(limited["cycle_wait_seconds"], 97)
            self.assertEqual(limited["number_of_cycles"], original["number_of_cycles"])
            with self.assertRaises(ValueError):
                expected_pairs(dict(expanded, trade_limits={"max_gold": -1, "max_divines": 1}))
            (shared / "run_state.json").write_text('{"last_scan_id": 4}')
            with self.assertRaises(ValueError):
                ascan.set_preset("starter", path, shared)
            (live / "last_processed.json").write_text('{"last_processed_id": 4}')
            ascan.set_preset("starter", path, shared)
            self.assertEqual(read_json(active), original)

    def test_vaal_search_retains_every_start_and_stops_at_four_legs(self):
        pairs = expected_pairs(read_json(PROFILE/"trade_config.vaal.json"))
        currencies = {c for pair in pairs for c in pair}
        graph = {c:{} for c in currencies}
        for a,b in pairs:
            for have, want in ((a,b), (b,a)):
                graph[have][want] = dict(have=have, want=want, weight=-.01)
        paths = arb.candidate_paths(graph, currencies)
        # Without Vaal/Alchemy, seven triangles and nine distinct four-leg
        # cycles remain, each in two directions and from every starting point.
        self.assertEqual(sum(len(p)==3 for p in paths), 7*2*3)
        self.assertEqual(sum(len(p)==4 for p in paths), 9*2*4)
        self.assertEqual(len(paths), 114)
        self.assertEqual([n for _,n in arb.sizes(75,0)],list(range(1,76)))

    def test_budget_checks_full_route_and_limits_divines_without_changing_the_wallet(self):
        # Scan 6 sizing. Only a Divine start is funded.
        frame = arb.pd.DataFrame([
            dict(currency_have=h, currency_want=w, trade_type=side,row_num=1,ratio=r,stock=1000)
            for h,w,buy,sell in [(D,C,18,19),(C,A,12,13),(D,A,150,155)]
            for side,r in [("available_trades",buy),("competing_trades",sell)]])
        with (tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()),
              patch.object(arb,"SETTINGS",ascan.get_settings().model_copy(update={"profile":None})),
              patch.object(arb,"load_and_filter_data",return_value=frame),
              patch.object(arb,"MY_CURRENCY_FILE",Path(tmp)/"wallet.json"),
              patch.object(arb,"append_to_csv"), patch.object(arb,"publish_alert") as publish):
            arb.MY_CURRENCY_FILE.write_text(json.dumps({D:2}))
            for gold, divines, eligible in [(50000,1,True),(46880,1,True),(46879,1,False),(50000,0,False)]:
                arb.run_analysis(6,replay_limits=dict(max_gold=gold,max_divines=divines))
                alert = publish.call_args.args[0]
                self.assertEqual(alert["profitable"],eligible)
                if eligible:
                    self.assertEqual(alert["best_loop"]["investment"],1)
                    self.assertEqual(alert["best_loop"]["gold_cost"],46880)
            self.assertEqual(read_json(arb.MY_CURRENCY_FILE), {D:2})

    def test_four_currency_graph_includes_overlapping_funded_triangles(self):
        frame = arb.pd.DataFrame([
            dict(currency_have=have, currency_want=want, trade_type=side, row_num=1, ratio=rate, stock=500)
            for have, want, buy, sell in [(D,E,268,269), (D,C,19.6,19.65), (C,E,14,14.4),
                                           (D,A,240,242), (C,A,11,11.2), (E,A,.64,.65)]
            for side, rate in [("available_trades", buy), ("competing_trades", sell)]])
        graph, books, currencies = arb.build_market_and_graph(frame)
        paths = {tuple(step["have"] for step in p): p for p in arb.candidate_paths(graph, currencies)}
        for key in [(D,A,E), (D,A,C), (A,E,C), (E,C,A), (C,A,E), (D,A,C,E)]:
            self.assertIn(key, paths)
        self.assertEqual([n for _, n in arb.sizes(16, 0)], list(range(1, 17)))
        result, cost, _ = arb.simulate_path(paths[A,E,C], books, 10, {C:160, E:120, A:200})
        self.assertEqual(result[A], 11)
        self.assertEqual(result[E], 0)
        self.assertEqual(cost, 15*120 + 160 + 11*200)


class CurrencyTabTests(unittest.TestCase):
    def setUp(self):
        self.reader = Reader()
        self.frame = np.full((1440, 2560, 3), 28, dtype=np.uint8)
        # Declare the fixture's empty artwork explicitly. Uniform dark pixels
        # have no such meaning on the live desktop.
        blank = blake2b(bytes([28]) * (60*60*3), digest_size=16).hexdigest()
        self.enterContext(patch.dict(VACANCIES, bag=[blank], flex=[blank],
                                     fixed=dict.fromkeys({**FIXED, **TIER_SLOTS}, blank)))
        for box, ref in zip(ANCHORS, self.reader.anchors):
            x,y,r,b = box
            self.frame[y:b, x:r] = ref
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "league.json").write_text('{"league":"Test","start_utc":"2025-01-01T00:00:00Z"}')
        self.wallet = self.root / "my_currency.json"
        self.before = {D: 1, E: 5, A: 15, "Manual": 99}
        self.wallet.write_text(json.dumps(self.before))
        self.stack(FIXED[D], D, 1)
        self.stack(FIXED[A], A, 16)
        self.stack(FIXED[E], E, 5)

    def stack(self, pos, name, count, gap=2):
        x, y = pos
        self.frame[y+26:y+61, x+8:x+61] = self.reader.icons[name]
        x += 7
        for digit in str(count):
            mask = self.reader.digits[digit]
            h,w = mask.shape
            self.frame[y+7:y+7+h, x:x+w][mask] = 255
            x += w+gap

    def test_dim_stack_never_saves_zero_even_after_repeated_checks(self):
        name = "Artificer's Orb"
        x, y = FIXED[name]
        tile = self.frame[y:y+68,x:x+68]
        self.stack((x, y), name, 15)
        good = self.reader.from_image(self.frame)
        self.assertFalse(good.warnings)
        saved = good.combined({})
        self.wallet.write_text(json.dumps(saved))
        sync = BalanceSync(self.root)
        original = tile.copy()
        for peak in (16, 28, 69, 110, 135):
            tile[:] = original.astype(np.uint16) * peak // 255
            for _ in range(4):
                dim = self.reader.from_image(self.frame)
                self.assertIn("unverified vacancy", dim.warnings[0])
                self.assertFalse(sync.observe(dim))
            self.assertTrue(sync.pending)
            self.assertEqual(read_json(self.wallet), saved)
        audit = wealth.last_read(self.root)
        self.assertNotIn(name, audit["stash"])
        self.assertIn(name, audit["coverage"]["deferred"])
        tile[:] = original
        for _ in range(3):
            sync.observe(self.reader.from_image(self.frame))
        self.assertFalse(sync.pending)
        self.assertEqual(read_json(self.wallet), saved)
        tile[:] = 28
        for _ in range(3):
            sync.observe(self.reader.from_image(self.frame))
        self.assertFalse(sync.pending)
        self.assertEqual(read_json(self.wallet)[name], 0)

    def test_blank_cache_rechecks_dark_count_area_and_respects_position(self):
        for position in (BAG[0], FLEX[0], FIXED[E], next(iter(TIER_SLOTS.values()))):
            x,y = position
            slot = self.frame[y:y+68, x:x+68]
            slot[:] = 28
            self.assertFalse(self.reader.from_image(self.frame).warnings)
            slot[8:20, 8:11] = 69
            self.assertTrue(self.reader.from_image(self.frame).warnings)
            if position in BAG:
                self.assertIsNone(self.reader.read_bag(crop(self.frame, PACK)))
            slot[:] = 28
            self.assertFalse(self.reader.from_image(self.frame).warnings)

    def test_raised_digits_all_rows_and_repeated_bag_checks(self):
        item = "Scroll of Wisdom"
        for row in range(5):
            x, y = BAG[row * 12 + 11]
            tile = self.frame[y:y+68, x:x+68]
            for n in range(1, 41):
                tile[:] = 28
                tile[26:61, 8:61] = self.reader.icons[item]
                col = 8
                for digit in str(n):
                    glyph = self.reader.digits[digit]
                    h, w = glyph.shape
                    top = (3 if digit in "68" else 5) + (row % 2)
                    tile[top:top+h, col:col+w][glyph] = 255
                    col += w + row
                self.assertEqual(self.reader.count(tile, item), n, (row, n))
                if n in (16, 18, 26, 28, 36, 38):
                    self.assertEqual(self.reader.read_bag(crop(self.frame, PACK)), {item: n})
                    result = self.reader.from_image(self.frame)
                    self.assertEqual((result.bag[item], result.warnings), (n, ()))
            tile[:] = 28

    def test_clipped_suffix_never_saves_the_prefix(self):
        x, y = BAG[-1]
        tile = self.frame[y:y+68,x:x+68]
        item = "Scroll of Wisdom"
        tile[26:61, 8:61] = self.reader.icons[item]
        for suffix in "68":
            for lost in (0, 3, 9, 12, 14):
                tile[:26] = 28
                first, second = self.reader.digits["3"], self.reader.digits[suffix]
                tile[5:20,8:16][first] = 255
                top = 3 if lost else 0
                tile[top:top+16,17:27][second] = 255
                tile[:top+lost,17:27] = 28
                self.assertIsNone(self.reader.read_bag(crop(self.frame, PACK)))
                reading = self.reader.from_image(self.frame)
                self.assertIn("Bag R5 C12 (Scroll of Wisdom)", reading.warnings)
                sync = BalanceSync(self.root)
                for _ in range(4):
                    sync.observe(reading)
                self.assertEqual(read_json(self.wallet), {**self.before, A: 16})
                self.assertNotIn(item, sync.audit["bag"])
                self.assertIsNone(sync.checked)

    def test_real_transfer_and_spending_can_look_like_a_prefix_after_restart(self):
        import campaign_gold
        item = "Scroll of Wisdom"
        saved = {**self.before,item:38}
        self.wallet.write_text(json.dumps(saved))
        with contextlib.closing(sqlite3.connect(self.root / "observations.sqlite3")) as db:
            campaign_gold.initialize(db)
        def check(sync, stash, bag, warnings=()):
            sync.observe(None)
            reading = Reading({item:stash}, {item:bag}, warnings)
            for _ in range(4):
                sync.observe(reading)
        sync = BalanceSync(self.root)
        check(sync, 38, 0)
        for stash, bag in ((0,3), (3,0)):
            sync = BalanceSync(self.root)
            last = sync.last_read
            check(sync, stash, bag, ("Bag R1 C1 (Scroll of Wisdom)",))
            self.assertTrue(sync.pending)
            self.assertEqual(sync.last_read, last)
            self.assertEqual(read_json(self.wallet), saved)
            check(sync, stash, bag)
            self.assertFalse(sync.pending)
            self.assertEqual(read_json(self.wallet)[item], 3)
            check(sync, stash and 38, bag and 38)
            self.assertEqual(read_json(self.wallet), saved)
        check(sync, 28, 8)  # Two genuinely used, ten removed from stash.
        self.assertFalse(sync.pending)
        self.assertEqual(read_json(self.wallet)[item], 36)

    def test_wallet_diagnostics_are_slot_only_and_hold_bad_counts(self):
        from capture_evidence import Evidence
        from PIL import Image
        item = "Scroll of Wisdom"
        x, y = BAG[-1]
        self.stack((x, y), item, 38)
        pack = crop(self.frame, PACK)
        tab = crop(self.frame, TAB)
        with patch.dict("os.environ", POM_CAPTURE_EVIDENCE="1"), Evidence(self.root, "currency") as store:
            broken = pack.copy()
            broken[:100] = 0
            self.assertIsNone(self.reader.read(tab, broken, evidence=store, at="a"))
            self.assertIsNone(store.thread)
            for _ in range(3):
                self.assertEqual(self.reader.read(tab, pack, evidence=store, at="b").bag[item], 38)
            self.frame[y:y+26, x:x+65] = 0
            self.assertIsNone(self.reader.read_bag(pack, evidence=store, at="c"))
        bag = []
        for path in sorted(store.folder.glob("*.png")):
            with Image.open(path) as img:
                self.assertEqual(img.size, (68,68))
                row = json.loads(img.info["observation"])
                if row["source"] == "bag":
                    self.assertEqual(row["origin"], [x,y])
                    bag.append((row["utc"],row["value"],row["reason"],row["paired"]))
        self.assertEqual(bag, [("b",38,None,True), ("c",None,"digits",False)])

    def test_touching_stack_digits_and_repeats(self):
        x, y = BAG[0]
        tile = self.frame[y:y+68, x:x+68]
        for number in range(10, 1000):
            tile[:] = 28
            self.stack((x, y), A, number, gap=0)
            self.assertEqual(self.reader.count(tile), number, str(number))
        self.assertIsNone(self.reader.read_bag(crop(self.frame, PACK)))
        tile[:] = 28
        self.stack((x, y), A, 11, gap=0)
        self.stack(FIXED[E], E, 555, gap=0)
        reading = self.reader.from_image(self.frame)
        self.assertEqual((reading.bag[A], reading.stash[E], reading.warnings), (11, 555, ()))

    def test_inventory_caps_apply_to_each_square_only(self):
        x, y = BAG[0]
        tile = self.frame[y:y+68, x:x+68]
        for name in self.reader.tracked:
            cap = stack_marks.LIMITS[name]
            base = stack_marks.TIERS.get(name, (name, 1))[0]
            for n in ((1, cap, cap+1) if cap < 10000 else (1, 999, 1000)):
                tile[:] = 28
                self.stack(BAG[0], base, n)
                self.assertEqual(self.reader.read_count(tile, name, panel="tab"), (n, None), name)
                expected = (n, None) if n <= cap else (None, f"over limit {n}/{cap}")
                self.assertEqual(self.reader.read_count(tile, name, panel="bag"), expected, name)
        tile[:] = 28
        for pos in BAG[:2]:
            self.stack(pos, D, 10)
        self.assertEqual(self.reader.read_bag(crop(self.frame, PACK)), {D: 20})
        tile[:] = 28
        self.stack(BAG[0], D, 11)
        reading = self.reader.from_image(self.frame)
        self.assertIn("over limit 11/10", reading.warnings[0])
        self.assertIsNone(self.reader.read_bag(crop(self.frame, PACK)))
        sync = BalanceSync(self.root)
        self.assertEqual([sync.observe(reading) for _ in range(4)], [False, False, True, False])
        self.assertNotIn(D, sync.audit["stash"])
        self.assertEqual(read_json(self.wallet), {**self.before, A: 16})

    def test_tier_badges_and_transfers(self):
        self.assertEqual(set(TIER_SLOTS), set(self.reader.empty_tiers))
        for i, (name, (base, tier)) in enumerate(stack_marks.TIERS.items()):
            x, y = BAG[i]
            self.stack(BAG[i], base, 1)
            tile = self.frame[y:y+68, x:x+68]
            tile[42:62, 45:65] = 0
            for left in range(59, 59-6*tier, -6):
                tile[45:59,left:left+3] = 255
            self.assertEqual(self.reader.identify(tile, None, bag=True)[0], name)
            self.assertIsNone(self.reader.identify(tile, base)[0])
            partial = tile.copy()
            partial[45:54,59-6*(tier-1):62-6*(tier-1)] = 0
            self.assertIsNone(self.reader.identify(partial, None, bag=True)[0])
        expected = {name: 1 for name in TIER_SLOTS}
        self.assertEqual(self.reader.read_bag(crop(self.frame, PACK)), expected)
        before = self.reader.from_image(self.frame)
        self.assertFalse(before.warnings)
        for (x,y), (u,v) in zip(BAG, TIER_SLOTS.values()):
            self.frame[v:v+68,u:u+68] = self.frame[y:y+68,x:x+68]
            self.frame[y:y+68,x:x+68] = 28
        after = self.reader.from_image(self.frame)
        self.assertFalse(after.warnings)
        self.assertEqual(after.bag[E], 0)
        self.assertEqual(after.stash[E], 5)
        for name in expected:
            self.assertEqual((before.bag[name], before.stash[name]), (1, 0))
            self.assertEqual((after.bag[name], after.stash[name]), (0, 1))

    def test_abyss_bones_survive_deposit_without_merging_tiers(self):
        names = [f"{tier} {part}" for tier in ("Gnawed", "Preserved", "Ancient")
                 for part in ("Jawbone", "Rib", "Collarbone")]
        names.extend(("Preserved Cranium", "Preserved Vertebrae", "Altered Collarbone"))
        expected = {name: i for i, name in enumerate(names, 2)}
        expected["Preserved Jawbone"] = 1
        slots = BAG[44:56]  # Preserved Jawbone in row 4, column 12, then Extra 4.
        for pos, (name, count) in zip(slots, expected.items()):
            self.stack(pos, name, count)
        self.assertEqual(self.reader.read_bag(crop(self.frame, PACK)), expected)
        before = self.reader.from_image(self.frame)
        self.assertFalse(before.warnings)
        for (x, y), (u, v) in zip(slots, FLEX):
            self.frame[v:v+68, u:u+68] = self.frame[y:y+68, x:x+68]
            self.frame[y:y+68, x:x+68] = 28
        after = self.reader.from_image(self.frame)
        self.assertFalse(after.warnings)
        self.assertEqual(after.combined(self.before), before.combined(self.before))
        for name, count in expected.items():
            self.assertEqual((after.stash[name], after.bag[name]), (count, 0), name)

    def test_inventory_references_compete_against_entire_catalog(self):
        x, y = BAG[0]
        tile = self.frame[y:y+68, x:x+68]
        for name, icon in list(self.reader.icons.items()) + list(self.reader.bag_icons.items()):
            tile[:] = 28
            self.stack(BAG[0], name, 1)
            tile[26:61,8:61] = icon
            if name in bag_units.references()[1]:
                # Keep testing the original winner and the printed numeral.
                # A fabricated count on an incomplete quest sprite cannot
                # establish that a tradable instance is in the bag.
                self.assertEqual(self.reader.identify(tile, None, bag=True)[0], name)
                self.assertEqual(self.reader.read_count(tile, name, panel="bag"), (1, None))
                self.assertIsNone(self.reader.read_bag(crop(self.frame, PACK)), name)
                self.assertEqual(self.reader.read_slot(tile, BAG[0], None, bag=True)[:3],
                                 (name, None, "unverified unit"))
            else:
                self.assertEqual(self.reader.read_bag(crop(self.frame, PACK)), {name: 1}, name)

    def test_wider_bag_columns_retry_icon_only_and_require_a_clear_leader(self):
        import cv2
        item = "Preserved Jawbone"
        x, y = BAG[-3]
        tile = self.frame[y:y+68, x:x+68]
        self.stack((x, y), item, 1)
        # One extra sprite pixel and fractional vertical sampling. Keep the
        # native numeral untouched so a rescaled count would fail.
        art = cv2.resize(tile[24:], (69, 44), interpolation=cv2.INTER_AREA)[:, :68]
        tile[24:] = cv2.addWeighted(art, .54, np.roll(art, 1, axis=0), .46, 0)
        for pos in (BAG[0], BAG[-1]):
            self.assertIsNone(self.reader.identify(tile, None, bag=True, position=pos)[0])
        for pos in (BAG[4], BAG[-3]):
            self.assertEqual(self.reader.identify(tile, None, bag=True, position=pos)[0], item)
        self.assertIsNone(self.reader.identify(tile, None, position=BAG[4])[0])
        self.assertEqual(self.reader.read_bag(crop(self.frame, PACK)), {item: 1})
        self.reader.icons["lookalike"] = self.reader.icons[item].copy()
        self.assertIsNone(self.reader.identify(tile, None, bag=True, position=BAG[4])[0])

    def test_alchemy_inventory_variant_is_scoped_to_the_bag(self):
        x, y = BAG[-2]
        self.stack((x, y), A, 1)
        tile = self.frame[y:y+68, x:x+68]
        tile[26:61, 8:61] = self.reader.bag_icons[A]
        self.assertIsNone(self.reader.identify(tile, None)[0])
        self.assertEqual(self.reader.read_bag(crop(self.frame, PACK)), {A: 1})
        self.assertEqual(self.reader.from_image(self.frame).combined(self.before)[A], 17)

    def test_rounded_suffixes_never_enter_wallet(self):
        x, y = FLEX[1]
        tile = self.frame[y:y+68, x:x+68]
        for label in ("1K", "12K", "49.5K"):
            tile[:] = 28
            tile[26:61,8:61] = self.reader.icons["Verisium"]
            left = 7
            for ch in label[:-1]:
                if ch == ".":
                    tile[19:21,left-1:left+1] = 255
                    left += 2
                    continue
                glyph = self.reader.digits[ch]
                h, w = glyph.shape
                tile[7:7+h,left:left+w][glyph] = 255
                left += w + 2
            if "." in label:
                self.assertEqual(self.reader.read_count(tile, "Verisium", panel="tab"),
                                 (None, f"decimal {label[:-1]}"))
            tile[7:21, left:left+2] = 255
            for i in range(14):
                arm = left + 2 + abs(6-i)
                tile[7+i,arm:arm+3] = 255
            self.assertEqual(self.reader.read_count(tile, "Verisium", panel="tab"),
                             (None, f"abbreviated {label}"))
            reading = self.reader.from_image(self.frame)
            self.assertIn(f"abbreviated {label}", reading.warnings[0])
            self.assertIsNone(self.reader.count(tile, "Verisium", panel="bag"))
        sync = BalanceSync(self.root)
        self.assertEqual([sync.observe(reading) for _ in range(4)], [False, False, True, False])
        self.assertNotIn("Verisium", sync.audit["stash"])
        self.assertEqual(read_json(self.wallet), {**self.before, A: 16})

    def test_bag_alone_requires_clear_stacks_and_a_stable_visit(self):
        tracker = BagTracker()
        pack = crop(self.frame, PACK)
        self.assertEqual(self.reader.read_bag(pack), {})
        self.stack(BAG[8], E, 2)
        self.stack(BAG[21], E, 3)
        self.native_stack(BAG[22], "Greater Essence of the Mind")
        view = dict(counts=self.reader.read_bag(pack), stash=False)
        self.assertEqual(view["counts"], {E:5, "Greater Essence of the Mind":1})
        for sample in (view, view, None, view, view):
            self.assertIsNone(tracker.observe(sample))
        self.assertEqual(tracker.observe(view), view)
        self.assertEqual(tracker.status, "Bag checked")
        x, y = BAG[8]
        self.frame[y:y+27,x:x+68] = 28
        self.assertIsNone(self.reader.read_bag(pack))
        self.stack(BAG[8], E, 4)
        changed = dict(counts=self.reader.read_bag(pack), stash=False)
        with patch("currency_tab.time.monotonic", side_effect=[10,10.12,14,14.12,14.24,14.36]):
            for _ in range(4):
                self.assertIsNone(tracker.observe(changed))
            with patch("builtins.print") as log:
                self.assertEqual(tracker.observe(changed), changed)
                self.assertEqual(tracker.observe(changed), changed)
                log.assert_called_once()
        self.assertEqual(tracker.status, "Bag +2 Exalted")
        self.assertEqual(read_json(self.wallet), self.before)
        self.assertFalse(wealth.ledger(self.root).exists())
        self.assertIsNone(tracker.observe(dict(changed, stash=True)))
        x,y,u,v = ANCHORS[4]
        self.frame[y:v,x:u] = 0
        self.assertIsNone(self.reader.read_bag(pack))

    def test_partially_covered_zero_does_not_turn_twenty_into_two(self):
        x, y = BAG[0]
        tile = self.frame[y:y+68, x:x+68]
        self.stack((x, y), A, 20)
        self.assertEqual(self.reader.count(tile, A), 20)
        tile[15:26, 17:28] = 28
        self.assertIsNone(self.reader.count(tile, A))
        self.assertIn("Bag R1 C1", str(self.reader.from_image(self.frame).warnings))

    def test_uncertain_joined_suffix_holds_entire_wallet(self):
        x, y = BAG[0]
        self.stack((x, y), A, 271, gap=0)
        self.frame[y+7:y+20, x+18:x+21] = 255
        reading = self.reader.from_image(self.frame)
        self.assertIn("Bag R1 C1", str(reading.warnings))
        sync = BalanceSync(self.root)
        for _ in range(3):
            self.assertFalse(sync.observe(reading))
        self.assertTrue(sync.pending)
        self.assertEqual(read_json(self.wallet), self.before)

    def test_two_digit_exalted_highlight_requires_exact_art(self):
        x, y = FIXED[E]
        tile = self.frame[y:y+68, x:x+68]
        tile[:26] = 28
        self.stack((x,y), E, 12, gap=3)
        tile[:28,24:65] = self.reader.backgrounds[E][:, -41:]
        self.assertIsNone(self.reader.count(tile))
        self.assertIsNone(self.reader.count(tile, A))
        reading = self.reader.from_image(self.frame)
        self.assertEqual((reading.stash[E], reading.warnings), (12, ()))
        tile[22,24] ^= 1
        uncertain = self.reader.from_image(self.frame)
        self.assertIn("Tab (Exalted Orb · count)", uncertain.warnings)
        sync = BalanceSync(self.root)
        self.assertEqual([sync.observe(uncertain) for _ in range(3)], [False, False, True])
        self.assertEqual(sync.display_status("Reading"), "Partial · Exalted held")
        self.assertEqual(read_json(self.wallet), {**self.before, A: 16})
        for _ in range(3):
            saved = sync.observe(reading)
        self.assertTrue(saved)
        self.assertEqual(read_json(self.wallet)[E], 12)

    def test_resin_highlight_needs_intact_art_after_a_real_one(self):
        name = "Sanguar Resin"
        x, y = FLEX[4]
        tile = self.frame[y:y+68, x:x+68]
        self.stack(FLEX[4], name, 1)
        tile[:26, :] = 28
        one = self.reader.digits["1"]
        tile[7:7+one.shape[0], 6:11][one] = 255
        tile[:28, 11:65] = self.reader.backgrounds[name]
        self.assertIsNone(self.reader.count(tile))
        self.assertIsNone(self.reader.count(tile, "Sanguar Oil"))
        self.assertEqual(self.reader.count(tile, name), 1)
        self.assertEqual(self.reader.from_image(self.frame).stash[name], 1)
        tile[5, 18, 0] ^= 1
        self.assertIsNone(self.reader.count(tile, name))
        self.assertIn("Extra 5 (Sanguar Resin)", self.reader.from_image(self.frame).warnings)
        for quantity in range(10, 20):
            tile[:26, :] = 28
            self.stack(FLEX[4], name, quantity)
            self.assertEqual(self.reader.count(tile, name), quantity)

    def test_exalted_third_digit_is_never_assumed_to_be_artwork(self):
        x, y = FIXED[E]
        tile = self.frame[y:y+68, x:x+68]
        for n in range(120, 130):
            tile[:26] = 28
            self.stack((x,y), E, n, gap=3)
            self.assertEqual(self.reader.count(tile, E), n)
        tile[7:20, 26:33] = 255
        self.assertIsNone(self.reader.count(tile, E))

    def test_outlined_font_over_calibrated_icon_highlights(self):
        import cv2
        # Include both clipped and intact artwork. The real 20 Ex capture
        # had white pixels of the reflection to the left of the 0's edge.
        for name, tail in self.reader.backgrounds.items():
            cases = range(1, 1000) if name == E else (1, 2, 8, 12, 20, 33, 47, 90, 111, 261, 999)
            for n in cases:
                for gap, stroke in ((0, 1), (2, 1), (3, 2)):
                    tile = np.full((68,68,3), 28, np.uint8)
                    tile[:28,65-tail.shape[1]:65] = tail
                    ink = np.zeros(tile.shape[:2], np.uint8)
                    left = 8
                    for digit in str(n):
                        glyph = self.reader.digits[digit]
                        h, w = glyph.shape
                        top = 8 if h == 16 else 9
                        ink[top:top+h, left:left+w] = glyph
                        left += w + gap
                    tile[cv2.dilate(ink, np.ones((2*stroke+1,)*2, np.uint8)) != 0] = 0
                    tile[ink != 0] = 255
                    self.assertEqual(self.reader.count(tile, name), n, (name, n, gap, stroke))

    def test_panel_artwork_under_other_counts(self):
        import cv2
        # Exercise every reviewed alignment, including joined and raised
        # digits, without saving any player's frames or wallet in the suite.
        for (panel, name), variants in self.reader.panel_art.items():
            for art in variants:
                for n in range(1, 101):
                    for gap, stroke in ((0, 1), (2, 1), (3, 2)):
                        tile = np.full((68,68,3), 28, np.uint8)
                        tile[:28,65-art.tail.shape[1]:65] = art.tail
                        ink = np.zeros(tile.shape[:2], np.uint8)
                        left = 8
                        for digit in str(n):
                            glyph = self.reader.digits[digit]
                            h, w = glyph.shape
                            top = (3 if panel == "bag" else 7) + (16-h)//2
                            ink[top:top+h, left:left+w] = glyph
                            left += w + gap
                        tile[cv2.dilate(ink, np.ones((2*stroke+1,)*2, np.uint8)) != 0] = 0
                        tile[ink != 0] = 255
                        cap = stack_marks.LIMITS[name]
                        expected = ((None, f"over limit {n}/{cap}")
                                    if panel == "bag" and n > cap else (n, None))
                        if art.fringe is not None and n * 10 <= cap:
                            # This short reference cannot disprove a hidden suffix.
                            expected = (None, "digits")
                        self.assertEqual(self.reader.read_count(tile, name, panel=panel),
                                         expected, (panel, name, n, gap, stroke))

    def test_suffix_touching_a_verified_reflection(self):
        import cv2
        # Synthetic tab numerals touching the exposed glint directly or diagonally.
        for name, prefix, left, x in [(E, "10", 7, 26), ("Glassblower's Bauble", "1", 8, 15)]:
            art = (self.reader.panel_art.get(("tab", name)) or [self.reader.base_art[name]])[0]
            start = 65-art.tail.shape[1]
            tile = np.full((68, 68, 3), 28, np.uint8)
            tile[:28, start:65] = art.tail
            ink = np.zeros((68, 68), np.uint8)
            for col, d in [(left, "1"), (x, "7")] + ([(15, "0")] if len(prefix) == 2 else []):
                ref = self.reader.digits[d]
                h, w = ref.shape
                ink[9:9+h, col:col+w] = ref
            tile[cv2.dilate(ink, np.ones((3,3), np.uint8)) != 0] = 0
            tile[ink != 0] = 255
            if art.crown is not None:
                tile[:9, 14:21] = art.crown
                highlight = (8, 14)
            else:
                tile[9,25] = art.tail[9,25-start]
                highlight = (9, 25)
            def read(frame):
                return self.reader.count(frame, name, panel="tab")

            self.assertEqual(read(tile), int(prefix + "7"))
            damaged = tile.copy()
            damaged[highlight][0] ^= 1
            self.assertIsNone(read(damaged))
            damaged = tile.copy()
            damaged[9, x+4] = 0
            self.assertIsNone(read(damaged))
            damaged = tile.copy()
            damaged[11, x+12] ^= 1
            self.assertIsNone(read(damaged))

    def test_scrap_reflection_needs_both_digits_and_all_six_pixels(self):
        name = "Armourer's Scrap"
        art = self.reader.panel_art["tab", name][0]
        tile = np.full((68, 68, 3), 28, np.uint8)
        tile[:28, 65-art.tail.shape[1]:65] = art.tail
        for digit, x, y in (("2", 9, 9), ("6", 19, 7)):
            g = self.reader.digits[digit]
            tile[y:y+g.shape[0], x:x+g.shape[1]][g] = 255
        tile[15:19, 17] = tile[18, 15:18] = 255
        tile[18, 17, 2] = 252
        self.assertEqual(self.reader.count(tile, name, panel="tab"), 26)
        self.assertIsNone(self.reader.count(tile, name, panel="bag"))
        damaged = tile.copy()
        damaged[18, 17, 2] = 255
        self.assertIsNone(self.reader.count(damaged, name, panel="tab"))
        tile[7:23, 19:29] = 28
        self.assertIsNone(self.reader.count(tile, name, panel="tab"))

    def test_lower_bag_exalted_art_and_bauble_leading_glint(self):
        import cv2
        item = "Glassblower's Bauble"
        art = self.reader.panel_art["bag", item][0]
        tile = np.full((68,68,3), 28, np.uint8)
        tile[:28,65-art.tail.shape[1]:65] = art.tail
        tile[10:14,3:9] = art.leading[6,10]
        tile[6:19,7:12][self.reader.digits["1"]] = 255
        self.assertEqual(self.reader.count(tile, item, panel="bag"), 1)
        tile[11,7,0] -= 1
        self.assertIsNone(self.reader.count(tile, item, panel="bag"))
        art = self.reader.panel_art["bag", E][2]
        for value in (10, 20):
            tile[:] = 28
            tile[:28,14:65] = art.tail
            ink = np.zeros((68,68), np.uint8)
            for digit,x in zip(str(value), (7,15) if value==10 else (8,18)):
                glyph = self.reader.digits[digit]
                h,w = glyph.shape
                ink[5:5+h,x:x+w] = glyph
            tile[cv2.dilate(ink,np.ones((3,3),np.uint8)) != 0] = 0
            tile[ink != 0] = 255
            self.assertEqual(self.reader.count(tile, E, panel="bag"), value)
            tile[4:20,18:25] = 28
            self.assertIsNone(self.reader.count(tile, E, panel="bag"))

    def test_exalted_bag_glint_rejects_clipped_zero_and_unproven_pixels(self):
        import cv2
        art, = [a for a in self.reader.panel_art["bag", E] if a.fringe is not None]
        for text, left, second, top in (("20", 8, 18, 5), ("20", 8, 18, 6), ("10", 7, 15, 6)):
            tile = np.full((68, 68, 3), 28, np.uint8)
            tile[:28, 28:65] = art.tail
            tile[:28, 26:28][art.fringe] = 255
            ink = np.zeros((68, 68), np.uint8)
            for digit, col in zip(text, (left, second)):
                glyph = self.reader.digits[digit]
                h, w = glyph.shape
                ink[top:top+h, col:col+w] = glyph
            tile[cv2.dilate(ink, np.ones((3, 3), np.uint8)) != 0] = 0
            tile[ink != 0] = 255
            self.assertEqual(self.reader.count(tile, E, panel="bag"), int(text))
            self.assertIsNone(self.reader.count(tile, E, panel="tab"))
            for row, col in ((4, 27), (4, 28), (22, 42)):
                damaged = tile.copy()
                damaged[row, col, 0] ^= 1
                self.assertIsNone(self.reader.count(damaged, E, panel="bag"))
            for cut in range(1, w + 1):
                damaged = tile.copy()
                damaged[top:top+h, second:second+cut] = 28
                self.assertIsNone(self.reader.count(damaged, E, panel="bag"), (text, cut))

    def test_fixed_stack_dark_frame_drift_keeps_reflection_proofs(self):
        import cv2
        bauble = "Glassblower's Bauble"
        for name, text in ((E, "484"), (bauble, "16"), (bauble, "18")):
            art = (self.reader.base_art[name] if name == E
                   else self.reader.panel_art["tab", name][0])
            original = art.tail.copy()
            tile = np.full((68, 68, 3), 28, np.uint8)
            tile[:28, 65-art.tail.shape[1]:65] = art.tail
            ink = np.zeros(tile.shape[:2], np.uint8)
            for x, ch in zip((8, 19, 30) if name == E else (8, 16), text):
                glyph = self.reader.digits[ch]
                h, w = glyph.shape
                y = 7 if h == 16 else 9
                ink[y:y+h, x:x+w] = glyph
            tile[cv2.dilate(ink, np.ones((3, 3), np.uint8)) != 0] = 0
            tile[ink != 0] = 255
            for (x, y), ref in art.leading.items():
                h, w = ref.shape[:2]
                tile[y:y+h, x-3:x-3+w] = ref

            def read(frame):
                return self.reader.count(frame, name, panel="tab")

            self.assertEqual(read(tile), int(text))
            if name == E:
                tile[7, 56:59, 1] -= 1
                # Longer counts also need the alignment for suffix checks.
                self.assertIsNotNone(art.match(tile, 46, fixed_tab=True))
                for level in (0, 255):
                    altered = tile.copy()
                    altered[7, 56] = level
                    self.assertIsNone(art.match(altered, 46, fixed_tab=True))
            else:
                tile[1, 52:65] -= 1
            self.assertEqual(read(tile), int(text))
            self.assertTrue(np.array_equal(art.tail, original))
            self.assertIsNone(self.reader.count(tile, name, panel="bag"))
            for row, col, difference in ((1, 58, 80), (10, 48, 1), (4, 44, 1)):
                if name == bauble and col == 44:
                    col, row = 4, 13
                damaged = tile.copy()
                damaged[row, col, 0] ^= difference
                self.assertIsNone(read(damaged), (text, row, col))
            last = 30 if name == E else 16
            for width in range(1, 11):
                damaged = tile.copy()
                damaged[7:24, last:last+width] = 28
                self.assertIsNone(read(damaged), (text, width))

    def test_vacancy_variant_requires_right_cell_and_intact_count_band(self):
        tile = np.full((68, 68, 3), 31, np.uint8)
        stamp = blake2b(tile[4:64, 4:64].tobytes(), digest_size=16).hexdigest()
        with patch.dict(VACANCIES, fixed_variants={E: [stamp]}):
            self.assertEqual(self.reader.read_slot(tile, FIXED[E], E, bag=False)[1], 0)
            for pos, item, bag in ((FIXED[E], E, True), (FLEX[0], E, False),
                                   (FIXED[E], None, False), (FIXED[E], A, False)):
                self.assertIsNone(self.reader.read_slot(tile, pos, item, bag=bag)[1])
            tile[9, 11, 0] += 1
            self.assertIsNone(self.reader.read_slot(tile, FIXED[E], E, bag=False)[1])

    def test_silhouette_needs_matching_centre_local_peaks_color_and_position(self):
        # Synthetic embossed interior, with a stable peak in each block.
        tile = np.full((68, 68, 3), 32, np.uint8)
        core = tile[4:64, 4:64]
        core[5::10, 5::10] = 95
        core[20:40, 25:35] = 61
        signature, sums = empty_features(core)
        ref = dict(signature=signature, sums=sums.reshape(6, 18).tolist())
        with patch.dict(VACANCIES, silhouettes={E: ref}, fixed_variants={}):
            def read(a):
                return self.reader.read_slot(a, FIXED[E], E, bag=False)[1]

            tile[6, 7:59, 1] += 2
            self.assertEqual(read(tile), 0)
            for xy, item, bag in ((FIXED[E], None, False), (FIXED[E], E, True),
                                  (FIXED[A], A, False), (FLEX[0], E, False)):
                self.assertIsNone(self.reader.read_slot(tile, xy, item, bag=bag)[1])
            for region, level in ((np.s_[31, 28], 62), (np.s_[9, 8], 96),
                                  (np.s_[12:16, 10:12], 51), (np.s_[5:12, 5:59], 33)):
                damaged = tile.copy()
                damaged[region] = level
                self.assertIsNone(read(damaged))
            for value in (0, 50, 123, 255):
                damaged = tile.copy()
                damaged[9:22, 8:13][self.reader.digits["1"]] = value
                _, count, issue, _ = self.reader.read_slot(damaged, FIXED[E], E, bag=False)
                self.assertNotEqual(count, 0)
                self.assertIsNotNone(issue)

    def test_gap_reflection_requires_every_native_stroke_and_outline(self):
        name = "Orb of Augmentation"
        tail = self.reader.base_art[name].tail
        for d, stencil in stack_stencils.STENCILS.items():
            np.testing.assert_array_equal(stencil[1:-1, 1:-1] >= 243, self.reader.digits[d])
        for last, row in (("1", 11), ("2", 11), ("5", 14), ("8", 21)):
            tile = np.full((68, 68, 3), 28, np.uint8)
            tile[:28, 65-tail.shape[1]:65] = tail
            for digit, left in (("1", 7), ("5", 15), (last, 24)):
                mask = stack_stencils.STENCILS[digit]
                h, w = mask.shape
                tile[7:7+h, left-1:left-1+w][mask != -1] = mask[mask != -1, None]
            tile[row, 23] = 255
            self.assertEqual(self.reader.count(tile, name, panel="tab"), int("15"+last))
            damaged = tile.copy()
            damaged[9, 7] = 255  # Earlier graded ink is still white in the binary mask.
            self.assertIsNone(self.reader.count(damaged, name, panel="tab"))
            if last == "1":
                for y, x, level in ((8, 26, 255), (11, 24, 1), (12, 23, 255)):
                    damaged = tile.copy()
                    damaged[y, x] = level
                    self.assertIsNone(self.reader.count(damaged, name, panel="tab"))

    def test_outline_of_obscured_suffix_vetoes_shorter_quantity(self):
        import cv2
        for suffix in "0123456789":
            tile = np.full((68, 68, 3), 41, np.uint8)
            ink = np.zeros((68, 68), np.uint8)
            for x, digit in ((8, "3"), (19, suffix)):
                glyph = self.reader.digits[digit]
                h, w = glyph.shape
                ink[7:7+h, x:x+w] = glyph
            tile[cv2.dilate(ink, np.ones((3, 3), np.uint8)) != 0] = 0
            tile[ink != 0] = 255
            for panel in ("tab", "bag"):
                self.assertEqual(self.reader.count(tile, panel=panel), int("3"+suffix))
                damaged = tile.copy()
                damaged[7:7+h, 19:19+w] //= 3
                self.assertIsNone(self.reader.count(damaged, panel=panel), suffix)

    def test_bauble_glints_require_correct_panel_and_intact_suffix(self):
        import cv2
        name = "Glassblower's Bauble"
        for panel, left, top in (("tab", 8, 7), ("bag", 7, 3)):
            art = self.reader.panel_art[panel, name][0]
            tile = np.full((68,68,3), 28, np.uint8)
            tile[:28,65-art.tail.shape[1]:65] = art.tail
            ink = np.zeros(tile.shape[:2], np.uint8)
            ink[top+2:top+15,left:left+5] = self.reader.digits["1"]
            x = left + 8
            ink[top:top+16,x:x+10] = self.reader.digits["6"]
            tile[cv2.dilate(ink, np.ones((3,3), np.uint8)) != 0] = 0
            tile[ink != 0] = 255
            for (col, row), ref in art.leading.items():
                h, w = ref.shape[:2]
                tile[row:row+h,col-3:col-3+w] = ref
            def read(frame):
                return self.reader.count(frame, name, panel=panel)

            self.assertEqual(read(tile), 16)
            self.assertIsNone(self.reader.count(tile, name, panel="bag" if panel == "tab" else "tab"))
            self.assertIsNone(self.reader.count(tile, A, panel=panel))
            damaged = tile.copy()
            row, col = (13, 4) if panel == "tab" else (2, 60)
            damaged[row,col,0] ^= 1
            self.assertIsNone(read(damaged))
            for cut in range(1, 10):
                damaged = tile.copy()
                damaged[top:top+16,x:x+cut] = 28
                self.assertIsNone(read(damaged), (panel, cut))
            damaged = tile.copy()
            damaged[8:19,28:32] = 255
            self.assertIsNone(read(damaged))

    def test_panel_art_rejects_ambiguous_reference_and_unexplained_gap(self):
        variants = self.reader.panel_art["bag", E]
        tail = variants[0].tail
        x, y = BAG[0]
        self.stack((x, y), E, 2)
        tile = self.frame[y:y+68,x:x+68]
        tile[:28,65-tail.shape[1]:65] = tail
        self.assertEqual(self.reader.read_bag(crop(self.frame, PACK)), {E: 2})
        variants.append(variants[0])
        self.assertIsNone(self.reader.read_bag(crop(self.frame, PACK)))
        variants.pop()
        # One changed pixel between digit and anchor is too small to form
        # a glyph. A clean right edge alone cannot clear this discrepancy.
        tile[9,20,0] ^= 1
        self.assertIsNone(self.reader.read_bag(crop(self.frame, PACK)))

    def test_both_panels_split_stacks_flex_and_empty_slots(self):
        self.stack(BAG[0], E, 2)
        self.stack(BAG[19], E, 11)
        self.stack(BAG[59], "Regal Shard", 1)
        self.stack(FIXED["Regal Shard"], "Regal Shard", 2)
        self.stack(FLEX[12], "Gnawed Rib", 1)
        self.stack(FIXED["Orb of Augmentation"], "Orb of Augmentation", 100)
        read = self.reader.from_image(self.frame)
        self.assertFalse(read.warnings)
        self.assertEqual(read.combined(self.before), {
            D: 1, E: 18, A: 16, "Regal Shard": 3, "Manual": 99,
            "Gnawed Rib": 1, "Orb of Augmentation": 100})
        for x,y,r,b in ANCHORS:
            broken = self.frame.copy()
            broken[y:b, x:r] = 0
            self.assertIsNone(self.reader.from_image(broken))

    def test_verisium_moves_between_bag_and_extra_slots_without_double_counting(self):
        positions = [BAG[24], BAG[34], BAG[23], FLEX[6]]
        self.stack(FLEX[7], "Exceptional Verisium", 2)
        self.stack(BAG[18], "Liquid Verisium", 1)
        for pos in positions:
            self.stack(pos, "Verisium", 141)
            read = self.reader.from_image(self.frame)
            self.assertFalse(read.warnings)
            self.assertEqual(read.combined({})["Verisium"], 141)
            self.assertEqual(read.stash["Exceptional Verisium"], 2)
            self.assertEqual(read.bag["Liquid Verisium"], 1)
            x, y = pos
            self.frame[y:y+68, x:x+68] = 28

    def test_two_unreadable_positions_show_both_locations(self):
        sync = BalanceSync(self.root)
        failed = Reading({D:1}, {D:0}, ("Extra 5 (Sanguar Resin)", "Bag R2 C12 (unknown stack)"))
        for _ in range(3):
            self.assertFalse(sync.observe(failed))
        self.assertEqual(sync.display_status("Watching"), "Check Extra 5 + Bag R2 C12")
        self.assertEqual(read_json(self.wallet), self.before)

    def native_stack(self, pos, name):
        self.stack(pos, name, 1)
        x, y = pos
        return self.frame[y:y+68, x:x+68]

    def test_exchange_catalog_detects_new_names_fees_and_source_drift(self):
        self.assertEqual(currency_catalog.audit(), [])
        rows = ('<h5>Currency</h5><div class="flex-grow-1"><a>Cat Idol</a><span>1,500</span>'
                '<h5>Breach</h5><div class="flex-grow-1"><a>A &amp; B</a><span>3</span>'
                '<h5>Gems</h5><div class="flex-grow-1"><a>Gem</a><span>100</span>')
        fees = currency_catalog.exchange_fees(rows)
        self.assertEqual(fees, {"Cat Idol": 1500, "A & B": 3})
        errors = currency_catalog.audit(fees, {"Cat Idol": "Breach", "New Name": "Currency"})
        self.assertIn("New exchange items — A & B", errors)
        self.assertIn("Review price sources — Cat Idol", errors)
        self.assertIn("New price feed items — New Name", errors)
        self.assertTrue(any("Changed or absent fees" in s and "Cat Idol" in s for s in errors))
        with self.assertRaises(ValueError):
            currency_catalog.exchange_fees("<html>unavailable</html>")

    def test_breach_and_cat_move_between_extra_nine_eleven_and_bag(self):
        for name, slot, count, limit in (("Breach Splinter", 8, 11, 300), ("Cat Idol", 10, 1, 10)):
            self.stack(FLEX[slot], name, count)
            self.assertEqual(stack_marks.LIMITS[name], limit)
        read = self.reader.from_image(self.frame)
        self.assertFalse(read.warnings)
        self.assertEqual((read.stash["Breach Splinter"], read.stash["Cat Idol"]), (11, 1))
        for i, name in ((8, "Breach Splinter"), (10, "Cat Idol")):
            x, y = FLEX[i]
            self.frame[y:y+68, x:x+68] = 28
            self.stack(BAG[i], name, read.stash[name])
        moved = self.reader.from_image(self.frame)
        self.assertFalse(moved.warnings)
        self.assertEqual(read.combined({}), moved.combined({}))

    def test_prior_manual_holding_requires_review_on_catalog_expansion(self):
        name = "Greater Essence of Alacrity"
        self.wallet.write_text(json.dumps({**self.before, name: 17}))
        old = dict(at="2026-12-18T00:00:00Z", warnings=[], stash=self.before,
                   bag=dict.fromkeys(self.before, 0))
        with patch.object(wealth, "last_read", return_value=old):
            sync = BalanceSync(self.root)
        self.stack(BAG[8], name, 1)
        read = self.reader.from_image(self.frame)
        for _ in range(3):
            self.assertFalse(sync.observe(read))
        self.assertEqual(sync.display_status("Reading"), "Review changes")
        self.assertEqual(read_json(self.wallet)[name], 17)
        sync.accept_review(read.combined({}))
        self.assertNotIn(name, sync.prior_manual)

    def test_index_agrees_with_complete_search_at_native_offsets(self):
        for name in ("Breach Splinter", "Cat Idol", "Greater Essence of Alacrity",
                     "Ancient Rune (Dueling or Blades)", "Preserved Jawbone"):
            for x, y in ((2, 20), (9, 26), (14, 32)):
                tile = np.full((68, 68, 3), 23, dtype=np.uint8)
                tile[y:y+35, x:x+53] = self.reader.icons[name]
                indexed = self.reader.identify(tile, None, bag=True)
                with patch.object(self.reader, "_candidates",
                                  return_value=[(k, 1) for k in self.reader.icons]):
                    full = self.reader.identify(tile, None, bag=True)
                self.assertEqual(indexed, full)
                self.assertEqual(indexed[0], name)

    def test_visible_essences_and_runes_are_counted_by_name(self):
        names = ["Greater Essence of Alacrity", "Greater Essence of the Mind",
                 "Greater Desert Rune", "Greater Glacial Rune"]
        for index, name in zip([8, 22, 42, 10], names):
            self.native_stack(BAG[index], name)
        self.stack(BAG[11], C, 1)
        reading = self.reader.from_image(self.frame)
        self.assertEqual(reading.warnings, ())
        self.assertEqual(sum(reading.bag.values()), 5)
        sync = BalanceSync(self.root)
        for _ in range(3):
            saved = sync.observe(self.reader.from_image(self.frame))
        self.assertTrue(saved)
        self.assertEqual(read_json(self.wallet), {**self.before, **dict.fromkeys(names, 1), C:1, A:16})
        # A replacement in the same slot must be matched from scratch.
        x,y = BAG[8]
        self.frame[y:y+68, x:x+68] = 28
        self.stack(BAG[8], E, 12)
        self.assertEqual(self.reader.from_image(self.frame).combined({})[E], 17)

    def test_previously_excluded_rune_in_both_panels_still_rejects_lookalikes(self):
        name = "Greater Glacial Rune"
        tile = self.native_stack(BAG[8], name)
        self.native_stack(FLEX[0], name)
        self.assertEqual(self.reader.from_image(self.frame).combined({})[name], 2)
        self.reader.icons["lookalike"] = tile[26:61,8:61].copy()
        self.reader.icons["lookalike 2"] = self.reader.icons["lookalike"].copy()
        self.reader._matches.clear()
        self.assertIn("Bag R1 C9 (unknown stack)", self.reader.from_image(self.frame).warnings)

    def test_unknown_bag_stack_holds_previous_wallet_and_reports_reason(self):
        tile = self.native_stack(BAG[8], "Greater Essence of the Mind")
        self.assertFalse(self.reader.from_image(self.frame).warnings)
        tile[26:61,8:61] = 28
        reading = self.reader.from_image(self.frame)
        self.assertEqual(reading.warnings, ("Bag R1 C9 (unknown stack)",))
        sync = BalanceSync(self.root)
        log = self.root / "live" / "currency_holds.log"
        for _ in range(2):
            self.assertFalse(sync.observe(reading))
        self.assertFalse(log.exists())
        for _ in range(5):
            self.assertFalse(sync.observe(reading))
        self.assertEqual(sync.display_status("Reading"), "Check R1 C9 icon")
        self.assertEqual(sync.display_status("Move cursor"), "Move cursor")
        sync.observe(None)
        self.assertEqual(sync.display_status("Watching"), "Held R1 C9 icon")
        lines = log.read_text().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("Bag R1 C9 (unknown stack)", lines[0])
        self.assertIn("count=1", lines[0])
        tile[:26] = 28
        tile[26:61,8:61] = self.reader.icons[E]
        for _ in range(3):
            sync.observe(self.reader.from_image(self.frame))
        self.assertEqual(sync.display_status("Reading"), "Partial · Exalted held")
        self.assertEqual(sync.audit["warnings"], ["Bag R1 C9 (Exalted Orb)"])
        tile[:] = 28
        tile[13, 12, 0] += 1
        for _ in range(3):
            self.assertFalse(sync.observe(self.reader.from_image(self.frame)))
        self.assertEqual(sync.display_status("Reading"), "Check R1 C9 vacancy")
        self.assertEqual(sync.display_status("Watching"), "Held R1 C9 vacancy")
        self.assertIsNone(sync.last_read)
        self.assertEqual(read_json(self.wallet), {**self.before, A: 16})
        self.assertEqual(wealth.last_read(self.root)["stash"], {})
        self.stack(BAG[8], E, 2)
        for _ in range(3):
            saved = sync.observe(self.reader.from_image(self.frame))
        self.assertTrue(saved)
        self.assertEqual(read_json(self.wallet)[E], 7)

    def test_forgemarks_and_omens_match_by_icon_and_recheck_counts(self):
        self.stack(FLEX[5], "Sanguar Oil", 2)
        self.stack(FLEX[13], "Omen of Bartering", 3)
        self.stack(BAG[23], "Sanguar Oil", 1)
        self.stack(BAG[36], "Bloodvial of Eldra", 1)
        result = self.reader.from_image(self.frame)
        self.assertFalse(result.warnings)
        self.assertEqual(result.combined({})["Sanguar Oil"], 3)
        self.assertEqual(result.stash["Omen of Bartering"], 3)
        self.assertEqual(result.bag["Bloodvial of Eldra"], 1)
        x, y = FLEX[5]
        self.frame[y:y+26, x:x+68] = 28
        self.stack(FLEX[5], "Sanguar Oil", 7)
        self.assertEqual(self.reader.from_image(self.frame).stash["Sanguar Oil"], 7)
        self.frame[y:y+68, x:x+68] = 28
        self.stack(FLEX[5], "Crimson Iron", 4)
        read = self.reader.from_image(self.frame)
        self.assertEqual(read.stash["Crimson Iron"], 4)
        self.assertEqual(read.stash["Sanguar Oil"], 0)

    def test_catalog_covers_priced_and_unquoted_icons_and_rejects_lookalikes(self):
        root = Path(__file__).parent
        catalog = read_json(root / "currency_extras.json")
        fees = read_json(root / "currency_gold_lookup.json")
        for category, group in catalog.items():
            for name in group:
                if category != "Unquoted":
                    self.assertIn(name, fees)
                tile = np.full((68, 68, 3), 14, dtype=np.uint8)
                tile[26:61,8:61] = self.reader.icons[name]
                self.assertEqual(self.reader.identify(tile, None)[0], name)
        self.reader.icons["near-duplicate"] = self.reader.icons["Omen of Bartering"].copy()
        self.stack(FLEX[4], "Omen of Bartering", 2)
        result = self.reader.from_image(self.frame)
        self.assertIn("Extra 5 (unknown stack)", result.warnings)
        self.assertEqual(result.stash["Omen of Bartering"], 0)

    def test_auto_save_once_after_three_identical_reads_and_recover_audit(self):
        sync = BalanceSync(self.root)
        reading = self.reader.from_image(self.frame)
        for frame in (reading, reading, None, reading, reading):
            self.assertFalse(sync.observe(frame))
        self.assertEqual(read_json(self.wallet), self.before)
        self.assertTrue(sync.observe(reading))
        self.assertFalse(sync.observe(reading))
        self.assertEqual(read_json(self.wallet), {**self.before, A:16})
        self.assertEqual(len(wealth.report(self.root).history), 1)
        self.assertEqual(wealth.report(self.root).history[0].label, "Balance scan")
        new = BalanceSync(self.root)
        rows = list(audit_rows(read_json(self.wallet), new.audit))
        self.assertIn((A, 16, 0, 16, 15, 16), rows)
        self.assertIn(("Manual", None, None, None, None, 99), rows)
        for _ in range(3):
            self.assertFalse(new.observe(reading))
        self.assertEqual(len(wealth.report(self.root).history), 1)

    def test_pickup_deposit_withdrawal_and_redeposit_change_wallet_once(self):
        sync = BalanceSync(self.root)
        def confirm(stash, bag):
            reading = Reading({E:stash}, {E:bag}, ())
            for _ in range(2):
                self.assertFalse(sync.observe(reading))
            return sync.observe(reading)

        self.assertFalse(confirm(5, 0))
        self.assertTrue(confirm(5, 2))
        for stash, bag in ((7, 0), (4, 3), (6, 1), (7, 0)):
            sync.observe(None)
            self.assertFalse(confirm(stash, bag))
            self.assertEqual(read_json(self.wallet)[E], 7)
        self.assertEqual(len(wealth.report(self.root).history), 1)
        self.assertEqual(sync.audit["stash"][E], 7)
        self.assertEqual(sync.audit["bag"][E], 0)

    def test_repeat_checks_refresh_time_across_restart_without_inventing_balance_changes(self):
        path = self.root / "observations.sqlite3"
        import campaign_gold
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        campaign_gold.initialize(db)
        sync = BalanceSync(self.root)
        reading = self.reader.from_image(self.frame)
        for _ in range(3):
            sync.observe(reading)
        saved = wealth.ledger(self.root).read_bytes()
        sync.observe(None)
        with patch("currency_tab.datetime") as clock:
            for t in range(4):
                moment = datetime(2027, 1, 1, 1, 1, t, tzinfo=timezone.utc)
                clock.now.return_value = moment
                self.assertFalse(sync.observe(reading))
                if t >= 2:
                    self.assertEqual(sync.last_read, moment.isoformat())
        sync.observe(None)
        for _ in range(3):
            sync.observe(Reading(reading.stash,reading.bag,("Tab (Exalted Orb)",)))
        self.assertEqual(sync.last_read, moment.isoformat())
        self.assertEqual(BalanceSync(self.root).last_read, moment.isoformat())
        self.assertEqual(db.execute("SELECT count(*) FROM currency_checks").fetchone()[0], 2)
        self.assertEqual(wealth.ledger(self.root).read_bytes(), saved)
        from archive_export import records
        self.assertEqual(len([r for r in records(self.root,"Test") if r[1]=="check"]),2)

    def test_unchanged_transfer_preserves_paired_bag_and_legacy_archive(self):
        import campaign_gold
        from archive_export import records
        path = self.root / "observations.sqlite3"
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        campaign_gold.initialize(db)
        db.execute("CREATE TABLE currency_checks(first_utc TEXT PRIMARY KEY,confirmed_utc TEXT NOT NULL)")
        old = "2025-01-01T00:00:00+00:00"
        with db:
            db.execute("INSERT INTO currency_checks VALUES (?,?)", (old, old))
        def packets():
            return [r for r in records(self.root, "Test") if r[1] == "check"]
        original, = packets()
        sync = BalanceSync(self.root)
        reading = self.reader.from_image(self.frame)
        for _ in range(3):
            sync.observe(reading)
        saved = wealth.ledger(self.root).read_bytes()
        withdrawn = Reading({**reading.stash, E:reading.stash[E]-1},
                            {**reading.bag, E:reading.bag[E]+1}, ())
        for _ in range(3):
            self.assertFalse(sync.observe(withdrawn))
        self.assertEqual(wealth.ledger(self.root).read_bytes(), saved)
        self.assertIn(original, packets())
        bag = db.execute("SELECT bag FROM currency_checks WHERE first_utc=?", (sync.visit,)).fetchone()
        self.assertEqual(json.loads(bag[0])[E], reading.bag[E]+1)

    @unittest.skipUnless(sys.platform == "win32", "Desktop capture")
    def test_only_foreground_game_and_unobscured_panels(self):
        import cv2
        with (patch("mss.mss") as screen, patch("win32gui.GetForegroundWindow", return_value=12),
              patch("win32gui.GetWindowText", return_value="Path of Exile 2"),
              patch("win32gui.GetClientRect", return_value=(0, 0, 2560, 1440)),
              patch("win32gui.ClientToScreen", return_value=(0, 0)),
              patch("win32gui.WindowFromPoint", return_value=12) as owner,
              patch("win32api.GetCursorPos", return_value=(1300, 670)) as pointer):
            def grab(box):
                x, y, r, b = box
                return cv2.cvtColor(self.frame[y:b, x:r], cv2.COLOR_RGB2BGRA)
            screen.return_value.grab.side_effect = grab
            src = ScreenSource()
            with patch("win32gui.GetForegroundWindow", return_value=0):
                self.assertIsNone(src.poll())
                self.assertEqual(src.status, "Away")
                screen.return_value.grab.assert_not_called()
            self.assertEqual(src.poll(), self.reader.from_image(self.frame))
            grabs = [c.args[0] for c in screen.return_value.grab.call_args_list]
            self.assertEqual(grabs.count(WALLET_FRAME), 1)
            self.assertNotIn(TAB, grabs)
            self.assertNotIn(PACK, grabs)
            self.assertEqual(src.status, "Reading")
            self.assertEqual(src.bag, dict(counts={}, stash=True))
            x,y,u,v = ANCHORS[1]
            self.frame[y:v,x:u] = 0
            self.assertIsNone(src.poll())
            self.assertEqual(src.status, "Check tab")
            self.assertEqual(src.bag, dict(counts={}, stash=True))
            self.frame[y:v,x:u] = self.reader.anchors[1]
            owner.return_value = 13
            self.assertIsNone(src.poll())
            self.assertEqual(src.status, "Covered")
            owner.return_value = 12
            pointer.return_value = FIXED[D]
            self.assertIsNone(src.poll())
            self.assertEqual(src.status, "Move cursor")
            pointer.return_value = (1100, 1250)
            self.assertIsNotNone(src.poll())
            pointer.return_value = BAG[4]
            self.assertIsNone(src.poll())
            self.assertIsNone(src.bag)
            self.assertEqual(src.status, "Move cursor")
            x,y,u,v = ANCHORS[0]
            self.frame[y:v,x:u] = 0
            self.stack(BAG[8], D, 1)
            pointer.return_value = (1300,670)
            screen.return_value.grab.reset_mock()
            sync = BalanceSync(self.root)
            from currency_status import CurrencyFeed
            feed = CurrencyFeed("test", buffer=bytearray(CurrencyFeed.SIZE))
            tracker = BagTracker()
            for _ in range(4):
                self.assertFalse(sync.observe(src.poll()))
                self.assertEqual(src.bag, dict(counts={D:1}, stash=False))
                feed.publish(None, src.status, sync.last_read, bag=tracker.observe(src.bag))
            self.assertEqual(feed.fresh_bag(0), dict(counts={D:1}, stash=False))
            self.assertNotIn(WALLET_FRAME, [c.args[0] for c in screen.return_value.grab.call_args_list])
            self.assertIsNone(sync.last_read)
            self.assertEqual(read_json(self.wallet), self.before)
            pointer.return_value = BAG[8]
            self.assertIsNone(src.poll())
            self.assertIsNone(src.bag)
            self.assertIsNone(src.cells)
            self.assertFalse(src.sightings)
            self.assertEqual(src.status, "Move cursor")
            pointer.return_value = BAG[0]
            self.assertIsNone(src.poll())
            self.assertIsNone(src.bag)
            self.assertFalse(src.sightings)
            self.assertTrue(src.cells["cursor_filtered"])
            self.assertEqual([(i["column"], i["item"], i["quantity"])
                              for i in src.cells["items"]], [(9, D, 1)])
            pointer.side_effect = [BAG[0], BAG[10]]
            self.assertIsNone(src.poll())
            self.assertIsNone(src.cells)
            self.assertIsNone(src.bag)
            pointer.side_effect = None
            pointer.return_value = (1300,670)
            owner.return_value = 13
            self.assertIsNone(src.poll())
            self.assertIsNone(src.bag)
            self.assertIsNone(src.cells)
            self.assertEqual(src.status, "Covered")

    def test_hold_ambiguous_blank_and_manual_mode(self):
        x,y = FIXED[A]
        clear = self.reader.from_image(self.frame)
        self.frame[y+2:y+25,x:x+65] = 0
        ambiguous = self.reader.from_image(self.frame)
        self.assertTrue(ambiguous.warnings)
        for reading, auto in [(ambiguous, True), (clear, False),
                              (Reading({D:0,E:0,A:0}, {D:0,E:0}, ()), True)]:
            sync = BalanceSync(self.root)
            sync.automatic = auto
            for _ in range(4):
                self.assertFalse(sync.observe(reading))
            self.assertTrue(sync.pending)
            self.assertEqual(read_json(self.wallet), self.before)
            self.assertNotIn(A, wealth.last_read(self.root)["stash"])
            self.assertIn(A, wealth.last_read(self.root)["coverage"]["deferred"])

    def test_verified_empty_pair_is_a_real_wallet_even_after_restart(self):
        import stash_coverage
        wallet = {D:1, E:200, A:30, C:53}
        self.wallet.write_text(json.dumps(wallet))
        for name in wallet:
            x, y = FIXED[name]
            self.frame[y:y+68, x:x+68] = 28
        clear = self.reader.from_image(self.frame)
        self.assertFalse(clear.warnings)
        self.assertFalse(any(clear.stash.values()) or any(clear.bag.values()))
        sync = BalanceSync(self.root)
        for frame in (clear, None, clear, clear):
            self.assertFalse(sync.observe(frame))
        self.assertEqual(read_json(self.wallet), wallet)
        self.assertTrue(sync.observe(clear))
        zero = read_json(self.wallet)
        self.assertEqual(zero, dict.fromkeys(wallet, 0))
        self.assertEqual(stash_coverage.funding_counts(zero, sync.coverage), {})
        self.assertEqual(wealth.value_wallet(zero, {}, {})["TotalDiv"], 0)
        sync = BalanceSync(self.root)
        for _ in range(3):
            self.assertFalse(sync.observe(clear))
        self.assertFalse(sync.pending)
        self.assertEqual(sync.checked[1], zero)
        self.assertEqual(len(wealth.report(self.root).history), 1)

    def test_observations_can_change_without_an_explanation(self):
        import stash_coverage
        before = {D:5, E:900, A:120, C:20, "Manual":7}
        self.wallet.write_text(json.dumps(before))
        sync = BalanceSync(self.root)
        # Many sales, windfall, purchase, large crafting spend, empty bag.
        for i, (d, ex, alc, chaos) in enumerate(((0,0,0,37), (300,8200,294,500),
                                                (3,82,294,10), (0,0,1,0), (0,0,0,0))):
            totals = {D:d, E:ex, A:alc, C:chaos}
            grid = Reading(totals, dict.fromkeys(totals, 0), ())
            if i == 2:
                sync = BalanceSync(self.root)
            for _ in range(2):
                self.assertFalse(sync.observe(grid))
            self.assertTrue(sync.observe(grid))
            self.assertFalse(sync.pending)
            self.assertEqual(read_json(self.wallet), {**totals, "Manual":7})
            self.assertEqual(stash_coverage.funding_counts(totals, sync.coverage),
                             {k:v for k,v in totals.items() if v})
        self.assertEqual(len(wealth.report(self.root).history), 5)

    def test_missing_or_invalid_pair_cannot_generate_a_zero(self):
        bag_only = self.reader._scan(crop(self.frame, PACK))
        for reading in (bag_only, Reading({}, {}, ()), Reading({E:0}, {}, ()),
                        Reading({}, {D:0}, ()), Reading({E:0}, {E:0}, (), panel="unknown"),
                        Reading({D:0}, {D:0}, (), unknown=(D,)),
                        Reading({D:False}, {D:0}, ()), Reading({D:0}, {D:-1}, ()),
                        Reading({D:0}, {D:0}, ("Tab obscured",))):
            sync = BalanceSync(self.root)
            for _ in range(3):
                self.assertFalse(sync.observe(reading))
            self.assertTrue(sync.pending)
            self.assertIsNone(sync.checked)
            self.assertIsNone(sync.last_read)
            self.assertNotEqual(sync.display_status("Reading"), "Check reading")
            self.assertEqual(reading.combined(self.before), self.before)
            self.assertEqual(read_json(self.wallet), self.before)
        self.assertFalse(wealth.ledger(self.root).exists())

    def test_revisit_cannot_refresh_a_wallet_changed_by_another_writer(self):
        sync = BalanceSync(self.root)
        pair = self.reader.from_image(self.frame)
        for _ in range(3):
            sync.observe(pair)
        stamp = sync.last_read
        sync.observe(None)
        edit = {**read_json(self.wallet), E:345}
        self.wallet.write_text(json.dumps(edit))
        for _ in range(4):
            self.assertFalse(sync.observe(pair))
        self.assertEqual(sync.last_read, stamp)
        self.assertIsNone(sync.checked)
        self.assertEqual(sync.display_status("Reading"), "Wallet changed · review")
        self.assertEqual(read_json(self.wallet), edit)

    def test_preserve_legacy_rows_and_guard_simultaneous_edits(self):
        path = wealth.ledger(self.root)
        path.parent.mkdir()
        path.write_text("Timestamp,Event,TotalDiv,Divine Orb\n2025-01-01T00:00:00Z,Reference,1,1\n")
        changed = {**self.before, E:7}
        wealth.save_balances(self.root, self.before, changed)
        with self.assertRaises(ValueError):
            wealth.save_balances(self.root, self.before, self.before)
        with patch.object(wealth, "record", side_effect=OSError("write failed")), self.assertRaises(OSError):
            wealth.save_balances(self.root, changed, self.before)
        self.assertEqual(read_json(self.wallet), changed)
        with path.open() as stream:
            self.assertEqual([r["Event"] for r in csv.DictReader(stream)], ["Reference", "Edit"])
        self.assertEqual(len(wealth.report(self.root).history), 2)
