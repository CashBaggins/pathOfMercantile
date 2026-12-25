"""Offline tests. No active profile, real character or shared archive."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch

import character_archive as archive
import character_history as history
from archive_wire import digest, save


def line(tick, text, clock="2025/02/01 11:22:33"):
    return f"{clock} {tick} a1 [INFO Client 99] {text}\r\n".encode()


def edit(tick, action="", node="n1", **kwargs):
    return line(
        tick,
        f"Successfully {action}allocated passive skill id: {node}, name: Swift",
        **kwargs,
    )


class Preservation(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(folder)
        self.profile = self.root / "fixture"
        self.remote = self.root / "remote"
        self.local = self.root / "local"
        self.path = self.root / "Client.txt"
        self.file = history.journal(self.profile)
        self.file.parent.mkdir(parents=True)
        self.db = self.enterContext(closing(sqlite3.connect(self.file)))
        self.stream = history.initialize(self.db, self.profile.name)
        self.folder = self.remote / "character" / self.profile.name / self.stream

    def poll(self, db=None, session="one", since=0):
        return history.poll(
            db or self.db, self.path, watch="Test", session=session, since=since
        )

    def add(self, *parts):
        with self.path.open("ab") as f:
            for b in parts:
                f.write(b)
        while self.poll():
            pass

    def rows(self, kind):
        return [r for r in history.revisions(self.db) if r["state"]["kind"] == kind]

    def backup(self, **kw):
        return archive.backup(self.profile, self.remote, self.local, **kw)

    def test_keep_valid_neighbors_clock_and_scope(self):
        a = edit(10)
        self.add(
            line(7, ": Other (Class) is now level 4."),
            line(8, ": Test (Class) is now level 6."),
            line(9, "@Bob: private text"),
            a,
            edit(11, node="new_unknown_tree"),
            edit(12, node="??"),
            edit(13, clock="2025/02/31 11:22:33"),
            edit(14, "un"),
            line(15, ": Test (Class) is now level 7."),
        )
        levels = self.rows("level")
        self.assertEqual([r["state"]["level"] for r in levels], [6, 7])
        self.assertEqual(len(self.rows("gap")), 1)
        result = history.reconstruct(self.db, "Test")
        self.assertEqual(result["confirmed"], {})
        self.assertEqual(result["last_level"], levels[-1])
        self.assertEqual(
            history.reconstruct(self.db, "Test", known_through=levels[0]["seq"])[
                "last_level"
            ],
            levels[0],
        )
        self.assertIsNone(history.reconstruct(self.db, "Other")["last_level"])
        events = result["unlinked_passives"]
        self.assertEqual([r["state"]["tick"] for r in events], ["10", "11", "13", "14"])
        self.assertNotIn("character", events[0]["state"])
        self.assertEqual(events[2]["state"]["uncertainty"], "invalid clock")
        self.assertEqual(events[0]["line_sha256"], digest(a))
        self.assertEqual(events[0]["end"] - events[0]["offset"], len(a))
        self.assertEqual(events[-1]["state"]["action"], "remove")
        stored = str(list(history.revisions(self.db)))
        self.assertNotIn("private", stored)
        self.assertNotIn("Other", stored)

    def test_explicit_witness_does_not_promote_siblings(self):
        self.add(edit(1), edit(2, node="n2"))

        def witness(id, when, active):
            return history.confirm_node(
                self.db,
                character="Test",
                scope="tree-A",
                node="n1",
                allocated=active,
                observed=f"2025-02-01T{when}:00+00:00",
                evidence_id=id,
            )

        self.assertTrue(witness("a", "10:00", True))
        self.assertFalse(witness("a", "10:00", True))
        cut = self.rows("witness")[-1]["seq"]
        with self.assertRaises(ValueError):
            witness("a", "10:00", False)
        self.assertTrue(witness("b", "11:00", False))
        self.assertTrue(witness("late", "09:00", True))
        with self.assertRaises(ValueError):
            witness("bad", "12:00", None)

        def status(**kw):
            got = history.reconstruct(self.db, "Test", **kw)["confirmed"]
            self.assertEqual(set(got), {("tree-A", "n1")})
            return got[("tree-A", "n1")]["state"]["allocated"]

        self.assertTrue(status(known_through=cut))
        self.assertTrue(status(as_of="2025-02-01T10:30:00Z"))
        self.assertFalse(status())
        self.assertEqual(len(self.rows("passive")), 2)

    def test_conflicting_one_node_does_not_invalidate_other_evidence(self):
        for key, node, active in (
            ("a", "alpha", True),
            ("b", "beta", True),
            ("c", "beta", False),
        ):
            history.confirm_node(
                self.db,
                character="Test",
                scope="tree",
                node=node,
                allocated=active,
                observed="2025-02-01T10:00:00Z",
                evidence_id=key,
            )
        self.add(edit(9, node="alpha"), line(10, ": Test (Class) is now level 8."))
        result = history.reconstruct(self.db, "Test")
        self.assertEqual(set(result["confirmed"]), {("tree", "alpha")})
        self.assertEqual(len(result["conflicts"][("tree", "beta")]), 2)
        self.assertEqual(result["last_level"]["state"]["level"], 8)
        self.assertEqual(len(result["unlinked_passives"]), 1)
        self.assertEqual(
            len(history.reconstruct(self.db, "Test", known_through=2)["confirmed"]), 2
        )

    def test_rotate_copy_truncate_and_resume(self):
        self.add(edit(1), edit(2), edit(3)[:-1])
        self.assertEqual(len(self.rows("passive")), 2)
        with self.path.open("ab") as f:
            f.write(b"\n")
        self.poll(session="two")
        self.path.rename(self.root / "old")
        self.add(edit(2), edit(3).replace(b"\r\n", b"\n"), edit(4))
        self.path.write_bytes(edit(5) + edit(4) + edit(6) + edit(7))
        self.poll()
        self.path.write_bytes(edit(8))
        self.poll()
        self.assertEqual(
            [e["state"]["tick"] for e in self.rows("passive")], list("12345678")
        )
        self.assertEqual(len(self.rows("alias")), 3)
        self.assertEqual(len(self.rows("gap")), 3)
        self.assertEqual(self.rows("passive")[2]["read_in"], "two")

    def test_oversize_and_partial_bound(self):
        self.path.touch()
        self.poll()
        with self.path.open("ab") as f:
            f.write(b"x" * (history.BATCH + 1) + edit(1) + edit(2))
        self.assertTrue(self.poll())
        self.assertFalse(self.poll())
        self.assertEqual([r["state"]["tick"] for r in self.rows("passive")], ["2"])
        self.assertEqual(len(self.rows("gap")), 1)

    def test_rollback_before_checkpoint(self):
        self.add(edit(1))
        pos = self.db.execute("select body from cursor").fetchone()
        self.db.execute(
            "create trigger break_position before insert on cursor begin select raise(abort,'power');end"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.add(edit(2), edit(3))
        self.assertEqual(pos, self.db.execute("select body from cursor").fetchone())
        self.assertEqual(len(self.rows("passive")), 1)
        self.db.execute("drop trigger break_position")
        with closing(sqlite3.connect(self.file)) as db:
            self.poll(db)
            self.poll(db)
        self.assertEqual(len(self.rows("passive")), 3)

    def test_equal_sized_endpoints_do_not_hide_intermediate_edits(self):
        # Three removals and three additions before a single archive poll.
        # This fixture has an independent opening set for comparison only.
        self.add(*(edit(i, "un" if i < 3 else "", f"p{i}") for i in range(6)))
        tip = self.backup()
        path = self.root / "replay.db"
        archive.restore(self.folder, path, expected=tip)
        with closing(sqlite3.connect(path)) as recovered:
            result = history.reconstruct(recovered, "Test")
        members = {"p0", "p1", "p2"}
        sizes = [len(members)]
        for r in result["unlinked_passives"]:
            event = r["state"]
            (members.add if event["action"] == "add" else members.remove)(event["node"])
            sizes.append(len(members))
        self.assertEqual(sizes, [3, 2, 1, 0, 1, 2, 3])
        self.assertEqual(members, {"p3", "p4", "p5"})
        self.assertEqual(result["confirmed"], {})

    def test_archive_retry_after_remote_commit_and_lost_receipt(self):
        self.add(edit(1), edit(2))
        with patch.object(archive, "save", side_effect=OSError("local unavailable")):
            with self.assertRaises(OSError):
                self.backup()
        self.add(edit(3))
        first = self.backup()
        self.assertEqual(first["remaining"], 1)
        last = self.backup()
        self.assertEqual(last, self.backup())
        self.assertEqual(last, self.backup(reconcile=True))
        self.assertEqual(len(list(self.folder.glob("*.json.gz"))), 2)
        restore = self.root / "restored"
        archive.restore(self.folder, restore, expected=last)
        with self.assertRaises(FileExistsError):
            archive.restore(self.folder, restore)
        with closing(sqlite3.connect(restore)) as db:
            self.assertEqual(
                list(history.revisions(self.db)), list(history.revisions(db))
            )
            self.poll(db)
            self.assertEqual(
                list(history.revisions(self.db)), list(history.revisions(db))
            )
        self.assertFalse((self.remote / "desktop").exists())

    def test_archive_delivery_does_not_lock_recorder(self):
        self.add(edit(1))
        waiting = Event()
        release = Event()
        failures = []
        publish = archive._publish

        def stall(*args):
            waiting.set()
            if not release.wait(4):
                raise TimeoutError()
            publish(*args)

        def sync():
            try:
                self.backup()
            except Exception as e:
                failures.append(e)

        with patch.object(archive, "_publish", side_effect=stall):
            job = Thread(target=sync, daemon=True)
            job.start()
            self.assertTrue(waiting.wait(2))
            try:
                self.add(edit(2))
                self.assertEqual(len(self.rows("passive")), 2)
            finally:
                release.set()
                job.join(3)
        self.assertFalse(failures)
        self.assertEqual(self.backup()["through"], 3)

    def test_bounded_chunks_disconnect_corruption_and_missing_tail(self):
        self.path.touch()
        self.poll()
        self.add(*(edit(n) for n in range(300)))
        with patch.object(archive, "_publish", side_effect=OSError("offline")):
            with self.assertRaises(OSError):
                self.backup()
        self.assertFalse((self.local / "character-backup.json").exists())
        self.assertEqual(self.backup()["through"], archive.LIMIT)
        end = self.backup()
        self.assertEqual(end["through"], 301)
        (self.folder / "unfinished.partial").write_bytes(b"not complete")
        file = self.root / "recovered"
        archive.restore(self.folder, file, expected=end)
        with closing(sqlite3.connect(file)) as db:
            self.assertEqual(
                list(history.revisions(db)), list(history.revisions(self.db))
            )
        tail = archive._packet(self.folder, end["start"])
        tail.rename(self.folder / "lost")
        with self.assertRaises(ValueError):
            archive.restore(self.folder, self.root / "missing", expected=end)
        self.assertFalse((self.root / "missing").exists())
        with self.assertRaises(FileNotFoundError):
            self.backup()
        tail.write_bytes(b"bad")
        with self.assertRaises(OSError):
            self.backup()
        self.assertEqual(tail.read_bytes(), b"bad")

    def test_worker_never_waits_for_poll_on_caller(self):
        entered = Event()
        resume = Event()

        def stall(*args, **kw):
            entered.set()
            resume.wait(4)
            return False

        with patch.object(history, "poll", side_effect=stall):
            worker = history.Collector(self.profile, self.path, "session", 0).start()
            try:
                self.assertTrue(entered.wait(2))
                t = time.monotonic()
                worker.close()
                self.assertLess(time.monotonic() - t, 0.7)
                self.assertTrue(worker.thread.is_alive())
            finally:
                resume.set()
                worker.thread.join(2)
        self.assertFalse(worker.thread.is_alive())

    def test_missing_earlier_range_never_repacked_over_following_one(self):
        self.add(edit(1))
        self.backup()
        self.add(edit(2))
        self.backup()
        first = archive._packet(self.folder, 1)
        first.rename(self.folder / "missing")
        with self.assertRaises(ValueError):
            self.backup(reconcile=True)
        self.assertFalse(first.exists())
        self.add(edit(3))
        with self.assertRaisesRegex(ValueError, "prefix"):
            self.backup()
        self.assertTrue(archive._packet(self.folder, 4).is_file())
        with self.assertRaises(ValueError):
            archive.restore(self.folder, self.root / "bad")
        (self.folder / "missing").rename(first)
        self.assertEqual(self.backup(reconcile=True)["through"], 4)

    def test_missing_label_preserves_node(self):
        self.add(line(1, "Successfully allocated passive skill id: opaque"), edit(2))
        r = self.rows("passive")[0]
        self.assertIsNone(r["state"]["name"])
        self.assertEqual(r["state"]["node"], "opaque")
        self.assertNotIn("scope", r["state"])
        self.assertEqual(len(self.rows("passive")), 2)

    def test_same_second_levels_need_supporting_clock(self):
        self.add(
            line(3, ": Test (Class) is now level 5."),
            line(2, ": Test (Class) is now level 6."),
            edit(4),
        )
        result = history.reconstruct(self.db, "Test")
        self.assertIsNone(result["last_level"])
        self.assertEqual(len(result["conflicts"]["level"]), 2)
        self.assertEqual(len(result["unlinked_passives"]), 1)

    def test_start_omits_earlier_history_and_retains_changes_during_restart(self):
        self.path.write_bytes(edit(1))
        self.poll(since=time.time())
        self.assertFalse(self.rows("passive"))
        self.add(edit(2, clock="2090/03/03 22:01:01"))
        self.assertEqual(len(self.rows("passive")), 1)

    def test_real_sync_hook_in_disposable_profile(self):
        import archive_sync

        meta = dict(league="Synthetic", start_utc="2025-01-01T00:00:00Z")
        save(self.profile / "league.json", meta)
        save(self.remote / "active.json", dict(profile=meta))
        self.add(edit(1))

        def run():
            return archive_sync.sync(
                self.profile, self.local, self.remote, self.root / "absent"
            )

        with patch.object(
            archive_sync.archive_export, "combined", return_value=()
        ), patch.object(archive_sync, "history"), patch.object(
            archive_sync, "benchmarks"
        ), patch.object(archive_sync, "recovery_copy", return_value=None):
            # Simulate another component failing alongside a healthy sidecar.
            with patch.object(
                archive_sync.review_archive, "capture", side_effect=ValueError("review")
            ):
                got = run()
                self.assertIn("reviews", got["errors"])
                self.assertEqual(got["character"]["state"], "verified")
            with patch.object(archive, "backup", side_effect=OSError("blocked")):
                got = run()
                self.assertIn("character", got["errors"])
                self.assertEqual(got["new"], 0)
            save(self.remote / "active.json", dict(profile={"league": "different"}))
            with patch.object(archive, "backup") as forbidden:
                self.assertIn("connection", run()["errors"])
                forbidden.assert_not_called()


if __name__ == "__main__":
    unittest.main()
