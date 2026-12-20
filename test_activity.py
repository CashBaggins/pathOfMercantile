"""Offline checks. No game window, network, current league data or input hooks."""
from contextlib import redirect_stdout
import csv
import io
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

import activity_reader as reader
import campaign_gold as gold
from archive_export import records
from gold_sessions import Session, iso
import session_review as sr
import wealth


def map_image(number, space=0):
    gray = np.zeros((30, 102), np.uint8)
    with np.load(Path(reader.__file__).with_name("activity_signatures.npz")) as refs:
        gray[8:25, 11:37] = refs["coin"]
        glyphs = refs["digits"]
    x = 96
    for c in number[::-1]:
        n = "0123456789,".index(c)
        w = sum(reader.WIDTHS[n]) // 2
        gray[9:24, x - w : x] = cv2.resize(glyphs[n], (w, 15))
        x -= w + space
    return gray


class ProbeTests(unittest.TestCase):
    def test_separators_touching_repeats_and_damage(self):
        for space in range(3):
            for n in ("123,456", "98,765", "111,222", "188,443", "1,000"):
                self.assertEqual(
                    reader.map_counter(map_image(n, space)), int(n.replace(",", ""))
                )
        for bad in ("12,34", "1234", "01,234", "1,23,456", "1,,234"):
            self.assertIsNone(reader.map_counter(map_image(bad)))
        image = map_image("188,443")
        image[:, 94:] = 0
        self.assertIsNone(reader.map_counter(image))
        image = map_image("188,443")
        image[:, :35] = 0
        self.assertIsNone(reader.map_counter(image))
        refs = dict(reader.signatures())
        refs["digits"] = refs["digits"].copy()
        refs["digits"][3] = refs["digits"][2]
        with patch.object(reader, "signatures", return_value=refs):
            self.assertIsNone(reader.map_counter(map_image("222,222")))

    def test_titles_ambiguous_and_centered(self):
        def put(name, offset=0):
            x, y, w, h = reader.TITLES[name]
            x += offset - 240
            y -= 48
            pixels = np.repeat(
                np.repeat(reader.signatures()[name], 2, axis=0), 2, axis=1
            )
            image[y : y + h, x : x + w] = np.pad(pixels, ((0, 1), (0, 1)), mode="edge")[
                :h, :w
            ]

        image = np.zeros((186, 864), np.uint8)
        self.assertIsNone(reader.heading(image))
        for title in reader.TITLES:
            image.fill(0)
            put(title)
            self.assertEqual(
                reader.heading(image[:, :534]),
                "vendor" if title == "obscurities" else title,
            )
        image.fill(0)
        put("exchange", 334)
        self.assertEqual(reader.heading(image), "exchange")
        put("stash")
        self.assertIsNone(reader.heading(image))
        image = np.zeros((240, 534), np.uint8)
        put("vendor")
        tab = np.repeat(np.repeat(reader.signatures()["buyback"], 2, axis=0), 2, axis=1)
        image[199:227, 431:527] = tab
        self.assertEqual(reader.heading(image), "buyback")
        image[199:227, 431:527] = tab // 2
        self.assertEqual(reader.heading(image), "vendor")

    def test_resampling_does_not_resolve_conflicts_or_accept_one_threshold(self):
        sample = map_image("112,300")
        for readings in ([116, 117], [116, None, 117, 117], [None, 116, 116, None]):
            with patch.object(reader, "_digits", side_effect=readings):
                self.assertIsNone(reader.map_counter(sample))
        with patch.object(reader, "_digits", side_effect=[116, None, 116, 116]):
            self.assertEqual(reader.map_counter(sample), 116)

    def test_only_the_native_map_coin_can_supply_probe_evidence(self):
        from unittest.mock import Mock
        evidence = Mock()
        probe = reader.Probe(evidence)
        zone = SimpleNamespace(scene="Act 5", code="G5_1", revision=1)
        def capture(*box):
            return SimpleNamespace(bgra=bytes([0,1,2,3]) * (box[2]*box[3]))
        probe.poll(0, zone, False, capture)
        evidence.record.assert_not_called()
        with patch.object(reader, "map_counter", return_value=18000):
            probe.poll(.2, zone, False, capture)
        source, origin, pixels, value = evidence.record.call_args.args
        self.assertEqual((source,origin,value), ("map",(1104,1200),18000))
        self.assertEqual(pixels(), bytes([2,1,0])*(136*40))
        zone.scene = "Home"
        zone.code = "HideoutTest"
        probe.poll(1, zone, True, capture)
        evidence.record.assert_called_once()

    def test_stability_breaks_and_unrelated_areas(self):
        probe = reader.Probe()
        zone = SimpleNamespace(scene="Quarry", code="G5_1", revision=1)
        self.assertEqual(probe.poll(0, zone, False, self.fail), (None, None))
        zone.scene = "Act 5"

        def capture(*args):
            return SimpleNamespace(bgra=bytes(40 * 136 * 4))

        with patch.object(
            reader,
            "map_counter",
            side_effect=[120] * 3 + [105] * 3 + [100] * 3 + [80] * 3,
        ):
            got = [probe.poll(i * 0.2, zone, False, capture)[1] for i in range(6)]
            self.assertEqual(got, [None, None, 120, 120, 120, 105])
            self.assertEqual(
                probe.poll(1.2, zone, False, lambda *_: None), ("map", None)
            )
            self.assertEqual(probe.poll(1.4, zone, False, capture), ("map", None))
            probe.poll(1.6, zone, False, capture)
            zone.revision += 1
            self.assertEqual(probe.poll(1.8, zone, False, capture), ("map", None))
            self.assertEqual(probe.poll(4, zone, False, capture), ("map", None))


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.live = self.root / "live"
        self.live.mkdir()
        self.db = sqlite3.connect(self.root / "observations.sqlite3")
        self.addCleanup(self.db.close)
        gold.initialize(self.db)
        self.session = Session(self.db, 10)
        self.zone = SimpleNamespace(
            code="HideoutTest", scene="Home", level=1, revision=1
        )
        self.ledger = gold.Ledger(self.db, self.session.id)

    def tick(self, t, balance=None, *, focus="foreground", panel=None, counter=None, bag=None):
        zone = self.zone
        with redirect_stdout(io.StringIO()):
            if focus != "foreground":
                self.ledger.interrupt()
            else:
                for i in range(3):
                    self.ledger.sample(
                        balance,
                        (zone.code, zone.scene, zone.revision),
                        iso(t - 0.02 + 0.01 * i),
                    )
        self.session.update(
            t,
            focus,
            "visible" if balance is not None else "hidden",
            zone,
            balance is not None,
            panel=panel,
            map_gold=counter,
            bag=bag,
        )

    def result(self):
        self.session.finish()
        return sr.review(self.db, self.root, self.session.id)

    def test_map_movement_separate_from_wallet_and_no_gap_bridge(self):
        self.tick(10, 100)
        self.zone.scene = "Act 5"
        self.tick(11, panel="map", counter=110)
        self.tick(12, panel="map", counter=85)
        self.tick(13, focus="background", panel="map", counter=15)
        self.tick(14, panel="map", counter=65)
        self.zone.scene = "Home"
        self.tick(15, 90)
        r = self.result()
        self.assertEqual(len(r["changes"]), 1)
        c = r["changes"][0]
        self.assertEqual(
            (c["net"], c["label"], c["movement"]),
            (-10, "Act map overlap", [[12, 110, 85]]),
        )
        self.assertTrue(c["away"])
        self.assertEqual(r["readings"], [[10, 100], [15, 90]])
        self.assertEqual(sum(v["b"] - v["a"] for v in r["visits"]), 5)
        self.assertIsNone(r["states"][3]["panel"])
        packet = [
            json.loads(p[-1]) for p in records(self.root, "demo") if p[1] == "state"
        ]
        self.assertEqual(
            [p["map_gold"] for p in packet if "map_gold" in p], [110, 85, 65]
        )
        self.assertTrue(
            all("panel" not in p for p in packet if p["focus"] == "background")
        )

    def test_quiet_wallet_and_panels_do_not_split_focus_or_claim_idle(self):
        self.tick(10, 100)
        self.tick(11, 100, panel="market")
        self.tick(12, 100, panel="stash")
        self.tick(13)
        self.tick(14, 100)
        self.tick(16, 100)
        self.tick(18, focus="background")
        self.tick(19, 100)
        self.tick(20, 100)
        r = self.result()
        self.assertFalse(r["changes"])
        self.assertEqual(len(r["visits"]), 3)
        v = r["visits"][0]
        self.assertEqual((v["views"], v["visible"], v["count"]), (2, 7, 0))
        self.assertEqual(v["panels"], {"Item market": 1, "Stash": 1})

    def test_zero_net_has_changes_and_mixed_visit_is_not_a_vendor(self):
        self.tick(10, 100)
        self.tick(11, 110)
        self.tick(12, 120)
        self.tick(13, 100)
        self.tick(14, 105, panel="exchange")
        self.tick(15, 110)
        self.zone.revision += 1
        self.tick(16, 100)
        r = self.result()
        self.assertEqual(r["opening"], r["closing"])
        self.assertEqual(
            [c["label"] for c in r["changes"]],
            [
                "Possible sales",
                "Possible sales",
                "Hideout · unresolved",
                "Hideout · unresolved",
                "Exchange visible",
                "Transition",
            ],
        )
        self.assertEqual(r["visits"][0]["count"], 6)

    def test_old_database_read_only_migration_and_identical_archive(self):
        self.tick(10, 100)
        self.tick(11, 110)
        self.session.finish()
        self.db.execute("ALTER TABLE gold_states DROP COLUMN panel")
        self.db.execute("ALTER TABLE gold_states DROP COLUMN map_gold")
        self.db.execute("ALTER TABLE gold_states DROP COLUMN bag")
        self.db.execute("ALTER TABLE gold_states DROP COLUMN trace")
        self.db.commit()
        before = list(records(self.root, "demo"))
        self.db.execute("PRAGMA query_only=1")
        self.assertEqual(sr.review(self.db, self.root)["closing"], 110)
        self.assertTrue(sr.write_review(self.db, self.root).is_file())
        self.db.execute("PRAGMA query_only=0")
        gold.initialize(self.db)
        gold.initialize(self.db)
        self.assertEqual(before, list(records(self.root, "demo")))

    def test_bag_views_show_zone_and_transfers_without_creating_wealth_events(self):
        def pack(n, stash=False):
            return dict(counts={wealth.EX:n} if n else {}, stash=stash)
        self.tick(10, 100, bag=pack(2, True))
        self.tick(11, 100, bag=pack(2, True))
        self.tick(12, 100, focus="background", bag=pack(40))
        self.tick(13, bag=pack(12))
        self.zone.scene = "Crypt"
        self.tick(14, 100, bag=pack(3))
        self.tick(15, 100, bag=pack(3))
        self.zone.scene = "Home"
        self.tick(16, 100, bag=pack(0, True))
        self.tick(17, 100)
        result = self.result()
        moves = result["bag"]
        self.assertEqual([(b["delta"],b["after"]) for b in moves], [(None,2),(1,3),(-3,0)])
        self.assertEqual((moves[1]["scene"],moves[1]["t"]), ("Crypt",14))
        self.assertEqual(moves[1]["interval"], "Interrupted")
        self.assertEqual(moves[2]["panel"], "Stash")
        self.assertEqual(result["currency"], [])
        self.assertEqual(result["opening"], result["closing"])
        self.assertFalse(wealth.ledger(self.root).exists())
        rows = [json.loads(p[-1]) for p in records(self.root,"demo") if p[1]=="state"]
        self.assertEqual([json.loads(r["bag"]) for r in rows if "bag" in r],
                         [pack(2,True),pack(3),pack(0,True)])
        self.assertIn("Bag changes",sr.write_review(self.db,self.root).read_text(encoding="utf-8"))

    def test_bag_interval_keeps_the_observation_separate_from_a_mixed_route(self):
        def read(t, n, stash=False):
            self.tick(t, 100, bag=dict(counts={wealth.EX:n} if n else {}, stash=stash))
        self.zone.code, self.zone.scene = "G4_1", "Beach"
        read(10, 1)
        self.tick(11)
        read(12, 3)
        self.zone.code, self.zone.scene = "G4_2", "Crypt"
        self.tick(13)
        self.zone.code, self.zone.scene = "G4_1", "Beach"
        read(14, 4)
        self.tick(14.5)
        read(15, 4)
        read(16, 0, True)
        self.tick(17)
        moves = self.result()["bag"]
        self.assertEqual([m["interval"] for m in moves],
                         ["First view", "Same area", "Mixed areas", "Panel open"])
        self.assertEqual(moves[2]["scene"], "Beach")
        self.assertEqual(moves[3]["lower"], 15)

    def test_bag_link_requires_one_matching_movement_and_no_stash_source(self):
        marker = dict(lower=11, observed=17, items={wealth.DIV:1})
        move = dict(t=13, panel="Inventory", item=wealth.DIV, delta=1)
        for candidates in ([move,move], [dict(move, t=10)], [dict(move, delta=2)],
                           [dict(move, panel="Stash")], [dict(move, delta=None)]):
            sr.link_bag_changes([marker],candidates)
            self.assertNotIn("bag_seen",marker)
        sr.link_bag_changes([marker],[move])
        self.assertEqual(marker["bag_seen"], [move])
        self.assertEqual(marker["items"], {wealth.DIV:1})

    def test_exact_trade_evidence_conflicts_and_review(self):
        self.tick(10, 100)
        self.tick(11, 90)
        self.tick(12, 92)
        self.tick(13, 99)
        r = self.result()
        first, second, later = r["changes"]
        gold_rows = [
            dict(
                segment=r["id"],
                observed_utc=iso(c["b"]),
                balance=c["balance"],
                net=c["net"],
            )
            for c in (first, second)
        ]
        record = dict(
            ScanID="5",
            Status="Verified",
            ActualGold="8",
            Charged="10",
            Refunded="2",
            Evidence=json.dumps(dict(gold=gold_rows)),
        )
        for wrong in (
            [record, record],
            [dict(record, Charged="11")],
            [dict(record, Refunded="3")],
        ):
            sr.match_trades(r["changes"], wrong, r["id"])
            self.assertIsNone(first["trade"])
        sr.match_trades(r["changes"], [record], r["id"])
        self.assertEqual(first["trade"], "Scan 5 · Verified")
        self.assertEqual(second["label"], "Trade log match")
        self.assertIsNone(later["trade"])
        sr.match_trades(
            r["changes"], [dict(record, Status="Review", ActualGold="")], r["id"]
        )
        self.assertEqual(first["label"], "Trade under review")

    def test_script_injection_no_wallet_missing_optional_sources(self):
        self.zone.scene = "</script><script>oops</script>"
        self.tick(10)
        self.tick(11)
        self.session.finish()
        self.assertIsNone(sr.write_review(self.db, self.root, "missing"))
        (self.live / "wealth_log.csv").write_text("Event,Timestamp\nInventory,\n")
        html = sr.write_review(self.db, self.root).read_text(encoding="utf-8")
        self.assertNotIn("<script>oops", html)
        self.assertIn("Currency history incomplete", html)
        self.assertIn('"readings":[]', html)

    def test_price_only_change_and_closing_mark_use_the_saved_reference(self):
        self.tick(10, 120)
        self.tick(12, 120)
        self.tick(14, 120)
        folder = self.root / "snapshots"
        folder.mkdir()
        profile = dict(league="Sample", start_utc=iso(1))
        (self.root / "league.json").write_text(json.dumps(profile))
        with wealth.ledger(self.root).open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=[*wealth.FIELDS, wealth.EX])
            writer.writeheader()
            for stamp, event, price in [
                (11, "Inventory", 0.005),
                (13, "Refresh", 0.010),
            ]:
                ref = dict(
                    **profile,
                    checked_utc=iso(stamp),
                    divine_per_unit={wealth.EX: price},
                )
                (folder / f"{stamp}.json").write_text(json.dumps(ref))
                writer.writerow(
                    dict(
                        Timestamp=iso(stamp),
                        Event=event,
                        ReferenceUTC=iso(stamp),
                        TotalDiv=price * 10,
                        **{wealth.EX: 10},
                    )
                )
        rows = self.result()["currency"]
        self.assertEqual([r["fixed"] for r in rows], [0.1, 0.1])
        self.assertEqual([r["recorded"] for r in rows], [0.05, 0.1])
        self.assertEqual(rows[1]["items"], {})
        ref["divine_per_unit"] = {wealth.EX: 0.025}
        (folder / "13.json").write_text(json.dumps(ref))
        result = self.result()
        self.assertIsNone(result["currency"][0]["fixed"])
        self.assertTrue(result["warnings"])

    def test_recorder_can_finish_after_a_display_only_reload(self):
        self.zone.scene, self.zone.code = "Crypt", "G5_2"
        self.tick(10, 100, bag=dict(stash=False, counts={}))
        self.tick(11, 100, bag=dict(stash=False, counts={wealth.DIV: 1}))
        self.tick(13, 100, bag=dict(stash=True, counts={}))
        self.tick(14, 100)
        with wealth.ledger(self.root).open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=[*wealth.FIELDS, wealth.DIV])
            writer.writeheader()
            for t, kind, n in [(9, "Reference", 1), (12, "Refresh", 1), (13, "Inventory", 2)]:
                writer.writerow(dict(
                    Timestamp=iso(t), Event=kind, TotalDiv=n, **{wealth.DIV: n},
                    BalanceRead=json.dumps(dict(stash={wealth.DIV: n}, bag={})) if t == 13 else "",
                ))
        with patch.object(wealth, "_Changes", side_effect=AssertionError("Older display module")):
            result = self.result()
        movement, = result["earnings"]
        self.assertEqual((movement["t"], movement["confirmed"], movement["scene"], movement["div"]),
                         (11, 13, "Crypt", 1))

    def test_item_sighting_matches_one_delta_only_and_refresh_does_not_reset_time(self):
        self.zone.scene = "Crypt"
        self.zone.code = "G5_2"
        self.tick(10, 100)
        self.tick(12, 100)
        self.tick(14, 100)
        self.zone.scene = "Town"
        self.zone.code = "G5_town"
        self.tick(16, 100)
        self.tick(18, 100)
        with wealth.ledger(self.root).open("w", newline="") as stream:
            writer = csv.DictWriter(
                stream, fieldnames=[*wealth.FIELDS, wealth.DIV, "Other"]
            )
            writer.writeheader()
            for t, event, n, other in [
                (10, "Inventory", 1, 0),
                (14, "Refresh", 1, 0),
                (17, "Inventory", 2, 1),
                (18, "Refresh", 2, 1),
            ]:
                audit = dict(at=iso(t - 0.1), beforeAt=iso(11), before={wealth.DIV: 1})
                writer.writerow(
                    dict(
                        Timestamp=iso(t),
                        Event=event,
                        TotalDiv=n,
                        BalanceRead=json.dumps(audit) if t == 17 else "",
                        **{wealth.DIV: n, "Other": other},
                    )
                )
        data = self.result()
        m = data["currency"][2]
        self.assertEqual(m["lower"], 11)
        self.assertEqual(m["candidates"], ["Crypt", "Town"])
        self.assertEqual(m["links"], [])
        self.assertIsNone(m["fixed"])
        folder = self.live / "reviews"
        folder.mkdir()
        path = folder / (data["id"] + ".evidence.json")
        drop = dict(
            drop=iso(12),
            in_bag=iso(13),
            item=wealth.DIV,
            count=1,
            scene="Crypt",
            source="clip",
        )
        for bad in (
            [drop, drop],
            [dict(drop, count=2)],
            [dict(drop, scene="Town")],
            [dict(drop, drop=iso(10))],
            [dict(drop, in_bag=iso(17))],
        ):
            path.write_text(json.dumps(bad))
            self.assertFalse(self.result()["currency"][2]["links"])
        path.write_text(json.dumps([drop]))
        r = self.result()
        self.assertEqual(len(r["currency"][2]["links"]), 1)
        self.assertEqual(r["currency"][2]["items"], {wealth.DIV: 1, "Other": 1})
        self.assertEqual(r["currency"][3]["items"], {})
        self.assertEqual(
            sum((m["items"] or {}).get(wealth.DIV, 0) for m in r["currency"]), 1
        )


if __name__ == "__main__":
    unittest.main()
