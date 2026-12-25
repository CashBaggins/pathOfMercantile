"""No personal screenshots, inputs, network access or real balances."""
import csv
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import currency_tab as ct
import currency_validation
from capture_evidence import Evidence
import dedicated_tabs as tabs
import inventory_value
import session_review
import stash_coverage as scope
import wealth


ICE = "Lesser Essence of Ice"
FIRE = "Greater Essence of Flames"
OMEN = "Omen of Bartering"
RUNE = "Ancient Rune of Animosity"
DIV = "Divine Orb"
IRE = "Diluted Liquid Ire"


def draw_grid(frame, expanded=False):
    for x, y in (tabs.EXPANDED if expanded else tabs.SLOTS["essence"]):
        left = x - int(x in (61, 133, 205, 282, 762))
        for i, shade in zip((-1, 0, 1, 2), (60, 175, 66, 12)):
            frame[y+12:y+56, (left+i, left+68-i)] = shade
            frame[(y+i, y+68-i), left+12:left+56] = shade


class Recognition(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reader = ct.Reader()
        cls.reader.crystals = tabs.Crystals(cls.reader.icons)

    def tile(self, name, amount):
        tile = np.full((68, 68, 3), 28, dtype=np.uint8)
        if name in tabs.GROUPS["essence"]:
            tile[26:58, 10:58] = self.reader.crystals.ref[name]
        else:
            tile[26:61, 8:61] = self.reader.icons[name]
        left = 7
        for digit in str(amount):
            mask = self.reader.digits[digit]
            h, w = mask.shape
            tile[6:6+h, left:left+w][mask] = 255
            left += w + 2
        return tile

    def test_all_tiers_and_special_essences(self):
        self.assertEqual(len(tabs.GROUPS["essence"]), 82)
        self.assertEqual({n for n in self.reader.tracked if "Essence of " in n},
                         tabs.GROUPS["essence"])
        for pos, name in tabs.ESSENCE.items():
            for n in (1, 112, 5000):
                meta = dict(source="essence", origin=pos)
                self.assertEqual(currency_validation._replay(self.reader, meta, self.tile(name, n)),
                                 (name, n, None), (name, n))

    def test_bad_tier_missing_digits_and_oversize_do_not_prove_a_quantity(self):
        pos = next(xy for xy, k in tabs.ESSENCE.items() if k == ICE)
        for tile in (self.tile("Essence of Ice", 2), self.tile(ICE, ""),
                     self.tile(ICE, 5001), np.zeros((68, 68, 3), np.uint8)):
            _, n, issue, _ = tabs.read_slot(self.reader, "essence", pos, tile)
            self.assertIsNone(n)
            self.assertTrue(issue)

    def reflected(self, name, *, left, leading):
        # Synthetic bare artwork. Use different crystals from the private
        # examples and fingerprint the strips before adding any digits.
        tile = self.tile(name, "")
        if leading:
            tile[11:13, left-1] = 255
            tile[13, left-2] = 255
        else:
            for i in range(18):
                tile[10+i, left+10+i:left+13+i] = 255
        right = left + 7
        ref = {"right": [right, tabs._stamp(tile[:28, right:65])]}
        if leading:
            ref["left"] = [left, tabs._stamp(tile[:28, 4:left])]
        self.enterContext(patch.dict(tabs.LAYOUT["essence"], count_art={name: ref}))
        pos = next(p for p, item in tabs.ESSENCE.items() if item == name)

        def numbered(text):
            out = tile.copy()
            x = left
            for d in text:
                glyph = self.reader.digits[d]
                h, w = glyph.shape
                out[10:10+h, x:x+w][glyph] = 255
                x += w + 2
            return out

        def read(t):
            return tabs.read_slot(self.reader, "essence", pos, t)[:3]

        return numbered, read

    def test_merged_left_reflection_requires_exact_ink_and_trusted_edges(self):
        for x in (9, 10):
            tile, read = self.reflected(FIRE, left=x, leading=True)
            self.assertEqual(self.reader.read_count(tile("1"), FIRE, panel="essence"), (None, "digits"))
            for text in ("1", "10", "11", "18", "121", "1000"):
                original = tile(text)
                self.assertEqual(read(original), (FIRE, int(text), None), text)
                np.testing.assert_array_equal(original, tile(text))
            for y, col in ((11, x-1), (15, x+3), (17, x+8)):
                changed = tile("1")
                changed[y, col, 0] ^= 1 if col != x+3 else 255
                self.assertEqual(read(changed), (FIRE, None, "digits"))
            for text in ("", "01", "5001"):
                self.assertIsNone(read(tile(text))[1])
            clipped = tile("18")
            clipped[9:27, x+12:] = 28
            self.assertEqual(read(clipped), (FIRE, None, "digits"))
            # A compact tab correction cannot transfer to a bag or extra slot.
            self.assertIsNone(self.reader.read_count(tile("1"), FIRE, panel="bag")[0])
            extra = next(iter(tabs.OVERFLOW))
            self.assertIsNone(tabs.read_slot(self.reader, "essence", extra, tile("1"))[1])

    def test_streak_to_right_requires_all_exposed_art_and_a_real_number(self):
        tile, read = self.reflected(ICE, left=9, leading=False)
        self.assertEqual(self.reader.read_count(tile("1"), ICE, panel="essence"), (None, "digits"))
        self.assertEqual(read(tile("1")), (ICE, 1, None))
        self.assertEqual(read(tile("")), (ICE, None, "digits"))
        for y, x in ((10, 11), (11, 21), (17, 50)):
            damaged = tile("1")
            damaged[y, x, 0] ^= 255 if x == 11 else 1
            self.assertEqual(read(damaged), (ICE, None, "digits"))
        covered = tile("1")
        covered[10:23, 16:20] = 255
        self.assertIsNone(read(covered)[1])

    def test_only_positive_omens_and_runes_on_their_own_pages(self):
        for panel, name, other in (("ritual", OMEN, RUNE), ("runes", RUNE, OMEN)):
            pos = next(p for p in tabs.SLOTS[panel] if p not in tabs.RUNE_TRIPLETS)
            def read(t):
                return tabs.read_slot(self.reader, panel, pos, t)[:3]

            self.assertEqual(read(self.tile(name, 3)), (name, 3, None))
            self.assertTrue(read(self.tile(other, 1))[2])
            dark = np.full((68, 68, 3), 28, np.uint8)
            dark[:20, :20] = 255
            self.assertIsNone(read(dark)[1])

    def test_personal_tab_and_same_frame_inventory_with_unknown_and_auxiliary(self):
        frame = np.full((1440, 2560, 3), 28, dtype=np.uint8)
        for i in (0, 3, 4):
            ct.crop(frame, ct.ANCHORS[i])[:] = self.reader.anchors[i]
        draw_grid(frame)
        blank = tabs._stamp(frame[:60, :60])
        refs = {k or f"{x},{y}": blank for (x,y), k in tabs.SLOTS["essence"].items()}
        marks = [(box, tabs._stamp(ct.crop(frame, box))) for box,_ in tabs.LAYOUT["essence"]["marks"]]
        self.enterContext(patch.dict(ct.VACANCIES, bag=[blank]))
        self.enterContext(patch.dict(tabs.LAYOUT["essence"], marks=marks, vacant=refs))
        x, y = next(p for p, k in tabs.ESSENCE.items() if k == ICE)
        frame[y+4:y+64, x+4:x+64] = self.tile(ICE, 2)[4:64, 4:64]
        u, v = next(iter(tabs.OVERFLOW))
        frame[v+4:v+64, u+4:u+64] = self.tile(ICE, 1)[4:64, 4:64]
        a, b = ct.BAG[3]
        frame[b:b+68, a:a+68] = self.tile(OMEN, 1)
        def read():
            return self.reader.from_image(frame)
        view = read()
        self.assertEqual((view.panel, view.stash[ICE], view.bag[OMEN]), ("essence", 3, 1))
        self.assertFalse(view.warnings)
        self.assertEqual(view.stash[FIRE], 0)
        frame[y+4:y+64, x+4:x+64] = 35
        view = read()
        self.assertIn(ICE, view.unknown)
        self.assertNotIn(ICE, view.stash)
        frame[marks[0][0][1], marks[0][0][0]] = 255
        self.assertEqual(read().panel, "essence")
        frame[y, x+20] = 0
        self.assertIsNone(read())

    def test_miscellaneous_stacks_and_fixed_slots_stay_separate(self):
        for name in (IRE, "Ancient Diluted Liquid Ire", "Diluted Liquid Greed", DIV):
            tile = self.tile(name, 2)
            pos = next(iter(tabs.OVERFLOW))
            self.assertEqual(tabs.read_slot(self.reader, "essence", pos, tile)[:3], (name, 2, None))
            fixed = next(iter(tabs.ESSENCE))
            self.assertIsNone(tabs.read_slot(self.reader, "essence", fixed, tile)[1])
            self.assertIsNone(tabs.read_slot(self.reader, "essence", (375, 922), tile, layout=2)[1])
            compact = self.tile(name, "")
            compact[20:] = 28
            compact[26:58, 11:59] = self.reader.compact_icons[name]
            self.assertIsNone(tabs.read_slot(self.reader, "essence", pos, compact)[1])
            compact[10:23, 10:15][self.reader.digits["1"]] = 255
            self.assertEqual(tabs.read_slot(self.reader, "essence", pos, compact)[:3], (name, 1, None))

    def test_shifted_specials_keep_the_layout_in_replay(self):
        place = (375, 760)
        for version, name in ((1, "Essence of Hysteria"), (2, "Essence of Delirium")):
            meta = dict(source="essence", origin=place, layout=version)
            t = self.tile(name, 3)
            self.assertEqual(currency_validation._replay(self.reader, meta, t), (name, 3, None))
            self.assertIsNone(currency_validation._replay(self.reader, dict(meta, layout=3-version), t)[1])

    def test_unconfirmed_landmarks_survive_diagnostic_round_trip(self):
        import cv2
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", POM_CAPTURE_EVIDENCE="1"):
            with Evidence(tmp, "currency") as writer:
                for panel in ("ritual", "runes"):
                    tab = np.zeros((940, 847, 3), np.uint8)
                    for box, ref in tabs.LAYOUT[panel][:2]:
                        block = ct.crop(tab, box, ct.TAB)
                        block[:] = cv2.resize(np.uint8(ref), block.shape[1::-1],
                                              interpolation=cv2.INTER_NEAREST)[:, :, None]
                    self.assertIs(tabs._matches(block, ref), True)
                    found, _, hint = tabs.inspect(tab)
                    self.assertIsNone(found)
                    self.assertIs(type(hint["marks"]), int)
                    self.assertEqual(hint["marks"], 2)
                    self.assertEqual(hint["panel"], panel)
                    writer.record_dedicated(tab, hint, "unconfirmed", at="test")
            self.assertEqual((writer.failed, writer.written), (0, 2))
            for path in (Path(tmp)/"live/capture-evidence/dedicated-layout").glob("*.png"):
                with Image.open(path) as im:
                    meta = json.loads(im.info["observation"])
                    self.assertEqual(tabs.inspect(np.array(im))[2]["panel"], meta["panel"])
                    self.assertEqual(meta["marks"], 2)

    def test_masked_diagnostics_on_blocked_expanded_grid(self):
        frame = np.full((1440, 2560, 3), 28, dtype=np.uint8)
        for i in (0, 4):
            ct.crop(frame, ct.ANCHORS[i])[:] = self.reader.anchors[i]
        draw_grid(frame, expanded=True)
        tab, pack = ct.crop(frame, ct.TAB), ct.crop(frame, ct.PACK)
        self.assertEqual(tabs.inspect(tab)[:2], ("essence", 2))
        frame[679, 410] = 0
        self.assertIsNone(tabs.detect(tab))
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", POM_CAPTURE_EVIDENCE="1"):
            with Evidence(tmp, "currency") as writer:
                for i in range(5):
                    with patch("capture_evidence.time.monotonic", return_value=100+i):
                        self.assertIsNone(self.reader.read(tab, pack, evidence=writer, at="test"))
            paths = list((Path(tmp)/"live/capture-evidence/dedicated-layout").glob("*.png"))
            self.assertEqual(len(paths), 2)
            with Image.open(paths[0]) as im:
                meta = json.loads(im.info["observation"])
                masked = np.array(im)
            self.assertEqual((meta["reason"], meta["panel"]), ("unconfirmed", "essence"))
            self.assertFalse(masked[:100].any())
            self.assertFalse(ct.crop(masked, (390, 280, 490, 450), ct.TAB).any())
            self.assertEqual(tabs.inspect(masked), tabs.inspect(tab))


def view(panel, stash, bag=None, unknown=()):
    return ct.Reading(stash, {**dict.fromkeys(stash, 0), **(bag or {})}, (),
                      panel=panel, unknown=unknown)


class Balances(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "league.json").write_text('{"league":"Test","start_utc":"2025-01-01T00:00:00Z"}')
        self.wallet = self.root / "my_currency.json"
        self.wallet.write_text(json.dumps({DIV: 1}))
        self.db = self.root / "observations.sqlite3"
        self.db.touch()
        self.sync = ct.BalanceSync(self.root)

    def check(self, reading):
        self.assertFalse(self.sync.observe(reading))
        self.assertFalse(self.sync.observe(reading))
        self.sync.observe(reading)
        self.assertFalse(self.sync.pending, self.sync.audit)
        self.sync.observe(None)
        return json.loads(self.wallet.read_text())

    def test_unseen_zero_and_withdrawal_redeposit_across_restart(self):
        normal = view("currency", {ICE:0, DIV:1})
        self.check(normal)
        self.assertIsNone(scope.observed(scope.latest(self.root)["views"], "essence", ICE))
        self.assertEqual(self.check(view("essence", {ICE:5, FIRE:0})), {DIV:1, ICE:5})
        self.assertEqual(self.sync.audit["opening"], {ICE:5})
        self.assertEqual(self.check(normal)[ICE], 5)
        self.sync = ct.BalanceSync(self.root)
        self.assertEqual(scope.observed(self.sync.coverage["views"], "essence", FIRE), 0)
        self.assertEqual(self.check(view("currency", {ICE:0, DIV:1}, {ICE:2}))[ICE], 5)
        self.assertNotIn(ICE, scope.funding_counts({ICE:5}, scope.latest(self.root)))
        self.assertEqual(self.check(view("essence", {ICE:3}, {ICE:2}))[ICE], 5)
        self.assertEqual(self.check(view("essence", {ICE:5}))[ICE], 5)
        self.assertEqual(scope.funding_counts({ICE:5}, scope.latest(self.root)), {ICE:5})
        with wealth.ledger(self.root).open(encoding="utf-8-sig") as f:
            self.assertEqual(len(list(csv.DictReader(f))), 1)
        self.assertEqual(self.check(view("essence", {ICE:0}))[ICE], 0)

    def test_deposit_affinity_and_unknown_do_not_erase(self):
        self.check(view("currency", {ICE:0, DIV:1}, {ICE:4}))
        self.assertEqual(self.check(view("currency", {ICE:0, DIV:1}))[ICE], 4)
        self.assertEqual(self.check(view("essence", {FIRE:0}, unknown=(ICE,)))[ICE], 4)
        self.assertIsNone(scope.observed(self.sync.coverage["views"], "essence", ICE))
        self.assertEqual(self.check(view("essence", {ICE:4}))[ICE], 4)
        self.assertNotIn("opening", self.sync.audit)

    def test_positive_only_tabs_and_other_bag_items(self):
        self.check(view("ritual", {OMEN:3}, {DIV:2}))
        self.check(view("runes", {RUNE:2}, {DIV:2}))
        self.check(view("essence", {ICE:1}, {DIV:2}))
        saved = self.check(view("currency", {OMEN:0, RUNE:0, DIV:1, ICE:0}, {DIV:2}))
        self.assertEqual(saved, {OMEN:3, RUNE:2, DIV:3, ICE:1})
        self.assertEqual(inventory_value.paired(self.sync.audit, saved), {DIV:2})
        saved = self.check(view("ritual", {OMEN:1}))
        self.assertEqual(saved[OMEN], 3)
        self.assertNotIn(OMEN, scope.funding_counts(saved, scope.latest(self.root)))

    def test_affinity_to_uncalibrated_pages_stays_unobserved(self):
        names = ["Cat Idol", "Breach Splinter", "Soul Core of Vizoma", "Liquid Envy"]
        before = {DIV:1, **dict.fromkeys(names, 3)}
        self.check(view("currency", before))
        after = self.check(view("currency", {DIV:1, **dict.fromkeys(names, 0)}))
        self.assertEqual(before, after)
        coverage = scope.latest(self.root)
        self.assertEqual(scope.funding_counts(after, coverage), {DIV:1})
        for name in names:
            self.assertIsNone(scope.observed(coverage["views"], scope.dedicated_page(name), name))

    def test_even_repeated_tab_switches_cannot_prove_two_distinct_stacks(self):
        a = view("essence", {ICE:5})
        b = view("currency", {DIV:1, ICE:2})
        self.check(a)
        self.assertEqual(self.check(b)[ICE], 5)
        self.sync = ct.BalanceSync(self.root)
        self.assertEqual(self.check(a)[ICE], 5)
        self.assertEqual(self.check(b)[ICE], 5)
        self.assertEqual(self.check(a)[ICE], 5)
        self.assertEqual(self.check(b)[ICE], 5)
        self.assertEqual(self.check(a)[ICE], 5)
        self.assertEqual(self.sync.coverage["overlap"], [ICE])
        self.assertEqual(scope.funding_counts(json.loads(self.wallet.read_text()), self.sync.coverage),
                         {DIV: 1})
        self.assertEqual(self.check(view("currency", {DIV:1, ICE:0}))[ICE], 5)
        self.assertEqual(self.check(view("essence", {ICE:7}))[ICE], 7)
        self.assertFalse(self.sync.coverage["overlap"])
        self.assertEqual(scope.funding_counts(json.loads(self.wallet.read_text()), self.sync.coverage),
                         {DIV: 1, ICE: 7})

    def test_partial_dedicated_sale_preserves_unresolved_balance_without_funding_it(self):
        self.check(view("essence", {ICE:1, FIRE:3}))
        after = self.check(view("essence", {ICE:0}, unknown=(FIRE,)))
        self.assertEqual(after, {DIV:1, ICE:0, FIRE:3})
        self.assertEqual(scope.funding_counts(after, scope.latest(self.root)), {DIV:1})
        self.assertEqual(self.check(view("essence", {ICE:0, FIRE:0}))[FIRE], 0)

    def test_deferred_funding_is_not_restored_by_an_unrelated_page(self):
        self.check(view("essence", {ICE:4}))
        saved = self.check(view("currency", {ICE:0, DIV:1}))
        self.assertEqual(saved[ICE], 4)
        self.assertIn(ICE, self.sync.coverage["deferred"])
        self.check(view("ritual", {OMEN:2}))
        self.assertNotIn(ICE, scope.funding_counts(saved, scope.latest(self.root)))
        self.check(view("essence", {ICE:4}))
        self.assertEqual(scope.funding_counts(saved, scope.latest(self.root))[ICE], 4)

    def test_portable_liquid_withdrawal_deposit_and_hidden_owner(self):
        first = self.check(view("essence", {ICE: 0, IRE: 3}, {IRE: 2}))
        self.assertEqual(first[IRE], 5)
        self.assertEqual(self.sync.audit["opening"], {IRE: 3})
        self.assertEqual(self.check(view("currency", {DIV: 1, IRE: 0}, {IRE: 2})), first)
        self.assertNotIn(IRE, scope.funding_counts(first, scope.latest(self.root)))
        self.sync = ct.BalanceSync(self.root)
        self.assertEqual(self.check(view("essence", {ICE: 0}, {IRE: 5})), first)
        self.assertNotIn(IRE, self.sync.coverage["held"])
        self.assertEqual(self.check(view("currency", {DIV: 1, IRE: 5})), first)
        self.assertEqual(self.check(view("essence", {ICE: 0, IRE: 5})), first)
        self.assertIn(IRE, self.sync.coverage["overlap"])
        self.assertNotIn("opening", self.sync.audit)
        self.assertEqual(self.check(view("currency", {DIV: 1, IRE: 0})), first)
        self.assertEqual(self.check(view("essence", {ICE: 0})), first)
        self.assertNotIn(IRE, scope.funding_counts(first, self.sync.coverage))
        self.assertIsNone(scope.observed(self.sync.coverage["views"], "delirium", IRE))

    def test_auxiliary_is_not_authority_to_reduce_other_holdings(self):
        for item in (IRE, OMEN, "Orb of Alchemy"):
            saved = {item: 12}
            balance, stash, _, cov, opening = scope.reconcile(
                view("essence", {item: 3}, {item: 1}), saved, {}, "one")
            self.assertEqual(balance, saved)
            self.assertEqual((stash, opening), ({}, {}))
            self.assertNotIn(item, scope.funding_counts(balance, cov))
            balance, _, _, cov, _ = scope.reconcile(
                view("currency", {item: 0}), saved, cov, "two")
            self.assertEqual(balance, saved)
            self.assertNotIn(item, scope.funding_counts(balance, cov))
            balance, _, _, cov, _ = scope.reconcile(
                view("essence", {item: 7}, {item: 5}), saved, cov, "three")
            self.assertEqual(scope.funding_counts(balance, cov), saved)

    def test_missing_bag_part_of_portable_stack_is_unresolved(self):
        start = self.check(view("essence", {IRE: 3}, {IRE: 2}))
        after = self.check(view("currency", {IRE: 0, DIV: 1}))
        self.assertEqual(start, after)
        self.assertEqual(self.sync.coverage["held"], [IRE])
        self.assertNotIn(IRE, scope.funding_counts(after, self.sync.coverage))

    def test_portable_balance_remains_a_single_lower_bound_on_three_pages(self):
        first = self.check(view("ritual", {OMEN: 3}))
        for panel in ("currency", "essence", "ritual", "currency", "essence"):
            self.assertEqual(self.check(view(panel, {OMEN: 3})), first)
            self.assertNotIn("opening", self.sync.audit)
        self.assertIn(OMEN, self.sync.coverage["overlap"])

    def test_legacy_checks_migrate_without_zeroes(self):
        with closing(sqlite3.connect(self.db, isolation_level=None)) as db:
            db.execute("CREATE TABLE currency_checks(first_utc TEXT PRIMARY KEY, confirmed_utc TEXT)")
            db.execute("INSERT INTO currency_checks VALUES ('2024-01-01T00:00:00Z','2024-01-01T00:00:00Z')")
            self.check(view("essence", {ICE:0}))
            self.assertEqual(db.execute("SELECT COUNT(coverage) FROM currency_checks").fetchone()[0], 1)
            _, events = inventory_value.anchors(db, [], 0, 1e11, [])
            self.assertIsNone(events[0][3])
            self.assertEqual(events[1][3]["panel"], "essence")

    def test_archive_keeps_scope_for_both_a_change_and_an_unchanged_check(self):
        import archive_export
        with closing(sqlite3.connect(self.db, isolation_level=None)) as db:
            db.execute("CREATE TABLE wallet(id INTEGER, observed_utc TEXT)")
        self.check(view("essence", {ICE:3, FIRE:0}))
        self.check(view("currency", {DIV:1, ICE:0}))
        history = list(archive_export.wallet_records(self.root, "Test"))
        self.assertEqual(len(history), 1)
        audit = json.loads(history[0][-1])["BalanceRead"]
        self.assertEqual(audit["opening"], {ICE:3})
        self.assertEqual(audit["coverage"]["panel"], "essence")
        checks = [json.loads(json.loads(r[-1])["coverage"]) for r in
                  archive_export.records(self.root, "Test") if r[1] == "check"]
        self.assertEqual([c["panel"] for c in checks], ["essence", "currency"])
        self.assertEqual(scope.observed(checks[-1]["views"], "essence", FIRE), 0)
        self.assertEqual(scope.observed(checks[-1]["views"], "essence", ICE), 3)
        self.assertIsNone(scope.observed(checks[-1]["views"], "ritual", OMEN))

    def test_discovery_lifts_value_but_only_observed_pickup_earns_income(self):
        changes = wealth._Changes((1, 1, None))
        audit = {"opening": {ICE:5}}
        for t, n in ((0,0),(4,5)):
            changes.observe({"Timestamp":datetime.fromtimestamp(t,timezone.utc).isoformat(),
                             "Event":"Inventory", DIV:1, ICE:n,
                             "BalanceRead":json.dumps(audit) if n else ""})
        rates = {wealth.EX:1, ICE:2}
        now = {DIV:1, ICE:5}
        self.assertEqual(changes.totals(now, rates)["SessionEx"], 0)
        self.assertFalse(session_review.partition_receipts(changes.receipts, [], 1, 6, rates))
        moves = [dict(t=2, item=ICE, delta=1, confirmed=4)]
        self.assertEqual(changes.totals(now, rates, moves)["SessionEx"], 2)
        self.assertEqual([m["delta"] for m in session_review.partition_receipts(
            changes.receipts, moves, 1, 6, rates)], [1])

    def test_unrelated_pickup_waits_for_its_own_tab(self):
        def state(t, n):
            return dict(a=t, b=t+1, code="A", scene="Campaign", focus="foreground",
                        panel=None, wallet="visible", bag=json.dumps(dict(stash=False, counts={ICE:n})))
        self.check(view("currency", {ICE:0, DIV:1}))
        events = [(3, {DIV:1, OMEN:2}, {ICE:1}, {"panel":"ritual", "confirmed":[OMEN]}),
                  (4, None, {}, self.sync.coverage),
                  (5, {DIV:1, OMEN:2, ICE:1}, {}, {"panel":"essence", "confirmed":[ICE]})]
        got = list(inventory_value.replay([state(1,0),state(2,1)], {DIV:1}, events, live=True))
        self.assertEqual([(m["t"], m["confirmed"], m["delta"]) for m in got], [(2,5,1)])

    def test_saved_replay_excludes_uncertain_capital_even_when_wallet_is_unchanged(self):
        import arbitrage_opportunity as engine
        ex = wealth.EX
        books = {ex: {ICE: {"available_trades": [], "competing_trades": [(0.5, 30)]}}}
        request = dict(mode="consolidate", source=ICE, target=ex, policy="test",
                       pairs=[[ex, ICE]], previous=None)
        wallet = self.check(view("essence", {ICE:5}))
        args = dict(wallet=wallet, request=request, pending=[], gold={"balance":2000})

        def replay(params):
            return engine.portfolio_result(books, {ex:1, ICE:2}, {ex:120, ICE:100},
                                           [], json.loads(json.dumps(params)))

        self.assertTrue(replay(args)["plan"]["sales"])
        self.assertEqual(self.check(view("currency", {ICE:0,DIV:1}, {ICE:2})), wallet)
        snapshot = dict(args, held=scope.latest(self.root)["held"])
        self.check(view("essence", {ICE:3}, {ICE:2}))
        self.assertFalse(scope.latest(self.root)["held"])
        self.assertEqual(replay(snapshot)["reserved"], {ICE:5})
        self.assertFalse(replay(snapshot)["plan"]["sales"])
        self.assertTrue(replay(args)["plan"]["sales"])
