"""Small allowlist for live and historical Client.txt observations. No chat text."""
from datetime import datetime, timezone
import os
import re


PREFIX = rb"^(?:(\d{4}/\d\d/\d\d \d\d:\d\d:\d\d) (\d+) \w+ )?"
AREA = re.compile(
    PREFIX + rb'\[DEBUG Client (\d+)\] Generating level (\d+) area "([\w-]+)" with seed (\d+)\b'
)
LOGIN = re.compile(PREFIX + rb"\[INFO Client (\d+)\] Connected to [\w-]+\.login\.pathofexile2\.com\b")
SCENE = re.compile(PREFIX + rb"\[INFO Client (\d+)\] \[SCENE\] Set Source \[([^\]]+)\]")
MILESTONE = re.compile(
    PREFIX
    + rb"\[(?:INFO|DEBUG) Client (\d+)\] : (.+?) (?:\(([^()]+)\) is now level (\d{1,3})|has been slain)\.?\r?$"
)


def character():
    return os.environ.get("POM_CHARACTER") or "FlashBaggins"


def parse(line, watch, pid=None):
    """Level messages can be for someone else. Even a match is only point evidence."""
    if b"Generating level " in line:
        m = AREA.match(line)
        if not m or len(m[4]) > 3 or len(m[6]) > 20:
            return
        event = dict(
            kind="entry", area=m[5].decode("ascii"), level=int(m[4]), seed=m[6].decode("ascii")
        )
    elif b"Connected to " in line:
        m = LOGIN.match(line)
        if not m:
            return
        event = dict(kind="login")
    elif b"is now level " in line or b"has been slain" in line:
        m = MILESTONE.fullmatch(line)
        if not m or m[4] != watch.encode():
            return
        event = dict(kind="death", character=watch)
        if m[6]:
            if not 1 <= int(m[6]) <= 100:
                return
            event.update(kind="level", level=int(m[6]), role=m[5].decode("utf8", "replace"))
    else:
        return
    if pid and m[3] != str(pid).encode():
        return
    if m[1]:
        try:
            stamp = datetime.strptime(m[1].decode(), "%Y/%m/%d %H:%M:%S").astimezone(timezone.utc)
        except (ValueError, OSError, OverflowError):
            return
        event.update(utc=stamp.isoformat(), tick=m[2].decode(), pid=m[3].decode())
    return event


def recover(path, start, stop, watch):
    """Recover only dated observations in a closed session. Return no raw lines."""
    with path.open("rb") as stream:
        for line in stream:
            if not line.endswith(b"\n"):
                continue
            event = parse(line[:-1], watch)
            if (
                event
                and "utc" in event
                and start <= datetime.fromisoformat(event["utc"]).timestamp() < stop
            ):
                yield event
