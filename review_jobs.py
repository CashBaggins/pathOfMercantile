"""One short-lived local publisher for completed reviews. The recorder never waits for it."""
from contextlib import closing, contextmanager
from datetime import datetime
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import traceback
from uuid import uuid4

from archive_wire import atomic
from observation_snapshot import display_replay, read_snapshot


def _jobs(path):
    return path.parent / "live" / "report-jobs"


def _ticket(path, sid):
    if not re.fullmatch(r"[\w-]+", sid):
        raise ValueError("Invalid session ID")
    return _jobs(path) / (sid + ".pending")


def arm(path, sid):
    """Leave a retry hint before capture. Only a committed end can authorize publication."""
    try:
        atomic(_ticket(path, sid), b"")
    except (OSError, ValueError) as exc:
        print(f"Could not register review. Will retry at close. {exc}", flush=True)


def launch(path, sid):
    """Called only after recorder and observer cleanup. No pipes or inherited stop handles."""
    ticket = _ticket(path, sid)
    if not ticket.exists():
        atomic(ticket, b"")
    flags = 0
    if os.name == "nt":
        flags = (subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP |
                 subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    log = ticket.parent / "worker.log"
    with log.open("ab") as stream:
        subprocess.Popen([sys.executable, "-B", "-u", str(Path(__file__).resolve()), str(path.resolve())],
                         stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                         close_fds=True, creationflags=flags)
    print(f"Session saved. Review queued for {sid}. Check {log}", flush=True)


@contextmanager
def _lock(path, purpose):
    """Per-profile, automatically released if a publisher is interrupted."""
    if os.name == "nt":
        from hashlib import sha256
        import win32event

        key = sha256(str(path.resolve()).casefold().encode()).hexdigest()
        name = rf"Local\MercantileReport-{purpose}-{key}"
        with closing(win32event.CreateMutex(None, False, name)) as mutex:
            win32event.WaitForSingleObject(mutex, win32event.INFINITE)
            try:
                yield
            finally:
                win32event.ReleaseMutex(mutex)
    else:
        import fcntl

        root = _jobs(path)
        root.mkdir(parents=True, exist_ok=True)
        with (root / (purpose + ".lock")).open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield


def transition(path):
    """Serialize only recorder ownership changes and final renames, even in WAL mode."""
    return _lock(path, "commit")


class Superseded(Exception):
    """A recorder start, resume or close changed the inputs."""


def _versions(db):
    # A resume replaces owner even if the next close has the very same end time.
    # Do not invalidate an explicit live snapshot on every normal heartbeat.
    owner = db.execute("SELECT 1 FROM sqlite_master WHERE name='gold_recorder'").fetchone()
    cols = "r.owner" if owner else "NULL"
    join = "LEFT JOIN gold_recorder r ON s.id=r.session" if owner else ""
    return [tuple(row) for row in db.execute(
        f"SELECT s.id,s.start,s.ended,{cols} FROM gold_sessions s {join} ORDER BY s.start,s.id"
    )]


def _build(path, source, snapshot, jobs, manual, version):
    import session_performance
    import session_review

    if _versions(snapshot) != version:
        raise Superseded
    closed = {sid for sid, _, end, _ in version if end is not None}
    index = _jobs(path) / "performance.due"

    def check():
        if _versions(source) != version:
            raise Superseded

    def publish(dest, content):
        # No source transaction during build, fsync or file replacement.
        check()
        stage = dest.with_name(uuid4().hex + ".partial")
        try:
            atomic(stage, content)
            with transition(path):
                check()
                stage.replace(dest)
                if dest.parent.name == "reviews":
                    if dest.stem in closed:
                        ticket = _ticket(path, dest.stem)
                        if ticket.exists():
                            ticket.replace(index)
                else:
                    index.unlink(missing_ok=True)
        finally:
            stage.unlink(missing_ok=True)

    check()
    if manual:
        return session_review.write_review(snapshot, path.parent, jobs[0], save=publish)

    failures = []
    for sid in jobs:
        if sid not in closed:
            continue  # Unclosed or awaiting recorder checkpoint recovery.
        check()
        try:
            page = session_review.write_review(snapshot, path.parent, sid, save=publish,
                                               index=False, checkpoint=check)
            if page is None:
                raise ValueError("Missing session review")
            print(f"Saved {page}")
        except Superseded:
            raise
        except Exception:
            traceback.print_exc()
            failures.append(sid)
    if index.exists():
        check()
        print("Saved", session_performance.publish(snapshot, path.parent, save=publish, checkpoint=check))
    if failures:
        raise RuntimeError(f"Reviews still pending: {', '.join(failures)}")


def run(path, *, requested=None):
    """Automatic close drains all closed tickets. --review [ID] stays synchronous."""
    manual = requested is not None
    with _lock(path, "writer"):
        jobs = ([requested or None] if manual else
                [p.stem for p in sorted(_jobs(path).glob("*.pending"))])
        if not jobs and not (_jobs(path) / "performance.due").exists():
            return
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True,
                                     timeout=.12)) as source:
            if not source.execute("SELECT 1 FROM sqlite_master WHERE name='gold_sessions'").fetchone():
                if manual:
                    return None
                raise ValueError("No recorder sessions table")
            version = _versions(source)
            if not manual and (not version or version[-1][2] is None):
                raise Superseded
            # Allow long forward progress, retaining the short stall limit.
            with display_replay(), read_snapshot(path) as snapshot:
                return _build(path, source, snapshot, jobs, manual, version)


if __name__ == "__main__":
    print(datetime.now().astimezone().isoformat(), "Checking pending session reports")
    try:
        run(Path(sys.argv[1]))
    except Superseded:
        print("Recorder changed. Pending reports deferred until next close.")
