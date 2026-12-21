"""Optional callback for a low-priority evidence consumer, plus a one-shot private replay.

Importing this module starts nothing. No recording, computer input, image reader or network.
"""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import time

from archive_wire import atomic
from earnings import canonical, reconcile, require, scope, name, integer


def private(path):
    folder = Path(path).resolve()
    require(
        not folder.is_relative_to(Path(__file__).resolve().parent),
        "choose output outside the repository",
    )
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Shadow:
    """One private inbox per shared wallet. Batch writes, idempotent retries, no idle polling."""

    def __init__(self, directory, account, league):
        require(name(account) and name(league), "missing wallet scope")
        self.directory = private(directory)
        self.wallet = account, league
        self.db = sqlite3.connect(self.directory / "experimental.sqlite")
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS input (
                seq INTEGER PRIMARY KEY, sha TEXT NOT NULL UNIQUE, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS decisions (
                seq INTEGER PRIMARY KEY, sha TEXT NOT NULL UNIQUE, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS files (
                name TEXT PRIMARY KEY, sha TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS streams (
                session TEXT PRIMARY KEY, stream TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sealed (
                session TEXT PRIMARY KEY, stream TEXT NOT NULL, sha TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS generations (
                seq INTEGER PRIMARY KEY, session TEXT NOT NULL, samples INTEGER NOT NULL,
                source TEXT NOT NULL, members TEXT NOT NULL, coverage TEXT NOT NULL,
                UNIQUE(session,source));
        """
        )
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO config VALUES ('wallet',?)",
                (canonical(self.wallet),),
            )
        if self.db.execute("SELECT value FROM config WHERE key='wallet'").fetchone()[
            0
        ] != canonical(self.wallet):
            self.close()
            raise ValueError("different wallet in this private inbox")
        self.dirty = True

    def close(self):
        self.db.close()

    def generations(self):
        """One active version per producer. Earlier observations remain auditable."""
        return {
            sid: dict(samples=n, source=source, coverage=json.loads(coverage))
            for sid, n, source, coverage in self.db.execute(
                "SELECT session,samples,source,coverage FROM generations ORDER BY seq"
            )
        }

    def accept(self, events, *, seal=None, samples=None, coverage=None):
        """New observations only. Never mutate financial observations on retry."""
        rows = []
        streams = set()
        source_rows = {}
        for e in events:
            require(scope(e) == self.wallet, "different wallet")
            require(
                integer(e.get("v"))
                and e.get("v") == 1
                and name(e.get("id"))
                and name(e.get("kind"))
                and name(e.get("session"))
                and type(e.get("t")) in (int, float)
                and isinstance(e.get("proof"), list)
                and e["proof"]
                and all(map(name, e["proof"])),
                "invalid envelope",
            )
            text = canonical(e)
            rows.append((digest(text), text))
            meta = e.get("evidence")
            stream = meta.get("stream") if isinstance(meta, dict) else None
            if stream is None and e["kind"] in ("sale", "collection", "merchant_empty"):
                stream = "unspecified"
            if stream is not None:
                require(name(stream), "missing stream identity")
                key = (e["session"], stream)
                streams.add(key)
                source_rows.setdefault(key, set()).add(rows[-1][0])
        if not rows and seal is None:
            return 0
        with self.db:
            if seal is not None:
                sid, stream = seal
                require(
                    name(sid) and name(stream) and not (streams - {seal}),
                    "mixed streams",
                )
                streams.add(seal)
                signature = digest(canonical(sorted({sha for sha, _ in rows})))
                if samples is not None:
                    require(
                        stream == "live/" + sid and samples, "invalid producer archive"
                    )
                    previous = self.db.execute(
                        "SELECT samples,source FROM generations WHERE session=? ORDER BY seq DESC LIMIT 1",
                        (sid,),
                    ).fetchone()
                    if previous:
                        n, source = previous
                        require(
                            len(samples) >= n
                            and digest(canonical(samples[:n])) == source,
                            "capture history changed before resume",
                        )
                        if len(samples) > n:
                            self.db.execute(
                                "UPDATE sealed SET sha=? WHERE session=? AND stream=?",
                                (signature, sid, stream),
                            )
                    self.db.execute(
                        "INSERT OR IGNORE INTO generations(session,samples,source,members,coverage) VALUES(?,?,?,?,?)",
                        (
                            sid,
                            len(samples),
                            digest(canonical(samples)),
                            canonical([sha for sha, _ in rows]),
                            canonical(coverage or {}),
                        ),
                    )
                self.db.execute(
                    "INSERT OR IGNORE INTO sealed VALUES(?,?,?)",
                    (sid, stream, signature),
                )
                require(
                    self.db.execute(
                        "SELECT stream,sha FROM sealed WHERE session=?", (sid,)
                    ).fetchone()
                    == (stream, signature),
                    "changed finalized stream requires review",
                )
            for sid, stream in streams:
                require(name(stream), "missing stream identity")
                self.db.execute(
                    "INSERT OR IGNORE INTO streams VALUES(?,?)", (sid, stream)
                )
                active = self.db.execute(
                    "SELECT stream FROM streams WHERE session=?", (sid,)
                ).fetchone()
                require(
                    active[0] == stream,
                    "supplementary stream requires independent review",
                )
                if (
                    seal is None
                    and self.db.execute(
                        "SELECT 1 FROM sealed WHERE session=?", (sid,)
                    ).fetchone()
                ):
                    require(
                        all(
                            self.db.execute(
                                "SELECT 1 FROM input WHERE sha=?", (sha,)
                            ).fetchone()
                            for sha in source_rows[sid, stream]
                        ),
                        "changed finalized stream requires review",
                    )
            count = self.db.executemany(
                "INSERT OR IGNORE INTO input(sha,body) VALUES(?,?)", rows
            ).rowcount
        self.dirty |= count > 0
        return count

    def receive(self, path):
        """Completion callback for one immutable capture export. Crash retries are harmless."""
        source = Path(path)
        require(
            source.suffix.lower() == ".jsonl", "accept only finalized JSONL batches"
        )
        raw = source.read_text(encoding="utf-8-sig")
        signature = digest(raw)
        previous = self.db.execute(
            "SELECT sha FROM files WHERE name=?", (source.name,)
        ).fetchone()
        if previous:
            require(previous[0] == signature, "changed capture batch")
            return 0
        new = self.accept(json.loads(s) for s in raw.splitlines() if s.strip())
        with self.db:
            self.db.execute("INSERT INTO files VALUES(?,?)", (source.name, signature))
        return new

    def catch_up(self, inbox):
        """One directory pass at startup to recover batches missed while offline."""
        seen = {name for (name,) in self.db.execute("SELECT name FROM files")}
        return sum(
            self.receive(p)
            for p in sorted(Path(inbox).glob("*.jsonl"))
            if p.name not in seen
        )

    def decide(self, original, decision, reason, seconds):
        """Append a review against the exact evidence version. The original always survives."""
        require(
            decision in ("accept", "reject", "defer") and name(reason), "invalid review"
        )
        require(
            type(seconds) in (float, int) and 0 <= seconds < 86400,
            "invalid review duration",
        )
        key = digest(canonical(original))
        require(
            self.db.execute("SELECT 1 FROM input WHERE sha=?", (key,)).fetchone(),
            "unknown observation",
        )
        note = canonical(
            dict(
                input=key,
                decision=decision,
                reason=reason,
                seconds=seconds,
                t=time.time(),
            )
        )
        with self.db:
            self.db.execute(
                "INSERT INTO decisions(sha,body) VALUES(?,?)", (digest(note), note)
            )
        self.dirty = True

    def inputs(self, previews=None):
        notes = [
            json.loads(x)
            for (x,) in self.db.execute("SELECT body FROM decisions ORDER BY seq")
        ]
        latest = {x["input"]: x for x in notes}
        active = {
            sid: set(json.loads(members))
            for sid, members in self.db.execute(
                "SELECT session,members FROM generations ORDER BY seq"
            )
        }
        transient = []
        for sid, rows in (previews or {}).items():
            stream = self.db.execute(
                "SELECT stream FROM streams WHERE session=?", (sid,)
            ).fetchone()
            require(
                not stream or stream[0] == "live/" + sid, "different source for preview"
            )
            active[sid] = set()
            for row in rows:
                require(
                    scope(row) == self.wallet
                    and row["session"] == sid
                    and row["evidence"]["stream"] == "live/" + sid,
                    "invalid preview scope",
                )
                transient.append((digest(canonical(row)), row))

        def eligible():
            for sha, text in self.db.execute("SELECT sha,body FROM input ORDER BY seq"):
                row = json.loads(text)
                sid = row["session"]
                meta = row.get("evidence")
                if (
                    sid in active
                    and isinstance(meta, dict)
                    and meta.get("stream") == "live/" + sid
                    and sha not in active[sid]
                ):
                    continue
                yield sha, row
            yield from transient

        events = []
        for sha, row in eligible():
            resolution = latest.get(sha, {}).get("decision")
            if resolution == "reject":
                continue
            if resolution:
                row = dict(
                    row,
                    status="clear" if resolution == "accept" else "review",
                    reviewed=resolution,
                )
            events.append(row)
        return events, notes

    def flush(self, *, observed=None, folder=None):
        """Call off the UI thread after evidence or a wallet change. No scan on idle ticks.

        observed is a replayable snapshot of non-overlapping intervals from the existing
        wallet reader. folder requests full pricing and retrospective reconciliation.
        """
        require(
            observed is None or folder is None,
            "choose one source of wallet observations",
        )
        if observed is None and folder is None and not self.dirty:
            return None
        events, notes = self.inputs()
        if folder is not None:
            from earnings_history import build

            result = build(Path(folder), *self.wallet, events)
        else:
            result = reconcile(events, observed or [])
        return self.publish(result, events, notes)

    def publish(self, result, events, notes, *, persist=True):
        """Keep provisional pages replaceable. Immutable snapshots only on completion."""
        held_ids = {x["id"] for x in result["exceptions"]}
        result["held"] = [e for e in events if e["id"] in held_ids]
        result.update(
            experimental=True,
            reviews=notes,
            review_seconds=sum(n["seconds"] for n in notes) if notes else None,
        )
        if persist:
            data = canonical(result)
            version = digest(data)
            destination = self.directory / "runs" / (version + ".json")
            if not destination.exists():
                atomic(destination, data.encode("utf8"))
            manifest = canonical(
                dict(version=version, report="runs/" + destination.name)
            )
            atomic(self.directory / "latest.json", manifest.encode("utf8"))
        from earnings_view import render

        atomic(self.directory / "index.html", render(result).encode("utf8"))
        self.dirty = False
        return result


def read_files(files):
    for f in files:
        with Path(f).open(encoding="utf-8-sig") as source:
            for line in source:
                if line.strip():
                    yield json.loads(line)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for k in ("folder", "account", "league", "output"):
        p.add_argument("--" + k, required=True)
    p.add_argument("--inbox")
    p.add_argument("batches", nargs="*")
    args = p.parse_args()
    with closing(Shadow(args.output, args.account, args.league)) as shadow:
        new = shadow.catch_up(args.inbox) if args.inbox else 0
        new += sum(shadow.receive(p) for p in args.batches)
        r = shadow.flush(folder=args.folder)
    print(
        f"Experimental | {new} new | {len(r['ledger'])} posted | {len(r['exceptions'])} exceptions"
    )


if __name__ == "__main__":
    main()
