"""Launch the two desktop overlays for one Path of Exile 2 process."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from functools import lru_cache

import win32api
import win32event
import win32gui
import win32process
import winerror

ROOT = Path(__file__).resolve().parent
GOLD = r"Local\PathOfMercantileWallet"
ASCAN = r"Local\PathOfMercantileAscan"
STOP = r"Local\PathOfMercantileDesktopStop"
SYNCHRONIZE = 0x100000


def signaled(handle):
    return win32event.WaitForSingleObject(handle, 0) == win32event.WAIT_OBJECT_0


def running(name):
    try:
        handle = win32event.OpenMutex(SYNCHRONIZE, False, name)
    except win32api.error as error:
        if error.winerror == winerror.ERROR_FILE_NOT_FOUND:
            return False
        raise
    handle.Close()
    return True


@contextmanager
def scanner_lock():
    with closing(win32event.CreateMutex(None, False, ASCAN)):
        if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
            raise ValueError("Desktop ascan is already running.")
        yield


class Game:
    """Pin the first game process. Loss of focus or a recreated window is harmless."""
    def __init__(self):
        self.handle = None
        self.pid = None

    def attach(self):
        if self.handle is None:
            try:
                hwnd = win32gui.FindWindow(None, "Path of Exile 2")
                if not hwnd:
                    return False
                pid = win32process.GetWindowThreadProcessId(hwnd)[1]
                self.handle = win32api.OpenProcess(SYNCHRONIZE, False, pid)
                self.pid = pid
            except win32api.error as error:
                if error.winerror not in (winerror.ERROR_INVALID_WINDOW_HANDLE, winerror.ERROR_INVALID_PARAMETER):
                    raise
                return False
        return True

    def ended(self):
        return self.attach() and signaled(self.handle)


def desktop_stop():
    """Only children launched together participate in this stop event."""
    if os.environ.get("POM_DESKTOP_GAME"):
        return win32event.OpenEvent(SYNCHRONIZE, False, STOP)
    return None


@lru_cache(maxsize=1)
def scan_stop():
    """A private, manual-reset event shared by just one ascan process tree."""
    name = os.environ.get("POM_ASCAN_STOP")
    if name:
        return win32event.OpenEvent(SYNCHRONIZE, False, name)
    return None


def scan_stopping():
    event = scan_stop()
    return event is not None and signaled(event)


def wait_or_stop(seconds):
    event = scan_stop()
    if event is None:
        time.sleep(seconds)
        return False
    return win32event.WaitForSingleObject(event, int(seconds * 1000)) == win32event.WAIT_OBJECT_0


def start_shadow():
    """Keep the private reader independent from either child and its restart cycle."""
    try:
        from ascan_settings import PROFILE
        from execution_shadow import Supervisor
        return Supervisor(PROFILE)
    except Exception as error:
        print(f"Execution shadow unavailable. {error}", flush=True)


def start_pair(game, stop, resume_id=None):
    env = dict(os.environ, POM_DESKTOP_GAME=str(game.pid), PYTHONUNBUFFERED="1")
    children = {}
    shadow = None
    try:
        for name, script, flag in (("Gold", "campaign_gold.py", "--watch"),
                                   ("ascan", "ascan.py", "--live")):
            if game.ended() or signaled(stop):
                return
            command = [sys.executable, "-B", script, flag]
            if name == "Gold" and resume_id is not None:
                command.extend(["--resume-session", resume_id])
            children[name] = subprocess.Popen(
                command, cwd=ROOT, env=env,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        shadow = start_shadow()
        print(f"Tracking PoE 2 process {game.pid}. Exit the game or press Ctrl+C here to finish.", flush=True)
        while children and not game.ended() and not signaled(stop):
            for name, child in list(children.items()):
                code = child.poll()
                if code is not None:
                    del children[name]
                    print(f"{name} exited with code {code}.", flush=True)
                    if name == "Gold":
                        return
                    print("Gold tracking continues. You can restart ascan separately with python ascan.py --live.",
                          flush=True)
            time.sleep(0.25)
    except KeyboardInterrupt:
        pass
    finally:
        # Each owner closes its own widgets and flushes its own records.
        win32event.SetEvent(stop)
        for child in children.values():
            child.wait()
        if shadow is not None:
            shadow.close()
        print("Desktop session ended.", flush=True)


@contextmanager
def desktop_session():
    """Claim the combined session before advertising ownership to any caller."""
    with closing(win32event.CreateEvent(None, True, False, STOP)) as stop:
        if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS or running(GOLD) or running(ASCAN):
            raise SystemExit("A desktop tracker is already running. Check python session.py status.")
        yield stop


def track(stop, resume_id=None, on_attach=None):
    game = Game()
    if resume_id is not None:
        if not game.attach():
            raise SystemExit("Resuming a session requires the game to be running.")
        return start_pair(game, stop, resume_id)
    print("Waiting for Path of Exile 2. Open the game when ready.", flush=True)
    while not signaled(stop):
        if game.attach():
            if on_attach:
                on_attach()
            return start_pair(game, stop)
        time.sleep(0.5)


def start(resume_id=None):
    with desktop_session() as stop:
        return track(stop, resume_id)


def request_stop():
    try:
        stop = win32event.OpenEvent(0x0002, False, STOP)
    except win32api.error as error:
        if error.winerror == winerror.ERROR_FILE_NOT_FOUND:
            return print("No combined desktop session is running.")
        raise
    with closing(stop):
        win32event.SetEvent(stop)
    print("Requested desktop session shutdown.")


def status():
    try:
        stop = win32event.OpenEvent(SYNCHRONIZE, False, STOP)
    except win32api.error as error:
        if error.winerror != winerror.ERROR_FILE_NOT_FOUND:
            raise
        print("Combined launcher inactive")
    else:
        with closing(stop):
            print("Combined launcher stopping" if signaled(stop) else "Combined launcher active")
    for name, mutex in (("Gold recorder", GOLD), ("Desktop ascan", ASCAN)):
        print(name, "running" if running(mutex) else "stopped")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "stop", "status"), default="start", nargs="?")
    parser.add_argument("--resume-session", metavar="ID",
                        help="Continue the latest stopped session during a desktop tracker reload")
    args = parser.parse_args()
    action = args.action
    if args.resume_session is not None and action != "start":
        parser.error("--resume-session requires start")
    if action == "stop":
        request_stop()
    elif action == "status":
        status()
    else:
        try:
            start(args.resume_session)
        except KeyboardInterrupt:
            pass
