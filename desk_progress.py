"""User-reported completion of a quoted execution. No fill, cash or settlement claims."""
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


def completion(profile, record):
    """Read only durable progress for this exact focused quote. None is not an Undo."""
    try:
        if (record["plan"]["mode"] != "refresh" or not record["best_loop"]["orders"]
                or record.get("problem") or record.get("modeled_only") or record.get("comparison_only")):
            return None
        attempt = desk_observer.attempt(profile, record)
        if not attempt:
            return None
        marks = Marks()
        marks.bind(profile, attempt, record)
        if not marks.revision:
            return None
        final = marks.completed
        return dict(marks.identity, revision=marks.revision, steps=list(marks.active.values()),
                    complete=bool(final), via=("finish" if marks.finish else "all_steps") if final else None,
                    at=final and final["at"], id=final and final["id"])
    except (OSError, AttributeError, ValueError, TypeError, KeyError, IndexError, OverflowError):
        return None


class Marks:
    def __init__(self):
        self.writer = None
        self.pending = []
        self.failures = {}
        self.legs = []
        self.report = None
        self.identity = None
        self.folder = None
        self.error = ""
        self.active = {}
        self.finish = None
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
                            if event["action"] != self._operation(event["step"] - 1 if "step" in event else None):
                                break  # A second desk published a different revision. Wait for the write result.
                            self._apply(event)
            return True
        return False

    @property
    def completed(self):
        if not self.revision:
            return None
        if self.finish:
            return self.finish
        if self.count and len(self.active) == self.count:
            return next(reversed(self.active.values()))

    def receive(self, state):
        """A later correction can remove facts. A missing file cannot."""
        prior = self.report
        if (prior and prior["attempt_id"] == state["attempt_id"]
                and not {r["id"] for r in prior.get("reports", ())} <=
                {r["id"] for r in state.get("reports", ())}):
            return
        self.report = state
        if (self.folder and self.identity["plan_id"] == state.get("plan_id")
                and not self.saving and state["revision"] > (self.revision or 0)):
            self._read()  # Another view corrected a mark on this open plan.

    @property
    def facts(self):
        r = self.report
        if (r and self.identity and r["attempt_id"] == self.identity["attempt_id"]
                and r.get("plan_id") in (None, self.identity["plan_id"])):
            return r.get("facts", ())
        return ()

    @property
    def reported_steps(self):
        return {f["step"] - 1 for f in self.facts if f["field"] == "completed"
                and f.get("value") is True and f.get("step")}

    @property
    def confirmed(self):
        # Apply local clicks immediately. An older background snapshot cannot undo them.
        whole = any(f["field"] == "completed" and f.get("value") is True
                    and not f.get("step") for f in self.facts)
        return bool(self.completed or whole or self.count and not self.error
                    and len(self.active.keys() | self.reported_steps) == self.count)

    @property
    def next_step(self):
        if self.confirmed:
            return None
        return next((i for i in range(self.count) if i not in self.active and i not in self.reported_steps), None)

    def _read(self):
        self.active, self.finish, self.revision, self.error = {}, None, 0, ""
        seen = set()
        if not self.folder:
            return
        try:
            for f in sorted(self.folder.glob("*.json")):
                event = json.loads(f.read_text(encoding="utf8"))
                if (f.stem != f"{self.revision+1:08d}" or not all(event[k] == v for k, v in self.identity.items())
                        or not isinstance(event["id"], str) or not event["id"] or event["id"] in seen
                        or datetime.fromisoformat(event["at"]).utcoffset() is None):
                    raise ValueError("Inconsistent user marks")
                seen.add(event["id"])
                if event["action"] in ("finish", "undo_finish"):
                    if (any(k in event for k in ("step", "leg_id", "planned_pair"))
                            or event["action"] != self._operation(None)
                            or event.get("undoes") != (self.finish or {}).get("id")):
                        raise ValueError("Inconsistent completion")
                else:
                    i = event["step"] - 1
                    if (type(event["step"]) is not int or not 0 <= i < self.count
                            or event["leg_id"] != key(self.identity["plan_id"], "leg", i)
                            or event["planned_pair"] != self.legs[i] or event["action"] != self._operation(i)
                            or event.get("undoes") != self.active.get(i, {}).get("id")):
                        raise ValueError("Inconsistent step")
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
        if event["action"] == "finish":
            self.finish = event
        elif event["action"] == "undo_finish":
            self.finish = None
        elif event["action"] == "done":
            self.active[event["step"] - 1] = event
        else:
            del self.active[event["step"] - 1]
        self.revision += 1

    def _operation(self, i):
        if i is None:
            return "undo_finish" if self.finish else None if self.completed else "finish"
        return "undo" if i in self.active else "done"

    def target(self, i):
        if ((i is None and self.confirmed and not self.finish)
                or (type(i) is int and i in self.reported_steps and i not in self.active)):
            return None
        if (self.folder and self.count and self.revision is not None
                and (i is None or type(i) is int and 0 <= i < self.count)):
            action = self._operation(i)
            if action:
                return ("mark", self.identity["plan_id"], i, action, self.revision)

    def save(self, target, at):
        if not target or len(target) != 5:
            return False
        i = target[2]
        if target != self.target(i):
            return False
        event = dict(self.identity, id=uuid4().hex, at=at.astimezone(timezone.utc).isoformat(),
                     action=self._operation(i))
        if i is None:
            if self.finish:
                event["undoes"] = self.finish["id"]
        else:
            event.update(planned_pair=self.legs[i], step=i+1, leg_id=key(self.identity["plan_id"], "leg", i))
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
