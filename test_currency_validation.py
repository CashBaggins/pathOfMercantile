"""Offline tests for bounded evidence, trusted replay and scheduler isolation."""
import csv
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

import automation
from archive_wire import digest, read, save
from capture_evidence import Evidence
import currency_tab as ct
import currency_validation as audit


class ReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reader = ct.Reader()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.live = self.root / "live"
        self.dest = self.live / "currency-validation"
        self.folder = self.dest / "reviewed"
        self.ring = self.live / "capture-evidence" / "currency"
        self.enterContext(patch.dict(os.environ, POM_CAPTURE_EVIDENCE="1"))

    def test_private_bag_art_needs_a_verified_pack_and_exact_pixels(self):
        path = self.root / "bag-controls.npz"
        self.assertEqual(ct.bag_controls(path), b"")
        path.write_bytes(b"unreviewed")
        self.assertEqual(ct.bag_controls(path), b"")
        reader = self.reader
        name = "Scroll of Wisdom"
        tile = np.full((68, 68, 3), 28, np.uint8)
        tile[33, 22] = 240
        with patch.object(reader, "_rank_icons", return_value=(name, .83, .53)), patch.object(
            reader, "highlighted_scroll", tile[30:65, 9:62].copy()
        ):
            self.assertEqual(reader.identify(tile, None, bag=True)[0], name)
            self.assertIsNone(reader.identify(tile, None, bag=False)[0])
            with patch.object(reader, "read_count", return_value=(3, None)):
                self.assertEqual(reader.read_slot(tile, ct.BAG[0], None, bag=True)[:3],
                                 (name, 3, "highlighted"))
            tile[7, 7] = 255
            self.assertEqual(reader.identify(tile, None, bag=True)[0], name)
            tile[35, 34] = 255
            self.assertIsNone(reader.identify(tile, None, bag=True)[0])

    def test_highlighted_hint_cannot_confirm_inventory(self):
        reader = ct.Reader()
        item = "Scroll of Wisdom"
        x, y, right, bottom = ct.PACK
        pack = np.zeros((bottom-y, right-x, 3), np.uint8)
        def slot(tile, position, fixed, *, bag):
            if position == ct.BAG[0]:
                return item, 3, "highlighted", .83
            if position == ct.BAG[1]:
                return item, 5, None, .98
            return None, 0, None, None

        with patch.object(reader, "read_slot", side_effect=slot), patch.object(reader, "matches", return_value=True):
            self.assertIsNone(reader.read_bag(pack))
            self.assertEqual(reader.sightings, {item: 8})
            snapshot = reader._scan(pack, paired=True)
            self.assertTrue(snapshot.warnings)
            self.assertEqual(snapshot.bag[item], 5)

    def capture(self):
        tile = np.full((68, 68, 3), 28, np.uint8)
        tile[26:61, 8:61] = self.reader.icons["Divine Orb"]
        glyph = self.reader.digits["1"]
        h, w = glyph.shape
        tile[7 : 7 + h, 7 : 7 + w][glyph] = 255
        with Evidence(self.root, "currency") as writer:
            # Incorrect prior OCR result must never become a reference label.
            writer.record("bag", ct.BAG[0], tile.tobytes, 2, item="Divine Orb", at="a")
            tile[:] = 68
            for i in (1, 1, 2):
                tile[10, 12] = i
                writer.record(
                    "bag",
                    ct.BAG[0],
                    tile.tobytes,
                    None,
                    reason="digits",
                    signature=bytes([i]),
                    at=str(i),
                )
        self.assertEqual(writer.written, 3)
        return (self.ring / "0000.png").read_bytes()

    def label(self, raw, **values):
        self.folder.mkdir(exist_ok=True, parents=True)
        (self.folder / "test.png").write_bytes(raw)
        save(
            self.folder / "labels.json",
            {"test.png": dict(sha256=digest(raw), role="regression", **values)},
        )

    def test_labels_never_come_from_prior_reads_or_rotating_filenames(self):
        raw = self.capture()
        self.label(raw, item="Divine Orb", value=1)
        (case,) = audit.verified_cases(self.folder, self.reader)
        self.assertEqual(case["result"], "pass")
        self.label(raw, item="Divine Orb", value=2)
        self.assertEqual(
            audit.verified_cases(self.folder, self.reader)[0]["result"], "unsafe"
        )
        self.label(raw, item=None, value=None)
        self.assertEqual(
            audit.verified_cases(self.folder, self.reader)[0]["result"], "unsafe"
        )
        (self.folder / "test.png").write_bytes((self.ring / "0001.png").read_bytes())
        with self.assertRaisesRegex(ValueError, "changed sample"):
            audit.verified_cases(self.folder, self.reader)

    def test_cache_and_preservation_across_rotation(self):
        self.capture()
        with patch.object(audit, "synthetic", return_value=[]) as synthetic:
            report = audit.refresh(self.root)
            self.assertEqual(report["counts"], {"disagreed": 1, "held": 2})
            self.assertEqual(report["retained"], 3)
            self.assertEqual(report["verified"], 0)
            self.assertEqual(report["metrics"]["clear_cases"], 0)
            self.assertEqual(report["metrics"]["replay_slot_ms"]["samples"], 3)
            self.assertEqual(sum(report["triage"].values()), 2)
            self.assertIn("CHECK", audit.status(self.root))
            data = read(self.dest / "report.json")
            self.assertEqual(data["samples"]["0000.png"]["reader"], audit.revision())
            with patch.object(
                ct, "Reader", side_effect=AssertionError("loaded reader on idle tick")
            ):
                self.assertIsNone(audit.refresh(self.root))
            for f in self.ring.glob("*.png"):
                f.unlink()
            report = audit.refresh(self.root)
            self.assertEqual(report["retained"], 3)
            self.assertFalse(report["counts"])
            self.assertIsNone(report["metrics"]["replay_slot_ms"]["p95"])
            self.assertEqual(report["retained_changes"], 1)
            self.assertIn("CHECK", audit.status(self.root))
            synthetic.assert_called_once()
            self.assertFalse((self.root / "my_currency.json").exists())
            self.assertFalse((self.live / "wealth_log.csv").exists())
            self.assertEqual(len(list((self.dest / "examples").glob("*.png"))), 3)

    def test_review_quality_separates_calibration_uncertainty_and_omissions(self):
        def case(value, actual, result, role="regression"):
            return dict(value=value, actual=actual, result=result, role=role)

        cases = [
            case(7, ["Exalted Orb", 7, None], "pass"),
            case(None, [None, None, "digits"], "pass"),
            case(1, [None, None, "icon"], "held"),
            case(15, [None, 0, None], "unsafe"),
            case(None, ["Chaos Orb", 2, None], "unsafe"),
            case(5, [None, None, None], "unsafe"),
            case(0, [None, 0, None], "pass", "calibration"),
        ]
        metrics = audit._metrics(cases, [{"ms": v} for v in range(20, 0, -1)])
        self.assertEqual(metrics["clear_cases"], 4)
        self.assertEqual(metrics["exact"], 1)
        self.assertEqual(metrics["unnecessary_holds"], 1)
        self.assertEqual(metrics["must_hold"], 2)
        self.assertEqual(metrics["correctly_held"], 1)
        self.assertEqual(metrics["false_acceptances"], 2)
        self.assertEqual(metrics["unsafe_omissions"], 1)
        self.assertEqual(metrics["replay_slot_ms"]["p95"], 19)

    def test_diagnostic_hints_distinguish_low_light_close_icons_and_missing_art(self):
        meta = dict(source="bag", origin=ct.BAG[0])
        tile = np.full((68, 68, 3), 141, np.uint8)

        def explain(reason):
            return audit._diagnosis(self.reader, meta, tile, reason)

        self.assertIsNone(explain(None))
        self.assertEqual(explain("digits"), "possible dimming or obstruction")
        self.assertEqual(explain("over limit 11/10"), "quantity format or limit")
        tile[7:23, 7:12] = 255
        self.assertEqual(explain("digits"), "unreadable quantity")
        with patch.object(self.reader, "_rank_icons", return_value=("A", 0.95, 0.94)):
            self.assertEqual(explain("icon"), "ambiguous identity")
        with patch.object(self.reader, "_rank_icons", return_value=("A", 0.47, 0.46)):
            self.assertEqual(explain("icon"), "unmatched artwork or obstruction")

    def test_vacancies_have_their_own_coverage_separate_from_positive_sightings(self):
        target = self.root / "coverage.csv"
        name = "Artificer's Orb"
        failed = dict(
            source="tab",
            origin=ct.FIXED[name],
            replay=[name, None, "unverified vacancy"],
        )
        with patch.object(ct, "VACANCIES", {"fixed": {"Divine Orb": "known"}}):
            labels, missing = audit._coverage(target, self.reader, [], [failed], [])
        self.assertEqual(labels, 0)
        self.assertGreater(missing, 0)
        with target.open(encoding="utf8") as f:
            rows = {row["Label"]: row for row in csv.DictReader(f)}
        self.assertEqual(rows[name]["Vacancy checks"], "1")
        self.assertEqual(rows[name]["Fixed empty reference"], "needed")
        self.assertEqual(rows[name]["Ring sightings"], "0")
        self.assertEqual(rows["Divine Orb"]["Fixed empty reference"], "ready")
        self.assertEqual(rows["Gnawed Rib"]["Fixed empty reference"], "")

    def test_retention_is_bounded_per_problem_and_deduplicated(self):
        pins = {}
        with patch.object(audit, "PER_BUCKET", 2):
            for result, why in (
                ("held", "digits"),
                ("held", "icon"),
                ("zero_checked", "unverified vacancy"),
                ("new_hold", "digits"),
            ):
                for i in (1, 1, 2, 3):
                    row = dict(
                        result=result,
                        replay=[None, None, why],
                        key=str(i),
                        source="bag",
                        at=str(i),
                    )
                    audit._retain(self.dest, pins, b"example", row)
        self.assertEqual(len(list(self.dest.glob("*.png"))), 8)
        self.assertEqual(len(pins), 8)
        self.assertEqual({row["at"] for row in pins.values()}, {"2", "3"})

    def test_fixed_catalog_has_all_three_empty_proofs(self):
        target = self.root / "coverage.csv"
        self.assertEqual(audit._coverage(target, self.reader, [], [], []), (0, 0))
        with target.open(encoding="utf8") as f:
            rows = {row["Label"]: row for row in csv.DictReader(f)}
        for name in (*ct.FIXED, *ct.TIER_SLOTS):
            self.assertEqual(rows[name]["Fixed vacancy paths"], "exact+edge+silhouette", name)
            self.assertEqual(rows[name]["Fixed empty reference"], "ready", name)
        self.assertEqual(rows["Gnawed Rib"]["Fixed vacancy paths"], "")
        # Edge restoration cannot work without its original site-specific key.
        with patch.dict(ct.VACANCIES, fixed={}, fixed_variants={}):
            audit._coverage(target, self.reader, [], [], [])
        with target.open(encoding="utf8") as f:
            rows = {row["Label"]: row for row in csv.DictReader(f)}
        self.assertEqual(rows["Divine Orb"]["Fixed vacancy paths"], "silhouette")

    def test_newly_confirmed_vacancy_is_reviewable_and_distinct_from_loss(self):
        meta = dict(source="tab", origin=ct.FIXED["Orb of Alchemy"], utc="test",
                    item="Orb of Alchemy", reason="unverified vacancy", value=None)
        blank = np.zeros((68, 68, 3), np.uint8)
        with patch.object(audit, "_load", return_value=(b"", meta, blank)), patch.object(
                audit, "_replay", return_value=(None, 0, None)) as replay:
            _, row = audit._compare(self.reader, self.ring)
            self.assertEqual(row["result"], "new_vacancy")
            self.assertIn(row["result"], audit.CHANGES)
            replay.return_value = (None, None, None)
            self.assertEqual(audit._compare(self.reader, self.ring)[1]["result"], "lost")
            meta.update(reason=None, value=8)
            replay.return_value = (None, 0, None)
            self.assertEqual(audit._compare(self.reader, self.ring)[1]["result"], "disagreed")

    def test_bad_crop_never_becomes_an_empty_result(self):
        self.ring.mkdir(parents=True)
        (self.ring / "0000.png").write_bytes(bytes(audit.MAX_BYTES + 1))
        with patch.object(audit, "synthetic", return_value=[]):
            result = audit.refresh(self.root)
        self.assertEqual(result["invalid"], 1)
        self.assertEqual(result["counts"], {})
        with patch.dict(os.environ, POM_CAPTURE_EVIDENCE="0"):
            self.assertIsNone(audit.refresh(self.root))

    def test_failures_do_not_affect_archive_sync_and_retry_after_errors(self):
        with patch.object(automation, "PROFILE", self.root), patch.object(
            automation, "get_settings"
        ), patch.object(
            automation.archive_sync, "sync", return_value={"errors": {}}
        ), patch.object(
            audit, "refresh", side_effect=OSError("replay unavailable")
        ), patch("builtins.print"):
            self.assertEqual(automation.main(["sync"]), 0)
        self.assertIn("replay unavailable", audit.status(self.root))
        with patch.object(audit, "refresh", return_value={"success": True}) as retried:
            audit.scheduled(self.root)
            retried.assert_called_once_with(self.root, force=True)
        self.assertFalse((self.dest / "error.json").exists())
