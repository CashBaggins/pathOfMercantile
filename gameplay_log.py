"""Small allowlist for live and historical Client.txt observations. No chat text."""
from datetime import datetime, timedelta, timezone
import os
import re
from typing import NamedTuple


PREFIX = rb"^(?:(\d{4}/\d\d/\d\d \d\d:\d\d:\d\d) (\d+) \w+ )?"
AREA = re.compile(
    PREFIX + rb'\[DEBUG Client (\d+)\] Generating level (\d+) area "([\w-]+)" with seed (\d+)\b'
)
INSTANCE = re.compile(PREFIX + rb"\[DEBUG Client (\d+)\] Client-Safe Instance ID = ([1-9]\d{0,9})\r?")
LOGIN = re.compile(PREFIX + rb"\[INFO Client (\d+)\] Connected to [\w-]+\.login\.pathofexile2\.com\b")
SCENE = re.compile(PREFIX + rb"\[INFO Client (\d+)\] \[SCENE\] Set Source \[([^\]]+)\]")
MILESTONE = re.compile(
    PREFIX
    + rb"\[(?:INFO|DEBUG) Client (\d+)\] : (.+?) (?:\(([^()]+)\) is now level (\d{1,3})|has been slain)\.?\r?$"
)


DEFAULT_CHARACTER = "FlashBaggins"


def character():
    return os.environ.get("POM_CHARACTER") or DEFAULT_CHARACTER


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


class InstanceHint(NamedTuple):
    key: tuple[bytes, bytes, bytes]
    value: str | None
    line: bytes


def _same_generation(hint, entry):
    """Check clocks only after physical adjacency has been established."""
    stamp, tick, pid = hint.key
    when, now, process = entry.group(1, 2, 3)
    if pid != process or not when or max(len(tick), len(now)) > 20:
        return False
    # The client's coarse millisecond counter advances in 15/16 ms steps.
    # Two consecutive writes can straddle one step or a printed second.
    if int(now) - int(tick) not in (0, 15, 16):
        return False
    if stamp == when:
        return True
    try:
        fmt = "%Y/%m/%d %H:%M:%S"
        return (datetime.strptime(when.decode(), fmt) -
                datetime.strptime(stamp.decode(), fmt)) == timedelta(seconds=1)
    except ValueError:
        return False


def parse_next(line, watch, pid=None, previous=None):
    """Consume one complete line. A client ID only describes an adjacent generation."""
    if b"Client-Safe Instance ID" in line and len(line) <= 256:
        m = INSTANCE.fullmatch(line)
        if m and m[1] and (not pid or m[3] == str(pid).encode()):
            key = m.group(1, 2, 3)  # local second, process tick, PID
            value = m[4].decode()
            if previous and previous.key[2] == m[3] and previous.value != value:
                value = None  # conflicting hints for this generation
            return None, InstanceHint(key, value, line)
    event = parse(line, watch, pid)
    if previous and previous.value and event and event["kind"] == "entry":
        if _same_generation(previous, AREA.match(line)):
            event["client_instance_id"] = previous.value
    return event, None


def recover(path, start, stop, watch):
    """Recover only dated observations in a closed session. Return no raw lines."""
    with path.open("rb") as stream:
        hint = None
        for line in stream:
            if not line.endswith(b"\n"):
                continue
            event, hint = parse_next(line[:-1], watch, previous=hint)
            if (
                event
                and "utc" in event
                and start <= datetime.fromisoformat(event["utc"]).timestamp() < stop
            ):
                yield event
