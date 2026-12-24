"""Offline balanced examples. No desktop input, profile or recordings."""
import copy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import area_evidence as ae
import history_enrichment
import session_review as review
import test_area_attribution as examples
from test_area_attribution import frame, home
from test_gui_evidence import ITEM, bag, move, span


def project(states, total=3, *, moves=None, opening=0, closing=0, samples=(), delta=None):
    end = states[-1]["a"] + 0.5
    rows = moves or [move(t=end, confirmed=end, delta=total, div=total * 0.25)]
    checks = [
        (0.5, {ITEM: 8}, {ITEM: opening} if opening else {}, None),
        (end, {ITEM: 8 + (total if delta is None else delta)}, {ITEM: closing} if closing else {}, None),
    ]

    def lookup(*args):
        return None

    lookup.samples = lambda: samples
    return ae.classify(states, rows, checks, recovery=lookup if samples else None)


def sample(at, n, *, tab=False, previous=8, **changes):
    return at, dict(
        dict(
            source="tab" if tab else "bag",
            paired=tab,
            item=ITEM,
            value=n,
            origin=[10, 20],
            reader="one",
            icon_score=0.96,
            previous=[ITEM, previous, None],
        ),
        **changes,
    )


def returns():
    return [
        home(0, panel="stash"),
        home(1, bag=bag()),
        span(2, entry=True),
        span(3),
        home(4, entry=True),
        home(5),
        home(6, panel="vendor", bag_cells=[frame(5.6, 3)]),
        home(7, panel="vendor", bag_cells=[frame(6.6, 3)]),
        home(8, panel="stash"),
        home(9, panel="stash", bag=bag()),
        home(10, panel="stash"),
    ]


def pair():
    return [
        home(0, panel="stash"),
        home(1, bag=bag()),
        span(2, entry=True),
        span(3, bag_cells=[frame(2.6, 1)]),
        span(4, bag_cells=[frame(3.6, 1)]),
        home(5, entry=True),
        home(6, bag_cells=[frame(5.6, 1)]),
        home(7, panel="stash", bag=bag()),
        home(8, bag=bag()),
        span(9, code="B", seed=42, entry=True),
        span(10, code="B", seed=42, bag_cells=[frame(9.6, 2)]),
        span(11, code="B", seed=42, bag_cells=[frame(10.6, 2)]),
        home(12, entry=True),
        home(13, bag_cells=[frame(12.6, 2)]),
        home(14, panel="stash", bag=bag()),
        home(15, panel="stash"),
    ]


class Flow(unittest.TestCase):
    def test_shared_confirmation_is_one_row_and_two_balanced_rates(self):
        states = pair()
        before = copy.deepcopy(states)
        raw = move(t=15.5, confirmed=15.5, delta=3, div=0.75)
        result = project(states, moves=[raw])
        self.assertEqual(len(result), 1)
        (r,) = result
        self.assertEqual([p["units"] for p in r["allocation"]], [1, 2])
        self.assertEqual([r[k] for k in ("t", "confirmed", "div", "delta")], [15.5, 15.5, 0.75, 3])
        self.assertIsNone(raw["area"])
        self.assertEqual(before, states)
        self.assertEqual(ae.summary(result)["gross"], 0)
        self.assertEqual(ae.summary(result)["inferred_gross"], 0.75)
        self.assertEqual([q["div"] for q in ae.area_parts(result)], [0.25, 0.5])
        projection = review.area_projection(states, result, settled=True)
        self.assertEqual(projection["locations"], {})
        self.assertIn("0", projection["area_reconstruction"])
        self.assertEqual({r["code"]: r["div"] for r in projection["area_rates"]}, {"A": 0.25, "B": 0.5})
        self.assertFalse(any(r["partial"] for r in projection["area_rates"]))
        with self.assertRaises(ValueError):
            list(ae.area_parts([dict(r, delta=4)]))

    def test_repeated_instance_and_relocated_cell(self):
        states = pair()
        for i in (9, 10, 11):
            states[i].update(code="A", scene="A", seed=99)
        states[11]["bag_cells"][0]["items"][0]["column"] = 3
        (r,) = project(states)
        self.assertEqual(r["area"], "A")
        self.assertEqual(sum(r["div"] for r in ae.area_parts([r])), 0.75)

    def test_access_before_departure_weakens_or_breaks_the_comparison(self):
        states = pair()[:9]
        states.insert(2, home(1, panel="vendor"))
        states[1].update(b=1.5)
        states[2].update(a=1.5)
        self.assertFalse(project(states, total=1)[0].get("allocation"))
        states[2]["panel"] = "stash"
        (part,) = project(states, total=1)[0]["allocation"]
        self.assertTrue(part["estimate"])
        self.assertIn("stash access", part["basis"])

    def test_missing_clear_cannot_split_two_peaks(self):
        states = pair()
        states[7] = home(7)
        states[8] = home(8)
        self.assertFalse(project(states)[0].get("allocation"))

    def test_partial_stack_carried_and_seen_again_before_increase(self):
        states = pair()
        states[7] = home(7)
        states[8] = home(8)
        states[10]["bag_cells"] = [frame(9.6, 1)]
        states[11]["bag_cells"] = [frame(10.6, 3)]
        # Independent second frame in the next delivery tick.
        states[11]["inventory_v1"] = [
            examples.GuardedPoints.event(10.8, 1, area="B", seed=42, items=[[0, ITEM, 3, 0.99]])
        ]
        states[13]["bag_cells"] = [frame(12.6, 3)]
        (r,) = project(states)
        self.assertEqual([q["units"] for q in r["allocation"]], [1, 2])
        self.assertTrue(all(q["estimate"] for q in r["allocation"]))
        for index, change in [
            (7, dict(panel="stash")),
            (7, dict(panel="purchase")),
            (10, dict(bag_cells=[])),
            (11, dict(inventory_v1=[])),
        ]:
            clone = copy.deepcopy(states)
            clone[index].update(change)
            self.assertFalse(project(clone)[0].get("allocation"))

    def test_pre_vendor_estimate_needs_support_not_delivery_time(self):
        states = returns()
        (r,) = project(states)
        self.assertTrue(r["allocation"][0]["estimate"])
        self.assertEqual(r["observed_at"], 5.6)
        for ix, change in [
            (5, dict(panel="vendor")),
            (5, dict(panel="stash")),
            (7, dict(bag_cells=[frame(5.6, 3)])),
            (4, dict(focus="background")),
            (2, dict(login=True)),
            (3, dict(seed=42)),
            (3, dict(panel="craft")),
            (3, dict(focus="unobserved")),
            (3, dict(unreliable=True)),
            (3, dict(bag_items={ITEM: 4})),
            (2, dict(a=2.1)),
        ]:
            with self.subTest(ix=ix, change=change):
                clone = copy.deepcopy(states)
                clone[ix].update(change)
                self.assertFalse(project(clone)[0].get("allocation"))

    def test_missing_economic_evidence_or_net_spending_does_not_create_rows(self):
        states = returns()
        for kw in (dict(total=2), dict(delta=1), dict(total=0), dict(opening=1)):
            self.assertFalse(project(states, **kw)[0].get("allocation"))
        for row in [
            move(t=10.5, confirmed=None, delta=3),
            move(t=10.5, confirmed=10.5, seen="Edit", delta=3),
        ]:
            self.assertEqual(project(states, moves=[row]), [row])
        self.assertEqual(ae.classify(states, [], []), [])

    def test_paid_stack_and_partial_deposit(self):
        states = pair()[:9]
        for idx in (3, 4, 6):
            states[idx]["bag_cells"][0]["items"][0]["quantity"] = 4
        states[1]["bag"] = bag(2)
        states[7]["bag"] = states[8]["bag"] = bag(1)
        (r,) = project(states, total=2, opening=2, closing=1)
        self.assertEqual(r["area"], "A")
        self.assertEqual(r["delta"], 2)
        self.assertFalse(project(states, total=1, opening=2, closing=1)[0].get("allocation"))

    def test_timed_increment_reserves_only_the_new_units(self):
        states = pair()
        states[11]["bag"] = bag(2)
        ledger = [move(t=11, confirmed=15.5, seen="B", delta=2), move(t=15.5, confirmed=15.5)]
        a, b = project(states, moves=ledger)
        self.assertEqual((a["area"], b["area"]), ("B", "A"))
        self.assertEqual([a["t"], b["t"]], [11, 15.5])
        states[11]["bag"] = bag(1)
        self.assertEqual(project(states, moves=ledger), ledger)

    def test_native_step_requires_the_complete_chain(self):
        states = returns()
        states[6].pop("bag_cells")
        states[7].pop("bag_cells")
        a, b = sample(5.25, 3), sample(8.6, 11, tab=True)
        self.assertEqual(project(states, samples=[a, b, b])[0]["area"], "A")
        for points in (
            [a],
            [b],
            [a, sample(8.6, 11, tab=True, previous=7)],
            [a, sample(8.6, 11, tab=True, reader="two")],
            [a, sample(8.6, 10, tab=True), b],
            [a, sample(7.5, 11, tab=True)],
            [a, b, sample(9.5, 8, tab=True)],
            [sample(6.25, 3), b],
        ):
            self.assertFalse(project(states, samples=points)[0].get("allocation"))

    def test_already_carried_item_does_not_become_a_return_gain(self):
        states = returns()
        states[2] = home(2)
        states[3] = span(3, entry=True)
        states[2]["bag_cells"] = [frame(2, 3)]
        self.assertFalse(project(states)[0].get("allocation"))

    def test_old_projection_cannot_credit_the_same_quantity_twice(self):
        states = pair()
        result = project(states)
        self.assertEqual(project(states, moves=result), result)
        self.assertEqual(sum(x["delta"] for x in ae.area_parts(result)), 3)

    def test_guarded_frames_follow_visits_without_double_voting(self):
        states = pair()
        for j, i in enumerate((3, 4, 10, 11)):
            source = states[i - 1]
            states[i]["inventory_v1"] = [
                examples.GuardedPoints.event(
                    i - 0.4,
                    j + 1,
                    area=source["code"],
                    seed=source["seed"],
                    items=[[0, ITEM, 1 if i < 5 else 2, 0.99]],
                )
            ]
            states[i].pop("bag_cells")
        states[8]["inventory_v1"] = [dict(gap="inventory closed")]
        result = project(states)[0]
        self.assertEqual([q["units"] for q in result["allocation"]], [1, 2])
        # A conflicting count for this item blocks the comparison.
        states[10]["bag_cells"] = [frame(9.6, 4)]
        self.assertFalse(project(states)[0].get("allocation"))

    def test_prior_closed_model_can_only_restore_bound_locations(self):
        states = returns()
        raw = dict(
            id="session",
            start=0,
            end=11,
            states=states,
            readings=[],
            changes=[],
            earnings=[move()],
            between_sessions=[],
            currency=[],
            history={},
            locations={},
        )
        loc = dict(scene="A", observed_at=3.5, basis="field stack and deposit")
        source = dict(raw, locations={"0": loc})
        envelope = dict(original=history_enrichment.identity(source))
        with TemporaryDirectory() as folder:
            path = Path(folder) / "session.html"
            path.write_bytes(
                review.render(source, '<script id="data" type="application/json">__REVIEW_DATA__</script>')
            )
            result = review._recover_locations(raw, path, envelope, raw["earnings"])
            self.assertEqual(result["archived_locations"], ["0"])
            self.assertEqual(result["earnings"], raw["earnings"])
            for newer in [
                dict(raw, end=10),
                dict(raw, earnings=[move(delta=2)]),
                dict(raw, locations={"0": {}}),
            ]:
                self.assertIs(review._recover_locations(newer, path, envelope, newer["earnings"]), newer)
            path.write_text("<script>invalid</script>")
            self.assertIs(review._recover_locations(raw, path, envelope, raw["earnings"]), raw)
