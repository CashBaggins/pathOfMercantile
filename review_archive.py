"""Version closed session reviews in the existing desktop queue. Never execute archived HTML."""
import argparse
import base64
from contextlib import closing
import csv
from datetime import datetime, timedelta
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
import zlib

from archive_wire import digest, encode, now, pack, record
import session_review

ROOT = Path(__file__).resolve().parent
LOCAL = ROOT / "nas/inbox/automation"
TEMPLATE = ROOT / "session_review.html"
FROZEN = ROOT / "review_templates"
# pythonw has no console. Without CREATE_NO_WINDOW every child can open its own.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SUFFIXES = ("history.json", "evidence.json", "enrichment.json")
SESSION = re.compile(r"^[a-f0-9]{32}$")
CHUNK = 60_000  # Base64 stays below the installed worker's CSV field limit.
MAX_BYTES = 96 * 1024**2


def initialize(db):
    # Preserve acknowledged revisions for reconciliation, even after later edits.
    db.execute(
        """CREATE TABLE IF NOT EXISTS review_revisions(
        league TEXT, session TEXT, captured TEXT, inputs TEXT, revision TEXT,
        packet TEXT UNIQUE, content BLOB, parts INTEGER,
        PRIMARY KEY(league, session, captured))"""
    )


def inputs(folder, sid):
    files = {}
    for ext in (*SUFFIXES, "html"):
        path = folder / f"{sid}.{ext}"
        if path.exists():
            if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
                raise ValueError(f"Unexpected review file {path.name}")
            files[ext] = path.read_bytes()
    return files


def packet(league, sid, stamp, data, notes, template):
    if not SESSION.fullmatch(sid) or data["id"] != sid or not data["ended"]:
        raise ValueError("Expected a closed session")
    rendered = session_review.render(data, template)
    bundle = dict(
        format=1,
        league=league,
        session=sid,
        captured=stamp,
        template=digest(template.encode()),
        rendered=digest(rendered),
        notes={k: base64.b64encode(v).decode() for k, v in notes.items()},
        model=data,
    )
    # Preserve insertion order for exact replay of the JSON embedded in the page.
    raw = json.dumps(bundle, allow_nan=False, separators=(",", ":")).encode()
    if len(raw) > MAX_BYTES:
        raise ValueError("Review exceeds snapshot limit")
    revision = digest(raw)
    content = gzip.compress(raw, mtime=0)
    fragments = [content[i : i + CHUNK] for i in range(0, len(content), CHUNK)]
    rows = []
    for i, part in enumerate(fragments):
        payload = dict(
            format=1,
            session=sid,
            captured=stamp,
            revision=revision,
            part=i,
            parts=len(fragments),
            files=sorted(notes),
            body=base64.b64encode(part).decode(),
        )
        rows.append(record(league, "review", [sid, stamp, revision, i], stamp, payload))
    return revision, pack(rows), len(rows)


def capture(db, profile, league, status, reconcile=False):
    """One packet per revision. A damaged review cannot roll back other desktop observations."""
    initialize(db)
    folder = profile / "live" / "reviews"
    source = profile / "observations.sqlite3"
    if reconcile:
        with db:
            db.execute(
                """INSERT OR IGNORE INTO pending SELECT packet,content,captured,parts
                          FROM review_revisions WHERE league=?""",
                (league,),
            )
    if not folder.is_dir() or not source.is_file():
        return 0
    sids = {
        p.name.split(".")[0]
        for p in folder.iterdir()
        if p.name.partition(".")[2] in (*SUFFIXES, "html") and SESSION.fullmatch(p.name.split(".")[0])
    }
    count = 0
    committed = None
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as obs:
        for sid in sorted(sids):
            try:
                files = inputs(folder, sid)
                fingerprint = digest(encode({k: digest(v) for k, v in files.items()}))
                prev = db.execute(
                    """SELECT inputs,captured FROM review_revisions
                    WHERE league=? AND session=? ORDER BY captured DESC LIMIT 1""",
                    (league, sid),
                ).fetchone()
                if not files or (prev and prev[0] == fingerprint):
                    continue
                # Archive the model immediately even while a designer is editing
                # the page. Only the committed renderer can become a dependency.
                # A provisional fingerprint makes us revisit the same inputs
                # after the template lands, without duplicate snapshots per tick.
                if committed is None:
                    try:
                        committed = _normalized(_git("cat-file", "blob", "HEAD:" + TEMPLATE.name)).decode()
                        if committed.count("__REVIEW_DATA__") != 1:
                            raise ValueError("Invalid committed review template")
                    except (OSError, ValueError, subprocess.SubprocessError) as exc:
                        status["errors"]["review template"] = str(exc)
                        break  # All changed reviews need this same renderer.
                if not TEMPLATE.is_file() or _normalized(TEMPLATE.read_bytes()) != committed.encode():
                    fingerprint += ":" + digest(committed.encode())
                    status.setdefault("reviews", {})["template"] = (
                        "Using the committed template while local edits are in progress"
                    )
                    if prev and prev[0] == fingerprint:
                        continue
                obs.execute("BEGIN")
                try:
                    current = session_review.review(obs, profile, sid)
                finally:
                    obs.rollback()
                if not current:
                    raise ValueError("Unknown session")
                if not current["ended"]:
                    continue
                if current["history"] is None or any(
                    w.startswith(
                        ("Invalid recording", "Currency history incomplete", "Trade history incomplete",
                         "Historical evidence is stale")
                    )
                    for w in current["warnings"]
                ):
                    raise ValueError("Invalid annotations or incomplete ledger. Retrying next sync")
                if inputs(folder, sid) != files:
                    raise ValueError("Review changed during snapshot. Retrying next sync")
                files.pop("html", None)
                stamp = now()
                if prev:
                    stamp = max(stamp, datetime.fromisoformat(prev[1]) + timedelta(microseconds=1))
                stamp = stamp.isoformat()
                rev, blob, size = packet(league, sid, stamp, current, files, committed)
                key = digest(blob)
                with db:
                    db.execute(
                        "INSERT INTO review_revisions VALUES(?,?,?,?,?,?,?,?)",
                        (league, sid, stamp, fingerprint, rev, key, blob, size),
                    )
                    db.execute("INSERT INTO pending VALUES(?,?,?,?)", (key, blob, stamp, size))
                count += 1
            except (
                OSError,
                sqlite3.Error,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                csv.Error,
            ) as exc:
                status["errors"]["review " + sid] = str(exc)
    return count


def unpack_rows(blob):
    for row in csv.reader(io.StringIO(gzip.decompress(blob).decode()), strict=True):
        if row[1] != "review":
            raise ValueError("Not a review packet")
        yield row[0], json.loads(row[4])


def latest(folder):
    index = json.loads((folder / "index.json").read_bytes())
    name = index["latest"]
    if not re.fullmatch(r"auto-\d{4}-\d{2}-\d{2}\.dump", name):
        raise ValueError("Unexpected backup name")
    return folder / name, index["dumps"][name]


def checked_dump(path, meta):
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != meta["digest"]:
            raise ValueError("Backup checksum mismatch")
    return path


def verify_backup(db, folder, league):
    """Once per new dump, check actual replay and coverage of earlier receipts."""
    if not (folder / "index.json").is_file():
        return None
    delivered = {
        row[0]
        for row in db.execute(
            """SELECT revision FROM review_revisions WHERE league=?
           AND NOT EXISTS (SELECT 1 FROM pending WHERE digest=review_revisions.packet)""",
            (league,),
        )
    }
    if not delivered:
        return None
    path, meta = latest(folder)
    name = "review_backup:" + league
    prev = db.execute("SELECT value FROM bookmarks WHERE key=?", (name,)).fetchone()
    state = json.loads(prev[0]) if prev else {"confirmed": {}}

    def save_state():
        value = encode(state).decode()
        if not prev or prev[0] != value:
            with db:
                db.execute("INSERT OR REPLACE INTO bookmarks VALUES(?,?)", (name, value))

    # First observation of a completed receipt is a conservative upper bound.
    # A dump that already existed when the receipt arrived can legitimately lag.
    observed = now()
    for rev in delivered:
        state["confirmed"].setdefault(rev, observed.isoformat())
    if state.get("digest") != meta["digest"]:
        # Persist a failed attempt separately from the last successful digest.
        # A new dump or a restored local template can be retried immediately.
        blocked = state.get("blocked", {})
        if (blocked.get("digest") == meta["digest"]
                and observed < datetime.fromisoformat(blocked["retry"])
                and not (blocked.get("missing") and _local_template(blocked["missing"]))):
            save_state()
            raise ValueError(blocked["error"])
        checked_dump(path, meta)
        verified, cache = [], {}
        subject = "review data"
        try:
            for key, parts in revisions(dump_rows(path)):
                if key[0] != league:
                    continue
                subject = "review " + key[3]
                rebuild(extract(key, parts), cache=cache)
                verified.append(key[3])
                subject = "review data"
        except (ValueError, KeyError, TypeError) as exc:
            retry = (observed + timedelta(hours=6)).isoformat()
            error = f"Unverified {subject} in {path.name}: {exc} Next attempt by {retry}"
            state["blocked"] = dict(
                digest=meta["digest"], retry=retry, error=error,
                missing=exc.expected if isinstance(exc, MissingTemplate) else None,
            )
            save_state()
            raise ValueError(error) from exc
        state.update(digest=meta["digest"], verified=verified)
    state.pop("blocked", None)
    save_state()
    missing = state["confirmed"].keys() - set(state["verified"])
    deadline = datetime.fromisoformat(meta["created"]) - timedelta(minutes=5)
    if any(datetime.fromisoformat(state["confirmed"][r]) < deadline for r in missing):
        raise ValueError(
            "Backup is missing previously acknowledged reviews. Check before reconciliation."
        )
    return dict(verified=len(state["verified"]), waiting=len(missing))


def dump_rows(path):
    """Stream only COPY data from a PostgreSQL custom dump. No SQL is executed."""
    if path == Path("latest"):
        path = checked_dump(*latest(LOCAL / "recovery"))
        print("Checking", path.name)
    pg = shutil.which("pg_restore") or str(
        Path(os.getenv("ProgramFiles", "C:/Program Files")) / "PostgreSQL/16/bin/pg_restore.exe"
    )
    with subprocess.Popen(
        [pg, "--data-only", "--table=archive", "--file=-", str(path.resolve())],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, creationflags=NO_WINDOW
    ) as proc:
        copying = False
        for line in proc.stdout:
            if line.startswith(b"COPY public.archive "):
                copying = True
            elif line.rstrip() == b"\\.":
                copying = False
            elif copying:
                fields = line.rstrip(b"\r\n").split(b"\t")
                if len(fields) == 5 and fields[1] == b"review":
                    # Review metadata and Base64 use only ASCII, without COPY escapes.
                    yield fields[0].decode(), json.loads(fields[4])
        code = proc.wait()
        if code:
            raise ValueError(f"pg_restore failed with exit code {code}")


def revisions(rows):
    groups = {}
    for league, p in rows:
        sid, stamp, rev = p["session"], p["captured"], p["revision"]
        if (
            not SESSION.fullmatch(sid)
            or not re.fullmatch("[0-9a-f]{64}", rev)
            or datetime.fromisoformat(stamp).tzinfo is None
            or p["format"] != 1
            or not 0 <= p["part"] < p["parts"] <= 2000
        ):
            raise ValueError("Malformed review metadata")
        parts = groups.setdefault((league, sid, stamp, rev), {})
        if p["part"] in parts:
            raise ValueError("Duplicate review fragment")
        parts[p["part"]] = p
    for key, parts in sorted(groups.items()):
        if any(p["parts"] != len(parts) for p in parts.values()):
            raise ValueError("Incomplete review revision")
        yield key, parts


def extract(key, parts):
    blob = b"".join(base64.b64decode(parts[i]["body"], validate=True) for i in range(len(parts)))
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(blob)) as stream:
            raw = stream.read(MAX_BYTES + 1)
    except (EOFError, OSError, zlib.error) as exc:
        raise ValueError("Corrupt review data") from exc
    if len(raw) > MAX_BYTES or digest(raw) != key[3]:
        raise ValueError("Review checksum mismatch")
    b = json.loads(raw)
    if (
        (b["league"], b["session"], b["captured"]) != key[:3]
        or b["format"] != 1
        or b["model"]["id"] != key[1]
        or not b["model"]["ended"]
        or set(b["notes"]) - set(SUFFIXES)
    ):
        raise ValueError("Review identity mismatch")
    return b


def _git(*args, data=None):
    result = subprocess.run(
        ["git", "--no-pager", *args], cwd=ROOT, capture_output=True,
        stdin=subprocess.DEVNULL if data is None else None, input=data,
        creationflags=NO_WINDOW, timeout=45,
        env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1"),
    )
    if result.returncode:
        reason = result.stderr.decode(errors="replace").strip()
        raise ValueError(f"Git {args[0]} failed ({result.returncode}): {reason[:300]}")
    return result.stdout


def _normalized(raw):
    # Match the universal newline handling of the original text-mode captures.
    return raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def _history():
    # Query only this path in reachable commit history. Never pass a value
    # from the archive to Git. The size prefix also handles non-ASCII HTML.
    commits = _git("log", "--full-history", "--format=%H", "--", TEMPLATE.name).splitlines()
    query = b"".join(c + b":" + TEMPLATE.name.encode() + b"\n" for c in commits)
    stream = io.BytesIO(_git("cat-file", "--batch", data=query))
    found = {}
    for _ in commits:
        header = stream.readline().split()
        if len(header) == 2 and header[1] == b"missing":  # file deletion
            continue
        if len(header) != 3 or header[1] != b"blob":
            raise ValueError("Unexpected Git template record")
        raw = stream.read(int(header[2]))
        if stream.read(1) != b"\n":
            raise ValueError("Truncated Git template")
        template = _normalized(raw)
        found[digest(template)] = template.decode("utf8")
    return found


class MissingTemplate(ValueError):
    def __init__(self, expected):
        self.expected = expected
        super().__init__(f"Missing trusted review template {expected}. Restore its commit or pinned source.")


def _local_template(expected):
    if not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected):
        raise ValueError("Invalid review template digest")
    frozen = FROZEN / (expected + ".html")
    if frozen.is_file():
        if frozen.is_symlink() or FROZEN.is_symlink():
            raise ValueError("Unexpected template link")
        template = frozen.read_text(encoding="utf8")
        if digest(template.encode()) != expected:
            raise ValueError(f"Invalid pinned review template {expected}")
        return template
    if TEMPLATE.is_file() and not TEMPLATE.is_symlink():
        # A partially-written working file need not even be valid UTF-8.
        current = _normalized(TEMPLATE.read_bytes())
        if digest(current) == expected:
            return current.decode("utf8")
    return None


def trusted_template(expected, cache=None):
    # The cache belongs to one verification pass. A later run sees new commits.
    if not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected):
        raise ValueError("Invalid review template digest")
    if cache is None:
        cache = {}
    if expected not in cache:
        template = _local_template(expected)
        if template is not None:
            cache[expected] = template
        elif "history" not in cache:
            cache.update(_history())
            cache["history"] = True
    if expected not in cache:
        raise MissingTemplate(expected)
    return cache[expected]


def rebuild(bundle, *, cache=None):
    html = session_review.render(bundle["model"], trusted_template(bundle["template"], cache))
    if digest(html) != bundle["rendered"]:
        raise ValueError("Rebuilt report differs from the archived revision")
    files = {ext: base64.b64decode(v, validate=True) for ext, v in bundle["notes"].items()}
    files["html"] = html
    return files


def restore(bundle, dest):
    sid = bundle["session"]
    files = rebuild(bundle)
    if dest.exists():
        raise FileExistsError("Choose a fresh restore directory")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as scratch:
        staged = Path(scratch) / "review"
        staged.mkdir()
        for ext, value in files.items():
            (staged / f"{sid}.{ext}").write_bytes(value)
        staged.rename(dest)
    return dest / f"{sid}.html"


def local_rows():
    with closing(sqlite3.connect((LOCAL / "queue.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
        for key, blob in db.execute("SELECT packet,content FROM review_revisions"):
            if digest(blob) != key:
                raise ValueError("Local packet checksum mismatch")
            yield from unpack_rows(blob)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dump", type=Path, help="PostgreSQL custom dump or latest instead of desktop cache"
    )
    parser.add_argument("--revision", help="Restore an unambiguous revision prefix")
    parser.add_argument("--out", type=Path, help="Fresh directory for one restore")
    args = parser.parse_args()
    if bool(args.out) != bool(args.revision):
        parser.error("Use --revision and --out together")
    found = []
    cache = {}
    for key, parts in revisions(dump_rows(args.dump) if args.dump else local_rows()):
        if not args.revision or key[3].startswith(args.revision):
            b = extract(key, parts)
            if not args.revision:
                rebuild(b, cache=cache)
            print(key[3][:16], key[0], key[1], key[2], ", ".join(b["notes"]) or "report only")
            found.append(b if args.revision else key)
    if args.revision:
        if len(found) != 1:
            parser.error("Select exactly one revision")
        print(restore(found[0], args.out))
    else:
        print(len(found), "revisions rebuilt and verified" if found else "revisions in this source")


if __name__ == "__main__":
    main()
