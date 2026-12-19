import io
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from PIL import Image

import campaign_gold as gold
import gold_activities as activities
from dataclasses import replace
from archive_export import records


class GoldTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.db = sqlite3.connect(self.root / "observations.sqlite3")
        self.addCleanup(self.db.close)
        gold.initialize(self.db)
        self.ledger = gold.Ledger(self.db)
        self.zone = ("G4_town", "Kingsmarch", 1)
        self.tick = 0

    def sample(self, amount, count=3):
        with redirect_stdout(io.StringIO()):
            for _ in range(count):
                self.tick += 1
                self.ledger.sample(amount, self.zone, f"2026-12-18T12:00:{self.tick:02d}+00:00")

    def test_hidden_mixed_noise_reset(self):
        self.sample(100)
        self.sample(999, 2)
        self.sample(None)
        self.zone = ("Conquerors_Karui_Offence", "Raider Village", 2)
        self.sample(128, 5)
        self.sample(0)
        self.ledger.reset()
        self.sample(300)
        rows = self.db.execute("select balance,net,context,visibility from wallet order by rowid").fetchall()
        self.assertEqual(rows, [(100,None,"town","initial"),(128,28,"mixed","gap"),
                                (0,-128,"conquerors","visible"),(300,None,"conquerors","initial")])
        exported = list(records(self.root, "sample"))
        self.assertEqual(len(exported), 4)
        self.assertEqual(exported,list(records(self.root, "sample")))

    def test_dated_ledger_net_and_reopening(self):
        self.sample(1709)
        self.sample(None)
        self.sample(1071)
        self.sample(2016)
        self.assertEqual(self.db.execute("select sum(net) from wallet").fetchone(), (307,))

    def test_contexts_and_level_bands(self):
        for code, label in [("G_Endgame_Town","town"), ("G4_3_2","campaign area"),
                            ("Conquerors_Karui_Offence","conquerors"), ("MapHideoutShoreline_Claimable","hideout claim"),
                            ("MapSavanna","map"), ("MapUniqueLake","unique map"),
                            ("ExpeditionLogBook_Tropical","expedition logbook"),
                            ("RitualLeagueBoss","ritual boss"), ("UnseenArea","other area")]:
            self.assertEqual(activities.activity(code), label)
        self.assertEqual(activities.stage("G4_town", 53), "Act 4")
        self.assertEqual(activities.stage("ExpeditionLogBook_Tropical", 68), "unspecified")
        self.assertEqual([activities.stage("MapSavanna", n).split()[0] for n in (None,64,65,69,70,79,80)],
                         ["map","map","early","early","mid","mid","late"])

    def test_crossings_and_report(self):
        reader = gold.Context(self.root/"Client.txt")
        self.sample(100)
        self.sample(None)
        for area in ("MapSavanna","G4_town"):
            reader.consume(f'[DEBUG Client 1] Generating level 69 area "{area}" with seed 123'.encode())
        self.zone = (reader.code,"Kingsmarch",reader.revision)
        with redirect_stdout(io.StringIO()):
            for _ in range(3):
                self.ledger.sample(250,self.zone,"2026-12-18T12:01:00Z",
                                   level=reader.level,crossings=reader.crossings)
        self.assertEqual(self.db.execute("SELECT area_level,crossed_areas FROM wallet WHERE net=150").fetchone(),
                         (69,'[["MapSavanna", 69], ["G4_town", 69]]'))
        self.sample(220)
        totals = activities.report(self.db)
        self.assertEqual(totals[("mixed","multiple contexts","unassigned")], [1,1,150])
        self.assertEqual(totals[("Act 4","town","Kingsmarch")], [1,0,-30])

    def test_omen_break_even(self):
        plain = activities.VendorBatch("legacy","sample","example",20,"bought",21000,1000,2,0,0,60)
        offer = replace(plain,sale_gold=46000,fee_gold=2000,omens=2,omen_total_ex=5,seconds=120)
        rates = dict(divine_per_ex=1/250, value_div_per_million=1)
        self.assertAlmostEqual(plain.cost_div_per_million(divine_per_ex=1/250), 0.4)
        self.assertIsNone(replace(plain,sale_gold=1000).cost_div_per_million(divine_per_ex=1/250))
        for invalid in (0, None, float("nan")):
            with self.assertRaises(ValueError):
                plain.cost_div_per_million(divine_per_ex=invalid)
        result = activities.compare_bartering(plain,offer,gold_per_hour=240000,**rates)
        self.assertEqual(result["extra_net_gold"], 24000)
        self.assertAlmostEqual(result["break_even_ex_per_omen"], 2.5)
        self.assertAlmostEqual(result["advantage_div"], 0)
        self.assertAlmostEqual(activities.compare_bartering(plain,offer,**rates)["advantage_div"],0.004)
        self.assertLess(activities.compare_bartering(plain,replace(offer,sale_gold=10000),**rates)["advantage_div"],0)
        with self.assertRaises(ValueError):
            activities.compare_bartering(plain,replace(offer,units=19),**rates)
        with self.assertRaises(ValueError):
            activities.compare_bartering(plain,plain,**rates)

    def test_area_stream_with_split_line_and_chat(self):
        log = self.root / "Client.txt"
        reader = gold.Context(log)
        log.write_bytes(b'[DEBUG Client 1] Generating level 53 area "G4_town" with seed 1\n'
                        b'[INFO Client 1] [SCENE] Set Source [Kings')
        self.assertEqual(reader.poll()[:2], ("G4_town",""))
        with log.open("ab") as file:
            file.write(b'march]\n[INFO Client 1] #name: Kingsmarch\n')
        self.assertEqual(reader.poll()[:2], ("G4_town","Kingsmarch"))
        log.write_bytes(b"new\n")
        self.assertEqual(reader.poll()[:2], ("",""))

    def test_missing_wallet_is_unknown(self):
        for color in ("black", "yellow", "white"):
            self.assertIsNone(gold.read_balance(Image.new("RGB",(150,60),color)))
