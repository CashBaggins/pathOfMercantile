"""No live directories or private data. Small synthetic manifests exercise boundaries."""
from dataclasses import asdict, replace
import json
import unittest

import partial_replay as replay
from partial_wallet import Cell, Confirmed, Grid, Poll, Shadow, Slot


CURRENCY = Grid(
    "currency",
    1,
    (
        Slot("ex", False, "Ex"),
        Slot("b", False, "B"),
        Slot("c", False, "C"),
        Slot("flex", False),
        Slot("1", True),
        Slot("2", True),
    ),
)
ESSENCE = Grid(
    "essence",
    2,
    (Slot("crystal", False, "Essence of Ice"), Slot("misc", False), Slot("1", True), Slot("2", True)),
)


def paired(i, rows, grid=CURRENCY, **options):
    p = replace(
        Poll(
            "L",
            "s",
            "hero",
            "scan",
            "cal",
            "r",
            grid.panel,
            grid.layout,
            i,
            10000 + i * 250,
            i * 250,
            (),
            True,
        ),
        **options,
    )
    cells = []
    for slot in grid.slots:
        v = rows.get(slot.key, 0)
        if v is None:
            continue
        if isinstance(v, dict):
            cells.append(Cell(p.capture, slot.key, **v))
        elif v:
            n, q = v
            cells.append(Cell(p.capture, slot.key, "stack", n, q))
        else:
            cells.append(Cell(p.capture, slot.key, "empty", count=0))
    return replace(p, cells=tuple(cells))


def check(model, i, rows, **kw):
    for j in range(i, i + 3):
        receipt = model.observe(paired(j, rows, **kw))
    return receipt


def prior(q, bag=0):
    return Confirmed(q, 600, bag, "hero", "s")


def trial(*names, **kwargs):
    return Shadow(
        "L",
        "r",
        (CURRENCY, ESSENCE),
        {k: "currency" for k in (names or ("Ex", "B"))},
        last_full_ms=500,
        **kwargs,
    )


DIGITS = dict(kind="quantity", item="B", reason="digits", icon_score=1.0)
UNKNOWN = dict(kind="ambiguous", reason="obscured")


class Decisions(unittest.TestCase):
    def test_split_deposit_and_same_value_freshness(self):
        m = trial(seed={"B": prior(18)})
        rows = {"ex": ("Ex", 480), "1": ("Ex", 3), "2": ("Ex", 2), "b": DIGITS}
        a = check(m, 1, rows)
        self.assertEqual((a.kind, a.last_full_ms), ("partial", 500))
        ex, b = a.items["Ex"], a.items["B"]
        self.assertEqual((ex.status, ex.retained.total, ex.retained.bag), ("first_seen", 485, 5))
        self.assertEqual((b.status, b.retained, b.visible_minimum), ("stale", prior(18), None))
        self.assertIn("b: digits", b.reasons)
        rows = {"ex": ("Ex", 485), "b": ("B", 18)}
        b = check(m, 4, rows)
        self.assertEqual(b.items["Ex"].status, "redistributed")
        self.assertEqual((b.kind, b.last_full_ms), ("full", b.utc_ms))
        c = m.observe(paired(7, rows))
        self.assertEqual((c.items["Ex"].status, c.items["Ex"].retained.at_ms), ("refreshed", c.utc_ms))
        self.assertEqual(c.items["Ex"].previous, b.items["Ex"].retained)
        self.assertEqual(c.items["Ex"].captures, ("scan/5", "scan/6", "scan/7"))

    def test_known_quantity_failure_and_missing_fixed(self):
        for cell in (None, DIGITS, UNKNOWN):
            a = check(trial(), 1, {"ex": ("Ex", 2), "b": cell, "2": ("B", 4)})
            self.assertEqual(a.kind, "partial")
            self.assertEqual(a.items["B"].visible_minimum, 4)
            self.assertIsNone(a.items["B"].retained)
        a = check(trial(), 1, {"ex": ("Ex", 1), "1": DIGITS})
        self.assertEqual(a.items["Ex"].retained.total, 1)
        self.assertIsNone(a.items["B"].retained)

    def test_unbounded_holes_and_narrow_certified_candidates(self):
        for slot in ("1", "2", "flex"):
            for v in (
                None,
                UNKNOWN,
                dict(UNKNOWN, candidates=("B",), exhaustive=False),
                dict(UNKNOWN, exhaustive=True, candidates=("B",)),
            ):
                r = check(trial(), 1, {"ex": ("Ex", 8), slot: v})
                self.assertEqual(r.kind, "held")
                self.assertIsNone(r.items["Ex"].retained)
        r = check(
            trial("Ex", "B", "C"),
            1,
            {
                "ex": ("Ex", 8),
                "b": ("B", 5),
                "1": dict(UNKNOWN, exhaustive=True, candidates=("B", "C"), evidence="proof"),
            },
        )
        self.assertEqual([n for n, d in r.items.items() if d.retained], ["Ex"])

    def test_per_item_streak_requires_identical_positions(self):
        m = trial()
        for i in (1, 2, 3):
            r = m.observe(paired(i, {"ex": ("Ex", 1), str(1 + i % 2): ("B", 9)}))
        self.assertEqual(r.items["Ex"].status, "first_seen")
        self.assertEqual(r.items["B"].captures, ("scan/3",))
        for i in (4, 5):
            r = m.observe(paired(i, {"ex": ("Ex", 1), "2": ("B", 9)}))
        self.assertEqual(r.items["B"].retained.total, 9)

    def test_repeats_and_gaps(self):
        data = {"ex": ("Ex", 1)}
        for change in (
            dict(scanner="new"),
            dict(character="alt"),
            dict(session="next"),
            dict(calibration="new"),
            dict(guarded=False),
            dict(utc_ms=15000),
            dict(mono_ms=4000),
            dict(seq=6),
            dict(seq=2),
            dict(seq=1),
            dict(layout=3),
            dict(league="other"),
            dict(revision="new"),
            dict(character=""),
            dict(veto="external"),
        ):
            m = trial("Ex")
            for i in (1, 2):
                m.observe(paired(i, data))
            self.assertIsNone(m.observe(paired(3, data, **change)).items["Ex"].retained, change)
        self.assertEqual(m.observe(paired(4, data)).kind, "held")

    def test_mixed_frame_duplicate_foreign_slots_and_invalid_counts(self):
        p = paired(1, {"ex": ("Ex", 1)})
        for bad in (
            dict(key="z"),
            dict(capture="scan/2"),
            dict(item="B"),
            dict(icon_score=float("nan")),
            dict(kind="empty"),
            dict(kind="unknown"),
        ):
            f = replace(p, cells=(replace(p.cells[0], **bad), *p.cells[1:]))
            self.assertEqual(trial().observe(f).kind, "gap")
        self.assertEqual(trial().observe(replace(p, cells=(*p.cells, p.cells[0]))).kind, "gap")
        for q in (0, -1, 1.5, None, True):
            self.assertIsNone(check(trial(), 1, {"ex": ("Ex", q)}).items["Ex"].retained)

    def test_redistribution_prefixes_and_disappearances(self):
        for qty, bag, proposed in (
            (485, 5, {"ex": ("Ex", 48)}),
            (510, 0, {"ex": ("Ex", 480), "1": ("Ex", 3)}),
            (510, 0, {"ex": ("Ex", 509)}),
        ):
            m = trial(seed={"Ex": prior(qty, bag)})
            a = check(m, 1, dict(proposed, b=("B", 3)))
            self.assertEqual(a.items["Ex"].retained.total, sum(v for _, v in proposed.values()))
            self.assertEqual(a.items["Ex"].status, "changed")
        m = trial("Ex", "B", "C", "D", seed={n: prior(1) for n in ("Ex", "B", "C")})
        for i, key in enumerate(("ex", "b", "c")):
            view = dict(ex=None, b=None, c=None, flex=("D", i + 1))
            view[key] = 0
            a = check(m, 1 + 3 * i, view, scanner=f"scanner{i}")
        self.assertFalse(a.guard)
        self.assertEqual(a.items["D"].retained.total, 3)
        self.assertEqual(a.items["C"].retained.total, 0)
        self.assertEqual(a.items["Ex"].status, "stale")
        a = check(trial(), 1, {})
        self.assertFalse(a.guard)
        self.assertEqual(a.items["Ex"].retained.total, 0)
        self.assertEqual(a.items["Ex"].status, "first_seen")
        self.assertEqual(check(trial(observation_policy="legacy/v1"), 1, {}).guard,
                         "empty or unreadable pair")

    def test_hidden_owner_misc_overflow_and_manual(self):
        m = Shadow(
            "L",
            "r",
            (CURRENCY, ESSENCE),
            {"Ex": "currency", "Essence of Ice": "essence", "B": "currency"},
            blocked={"B": "manual"},
            seed={"Ex": prior(5), "B": prior(3)},
        )
        a = check(m, 1, {"misc": ("Ex", 5), "crystal": ("Essence of Ice", 1)}, grid=ESSENCE)
        self.assertEqual(a.items["Essence of Ice"].retained.total, 1)
        self.assertEqual(a.items["Ex"].retained, prior(5))
        b = check(m, 4, {"ex": ("Ex", 5), "1": ("Ex", 5), "b": ("B", 10)})
        self.assertIn("other storage observed", b.items["Ex"].reasons)
        self.assertEqual(b.items["Ex"].retained, prior(5))
        self.assertEqual(b.items["B"].retained, prior(3))
        self.assertEqual(b.items["Essence of Ice"].retained, a.items["Essence of Ice"].retained)

    def test_restart_does_not_reopen_or_count_new_bag_as_income(self):
        m = trial("Ex")
        first = check(m, 1, {"ex": ("Ex", 10), "1": ("Ex", 1)})
        r = check(m, 4, {"ex": ("Ex", 10), "1": ("Ex", 3)})
        self.assertEqual(r.items["Ex"].status, "changed")
        self.assertEqual(r.items["Ex"].previous, first.items["Ex"].retained)
        for i, options in enumerate(
            (
                dict(scanner="reload"),
                dict(scanner="reload", character="alt"),
                dict(scanner="third", session="next"),
            )
        ):
            r = check(m, 7 + 3 * i, {"ex": ("Ex", 10), "2": ("Ex", 4)}, **options)
            self.assertEqual((r.items["Ex"].status, r.items["Ex"].retained.total), ("rebase", 14))
            self.assertEqual(r.items["Ex"].previous.total, 13 if i == 0 else 14)
        self.assertEqual(m.observe(paired(16, {"ex": ("Ex", 90)})).kind, "gap")
        self.assertFalse({"earnings", "funding", "available", "settled"} & asdict(r).keys())
        self.assertFalse(r.spendable or r.bookable)

    def test_hidden_quantity_only_sighting_preserves_overlap_even_on_veto(self):
        m = trial(seed={"B": prior(2)})
        m.observe(paired(1, {"misc": DIGITS}, grid=ESSENCE, veto="legacy hold"))
        r = check(m, 2, {"b": ("B", 4), "ex": ("Ex", 5)})
        self.assertEqual(r.items["B"].retained, prior(2))
        self.assertIn("other storage observed", r.items["B"].reasons)
        self.assertEqual(r.items["Ex"].retained.total, 5)

    def test_manual_with_unknown_time_and_verified_empty_currency(self):
        pinned = Confirmed(7, None, None, "", "")
        m = trial("Ex", "B", "C", seed={"B": pinned}, blocked={"B": "manual"})
        r = check(m, 1, {"b": ("B", 1), "ex": ("Ex", 3)})
        self.assertEqual(r.items["B"].retained, pinned)
        self.assertEqual(r.items["C"].retained.total, 0)
        self.assertEqual(r.items["C"].status, "first_seen")
        r = check(m, 4, {"b": ("B", 1), "ex": ("Ex", 3), "c": None})
        self.assertEqual(r.items["C"].status, "stale")
        self.assertEqual(r.items["C"].retained.at_ms, 10750)
        self.assertEqual(r.kind, "partial")
        self.assertEqual(r.last_full_ms, 500)

    def test_unknown_tier_family_and_unrelated_fixed_currency(self):
        m = trial("Base", "Greater", "Perfect", "Ex")
        v = dict(
            UNKNOWN,
            candidates=["Base", "Greater", "Perfect"],
            exhaustive=True,
            evidence="certified family",
        )
        r = check(m, 1, {"ex": ("Ex", 2), "1": v, "2": ("Base", 1)})
        self.assertEqual(r.items["Base"].visible_minimum, 1)
        self.assertEqual([k for k, x in r.items.items() if x.retained], ["Ex"])


class Integration(unittest.TestCase):
    def test_every_single_missing_currency_slot_both_art_revisions(self):
        for layout in (1, 2):
            g = replay.grid("currency", layout)
            fixed = {s.key: (s.fixed, i + 1) for i, s in enumerate(g.slots) if s.fixed}
            owners = {n: "currency" for n, _ in fixed.values()}
            self.assertEqual((len(g.slots), len(fixed)), (111, 37))
            for missing in g.slots:
                m = Shadow("L", "r", (g,), owners)
                r = check(m, 1, {**fixed, missing.key: None}, grid=g)
                confirmed = {n: x.retained.total for n, x in r.items.items() if x.retained}
                expected = {n: q for n, q in fixed.values() if n != missing.fixed}
                self.assertEqual(confirmed, expected if missing.fixed else {})
                self.assertIsNone(r.last_full_ms)

    def test_coverage_and_nonpositive_pages(self):
        exclusions = {k: [k] for k in ("manual", "held", "overlap", "deferred", "portable")}
        owners = {n: "currency" for n in (*exclusions, "Omen of X", "Ex", "B")}
        blocked = replay.ownership(owners, dict(exclusions, views={"essence": {"stacks": {"B": 1}}}))
        self.assertEqual(set(blocked), owners.keys() - {"Ex"})
        for page in ("runes", "ritual"):
            g = replace(CURRENCY, panel=page)
            m = Shadow("L", "r", (g,), {"Ex": page})
            self.assertEqual(check(m, 1, {"ex": ("Ex", 10)}, grid=g).kind, "held")

    def test_manifest_and_adapter(self):
        for pair in (
            ("currency", 1),
            ("currency", 2),
            ("essence", 1),
            ("essence", 2),
            ("ritual", 1),
            ("runes", 1),
        ):
            slots = replay.grid(*pair).slots
            self.assertEqual(sum(s.bag for s in slots), 60)
            self.assertEqual(len(set(s.key for s in slots)), len(slots))
        slot = Slot("1", True)
        for optical, kind in (
            ((None, None, None, 0.4), "ambiguous"),
            (("X", 4, "highlighted", 0.88), "ambiguous"),
            ((None, 0, None, None), "empty"),
            (("X", None, "digits", 1.0), "quantity"),
        ):
            self.assertEqual(replay.describe("r/1", slot, optical).kind, kind)

    def test_replay_resume_and_corrupt_tail(self):
        g = replay.grid("currency", 2)
        plan = dict(
            schema="partial-wallet-plan/v1",
            league="L",
            revision="r",
            layouts=[["currency", 2]],
            owners={"Divine Orb": "currency"},
            seed={},
            coverage={},
        )
        lines = [json.dumps(plan) + "\n"]
        key = next(s.key for s in g.slots if s.fixed == "Divine Orb")
        for i in (1, 2, 3):
            p = paired(i, {key: ("Divine Orb", 2)}, grid=g)
            lines.append(json.dumps(dict(asdict(p), schema="paired-cells/v1")) + "\n")
        self.assertEqual(list(replay.replay(lines[:-1]))[-1].kind, "held")
        with self.assertRaises(ValueError):
            list(replay.replay(lines[:-1] + [lines[-1][:-5]]))
        a = list(replay.replay(lines))
        self.assertEqual(a[-1].kind, "full")
        self.assertEqual(a, list(replay.replay(lines)))
        self.assertEqual(list(replay.replay(lines + [lines[-1]]))[-1].kind, "gap")


if __name__ == "__main__":
    unittest.main()
