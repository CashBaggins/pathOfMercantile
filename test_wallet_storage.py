"""Synthetic paired visits in disposable profiles. No capture or real funds."""
from contextlib import closing
from copy import deepcopy
import csv
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

import currency_tab as ct
import dedicated_tabs
import inventory_value as iv
import portfolio
import stash_coverage as sc
import wallet_scope as ws
import wealth
from test_inventory_value import stamp
from test_wallet_scope import E, A, H, V, stack, UNREAD
import test_wallet_minimums as observations


B, C = "Expedition Logbook", "Chaos Orb"
NEW = "Essence of the Sanguar"
CAT = "Cat Idol"


def pair(stash, bag=None, panel="currency", **options):
    return ct.Reading(stash, {**dict.fromkeys(stash, 0), **(bag or {})}, (),
                      panel=panel, **options)


def minima(audit):
    return ws.visible_minimums(audit, written=audit["at"], after=None)


class WalletStorage(unittest.TestCase):
    def start(self, saved, db=False):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.wallet = self.root / "my_currency.json"
        self.wallet.write_text(json.dumps(saved))
        (self.root / "league.json").write_text('{"league":"Test","start_utc":"2025-01-01T00:00:00Z"}')
        self.db = self.root / "observations.sqlite3"
        if db:
            self.db.touch()
        self.sync = ct.BalanceSync(self.root)

    def check(self, reading):
        self.assertFalse(self.sync.observe(reading))
        self.assertFalse(self.sync.observe(reading))
        self.sync.observe(reading)
        self.assertFalse(self.sync.observe(reading))
        self.sync.observe(None)
        saved = json.loads(self.wallet.read_bytes())
        scope = sc.latest(self.root)
        self.assertEqual(sc.funding_counts(saved, scope), sc.funding_counts(saved, self.sync.coverage))
        self.assertEqual(sc.funding_counts(saved, ct.BalanceSync(self.root).coverage),
                         sc.funding_counts(saved, scope))
        return saved, sc.funding_counts(saved, scope)

    def rows(self):
        with wealth.ledger(self.root).open(encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))

    def test_new_routes_are_observations_even_on_the_first_clean_pair(self):
        names = (B, "Adaptive Alloy", "The Runebinder's Alloy", "Aldur's Saga",
                 "Uhtred's Saga", "Chilling Flux", "Black Scythe Artifact",
                 "Exotic Coinage", NEW, "Bloodbound Essence", "Revelatory Wombgift", "Bat Idol")
        for item in names:
            with self.subTest(item=item):
                self.start({E: 16})
                saved, money = self.check(pair({E: 20, item: 2}, {item: 1}))
                self.assertEqual((saved, money), ({E: 20}, {E: 20}))
                audit = wealth.last_read(self.root)
                self.assertEqual(minima(audit), {item: ws.VisibleMinimum(audit["at"], 2, 1)})
                self.assertFalse(audit.get("opening"))
                self.assertEqual(iv.receipt_evidence(audit, saved)["splits"], {E: (0, 20)})
                self.assertNotIn(item, iv.covered({item}, audit["coverage"]))
                self.assertNotIn(item, self.check(pair({E: 20, item: 0}))[0])
                self.assertFalse(minima(wealth.last_read(self.root)))

    def test_smaller_hidden_split_and_return_never_book_or_finance_a_minimum(self):
        for db in (False, True):
            self.start({E: 20, B: 3}, db)
            for tab, pack in ((1, 2), (0, 3), (0, 0), (1, 0), (3, 2), (3, 0)):
                saved, free = self.check(pair({B: tab, E: 20}, {B: pack}))
                self.assertEqual((saved, free), ({E: 20, B: 3}, {E: 20}))
                orders = [[dict(give=E, take=B, offered=7, requested=1)]]
                self.assertEqual(portfolio.available(free, orders), {E: 13})
                if db:
                    with closing(sqlite3.connect(self.db)) as conn:
                        at, written, state = conn.execute(
                            "SELECT first_utc, confirmed_utc, coverage FROM currency_checks "
                            "ORDER BY first_utc DESC LIMIT 1").fetchone()
                    audit = dict(at=at, coverage=json.loads(state))
                else:
                    audit = wealth.last_read(self.root)
                    at, written = audit["at"], self.rows()[-1]["Timestamp"]
                seen = ws.visible_minimums(audit, written=written, after=None)
                self.assertEqual(seen, {B: ws.VisibleMinimum(at, tab or None, pack or None)}
                                 if tab + pack else {})
                self.assertFalse(ws.visible_minimums(audit, written=written, after=at))
                self.sync = ct.BalanceSync(self.root)
            self.assertFalse(wealth.recent(self.root)[0])
            if not db:
                self.assertFalse(self.db.exists())
                self.assertFalse(iv.performance([iv.receipt(r, None, wealth._counts)
                                                 for r in self.rows()], [], {}))

    def test_no_db_entry_and_exit_persist_even_when_money_does_not_change(self):
        for item in (CAT, "Breach Splinter", "Liquid Envy", "Soul Core of Vizoma",
                     "Verisium", "Medved's Crest of the Circle"):
            with self.subTest(item=item):
                self.start({E: 16, item: 3})
                expected = {E: 20, item: 3}
                self.assertEqual(self.check(pair(expected)), (expected, expected))
                for n in (0, 0, 1):
                    self.assertEqual(self.check(pair({E: 20, item: n})), (expected, {E: 20}))
                    self.sync = ct.BalanceSync(self.root)
                self.assertEqual(len(self.rows()), 3)
                self.assertEqual(minima(self.sync.audit)[item].minimum, 1)
                self.assertEqual(self.check(pair({H: 0}, panel="essence")), (expected, {E: 20}))
                self.assertFalse(minima(wealth.last_read(self.root)))
                self.assertEqual(self.check(pair({E: 20, item: 0}, {item: 3})), (expected, expected))
                self.assertEqual(len(wealth.recent(self.root)[0]), 1)
                self.assertNotIn(item, sc.latest(self.root)["held"])

    def test_essence_zeros_require_a_real_fixed_socket_not_a_family_name(self):
        for layout in (1, 2):
            known = dedicated_tabs.GROUPS["essence"]
            views = {"essence": dict(stacks={}, layout=layout)}
            self.assertTrue(all(sc.observed(views, "essence", n) == 0 for n in known))
            for item in (NEW, "Bloodbound Essence", "Greater Essence of Unknown"):
                self.assertIsNone(sc.observed(views, "essence", item))
                self.start({H: 2, item: 4})
                for n in (0, 1, 4, 0):
                    saved, funds = self.check(pair({H: 0, item: n}, panel="essence", layout=layout))
                    self.assertEqual((saved, funds), ({H: 0, item: 4}, {}))
                    self.assertEqual(sc.observed(self.sync.coverage["views"], "essence", item),
                                     n or None)
                    self.assertEqual(iv.receipt_evidence(self.sync.audit, saved)["splits"], {H: (0, 0)})
            self.assertIsNone(sc.observed({"essence": dict(stacks={}, layout=layout, unknown=[H])},
                                          "essence", H))

    def test_never_combine_interleaved_pages_or_reuse_a_stale_view(self):
        self.start({E: 5, B: 9})
        for tab, bag, panel in ((4, 2, "currency"), (1, 2, "essence"), (0, 1, "ritual")):
            stash = {B: tab} if tab else {}
            self.assertEqual(self.check(pair(stash, {B: bag}, panel)), ({E: 5, B: 9}, {E: 5}))
            audit = self.sync.audit
            self.assertEqual(minima(audit)[B].minimum, tab + bag)
            self.assertFalse(ws.visible_minimums(audit, written=stamp(1), after=None))
            for updates in (dict(at=stamp(1)), dict(warnings=["overlay"]), dict(source="other"),
                            dict(invalid=True), dict(partial_edit=True)):
                self.assertFalse(minima(dict(audit, **updates)))
            for field in ("confirmed", "paired_items", "bag_aliases", "manual", "corrections"):
                self.assertFalse(minima(dict(audit, coverage=dict(audit["coverage"], **{field: [B]}))))
            wrong = deepcopy(audit)
            wrong["coverage"]["views"][panel]["bag"][B] = True
            self.assertFalse(minima(wrong))
        self.check(pair({H: 0}, panel="essence"))
        self.assertFalse(minima(self.sync.audit))

    def test_first_unchanged_split_survives_reload_before_an_empty_owner_visit(self):
        self.start({H: 5})
        self.check(pair({H: 5}))
        self.sync = ct.BalanceSync(self.root)
        self.assertEqual(self.check(pair({H: 0}, panel="essence")), ({H: 5}, {}))
        self.assertFalse(wealth.recent(self.root)[0])

    def test_two_positive_pages_cannot_raise_a_total_until_the_conflict_clears(self):
        for item in (H, "Diluted Liquid Ire"):
            self.start({item: 2})
            self.check(pair({item: 2}))
            saved, free = self.check(pair({item: 5}, panel="essence"))
            self.assertEqual((saved, free), ({item: 2}, {}))
            self.assertEqual(minima(wealth.last_read(self.root))[item].minimum, 5)
            self.assertNotIn(item, iv.receipt_evidence(self.sync.audit, saved)["observed"])
            self.sync = ct.BalanceSync(self.root)
            self.assertEqual(self.check(pair({item: 0})), ({item: 2}, {}))
            self.assertEqual(self.check(pair({item: 5}, panel="essence")), ({item: 5}, {item: 5}))

    def test_legacy_zero_splits_survive_without_extending_authority_to_new_checks(self):
        now = stamp(5)
        item = "Adaptive Alloy"
        scope = dict(panel="currency", paired_items=[], views={"currency": dict(at=now)})
        audit = dict(at=now, stash={item: 0, E: 2}, bag={item: 0, E: 1},
                     carried={E: 1}, coverage=scope)
        wallet = {E: 3}
        self.assertEqual(iv.paired(audit, wallet), {E: 1})
        self.assertEqual(iv.receipt_evidence(audit, wallet)["splits"][item], (0, 0))
        scope["storage_revision"] = sc.STORAGE_REVISION
        self.assertEqual(iv.receipt_evidence(audit, wallet)["splits"], {E: (1, 2)})
        self.assertEqual(iv.covered({item, E}, scope), {E})
        self.assertIsNone(iv.paired(audit, wallet))

    def test_manual_hold_is_not_replaced_from_a_first_overflow_glimpse(self):
        self.start({E: 16, B: 9})
        self.sync.prior_manual = {B}
        saved, funds = self.check(pair({E: 20, B: 1}))
        self.assertEqual((saved, funds), ({E: 20, B: 9}, {E: 20}))
        self.assertFalse(self.sync.pending)
        self.assertFalse(minima(self.sync.audit))

    def test_partial_to_clear_and_repeat_book_only_the_verified_delta(self):
        # Inject cell classifications, not inferred identities or wallet receipts.
        fixture = observations.WalletMinimums()
        fixture.setUpClass()
        fixture.reader.tracked = tuple(dict.fromkeys((*fixture.reader.tracked, B)))
        before = {E: 16, C: 38, A: 2, V: 3, B: 8}
        self.start(before)
        cells = {ct.FIXED[E]: stack(E, 20), ct.FIXED[C]: stack(C, 41),
                 ct.FIXED[V]: stack(V, 3), ct.FIXED[A]: stack(A, 2), ct.FLEX[4]: observations.UNKNOWN}
        self.assertEqual(self.check(fixture.view(cells)), (before, {}))
        for name in (E, C):
            self.assertEqual(minima(self.sync.audit)[name].minimum, cells[ct.FIXED[name]][1])
        self.sync = ct.BalanceSync(self.root)
        cells[ct.FLEX[4]] = stack(B, 1)
        cells[ct.FIXED[A]] = UNREAD
        saved, funds = self.check(fixture.view(cells))
        self.assertEqual((saved, funds), ({**before, E: 20, C: 41}, {E: 20, C: 41, V: 3}))
        self.assertEqual(set(self.sync.audit["blocked"]), {A})
        self.assertEqual(minima(self.sync.audit)[B].minimum, 1)
        cells[ct.FIXED[A]] = stack(A, 2)
        self.assertEqual(self.check(fixture.view(cells)), (saved, {**funds, A: 2}))
        prior = deepcopy(self.sync.audit)
        self.assertEqual(self.check(fixture.view(cells)), (saved, {**funds, A: 2}))
        self.assertEqual(self.sync.audit, prior)
        self.assertEqual(minima(self.sync.audit)[B].minimum, 1)
        self.assertFalse(ws.visible_minimums(prior, written=self.sync.last_read, after=prior["at"]))
        view = self.sync.coverage["views"]["currency"]
        repeated = dict(at=view["at"], coverage=self.sync.coverage)
        result = ws.visible_minimums(repeated, written=self.sync.last_read, after=prior["at"])
        self.assertEqual(result[B], ws.VisibleMinimum(view["at"], 1, None))
        self.assertEqual(len(self.rows()), 3)
        history = [iv.receipt(r, None, wealth._counts) for r in self.rows()]
        self.assertEqual(sorted((m["item"], m["delta"]) for m in iv.performance(history, [], {})),
                         [(C, 3), (E, 4)])
        self.assertEqual(len(wealth.recent(self.root)[0]), 1)
