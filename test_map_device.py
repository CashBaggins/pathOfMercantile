"""All item and visit data here are simulated."""
import copy
from pathlib import Path
import unittest

import campaign_gold
import gameplay_log
from map_device import device_copy, project


STONE = """Item Class: Waystones
Rarity: Rare
Example Road
Waystone (Tier 8)
--------
{ Prefix Modifier }
A
{ Prefix Modifier }
B
{ Suffix Modifier }
C"""
TABLET = """Item Class: Tablet
Rarity: Magic
Sample Tablet
--------
Item Level: 60
4 uses remaining
--------
Some modifier"""


def event(id, kind, **extra):
    return dict(id=id, kind=kind, player="Example", session="test",
                at="2026-01-01T10:00:00+00:00", **extra)


def entry(id="e", area="MapSample", seed="11", **extra):
    return event(id, "entry", area=area, seed=seed, **extra)


def uses(events):
    return [r for r in project(events) if r["kind"] == "use"]


class DeviceTests(unittest.TestCase):
    def setUp(self):
        self.ctx = campaign_gold.Context(Path("unused"))
        self.ctx.pid, self.ctx.watch = 9, "Example"
        self.ctx.consume(b"[INFO Client 9] [SCENE] Set Source [Atlas]")

    def pick(self, id="s", text=STONE, **kw):
        opts = event(id, "copy", foreground_pid=9, text=text)
        opts.pop("kind")
        return device_copy(self.ctx, **{**opts, **kw})

    def test_explicit_device_context(self):
        self.assertEqual(project([event("browse", "scene", scene="Atlas")]), [])
        self.assertEqual(project([event("batch", "stock", text=STONE)]), [])
        self.assertEqual(project([event("prep", "copy", text=STONE)]), [])
        for kw in (dict(batch=True), dict(foreground_pid=11), dict(player="Other"),
                   dict(text="private notes"), dict(text=STONE + "\n" + TABLET)):
            self.assertIsNone(self.pick(**kw))
        self.ctx.consume(b"[INFO Client 9] [SCENE] Set Source [Hideout]")
        self.assertIsNone(self.pick())

    def test_native_entry_and_delayed_copy(self):
        area = gameplay_log.parse(
            b'2025/01/01 12:34:56 300 ab [DEBUG Client 9] Generating level 77 area "MapTest" with seed 13',
            "Example")
        events = [self.pick(), event("close", "scene"), event("unfocused", "focus"),
                  dict(event("zone", "entry"), **area) | {"at": "2026-01-01T11:30:00+00:00"}]
        selection, use = project(events)
        self.assertEqual(selection["item"]["tier"], 8)
        self.assertEqual((use["area"], use["selection_id"], use["status"]), ("MapTest", "s", "probable"))

    def test_copy_replacement_replay_and_revision(self):
        events = [self.pick(), self.pick("again"), self.pick("new", STONE.replace("Road", "Fork")),
                  entry()]
        saved = copy.deepcopy(events)
        a, b, c = project(events + events)
        self.assertEqual(events, saved)
        self.assertEqual((a["status"], b["status"], c["selection_id"]),
                         ("superseded", "associated", "new"))
        revised = uses(events + [entry(conflict=True)])
        self.assertEqual(len(revised), 1)
        self.assertIsNone(revised[0]["selection_id"])
        repeat, = uses([self.pick(), self.pick("again"), entry(used_selection_id="again")])
        self.assertEqual((repeat["selection_id"], repeat["status"]), ("s", "observed"))

    def test_no_stone_for_browsing_or_cancelled_setup(self):
        self.assertEqual(project([self.pick()])[0]["status"], "pending")
        for kind in ("end", "cancel", "login", "gap"):
            a, b = project([self.pick(), event("stop", kind), entry()])
            self.assertIn(a["status"], ("uncertain", "unlaunched"))
            self.assertEqual(b["status"], "unknown")
        self.assertEqual(uses([self.pick(), entry(pid="10")])[0]["status"], "unknown")
        self.assertEqual(uses([self.pick(), dict(entry(), session="later")])[0]["status"], "unknown")

    def test_returns_death_side_trip_and_new_layout(self):
        rows = uses([self.pick(), entry(client_instance_id="1"), entry("h", "HideoutTest"),
                     entry("back", client_instance_id="1"), event("death", "death"),
                     entry("retry", client_instance_id="2"), entry("side", "Delirium_Boss"),
                     entry("return", client_instance_id="2"), self.pick("another"),
                     entry("fresh", seed="12", client_instance_id="3")])
        self.assertEqual([r["selection_id"] for r in rows], ["s", "another"])

    def test_missed_copy_after_old_portal(self):
        rows = uses([entry(), self.pick(), entry("old"), entry("next", "MapOther")])
        self.assertEqual([x["status"] for x in rows], ["unknown", "unknown"])

    def test_positive_opening_freezes_evidence_before_entry(self):
        opened = event("open", "opening", area="MapSample")
        rows = uses([self.pick(), opened, self.pick("later"), entry(),
                     entry("next", "MapOther")])
        self.assertEqual([r["selection_id"] for r in rows], ["s", "later"])
        self.assertEqual((rows[0]["run_id"], rows[0]["entry_id"]), ("open", "e"))
        self.assertEqual(uses([self.pick(), opened])[0]["status"], "probable")

    def test_successful_opening_with_revised_entry_and_repeated_run(self):
        opened = event("open", "opening", run_id="run", area="MapSample")
        first = entry(run_id="run")
        original = [self.pick("t", TABLET, slot="1"), self.pick(), opened, first]
        row, = uses(original + [entry("again", run_id="run"), dict(opened, id="other")])
        self.assertEqual(row["entry_id"], "e")
        self.assertEqual(row["tablets"][0]["remaining"], 3)
        revised, = uses(original + [dict(opened, conflict=True)])
        self.assertEqual((revised["status"], revised["tablets"]), ("unknown", []))

    def test_unrelated_instance_conflict_does_not_reassign_the_selection(self):
        rows = uses([entry(client_instance_id="7"), self.pick(),
                     entry("bad", "MapOther", client_instance_id="7"),
                     entry("later", "MapThird")])
        self.assertEqual([r["status"] for r in rows], ["unknown", "unknown"])

    def test_only_explicit_participants_survive_an_unidentified_stone(self):
        a, b = self.pick("a", TABLET, slot="1"), self.pick("b", TABLET, slot="2")
        unknown, later = uses([a, b, entry(), self.pick(), entry("next", seed="12")])
        self.assertEqual(unknown["tablets"], [])
        self.assertEqual([p["remaining"] for p in later["tablets"]], [None, None])
        active, = uses([a, b, entry(active_slots=["2"])])
        self.assertEqual([p["tablet_id"] for p in active["tablets"]], ["b"])

    def test_direct_evidence_and_special_cases(self):
        for area in ("MapExample_Quest", "MapUniqueTest", "MapUberBossTest"):
            self.assertIsNone(uses([self.pick(), entry(area=area)])[0]["selection_id"])
            proof = entry(area=area, used_selection_id="s")
            self.assertEqual(uses([self.pick(), proof])[0]["status"], "observed")
        self.assertEqual(uses([self.pick(), entry(used_selection_id="wrong")])[0]["status"], "unknown")
        self.assertIsNone(uses([self.pick(), entry(item_key="different")])[0]["selection_id"])

    def test_charge_identity_lock_expiry_refresh_and_replacement(self):
        t = self.pick("t", TABLET, slot="1")
        b = self.pick("b", TABLET.replace("Sample", "Extra"), slot="2")
        refresh = self.pick("r", TABLET.replace("4 uses", "1 use"), slot="1")
        self.assertEqual(t["item"], refresh["item"])
        rows = uses([t, b, self.pick(), entry(locked_slots=["2"]), refresh, self.pick("s2"),
                     entry("e2", seed="12"), self.pick("s3"), entry("e3", seed="13"),
                     self.pick("t4", TABLET.replace("Sample", "Fresh"), slot="2"),
                     self.pick("s4"), entry("e4", seed="14")])
        self.assertEqual([[(p["tablet_id"], p["remaining"]) for p in r["tablets"]] for r in rows],
                         [[("t", 3)], [("r", 0), ("b", 3)], [("b", 2)], [("t4", 3)]])
        self.assertEqual(t["remaining"], 4)

    def test_tablet_evidence_independent_of_stone_and_charge(self):
        t = self.pick("t", TABLET.replace("4 uses remaining", ""), slot="left")
        row, = uses([t, entry(active_slots=["left"])])
        self.assertIsNone(row["selection_id"])
        part, = row["tablets"]
        self.assertEqual((part["participation"], part["remaining"]), ("observed", None))
        self.assertEqual(uses([self.pick("unknown", TABLET), self.pick(), entry()])[0]["tablets"], [])
