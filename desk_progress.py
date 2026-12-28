"""Local user bookmarks for one quoted execution. Never journal or wallet inputs."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from uuid import uuid4

import desk_observer
import scan_planner
from execution_evidence import key, elapsed


def history(profile):
    """One directory per marked quote. Enumerate only on a request to reopen."""
    root = profile / "live" / "step-marks"
    return sorted(root.glob("*/00000001.json"), key=lambda p: p.parent.stat().st_mtime_ns, reverse=True)


def reopen(profile, path):
    """Read the normal local plan archive, never put old terms into the live desk."""
    first = json.loads(path.read_bytes())
    file = scan_planner.path(profile, first["session"], first["scan_id"])
    quote = json.loads(file.with_suffix(".result.json").read_bytes())
    attempt = desk_observer.attempt(profile, quote)
    if (not attempt or attempt != first["attempt_id"] or quote["plan"]["mode"] != "refresh"
            or key("single-plan/v1", attempt, quote["best_loop"]["orders"]) != path.parent.name):
        raise ValueError("Different archived plan")
    return attempt, quote


class Marks:
    def __init__(self):
        self.writer = None
        self.pending = []
        self.failures = {}
        self.legs = []
        self.identity = None
        self.folder = None
        self.error = ""
        self.active = {}
        self.count = 0
        self.revision = None

    def bind(self, profile, attempt, record):
        """Use the same immutable single-plan / leg IDs as execution_routes."""
        orders = record["best_loop"]["orders"]
        plan = key("single-plan/v1", attempt, orders)
        identity = dict(version=1, source="user_mark", session=record.get("session"),
                        gameplay=(record.get("gold_read") or {}).get("session"),
                        scan_id=record.get("scan_id"), alert=record.get("timestamp"),
                        attempt_id=attempt, plan_id=plan)
        folder = profile / "live" / "step-marks" / plan if profile and attempt else None
        if self.identity != identity or self.folder != folder:
            self.folder, self.identity, self.count = folder, identity, len(orders)
            self.legs = [[o["give"], o["take"]] for o in orders]
            if folder in self.failures and not self.saving:
                self._failed(self.failures.pop(folder))
            else:
                self._read()
                # Reopening the same plan before a slow local save has caught up.
                if self.revision is not None:
                    for path, event, _ in self.pending:
                        if path.parent == folder and int(path.stem) == self.revision+1:
                            if event["action"] != self._operation(event["step"] - 1):
                                break  # A second desk published a different revision. Wait for the write result.
                            self._apply(event)
            return True
        return False

    @property
    def next_step(self):
        return next((i for i in range(self.count) if i not in self.active), None)

    def _read(self):
        self.active, self.revision, self.error = {}, 0, ""
        if not self.folder:
            return
        try:
            for f in sorted(self.folder.glob("*.json")):
                event = json.loads(f.read_text(encoding="utf8"))
                i = event["step"] - 1
                if (f.stem != f"{self.revision+1:08d}" or type(i) is not int or not 0 <= i < self.count
                        or not all(event[k] == v for k, v in self.identity.items())
                        or event["leg_id"] != key(self.identity["plan_id"], "leg", i)
                        or event["planned_pair"] != self.legs[i]
                        or event["action"] != self._operation(i) or not event["id"]
                        or event.get("undoes") != self.active.get(i, {}).get("id")
                        or datetime.fromisoformat(event["at"]).utcoffset() is None):
                    raise ValueError("Inconsistent user marks")
                if event["action"] == "done" and self.active:
                    previous = next(reversed(self.active.values()))
                    seconds = elapsed(previous["at"], event["at"])
                    if (event.get("previous_mark") != previous["id"]
                            or event.get("elapsed_seconds") != (seconds if seconds >= 0 else None)):
                        raise ValueError("Inconsistent user interval")
                elif "elapsed_seconds" in event or "previous_mark" in event:
                    raise ValueError("No previous mark")
                self._apply(event)
        except (OSError, AttributeError, ValueError, TypeError, KeyError, OverflowError):
            self.error = "Mark history incomplete. Check saved progress before continuing."
            self.revision = None

    def _apply(self, event):
        i = event["step"] - 1
        if event["action"] == "done":
            self.active[i] = event
        else:
            del self.active[i]
        self.revision += 1

    def _operation(self, i):
        return "undo" if i in self.active else "done"

    def target(self, i):
        if self.folder and self.revision is not None and type(i) is int and 0 <= i < self.count:
            return ("mark", self.identity["plan_id"], i, self._operation(i), self.revision)

    def save(self, target, at):
        if len(target) != 5:
            return False
        i = target[2]
        if target != self.target(i):
            return False
        event = dict(self.identity, id=uuid4().hex, at=at.astimezone(timezone.utc).isoformat(),
                     action=self._operation(i), planned_pair=self.legs[i], step=i+1, leg_id=key(self.identity["plan_id"], "leg", i))
        if i in self.active:
            event["undoes"] = self.active[i]["id"]
        elif self.active:
            # Time between user actions includes waits and relists. Never infer fills.
            previous = next(reversed(self.active.values()))
            event["previous_mark"] = previous["id"]
            seconds = elapsed(previous["at"], event["at"])
            event["elapsed_seconds"] = seconds if seconds >= 0 else None
        path = self.folder / f"{self.revision+1:08d}.json"
        tmp = path.with_suffix("." + event["id"] + ".tmp")
        if self.writer:
            # Only explicit clicks can queue. One worker keeps disk ordering and drains on normal exit.
            prior = next((future for file, _, future in reversed(self.pending)
                          if file.parent == self.folder), None)
            future = self.writer.submit(_publish, path, tmp, event, prior)
            self.pending.append((path, event, future))
        else:
            try:
                _publish(path, tmp, event)
            except OSError as exc:
                self._failed(isinstance(exc, FileExistsError))
                return False
        self.error = ""
        self._apply(event)
        return True

    def _failed(self, conflict):
        self._read()
        if not self.error:
            self.error = ("Progress changed. Check the current marks." if conflict
                          else "Mark not saved. Check local storage and try again.")

    def start(self):
        self.writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="Desk marks")

    def close(self):
        if self.writer:
            self.writer.shutdown(wait=False)

    @property
    def saving(self):
        return any(path.parent == self.folder for path, _, _ in self.pending)

    def collect(self):
        """Only Tk applies completions. A failure invalidates dependent unsaved marks."""
        if not self.pending or not self.pending[0][2].done():
            return False
        while self.pending and self.pending[0][2].done():
            path, _, future = self.pending.pop(0)
            if exc := future.exception():
                self.failures[path.parent] = isinstance(exc, FileExistsError)
        if self.folder in self.failures and not self.saving:
            self._failed(self.failures.pop(self.folder))
        return True


def _publish(path, tmp, event, prior=None):
    if prior:
        prior.result()  # An earlier failed mark cannot leave a hole in the sequence.
    try:
        if path.stem == "00000001":
            path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(event), encoding="utf8")
        os.link(tmp, path)  # Atomic create-only. Another desk cannot replace a mark.
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
