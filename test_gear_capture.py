"""Synthetic grids only. No desktop, recordings or live profiles."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import cv2 as cv
import numpy as np

import currency_tab as ct
import gear_capture as gc
import inventory_evidence as ie
import inventory_feed as feed
from test_inventory_evidence import fixture

ART = "123456789abc"
ALIAS = "0123456789ab"


def grid(n=12):
    rng = np.random.default_rng(392)
    tab = np.zeros((940, 847, 3), np.uint8)
    bag = np.zeros((374, 860, 3), np.uint8)

    def paint(out, rows):
        tile = rng.integers(6, 36, (16, 16, 1), np.uint8)
        out[:] = cv.resize(
            np.tile(tile, (rows, 12 if rows == 5 else n, 3)), out.shape[:2][::-1]
        )

    paint(tab[98:, 1:843], n)
    paint(bag[19:370, 6:848], 5)
    tab[6:40, 356:493] = rng.integers(10, 245, (34, 137, 3), np.uint8)
    tab[92:94, 120:220] = 210
    tab[61:89, 125:215] = rng.integers(0, 256, (28, 90, 1), np.uint8)
    sprite = np.tile(rng.integers(18, 244, (16, 32, 1), np.uint8), (1, 1, 3))
    a = bag.copy()
    a[19:89, 6:146] = cv.resize(sprite, (140, 70))
    b = tab.copy()
    step = round(842 / n)
    b[98 : 98 + step, 1 : 1 + step * 2] = cv.resize(sprite, (step * 2, step))

    def wells(rgb, x, y):
        return gc.features(np.median(gc.grid_cells(rgb, x, y), axis=0)[None])

    refs = dict(
        personal=gc.descriptor(tab[6:40, 356:493], (30, 8)),
        guild=np.zeros(128, np.float32),
        empty_bag=wells(bag[19:370, 6:848], 12, 5),
    )
    refs["empty_" + str(n)] = wells(tab[98:, 1:843], n, n)
    refs[f"tab_personal_{ALIAS}_{n}_100"] = gc.label_mark(tab[61:89, 125:215])
    refs[f"art_{ART}_2_1"] = gc.features(gc.grid_cells(a[19:370, 6:848], 12, 5)[:2])[
        None
    ]
    return gc.Sampler(refs), tab, a, b, bag


class GridTests(unittest.TestCase):
    def test_private_calibration_or_inert(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = SimpleNamespace(
                enabled=True, folder=root / "capture-evidence" / "currency"
            )
            self.assertIsNone(gc.safe_load(config))
            reader, tab, a, b, bag = grid()
            np.savez(root / "gear-controls-v1.npz", **reader.refs)
            loaded = gc.safe_load(config)
            self.assertEqual(loaded.inspect(tab, a, []), reader.inspect(tab, a, []))
            config.enabled = False
            self.assertIsNone(gc.safe_load(config))

    def test_personal_enrollment_limits_capture_to_same_frame_personal_title(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = SimpleNamespace(
                enabled=True, folder=root / "capture-evidence" / "currency"
            )
            reader, tab, bag, _, _ = grid()
            other = np.flip(tab[6:40, 356:493], axis=1).copy()
            reader.refs["guild"] = gc.descriptor(other, (30, 8))
            path = root / "gear-controls-v1.npz"
            np.savez(path, **reader.refs)
            loaded = gc.safe_load(config)
            self.assertEqual(loaded.inspect(tab, bag, [])["tab"][0], "personal")
            self.assertFalse(loaded.inspect(None, bag, []))
            self.assertIsNone(loaded.title(other))
            tab[6:40, 356:493] = other
            self.assertFalse(loaded.inspect(tab, bag, []))
            reader.refs[f"tab_guild_{ALIAS}_12_100"] = reader.tabs[0][-1]
            np.savez(path, **reader.refs)
            full = gc.safe_load(config)
            self.assertEqual(full.title(other), "guild")
            self.assertEqual(full.inspect(tab, bag, [])["tab"][0], "guild")
            self.assertIn("bag", full.inspect(None, bag, []))

    def test_independent_vacancy_survives_a_veto_without_changing_final_mask(self):
        buf = bytearray(feed.SIZE)
        recorder = feed.Recorder("test", buffer=buf)
        pub = ie.Publisher("test", buffer=buf)
        retained = []
        for raw in (".", "?"):
            now = datetime.now(timezone.utc).isoformat()
            mono = time.monotonic()
            point = dict(
                bag=[raw + "o" + "." * 58, []],
                tab=["personal", ALIAS, 12, "." * 144, []],
            )
            source = SimpleNamespace(gear_frame=(now, mono, point))
            sample = dict(
                utc=now, mono=mono, mask="u?" + "." * 58, items=[], cursor=False
            )
            with patch.object(ie, "sample", return_value=sample):
                pub.poll(source, None, "", False)
            (row,) = recorder.take(None, None, None, None, "unknown")
            self.assertEqual(row["mask"][:2], "u?")
            self.assertEqual(row["gear_v1"]["bag"][0][:2], "?o")
            self.assertEqual(row["gear_bag_vacancy_v1"], raw + "?" + "." * 58)
            gc.check(row["gear_v1"])
            retained.append(row["gear_v1"])
        self.assertEqual(*retained)

    def test_vacancy_requires_a_personal_grid_and_gear_bag(self):
        publisher = ie.Publisher("test", buffer=bytearray(feed.SIZE))
        tab = ["personal", ALIAS, 12, "." * 144, []]
        bag = ["." * 60, []]
        for point in (
            dict(tab=tab),
            dict(bag=bag),
            dict(bag=bag, hold="geometry"),
            dict(bag=bag, tab=["guild", *tab[1:]]),
        ):
            src = SimpleNamespace(gear_frame=("utc", 123, point))
            with patch.object(ie, "sample", return_value=dict(gap="Move cursor")):
                publisher.poll(src, None, "", False)
            row = json.loads(publisher.writer.rows[-1])
            self.assertIn("gear_v1", row)
            self.assertNotIn("gear_bag_vacancy_v1", row)

    def test_transport_sheds_vacancy_before_paired_evidence(self):
        writer = feed.Writer("test", buffer=bytearray(feed.SIZE))
        base = dict(gap="Move cursor", gear_v1={"hold": "selection"})
        extra = dict(gear_bag_vacancy_v1="." * 60)
        limit = (feed.SIZE - feed.HEADER.size - 2) // feed.WINDOW - 1
        size = len(json.dumps(dict(base, seq=1, pad=""), separators=(",", ":")))
        for spill in (0, 1):
            writer.append(dict(base, **extra, pad="a" * (limit - size + spill)))
            saved = json.loads(writer.rows[-1])
            self.assertEqual(saved["gap"], base["gap"])
            self.assertEqual("gear_v1" in saved, not spill)
            self.assertNotIn("gear_bag_vacancy_v1", saved)

    def test_identical_pixels_reuse_decode_but_not_cursor_or_new_glint(self):
        reader, tab, a, b, bag = grid()
        with patch.object(reader, "_decode", wraps=reader._decode) as decode:
            first = reader.inspect(tab, a, [])
            touched = reader.inspect(tab, a, [(1705, 806)])
            self.assertEqual(first["bag"][0][:2], "gg")
            self.assertEqual(touched["bag"][0][:2], "o?")
            self.assertEqual(reader.inspect(tab, a, []), first)
            self.assertEqual(decode.call_count, 2)
            tab[120:130, 24:34] = 255
            glint = reader.inspect(tab, a, [])
            self.assertEqual(glint["tab"][3][:2], "?.")
            self.assertEqual(glint["bag"], first["bag"])
            self.assertEqual(decode.call_count, 3)

    def test_scope_geometry_and_independent_vacancy(self):
        for n in (12, 24):
            reader, tab, a, b, bag = grid(n)
            start = reader.inspect(tab, a, [])
            end = reader.inspect(b, bag, [])
            self.assertEqual(start["tab"][:3], ["personal", ALIAS, n])
            self.assertEqual(start["tab"][3][:2], "..")
            self.assertEqual(start["bag"][0][:2], "gg")
            self.assertEqual(end["tab"][3][:2], "gg")
            self.assertEqual(end["bag"][0][:2], "..")
            self.assertEqual(gc.appearance(dict(gear_v1=start), "bag", (0, 1)), ART)
            self.assertIsNone(gc.appearance(dict(gear_v1=start), "bag", (0,)))
            # A tinted equipment interior can preserve luminance.
            bag[19:89, 6:76, 2] += 65
            self.assertNotEqual(reader.inspect(tab, bag, [])["bag"][0][0], ".")
            tab[98:] = 10
            self.assertEqual(reader.inspect(tab, a, [])["hold"], "geometry")
            self.assertEqual(reader.inspect(tab, a, [])["bag"], start["bag"])
            self.assertNotIn("bag", reader.inspect(tab, None, []))

    def test_ambiguous_controls_and_occlusion_are_local(self):
        reader, tab, a, b, bag = grid()
        p = reader.inspect(tab, a, [(1703, 801)])
        self.assertEqual(p["bag"][0][0], "o")
        self.assertFalse(p["bag"][1])
        self.assertEqual(p["tab"][3][:2], "..")
        self.assertEqual(reader.inspect(tab, a, [(2440, 1000)])["bag"][0][:2], "gg")
        self.assertEqual(reader.inspect(b, bag, [(31, 191)])["tab"][3][0], "o")
        for broken in ("duplicate", "heading", "rail"):
            c = tab.copy()
            if broken == "duplicate":
                c[61:89, 325:415] = tab[61:89, 125:215]
            if broken == "heading":
                c[:41] = 0
            if broken == "rail":
                c[92:94, 300:400] = 220
            self.assertEqual(reader.inspect(c, a, [])["hold"], "selection")
        a[19:89, 6:146] = 60
        self.assertFalse(reader.inspect(tab, a, [])["bag"][1])

    def test_only_relevant_appearance_not_other_contents_or_stale_marks(self):
        reader, tab, a, b, bag = grid()
        first = reader.inspect(tab, a, [])
        last = reader.inspect(b, bag, [])
        f = gc.Filter()
        self.assertFalse(f.retain(last, {})["tab"][4])
        for code in "+oqhs":
            masked = f.retain(first, {"mask": code + "?" * 59})
            self.assertFalse(masked["bag"][1])
        self.assertFalse(f.retain(last, {})["tab"][4])
        f.retain(first, {})
        partial = f.retain(dict(hold="selection"), {})
        self.assertEqual(partial, {"hold": "selection"})
        self.assertTrue(f.retain(last, {})["tab"][4])
        other = [*last["tab"]]
        other[0] = "guild"
        self.assertFalse(f.retain(dict(tab=other), {})["tab"][4])
        self.assertFalse(f.retain(last, {})["tab"][4])
        for bad in (
            dict(note="text"),
            dict(bag=["g" * 60, []]),
            dict(tab=["personal", "raw", 12, "." * 144, []]),
        ):
            with self.assertRaises(ValueError):
                gc.check(bad)

    def test_legacy_absent_and_corrupt_sidecar(self):
        d = SimpleNamespace(
            reader=SimpleNamespace(observation=None),
            status="Move cursor",
            gear_frame=(
                datetime.now(timezone.utc).isoformat(),
                time.monotonic(),
                dict(text="bad"),
            ),
        )
        buf = bytearray(feed.SIZE)
        p = ie.Publisher("private", buffer=buf)
        r = feed.Recorder("private", buffer=buf)
        p.poll(d, None, "", False)
        (row,) = r.take(None, None, None, None, "unknown")
        self.assertNotIn("gear_v1", row)
        self.assertEqual(row["gap"], "Move cursor")
        old = dict(id="a", utc=row["utc"], mask="g" + "." * 59)
        view = gc.as_view("s", old, lambda *args: args, None)
        self.assertIsNone(view[-1])
        self.assertEqual(view[-2][0], "?")
        self.assertIsNone(gc.appearance(old, "bag", (0,)))
        only_hold = dict(old, gear_v1=dict(hold="selection"))
        self.assertEqual(gc.as_view("s", only_hold, lambda *args: args, None), view)

    def test_separate_display_error_preserves_frame_but_pause_does_not(self):
        r, tab, a, b, bag = grid()
        p = ie.Publisher("test", buffer=bytearray(feed.SIZE))
        d = SimpleNamespace(
            reader=SimpleNamespace(observation=None), status="Move cursor"
        )
        for issue in ("feed unavailable", "audit open", "poll interrupted"):
            d.gear_frame = (
                datetime.now(timezone.utc).isoformat(),
                time.monotonic(),
                r.inspect(tab, a, []),
            )
            p.poll(d, None, issue, False)
            row = json.loads(p.writer.rows[-1])
            self.assertEqual(row["gap"], issue)
            self.assertEqual("gear_v1" in row, issue == "feed unavailable")

    def test_same_frame_only_and_transport_budget(self):
        r, tab, a, b, bag = grid(24)
        p = ie.Publisher("test", buffer=bytearray(feed.SIZE))
        s = SimpleNamespace(gear_frame=("wrong", 42, r.inspect(tab, a, [])))
        with patch.object(ie, "sample", return_value=dict(utc="right")):
            p.poll(s, None, "", False)
        self.assertNotIn("gear_v1", json.loads(p.writer.rows[-1]))
        p.writer.append(dict(gap="old", gear_v1="x" * 8192))
        self.assertEqual(json.loads(p.writer.rows[-1])["gap"], "old")
        self.assertNotIn("gear_v1", json.loads(p.writer.rows[-1]))


@unittest.skipUnless(sys.platform == "win32", "mocked Windows API")
class GuardTests(unittest.TestCase):
    def test_clear_ordinary_stash_visit_in_one_opening(self):
        d = fixture(self, paired=True)
        before = d.wallet.read_bytes()
        model, tab, a, b, bag = grid()
        heading = d.source.reader.anchors[0]
        model.refs["personal"] = gc.descriptor(heading, (30, 8))
        d.source._gear = model
        # The generated well has its own reference art. Real currency
        # verification runs normally, including its independent vacancy test.
        wells = {
            ct.vacancy_proof.digest(
                ct.crop(bag, (x + 4, y + 4, x + 64, y + 64), ct.PACK)
            )
            for x, y in ct.BAG
        }
        events = []
        with patch.dict(ct.VACANCIES, bag=wells):
            for x, y in [(tab, a), (b, bag)]:
                ct.crop(d.fake.rgb, ct.TAB)[:] = x
                ct.crop(d.fake.rgb, ct.PACK)[:] = y
                ct.crop(d.fake.rgb, ct.ANCHORS[0])[:] = heading
                ct.crop(d.fake.rgb, ct.ANCHORS[4])[:] = d.source.reader.anchors[4]
                d.tick()
                events.extend(d.drain())
        start, end = events
        self.assertEqual(start["opening"], end["opening"])
        self.assertEqual([e["panel"] for e in events], ["other_stash"] * 2)
        self.assertEqual(start["gear_v1"]["tab"][3][:2], "..")
        self.assertEqual(end["mask"][:2], "..")
        self.assertEqual(end["gear_v1"]["bag"][0][:2], "..")
        self.assertEqual(gc.appearance(start, "bag", (0, 1)), ART)
        self.assertEqual(gc.appearance(end, "tab", (0, 1)), ART)
        self.assertEqual(before, d.wallet.read_bytes())

    def test_covered_inventory_emits_two_changed_points_even_during_same_wallet_gap(
        self,
    ):
        import test_capture_reliability as reliability

        d = fixture(self, paired=True)
        before = d.wallet.read_bytes()
        model, tab, a, b, bag = grid()
        heading = d.source.reader.anchors[0]
        model.refs["personal"] = gc.descriptor(heading, (30, 8))
        d.source._gear = model
        d.pointer.return_value = (2370, 1010)

        def publish():
            for x, y in [(tab, a), (b, bag)]:
                ct.crop(d.fake.rgb, ct.TAB)[:] = x
                ct.crop(d.fake.rgb, ct.PACK)[:] = y
                ct.crop(d.fake.rgb, ct.ANCHORS[0])[:] = heading
                ct.crop(d.fake.rgb, ct.ANCHORS[4])[:] = d.source.reader.anchors[4]
                d.tick()

        with (
            closing(sqlite3.connect(":memory:")) as db,
            patch("inventory_feed.Recorder", return_value=d.recorder),
        ):
            written = reliability.record_ticks(db, d.ui.currency_feed, publish)
            self.assertEqual(db.execute("select count(*) from wallet").fetchone()[0], 0)
        rows = [p for _, _, trace in written for p in trace.get("inventory_v1", [])]
        self.assertEqual([p["gap"] for p in rows], ["Move cursor"] * 2)
        self.assertNotEqual(rows[0]["id"], rows[1]["id"])
        self.assertLess(rows[0]["utc"], rows[1]["utc"])
        self.assertEqual(rows[0]["gear_v1"]["bag"][0][:2], "gg")
        self.assertEqual(rows[1]["gear_v1"]["tab"][3][:2], "gg")
        self.assertTrue(all("mask" not in r and "items" not in r for r in rows))
        self.assertEqual(before, d.wallet.read_bytes())
        self.assertEqual(
            sum(
                call.args[0] == ct.WALLET_FRAME for call in d.screen.grab.call_args_list
            ),
            2,
        )
        self.assertIsNone(d.ui.currency_feed.fresh_bag(0))

    def test_one_actual_frame_and_guild_hint_does_not_authorize_wallet(self):
        d = fixture(self)
        model, tab, a, b, bag = grid()
        d.source._gear = model
        model.refs["guild"], model.refs["personal"] = (
            model.refs["personal"],
            model.refs["guild"],
        )
        model.tabs = [("guild", *item[1:]) for item in model.tabs]
        ct.crop(d.fake.rgb, ct.TAB)[:] = tab
        before = d.wallet.read_bytes()
        d.tick()
        (row,) = d.drain()
        self.assertEqual(row["gear_v1"]["tab"][0], "guild")
        self.assertEqual(row["panel"], "bag")
        self.assertNotIn("tab_v1", row)
        self.assertEqual(before, d.wallet.read_bytes())
        d.screen.grab.reset_mock()
        original = d.screen.grab.side_effect

        def changed(box):
            pixels = original(box)
            if box == ct.WALLET_FRAME:
                ct.crop(pixels, ct.ANCHORS[0], ct.WALLET_FRAME)[:] = 0
            return pixels

        d.screen.grab.side_effect = changed
        d.tick()
        self.assertNotIn("tab", d.drain()[0]["gear_v1"])

    def test_evidence_failure_leaves_currency_wallet_unchanged(self):
        d = fixture(self, paired=True)
        d.fake.draw(ct.BAG[1])
        d.source._gear = Mock()
        d.source._gear.inspect.side_effect = ValueError
        d.tick(3)
        self.assertEqual(d.ui.bag_tracker.matches, 3)
        self.assertEqual(d.ui.currency_feed.fresh_bag(0)["counts"]["Divine Orb"], 1)
        self.assertTrue(all("gear_v1" not in r for r in d.drain()))
