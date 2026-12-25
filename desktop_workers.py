"""Combined desktop children and explicit, per-exit recovery requests.

Only the original supervisor can start a replacement. The volatile status
mapping carries no balances, file paths, environment or arbitrary commands.
"""
from contextlib import closing
import json
import mmap
import os
import subprocess
import sys
from uuid import uuid4

import win32api
import win32event

import session


LABELS = {"gold": "Gold recorder", "ascan": "Desktop ascan", "display": "Gameplay display"}
SIZE = 4096
RECEIPT = "POM_RECORDER_RECEIPT"


def mutex(role):
    return {"gold": session.GOLD, "ascan": session.ASCAN, "display": session.DISPLAY}[role]


def receipt(session_id):
    """Only called after the recorder has claimed its mutex and opened its session."""
    name = os.environ.get(RECEIPT)
    if name:
        with mmap.mmap(-1, 128, tagname=name) as buf:
            buf[:] = session_id.encode("ascii").ljust(128, b"\0")


def _mapping():
    return mmap.mmap(-1, SIZE, tagname=session.STOP + "-components")


def report():
    """Only departures and separate replacements. No periodic file reads."""
    try:
        with _mapping() as buf:
            raw = buf[:]
            if not raw.startswith(b"{") or raw != buf[:]:
                return {}
        entries = json.loads(raw.rstrip(b"\0"))
        return {name: row for name, row in entries.items()
                if name in LABELS and isinstance(row, dict) and "id" in row and "reason" in row}
    except (OSError, ValueError, AttributeError, win32api.error):
        return {}


def issues():
    return {name: row for name, row in report().items() if not row.get("separate")}


def request(role, ticket):
    """A stale dialog cannot signal another run or a subsequent failure."""
    row = issues().get(role, {})
    if not ticket or row.get("ticket") != ticket or ticket != session.STOP + "-recover-" + row["id"]:
        return False
    try:
        with (closing(win32event.OpenEvent(session.SYNCHRONIZE, False, session.STOP)) as stop,
              closing(win32event.OpenEvent(0x0002, False, ticket)) as event):
            if session.signaled(stop) or session.running(mutex(role)):
                return False
            win32event.SetEvent(event)
            return True
    except win32api.error:
        return False


class Workers:
    def __init__(self, game, stop, resume_id):
        self.game, self.stop = game, stop
        self.env = dict(os.environ, POM_DESKTOP_GAME=str(game.pid), PYTHONUNBUFFERED="1")
        self.resume_id = resume_id
        self.claimed = False
        self.children = {}
        self.exits = {}
        self.requests = {}
        self.channel = self.confirmed = None
        try:
            self.channel = _mapping()
            self.channel[:] = bytes(SIZE)
            self.key = session.STOP + "-receipt-" + uuid4().hex
            self.confirmed = mmap.mmap(-1, 128, tagname=self.key)
        except OSError as exc:
            print(f"Component status unavailable. {exc}", flush=True)

    def stopping(self):
        return session.signaled(self.stop) or self.game.ended()

    def publish(self):
        if self.channel is not None:
            try:
                self.channel[:] = json.dumps(self.exits).encode("ascii").ljust(SIZE, b"\0")
            except (OSError, ValueError) as exc:
                print(f"Component status not published. {exc}", flush=True)

    def start(self, name, *, recovery=False):
        env = self.env.copy()
        if name == "gold":
            args = ["campaign_gold.py", "--watch", "--no-overlay"]
            if self.confirmed is not None:
                env[RECEIPT] = self.key
            if self.resume_id is not None:
                args.extend(["--resume-session", self.resume_id])
                if recovery and self.claimed:
                    args.append("--recover-interrupted")
        elif name == "display":
            # The display outlives recorder reloads but never its supervisor.
            args = ["gold_monitor.py", "--owner", str(os.getpid())]
        else:
            args = ["ascan.py", "--live"]
        try:
            self.children[name] = subprocess.Popen(
                [sys.executable, "-B", *args], cwd=session.ROOT, env=env,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        except OSError as exc:
            print(f"Could not start {LABELS[name]}. {exc}", flush=True)
            self.exited(name, None)

    def exited(self, name, code, *, external=False):
        if name == "gold" and self.confirmed is not None:
            value = self.confirmed[:].rstrip(b"\0").decode("ascii", errors="ignore")
            if value:
                self.resume_id = value
                self.claimed = True
        reason = "Launch failed" if code is None else "Stopped" if code == 0 else f"Exit {code}"
        event = dict(reason=reason, failed=code != 0, id=uuid4().hex)
        if name == "gold" and code is None and not external and not self.resume_id:
            event["initial"] = True
        if external:
            # The separate lock disappeared. We have no exit code.
            event.update(reason="Unavailable", failed=False, unknown=True)
        self.exits[name] = event
        # Never create a fresh session after a child ran without confirming its ID.
        can_restore = name != "gold" or self.claimed or (code is None and not external)
        if can_restore and self.channel is not None:
            ticket = session.STOP + "-recover-" + event["id"]
            try:
                self.requests[name] = win32event.CreateEvent(None, True, False, ticket)
                event["ticket"] = ticket
            except win32api.error:
                pass
        self.publish()
        action = (f"Pause play, then use python session.py recover {name}."
                  if event.get("ticket") else "Check the session log before recovery.")
        print(f"{LABELS[name]}: {event['reason']}. Other components continue. {action}", flush=True)

    def poll(self):
        for name, child in list(self.children.items()):
            code = child.poll()
            if code is not None:
                del self.children[name]
                self.exited(name, code)
        # Only check missing roles. A separately started replacement retains
        # its own lifetime and invalidates any outstanding recovery prompt.
        for name, row in list(self.exits.items()):
            try:
                busy = session.running(mutex(name))
            except win32api.error:
                continue
            if row.get("separate"):
                if not busy:
                    self.exited(name, None, external=True)
                continue
            if busy:
                if name in self.requests:
                    self.requests.pop(name).Close()
                self.exits[name] = dict(separate=True, reason="Separate", id=uuid4().hex)
                self.publish()
                continue
            if name not in self.requests or not session.signaled(self.requests[name]):
                continue
            self.requests.pop(name).Close()
            self.exits.pop(name)
            self.publish()
            if self.stopping():
                return
            print(f"Manual recovery requested for {LABELS[name]}.", flush=True)
            self.start(name, recovery=True)

    def close(self):
        for handle in self.requests.values():
            handle.Close()
        self.exits.clear()
        self.publish()
        for buf in (self.channel, self.confirmed):
            if buf is not None:
                buf.close()
        for name, child in self.children.items():
            code = child.wait()
            if code:
                print(f"{LABELS[name]} exited with code {code} during shutdown. Check the log.", flush=True)
