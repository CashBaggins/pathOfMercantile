"""Ownership is proved by the supervisor, never guessed from a PID or a window."""
import json
import os
from pathlib import Path
import subprocess
import sys
from contextlib import closing
from dataclasses import dataclass
from uuid import uuid4

import win32api
import win32event
import winerror

import session

ROOT = session.ROOT
PILOT = "POM_INVENTORY_HINT_PILOT"
HIDDEN = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP


def interpreter(windowed=False):
    path = Path(sys.executable)
    return path.with_name("pythonw.exe" if windowed else "python.exe")


def load(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data), encoding="utf-8")
    temp.replace(path)


def environment(settings):
    env = dict(os.environ, PYTHONIOENCODING="utf-8:backslashreplace", PYTHONUNBUFFERED="1")
    if type(settings.get("pilot")) is bool:
        env[PILOT] = "1" if settings["pilot"] else "0"
    return env


def pilot_status(env):
    """Startup eligibility only. The recorder owns focus and panel verification."""
    if env.get(PILOT) == "0":
        return "Off"
    if env.get(PILOT, "1") != "1":
        return "Blocked · invalid override"
    if env.get("POM_CAPTURE_EVIDENCE") == "0":
        return "Blocked · evidence off"
    if env.get("POM_INVENTORY_PROBE") == "0":
        return "Blocked · probe off"
    return "Eligible"


def marker(token):
    return session.STOP + "-owner-" + token


def supervise(folder):
    """Separate console-less process. Even a launcher crash leaves this stack alive."""
    token = uuid4().hex
    with session.desktop_session() as stop, closing(
        win32event.CreateMutex(None, False, marker(token))
    ), closing(win32event.CreateEvent(None, True, False, marker(token) + "-attached")) as attached:
        save(folder / "owner.json", dict(token=token, pilot=pilot_status(os.environ)))
        session.track(stop, on_attach=lambda: win32event.SetEvent(attached))


def event(name, access=session.SYNCHRONIZE):
    try:
        return win32event.OpenEvent(access, False, name)
    except win32api.error as exc:
        if exc.winerror != winerror.ERROR_FILE_NOT_FOUND:
            raise
        return None


@dataclass(frozen=True)
class State:
    phase: str
    token: str = ""
    pilot: str = ""
    recorder: bool = False
    scanner: bool = False


def inspect(folder):
    gold, scanner = session.running(session.GOLD), session.running(session.ASCAN)
    # Pin STOP before reading proof. The proof only exists inside the claim,
    # vanishes on owner death and cannot carry across to a later CLI start.
    stop = event(session.STOP)
    if stop is None:
        return State("Separate" if gold or scanner else "Idle", recorder=gold, scanner=scanner)
    with closing(stop):
        info = load(folder / "owner.json")
        token = info.get("token")
        if isinstance(token, str) and token and session.running(marker(token)):
            attached = event(marker(token) + "-attached")
            if attached is not None:
                with closing(attached):
                    phase = "Finishing" if session.signaled(stop) else (
                        "Playing" if session.signaled(attached) else "Waiting")
                    pilot = info.get("pilot")
                    return State(phase, token, pilot if isinstance(pilot, str) else "", gold, scanner)
        return State("Separate", recorder=gold, scanner=scanner)


def stop_owned(token):
    """Use only the original event, including across a modal confirmation."""
    if not token:
        return False
    stop = event(session.STOP, 0x0002)
    if stop is None:
        return False
    with closing(stop):
        if not session.running(marker(token)):
            return False
        win32event.SetEvent(stop)
        return True


def launch(folder, settings):
    folder.mkdir(parents=True, exist_ok=True)
    # A new log per session. No pipe back to the UI and no console to close.
    from datetime import datetime
    log = folder / datetime.now().strftime("session-%Y%m%d-%H%M%S-%f.log")
    with log.open("xb") as out:
        return subprocess.Popen(
            [interpreter(), "-B", "-m", "launcher.lifecycle", folder],
            cwd=ROOT, env=environment(settings), creationflags=HIDDEN,
            stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)


if __name__ == "__main__":
    supervise(Path(sys.argv[1]))
