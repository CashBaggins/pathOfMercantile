"""Private, local character evidence. No game input, screen reader or network client."""
from contextlib import closing
from datetime import datetime, timezone
import json
import logging
import os
import re
import sqlite3
from threading import Event, Thread
from uuid import uuid4

from archive_wire import digest, encode, now
import gameplay_log

BATCH = 65536
LINE = 4096
FORMAT = 1
APP = 0x50434831
PASSIVE = re.compile(
    rb"^(\d{4}/\d\d/\d\d \d\d:\d\d:\d\d) (\d{1,20}) \w+ \[INFO Client (\d{1,12})\] "
    rb"Successfully (un)?allocated passive skill id: ([\w.-]{1,160})(?:, name: ([^\r\n]{0,512}))?$"
)
LOG = logging.getLogger(__name__)


def journal(profile):
    return profile / "live" / "character" / "history.sqlite3"


def initialize(db, league, stream=None):
    """One recorder per local profile. This store is separate from gameplay locks."""
    app = db.execute("PRAGMA application_id").fetchone()[0]
    if app == APP:
        stored = origin(db, league)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        return stored
    if app or db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
        raise ValueError("Wrong character database")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.executescript(
        f"""
        BEGIN IMMEDIATE;
        PRAGMA application_id={APP};
        CREATE TABLE IF NOT EXISTS origin (
          id INTEGER PRIMARY KEY CHECK(id=1), league TEXT, stream TEXT, version INTEGER);
        CREATE TABLE IF NOT EXISTS journal (
          seq INTEGER PRIMARY KEY, identity TEXT NOT NULL UNIQUE, body BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS cursor (id INTEGER PRIMARY KEY CHECK(id=1), body BLOB);
    """
    )
    with db:
        db.execute(
            "INSERT OR IGNORE INTO origin VALUES(1,?,?,?)",
            (league, stream or uuid4().hex, FORMAT),
        )
    return origin(db, league)


def origin(db, league):
    if db.execute("PRAGMA application_id").fetchone()[0] != APP:
        raise ValueError("Expected character history")
    name, stream, version = db.execute(
        "SELECT league,stream,version FROM origin"
    ).fetchone()
    if name != league or version != FORMAT or not re.fullmatch("[a-f0-9]{32}", stream):
        raise ValueError("Unrecognized character stream")
    return stream


def _put(db, identity, event):
    return db.execute(
        "INSERT INTO journal(identity,body) VALUES(?,?) ON CONFLICT(identity) DO NOTHING",
        (identity, encode(event)),
    ).rowcount


def _stamp(stamp):
    parsed = datetime.fromisoformat(stamp)
    if parsed.tzinfo is None:
        raise ValueError("Expected a timestamp with offset")
    return parsed.astimezone(timezone.utc).isoformat()


def confirm_node(db, *, character, scope, node, allocated, observed, evidence_id):
    """For a separately witnessed single-node state. No log reader calls this.
    Corrections need their own evidence ID. Never infer absent siblings.
    """
    if not all(
        isinstance(x, str) and x.strip() and len(x) <= 160
        for x in (character, scope, node, evidence_id)
    ) or not isinstance(allocated, bool):
        raise ValueError("Incomplete allocation witness")
    state = dict(
        kind="witness",
        character=character,
        scope=scope,
        node=node,
        allocated=allocated,
        utc=_stamp(observed),
        evidence_id=evidence_id,
    )
    key = "w:" + digest(encode([evidence_id, character, scope, node]))
    with db:
        before = db.execute(
            "SELECT body FROM journal WHERE identity=?", (key,)
        ).fetchone()
        if before:
            if json.loads(before[0])["state"] != state:
                raise ValueError("Conflicting witness, supply a new revision ID")
            return False
        return bool(_put(db, key, dict(state=state, recorded=now().isoformat())))


def revisions(db, *, known_through=None, as_of=None):
    """Yield in receipt order. Do not treat a late receipt as the latest event."""
    end = _stamp(as_of) if as_of is not None else None
    for seq, key, body in db.execute(
        "SELECT seq,identity,body FROM journal WHERE seq<=? ORDER BY seq",
        (known_through if known_through is not None else 2**63 - 1,),
    ):
        r = json.loads(body)
        if end is None or (r["state"].get("utc") and r["state"]["utc"] <= end):
            yield dict(seq=seq, key=key, **r)


def reconstruct(db, character, **cut):
    """Last witnessed values, not a claim of uninterrupted coverage or a complete tree."""
    levels = []
    witnesses = {}
    observations = []
    for r in revisions(db, **cut):
        e = r["state"]
        if e["kind"] == "passive":
            observations.append(r)
        elif e.get("character") == character:
            if e["kind"] == "level":
                levels.append(r)
            elif e["kind"] == "witness":
                witnesses.setdefault((e["scope"], e["node"]), []).append(r)

    # Arrival order alone cannot break a tie between incompatible witnesses.
    conflicts = {}

    def latest(key, rows, fields):
        if not rows:
            return None
        stamp = max(r["state"]["utc"] for r in rows)
        candidates = [r for r in rows if r["state"]["utc"] == stamp]
        # Two levels can share a printed second. Only use tick order within
        # one source generation and process, with agreeing physical order.
        if (
            key == "level"
            and len({(r["generation"], r["state"]["pid"]) for r in candidates}) == 1
        ):
            ordered = sorted(candidates, key=lambda r: r["offset"])
            ticks = [int(r["state"]["tick"]) for r in ordered]
            if all(a < b for a, b in zip(ticks, ticks[1:])):
                return ordered[-1]
        if len({tuple(r["state"].get(f) for f in fields) for r in candidates}) > 1:
            conflicts[key] = candidates
            return None
        return candidates[-1]

    return dict(
        last_level=latest("level", levels, ("level", "role")),
        confirmed={
            k: r for k, v in witnesses.items() if (r := latest(k, v, ("allocated",)))
        },
        unlinked_passives=observations,
        conflicts=conflicts,
    )


def parse(raw, watch):
    line = raw.rstrip(b"\r\n")
    match = PASSIVE.fullmatch(line)
    if match:
        try:
            wall = datetime.strptime(match[1].decode(), "%Y/%m/%d %H:%M:%S")
            stamp = wall.astimezone(timezone.utc).isoformat()
        except (ValueError, OverflowError, OSError):
            stamp = None
        return dict(
            kind="passive",
            **({"utc": stamp} if stamp else {"uncertainty": "invalid clock"}),
            pid=match[3].decode(),
            tick=match[2].decode(),
            action="remove" if match[4] else "add",
            node=match[5].decode(),
            name=match[6].decode("utf8", "replace") if match[6] else None,
        )
    if b"] Successfully " in line and b"allocated passive skill id:" in line:
        if re.match(
            rb"^\d{4}/\d\d/\d\d \d\d:\d\d:\d\d \d+ \w+ \[INFO Client \d+\] Successfully ",
            line,
        ):
            return {"kind": "gap", "reason": "unparsed passive"}
    if b"is now level " in line or b"Connected to " in line:
        event = gameplay_log.parse(line, watch)
        if event and event["kind"] in ("login", "level") and "utc" in event:
            if len(event.get("role", "")) > 100:
                event.pop("role")
                event["uncertainty"] = "invalid role"
            return event


def _witness(f, offset):
    # Only bounded fingerprints of adjacent bytes, never raw log text.
    parts = []
    for start in (0, max(0, offset - 256)):
        f.seek(start)
        parts.append(digest(f.read(min(256, offset - start))))
    return parts


def poll(db, path, *, watch, session, since):
    """One bounded read. State revisions and complete-line checkpoint commit together."""
    previous = db.execute("SELECT body FROM cursor").fetchone()
    old = json.loads(previous[0]) if previous else None
    with path.open("rb", buffering=0) as f:
        stat = os.fstat(f.fileno())
        identity = [str(stat.st_dev), str(stat.st_ino)]
        rotated = old and (
            identity != old["file"]
            or stat.st_size < old["offset"]
            or old["check"] != _witness(f, old["offset"])
        )
        if old and not rotated:
            cur = old.copy()
            if stat.st_size == cur["offset"]:
                return False
        else:
            # Initial observer never walks the user's old chat history.
            start = 0 if old else max(0, stat.st_size - BATCH)
            if start:
                f.seek(start - 1)
            cur = dict(
                file=identity,
                generation=uuid4().hex,
                offset=start,
                skip=bool(start and f.read(1) != b"\n"),
                floor=old["floor"] if old else int(since),
                check=_witness(f, start),
            )
        begin = cur["offset"]
        f.seek(begin)
        block = f.read(BATCH)
        lines = []
        pos = begin
        while pos - begin < len(block):
            cut = block.find(b"\n", pos - begin)
            if cut < 0:
                if len(block) - (pos - begin) > LINE or cur["skip"]:
                    if not cur["skip"]:
                        lines.append(
                            (pos, None, {"kind": "gap", "reason": "oversize line"})
                        )
                    cur["skip"] = True
                    pos = begin + len(block)
                break
            end = begin + cut + 1
            raw = block[pos - begin : end - begin]
            if cur["skip"]:
                cur["skip"] = False
            elif len(raw) > LINE:
                lines.append((pos, None, {"kind": "gap", "reason": "oversize line"}))
            else:
                try:
                    e = parse(raw, watch)
                except (ValueError, UnicodeError, OverflowError):
                    # Do not copy untrusted input or reject the rest of this batch.
                    e = {"kind": "gap", "reason": "invalid record"}
                if e and (
                    "utc" not in e
                    or datetime.fromisoformat(e["utc"]).timestamp() >= cur["floor"]
                ):
                    lines.append((pos, raw, e))
            pos = end
        if old and not rotated and pos == begin:
            return False
        if cur["check"] != _witness(f, begin) or os.fstat(f.fileno()).st_size < pos:
            raise OSError("Source changed during read")
        cur.update(offset=pos, check=_witness(f, pos))
    at = now().isoformat()
    meta = dict(
        recorded=at, read_in=session, generation=cur["generation"], parser=FORMAT
    )
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT body FROM cursor").fetchone() != previous:
            raise RuntimeError("Source cursor advanced by another reader")
        if not old or rotated:
            state = dict(
                kind="gap" if old else "start",
                reason="source replaced or truncated"
                if old
                else "bounded initial tail",
                offset=begin,
                floor=cur["floor"],
                previous=old["generation"] if old else None,
            )
            _put(db, "start:" + cur["generation"], dict(meta, state=state))
        for offset, raw, event in lines:
            locator = dict(meta, offset=offset)
            key = f'{cur["generation"]}:{offset}'
            if raw is None:
                _put(db, "gap:" + key, dict(locator, state=event))
                continue
            locator.update(
                end=offset + len(raw),
                line_sha256=digest(raw),
                local=raw[:19].decode("ascii"),
            )
            # Same exact dated record after a copy or CRLF conversion is one fact.
            # Retain every physical position as a link, not a second transition.
            ref = "client:" + digest(raw.rstrip(b"\r\n"))
            if not _put(db, ref, dict(locator, state=event)):
                _put(
                    db, "alias:" + key, dict(locator, state=dict(kind="alias", ref=ref))
                )
        db.execute("INSERT OR REPLACE INTO cursor VALUES(1,?)", (encode(cur),))
    return pos < stat.st_size


class Collector:
    """One daemon on the recorder lifecycle. All file and database work stays here."""

    def __init__(self, profile, path, session, since):
        self.profile = profile
        self.path = path
        self.context = dict(
            watch=gameplay_log.character(), session=session, since=since
        )
        self.stop = Event()
        self.thread = Thread(target=self._run, name="character-history", daemon=True)

    def start(self):
        self.thread.start()
        return self

    def close(self):
        self.stop.set()
        self.thread.join(timeout=0.15)

    def _run(self):
        delay = 1
        while not self.stop.is_set():
            try:
                file = journal(self.profile)
                file.parent.mkdir(parents=True, exist_ok=True)
                with closing(sqlite3.connect(file, timeout=0.15)) as db:
                    initialize(db, self.profile.name)
                    while True:
                        last = self.stop.is_set()
                        more = poll(db, self.path, **self.context)
                        delay = 1
                        if last:
                            return
                        self.stop.wait(0.05 if more else 1)
            except Exception as error:
                LOG.warning(
                    "Character preservation deferred (%s). Retrying in %ss",
                    type(error).__name__,
                    delay,
                )
                self.stop.wait(delay)
                delay = min(delay * 2, 60)
