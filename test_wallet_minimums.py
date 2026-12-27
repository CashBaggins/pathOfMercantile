"""Offline wallet checks with disposable profiles and optional frozen evidence."""
from contextlib import closing
from copy import deepcopy
import csv
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

import area_evidence
import bag_units
import currency_tab as ct
import inventory_value as iv
import portfolio
import stash_coverage
import wallet_scope as scope
import wealth
from test_inventory_value import stamp
from test_wallet_scope import A, BLANK, D, E, H, L, Q, V, stack

C = "Chaos Orb"
UNKNOWN = (None, 1, "icon", .61)


def minimums(audit):
    return scope.visible_minimums(audit, written=audit["at"], after=None)


class WalletMinimums(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reader = ct.Reader()
        cls.frame = np.full((1440, 2560, 3), 28, np.uint8)
        for box, ref in zip(ct.ANCHORS, cls.reader.anchors):
            ct.crop(cls.frame, box)[:] = ref

    def view(self, cells):
        def slot(tile, pos, fixed, *, bag):
            return cells.get(pos, BLANK)
        with patch.object(self.reader, "read_slot", new=slot):
            return self.reader.from_image(self.frame)

    def project(self, cells, *, prior=None, saved=None, at=10, **kw):
        return scope.project(self.view(cells), saved or {E: 16, C: 38}, prior or {},
                             kw.get("manual", ()), kw.get("corrections", set()), stamp(at), None)

    def test_repeated_flex_hold_then_clear_cannot_create_extra_money(self):
        saved = {E: 16, C: 38}
        cells = {ct.FIXED[E]: stack(E, 20), ct.FIXED[C]: stack(C, 41), ct.FLEX[4]: UNKNOWN}
        rows = [(1, saved, dict(at=stamp(1), stash=saved, bag={}))]
        prior = {}
        for at in (10, 20, 30, 40):
            wallet, a = self.project(cells, prior=prior, saved=saved, at=at)
            prior = a["coverage"]
            rows.append((at, wallet, a))
            before = deepcopy(a)
            seen = minimums(a)
            self.assertEqual(seen[E], scope.VisibleMinimum(stamp(at), 20, None))
            self.assertEqual(seen[C].minimum, 41)
            self.assertEqual((wallet, a["stash"], a["bag"]), (saved, {}, {}))
            self.assertFalse(stash_coverage.funding_counts(wallet, prior))
            self.assertFalse(iv.receipt_evidence(a, wallet)["observed"])
            self.assertEqual(before, a)
        self.assertFalse(iv.performance(rows, [], {}))
        del cells[ct.FLEX[4]]
        wallet, stash, bag, cov, opening = stash_coverage.reconcile(self.view(cells), saved, prior, stamp(50))
        a = dict(at=stamp(50), stash=stash, bag=bag, coverage=cov, carried={})
        rows.append((50, wallet, a))
        self.assertFalse(opening or minimums(a))
        self.assertEqual(iv.receipt_evidence(a, wallet)["splits"][E], (0, 20))
        self.assertEqual([(m["item"], m["delta"], m["t"]) for m in iv.performance(rows, [], {})],
                         [(C, 3, 50), (E, 4, 50)])
        with closing(sqlite3.connect(":memory:")) as db:
            anchors = iv.anchors(db, rows, 0, 60, [])[1]
        self.assertIsNone(area_evidence.opening_for(anchors, 50, E))
        free = stash_coverage.funding_counts(wallet, cov)
        posted = [[dict(give=E, take=C, offered=7, requested=2)]]
        self.assertEqual(portfolio.available(free, posted), {E: 13, C: 41})

    def test_split_across_same_frame_only_then_move_and_spend(self):
        for stash, first, second in ((16, 2, 2), (0, 20, 0), (20, 0, 0), (1, 1, 1)):
            cells = {ct.BAG[11]: UNKNOWN}
            for pos, n in ((ct.FIXED[E], stash), (ct.BAG[0], first), (ct.BAG[1], second)):
                if n:
                    cells[pos] = stack(E, n)
            wallet, audit = self.project(cells, prior=dict(portable=[E], overlap=[E],
                                         views={"essence": dict(at=stamp(1), stacks={E: 50})}))
            self.assertEqual(wallet[E], 16)
            bound = minimums(audit)[E]
            self.assertEqual((bound.stash, bound.bag), (stash or None, (first + second) or None))
            self.assertEqual(bound.minimum, stash + first + second)
            self.assertNotIn(E, stash_coverage.funding_counts(wallet, audit["coverage"]))

    def test_bounded_exclusions_union_and_remaining_wildcard(self):
        cells = {ct.FLEX[2]: UNKNOWN, ct.BAG[5]: UNKNOWN, ct.FIXED[E]: stack(E, 20),
                 ct.FIXED[C]: stack(C, 41), ct.FIXED[V]: stack(V, 8),
                 ct.BAG[11]: (A, None, "digits", .95)}
        view = self.view(cells)
        self.assertTrue(view.scope.unrestricted)
        # Simulate separately certified possibilities at both unknowns, not
        # an OCR override. The original blocked name must remain blocked.
        for other in (None, {V, D}, {E, C}):
            possible = {V, L} | (other or set()) | set(view.scope.blocked)
            facts = replace(view.scope, blocked=tuple(sorted(possible)), unrestricted=other is None)
            wallet, a = scope.project(replace(view, scope=facts), {E: 16, C: 38}, {}, (), set(), stamp(10), None)
            self.assertFalse(possible.intersection(a["stash"]))
            self.assertIn(A, a["blocked"])
            self.assertEqual(minimums(a)[V].minimum, 8)
            if other == {V, D}:
                self.assertEqual((wallet[E], wallet[C]), (20, 41))
                self.assertEqual(iv.receipt_evidence(a, wallet)["splits"][E], (0, 20))
                self.assertNotIn(E, minimums(a))
            else:
                self.assertEqual((wallet[E], wallet[C]), (16, 38))
                self.assertEqual(minimums(a)[E].minimum, 20)
            if other is None:
                self.assertFalse(a["stash"])

    def test_failed_quantity_sibling_zeros_and_ownership(self):
        cells = {ct.FIXED[E]: stack(E, 7), ct.BAG[1]: (E, 999, "highlighted", .85),
                 ct.BAG[2]: stack(E, 3), ct.FIXED[C]: stack(C, 41),
                 ct.BAG[4]: stack(H, 2), ct.FLEX[3]: stack(L, 1),
                 ct.BAG[20]: (Q, None, bag_units.SHARED, .95)}
        wallet, a = self.project(cells, saved={E: 16, C: 38, D: 3, H: 4, L: 2})
        proof = iv.receipt_evidence(a, wallet)
        self.assertEqual((proof["splits"][D], proof["splits"][C]), ((0, 0), (0, 41)))
        self.assertEqual({k: v.minimum for k, v in minimums(a).items()}, {E: 10, H: 2, L: 1})
        self.assertEqual((wallet[E], wallet[H], wallet[L], wallet[D]), (16, 4, 2, 0))
        self.assertFalse({Q, E, H, L}.intersection(stash_coverage.funding_counts(wallet, a["coverage"])))
        cells[ct.BAG[1]] = (E, None, "digits", .93)
        cells[ct.BAG[11]] = UNKNOWN
        _, a = self.project(cells, manual=[E], corrections={C})
        self.assertEqual(set(minimums(a)), {H, L})

    def test_missing_clocks_aliases_interruption_and_corrupt_subtotal(self):
        cells = {ct.BAG[5]: UNKNOWN, ct.FIXED[E]: stack(E, 20), ct.FIXED[C]: stack(C, 41)}
        _, a = self.project(cells)
        for after in (10, stamp(10), stamp(11), "malformed"):
            self.assertFalse(scope.visible_minimums(a, written=12, after=after))
        self.assertFalse(scope.visible_minimums(a, written=9, after=None))
        self.assertTrue(scope.visible_minimums(a, written=600, after=9))
        for bad in (dict(a, partial_edit=True), dict(a, source="ritual"),
                    dict(a, coverage=dict(a["coverage"], partial_at=stamp(9))),
                    dict(a, visible={"stash": {E: 20}})):
            self.assertFalse(minimums(bad))
        a["coverage"]["bag_aliases"] = [E]
        self.assertEqual(set(minimums(a)), {C})
        a["coverage"]["bag_aliases"] = []
        for n in (False, 0, -1, 2.5, "3", None):
            a["visible"]["bag"][E] = n
            self.assertEqual(set(minimums(a)), {C})
        cells[ct.BAG[0]] = (None, None, "obscured", None)
        self.assertIsNone(self.project(cells))

    def test_desktop_restart_does_not_reissue_a_visit(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        file = root / "my_currency.json"
        before = {E: 16, C: 38}
        file.write_text(json.dumps(before))
        (root / "league.json").write_text('{"league":"Example","start_utc":"2025-01-01T00:00:00Z"}')
        (root / "observations.sqlite3").touch()
        sync = ct.BalanceSync(root)
        cells = {ct.FLEX[4]: UNKNOWN, ct.FIXED[E]: stack(E, 20), ct.FIXED[C]: stack(C, 41)}
        view = self.view(cells)
        for pair in [view, view, None, view, view]:
            self.assertFalse(sync.observe(pair))
        self.assertIsNone(wealth.last_read(root))
        for _ in range(4):
            self.assertFalse(sync.observe(view))
        saved = wealth.last_read(root)
        self.assertEqual(minimums(saved)[E].minimum, 20)
        self.assertEqual(json.loads(file.read_bytes()), before)
        self.assertFalse(stash_coverage.funding_counts(before, stash_coverage.latest(root)))
        sync = ct.BalanceSync(root)
        self.assertFalse(scope.visible_minimums(sync.audit, written=saved["at"], after=saved["at"]))
        self.assertTrue(sync.pending)
        self.assertIsNone(sync.last_read)
        del cells[ct.FLEX[4]]
        fresh = self.view(cells)
        self.assertEqual([sync.observe(fresh) for _ in range(3)], [False, False, True])
        self.assertEqual(json.loads(file.read_bytes()), {E: 20, C: 41})
        self.assertFalse(minimums(wealth.last_read(root)))
        with wealth.ledger(root).open(encoding="utf-8-sig") as f:
            rows = [iv.receipt(r, before, wealth._counts) for r in csv.DictReader(f)]
        self.assertEqual(len(rows), 2)
        self.assertEqual([(m["item"], m["delta"]) for m in iv.performance(rows, [], {})], [(C, 3), (E, 4)])

    @unittest.skipUnless(os.getenv("POM_FLEX_REPLAY"), "private saved receipt excerpt")
    def test_saved_flex_visits_are_independent_minima(self):
        path = Path(os.environ["POM_FLEX_REPLAY"]) / "wallet-excerpt.csv"
        hashes = {name: digest for digest, name in (s.split() for s in
                  path.with_name("SHA256SUMS.txt").read_text().splitlines())}
        self.assertEqual(sha256(path.read_bytes()).hexdigest(), hashes[path.name])
        checks = []
        timing = iv.ReceiptTimeline()
        with path.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                if row["Event"] != "Inventory":
                    continue
                t, wallet, a = iv.receipt(row, None, wealth._counts)
                proof = timing.observe(t, wallet, a)
                seen = scope.visible_minimums(a, written=t, after=None)
                self.assertFalse(seen.keys() & proof["observed"])
                if a.get("unidentified"):
                    self.assertFalse(proof["observed"] or stash_coverage.funding_counts(wallet, a["coverage"]))
                    self.assertEqual(wallet, iv.counts(a["before"]))
                    self.assertEqual(set(seen), a["visible"]["stash"].keys() | a["visible"]["bag"].keys())
                    checks.append({name: v.minimum for name, v in seen.items()})
                elif a.get("source") == scope.PANEL:
                    self.assertTrue(proof["splits"])
                    self.assertIn((0, 0), proof["splits"].values())
                    # A different holding can still be independently eligible
                    # at its carried amount. No minimum increases that amount.
                    eligible = stash_coverage.funding_counts(wallet, a["coverage"])
                    for name in seen.keys() & eligible.keys():
                        self.assertEqual(eligible[name], a["before"][name])
                else:
                    # Even a clear receipt can have a held dedicated stack.
                    # Only positives on the visited page count, never one of
                    # the other tabs retained in the same coverage object.
                    c = a["coverage"]
                    view = c["views"][c["panel"]]
                    expected = set(c["held"]) & (view["stacks"].keys() | view["bag"].keys())
                    self.assertEqual(set(seen), expected)
                    for k in expected:
                        self.assertEqual(seen[k], scope.VisibleMinimum(
                            a["at"], view["stacks"].get(k), view["bag"].get(k)))
                        self.assertNotIn(k, stash_coverage.funding_counts(wallet, c))
        self.assertGreater(len(checks), 1)
        self.assertTrue(all(c and c == checks[0] for c in checks))

    @unittest.skipUnless(os.getenv("POM_PALETTE_CASES"), "private palette controls")
    def test_identified_liquid_in_flex_with_unrelated_unknown_bag(self):
        from PIL import Image
        with Image.open(Path(os.environ["POM_PALETTE_CASES"]) / "0219.png") as image:
            tile = np.array(image.convert("RGB"))
        item = self.reader.read_slot(tile, ct.FLEX[4], None, bag=False)
        name = "Diluted Liquid Guilt"
        self.assertEqual(item[:3], (name, 1, None))
        wallet, a = self.project({ct.FLEX[4]: item, ct.BAG[1]: UNKNOWN})
        self.assertEqual(minimums(a)[name].minimum, 1)
        self.assertNotIn(name, wallet)
        self.assertNotIn(name, a["coverage"]["confirmed"])
