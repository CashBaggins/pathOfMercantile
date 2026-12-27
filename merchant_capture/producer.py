"""Producer boundaries for the private observation database.

Only the process owning the exclusive producer lock can open, drain or recover
streams. Consumers use closed_sessions(path) or the producer table, read-only.
"""
from contextlib import closing, contextmanager
from pathlib import Path
import json
import os
import sqlite3
import time


@contextmanager
def ownership(folder, timeout=5):
    path = Path(folder) / "producer.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        deadline = time.monotonic() + timeout
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("merchant producer already active")
                time.sleep(0.1)
        yield


def closed_sessions(path, *, timeout=0.2):
    """Only immutable, drained, fully recognized streams, never the current writer."""
    with closing(
        sqlite3.connect(
            Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=timeout
        )
    ) as db:
        return [
            row[0]
            for row in db.execute(
                """
            SELECT session FROM producer WHERE state='closed' ORDER BY started,session
        """
            )
        ]


def _seal(db):
    # UPDATE needs the writer lock even when it would change zero rows.
    # Recheck the full predicate in the write, never seal on a queue hint.
    if db.execute("SELECT 1 FROM producer WHERE state='drained' LIMIT 1").fetchone():
        db.execute(
            """
          UPDATE producer SET state='closed' WHERE state='drained'
          AND EXISTS (SELECT 1 FROM input i WHERE i.stream=producer.stream)
          AND NOT EXISTS (
            SELECT 1 FROM input i LEFT JOIN fact f ON i.id=f.id
            WHERE i.stream=producer.stream AND f.id IS NULL)
        """
        )


def complete(db):
    with db:
        _seal(db)


def begin(archive, gold_session, now):
    """Recover abandoned writers only under exclusive ownership. Keep reloads open."""
    db = archive.db
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS producer(
          session TEXT PRIMARY KEY, stream TEXT UNIQUE NOT NULL, gold_session TEXT NOT NULL,
          state TEXT NOT NULL, started REAL NOT NULL, stopped REAL)
    """
    )
    db.execute(
        """
        CREATE TRIGGER IF NOT EXISTS immutable_stream BEFORE INSERT ON input
        WHEN EXISTS(SELECT 1 FROM producer WHERE stream=new.stream AND state IN ('drained','closed'))
        BEGIN SELECT RAISE(ABORT,'merchant stream has ended'); END
    """
    )
    with db:
        previous = db.execute(
            "SELECT session, stream, gold_session, state, started, stopped FROM producer "
            "WHERE state IN ('open','paused')"
        ).fetchall()
        resumed = None
        for sid, stream, gold, state, started, stopped in previous:
            # A dead writer may have lost its last in-memory observations.
            if state == "open" or gold == gold_session:
                last = db.execute(
                    "SELECT meta FROM input WHERE stream=? ORDER BY t DESC LIMIT 1",
                    (stream,),
                ).fetchone()
                meta = json.loads(last[0]) if last else {}
                end = stopped or meta.get("through", meta.get("t", started))
                archive.add(
                    stream,
                    end,
                    "gap",
                    through=now,
                    reason="tracker reload"
                    if state == "paused"
                    else "producer interrupted",
                    role="resume-" + str(now),
                )
            if gold == gold_session:
                resumed = sid
                db.execute(
                    "UPDATE producer SET state='open',stopped=NULL WHERE session=?",
                    (sid,),
                )
            else:
                db.execute(
                    "UPDATE producer SET state='drained',stopped=coalesce(stopped,?) WHERE session=?",
                    (now, sid),
                )
        if resumed is not None:
            sid = resumed
        else:
            sid = gold_session
            # Even an explicit reload after a confirmed game exit must not
            # mutate a stream already handed to a consumer.
            serial = 1
            while db.execute(
                "SELECT 1 FROM producer WHERE session=?", (sid,)
            ).fetchone():
                serial += 1
                sid = f"{gold_session}.{serial}"
            db.execute(
                "INSERT INTO producer VALUES (?,?,?,'open',?,NULL)",
                (sid, "live/" + sid, gold_session, now),
            )
        # Starting and opportunistic recovery share one commit. A failed
        # seal cannot cause a retry to manufacture a second producer.
        _seal(db)
    return sid


def drained(archive, sid, now, *, final):
    """Only after the last input. Pending facts keep a stream unsealable."""
    db = archive.db
    with db:
        stream = "live/" + sid
        if not db.execute("SELECT 1 FROM input WHERE stream=?", (stream,)).fetchone():
            # No pixels. Even a zero-tick session has a definitive gap and
            # doesn't need a recognition worker on the next launch.
            key = archive.add(
                stream, now, "gap", reason="no usable observations", role="empty"
            )
            db.execute(
                "INSERT INTO fact SELECT id,json_set(meta,'$.id',id) FROM input WHERE id=?",
                (key,),
            )
        result = db.execute(
            "UPDATE producer SET state=?,stopped=? WHERE session=? AND state='open'",
            ("drained" if final else "paused", now, sid),
        )
        if result.rowcount != 1:
            raise ValueError("producer was not open")
        _seal(db)
