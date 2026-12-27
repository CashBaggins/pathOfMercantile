"""Read-only health contract for the combined parent. Never a source of financial evidence."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sqlite3

from execution_evidence import elapsed, utc


@contextmanager
def owner(root):
    """Lease only a dedicated local sidecar. OS releases the lock on process death."""
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / "owner.sqlite3", timeout=0)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        yield


def heartbeat(now, started, state):
    return dict(v=1, pid=os.getpid(), at=now, started=started, state=state, stopped=state == "stopped")


def recorder(profile, now):
    """A transition report, NOT a heartbeat. No reading of the recorder's outbox."""
    path = Path(profile) / "observations.sqlite3.health.json"
    try:
        f = json.loads(path.read_text(encoding="utf-8-sig"))
        at = f["at"]
        if (
            f["v"] != 1
            or not isinstance(at, (int, float))
            or not math.isfinite(at)
            or at <= 0
            or at > datetime.fromisoformat(utc(now)).timestamp() + 5
            or not isinstance(f["state"], str)
            or (f["state"] != "starting" and not isinstance(f.get("session"), str))
        ):
            raise ValueError("bad producer transition")
        return {
            k: f.get(k)
            for k in ("state", "session", "at", "queued", "dropped", "persisted", "blocked_since")
        }
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError):
        return {"state": "unreadable"}


def read_health(profile, *, now=None, session=None):
    """Separate parent-owned worker liveness, consumer progress and producer identity."""
    from execution_shadow import folder

    now = utc(now or datetime.now(timezone.utc).isoformat())
    try:
        info = json.loads((folder(profile) / "health.json").read_text(encoding="utf-8-sig"))
        age = elapsed(utc(info["at"]), now)
        if info.get("stopped"):
            state = "stopped"
        elif info.get("v") != 1 or info.get("state") not in (
            "starting",
            "active",
            "degraded",
            "retrying",
            "draining",
        ):
            state = "unknown"
        elif not -5 <= age <= 30:
            state = "stale"
        else:
            state = info["state"]
        observer = info.get("observer") or {}
        transition = info.get("recorder") or {}
        return dict(
            state=state,
            age=age,
            observer_matches=(observer.get("session") == session if session else None),
            recorder_matches=(transition.get("session") == session if session else None),
            report=info,
        )
    except FileNotFoundError:
        return dict(state="absent")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return dict(state="unreadable")
