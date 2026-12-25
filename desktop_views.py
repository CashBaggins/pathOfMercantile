"""Optional Windows status and show-window requests. No trading or session commands."""
from contextlib import closing
import json
import mmap
import time
from uuid import uuid4

import win32event

VIEWS = ("desk", "wallet", "trades")
SIZE = 4096
PREFIX = r"Local\MercantileView-"


def mapping(league):
    return mmap.mmap(-1, SIZE, tagname=rf"Local\MercantileViews-{league}")


def read(league):
    with closing(mapping(league)) as buf:
        data = buf[:]
        if not data.startswith(b"{") or data != buf[:]:
            return {}
    try:
        value = json.loads(data.rstrip(b"\0"))
        if (isinstance(value, dict) and 0 <= time.monotonic() - value["at"] <= 5
                and isinstance(value.get("key"), str) and value["key"].startswith(PREFIX)
                and type(value.get("capture")) is bool
                and all(isinstance(value.get(field), str) for field in ("progress", "block"))):
            return value
    except (KeyError, ValueError, TypeError):
        pass
    return {}


def show(status, view):
    if (view not in VIEWS or not status or status["capture"]
            or not 0 <= time.monotonic() - status["at"] <= 5):
        return False
    with closing(win32event.OpenEvent(2, False, status["key"] + view)) as event:
        win32event.SetEvent(event)
    return True


class DeskViews:
    def __init__(self, league, wallet):
        self.wallet = wallet
        self.key = PREFIX + uuid4().hex
        self.buffer = mapping(league)
        self.events = {name: win32event.CreateEvent(None, False, False, self.key + name)
                       for name in VIEWS}

    def update(self, overlay):
        desk = overlay.desk
        capture = overlay.scan_process is not None
        status = dict(key=self.key, at=time.monotonic(), capture=capture,
                      progress=desk.progress[:160], block=desk.block[:160],
                      editing=bool(overlay.editor or desk.edit is not None),
                      pending=bool(desk.attempt_key or desk.posting or desk.awaiting_choice),
                      audit=bool(self.wallet.sync and self.wallet.sync.pending))
        self.buffer[:] = json.dumps(status).encode("ascii").ljust(SIZE, b"\0")
        for name, event in self.events.items():
            if win32event.WaitForSingleObject(event, 0) != 0 or capture:
                continue
            if name == "trades":
                overlay.open_trades()
            else:
                window = self.wallet if name == "wallet" else overlay
                if window is self.wallet:
                    window.visible = True
                window.deiconify()
                window.lift()
