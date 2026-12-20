"""Replay inference without annotations. Compare to saved interpretations, never to training labels as truth."""
import argparse
import base64
from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path

import historical_analysis as history
import review_archive
from archive_wire import atomic, digest, encode


UNCERTAIN = {"Field residual", "Other gains", "Unassigned costs"}


def audit(bundle):
    model = bundle["model"]
    notes = bundle["notes"].get("history.json")
    items = json.loads(base64.b64decode(notes, validate=True)).get("annotations", []) if notes else []
    reviewed = {r["seq"]: r for r in items}
    changes = model["changes"]
    # Never pass retrospective splits, choices or breaks to the automatic classifier.
    predicted = history.statement(changes, {}, model["states"], [])
    by_seq = {c["seq"]: c for c in changes}
    result = []
    bad = [s for s in model["states"] if s["wallet"] == "unreadable"]
    for line in predicted["lines"]:
        c = by_seq[line["seq"]]
        p = reviewed.get(c["seq"])
        parts = p["parts"] if p else {}
        category = line["category"]
        known_reason = category not in UNCERTAIN
        if not p:
            status = "No review"
        elif len(parts) > 1:
            status = "Offset within one reading"
        elif next(iter(parts)) in UNCERTAIN:
            status = "Source unresolved in review"
        elif not known_reason:
            status = "No automatic source"
        elif parts == {category: line["amount"]}:
            status = "Same source"
        else:
            status = "Source conflict"
        steps = history.visible_steps(p or {}, c["balance"], c["net"])
        unreadable = sum(max(0, min(s["b"], c["b"]) - max(s["a"], c["a"])) for s in bad)
        result.append(
            dict(
                seq=c["seq"],
                utc=c["b"],
                place=c["place"],
                net=c["net"],
                balance=c["balance"],
                status=status,
                automatic=category,
                evidence=line["basis"],
                reviewed=parts,
                basis=p["basis"] if p else "",
                unreadable=unreadable,
                recording=p.get("recording", "") if p else "",
                seek=p.get("approx_seek", "") if p else "",
                steps=steps,
            )
        )
    if model["readings"] and (
        model["closing"] - model["opening"] != predicted["net"]
        or len(by_seq) != len(changes)
        or len(result) != len(changes)
    ):
        raise ValueError("Wallet failed reconciliation")
    return result


def report(bundles):
    text = [
        "# Session review audit",
        "",
        "Automated inference runs on the saved state and wallet changes with review notes withheld. The comparison includes earlier estimates and shared trade evidence. Agreement measures reproducibility. Only independent observation can establish accuracy.",
        "",
    ]
    for key, b in bundles:
        rows = audit(b)
        text.extend(
            [
                f"## {datetime.fromtimestamp(b['model']['start']):%b %d %Y} · {key[0]} · {key[3][:16]}",
                "",
                "| Result | Changes | Absolute gold |",
                "|---|---:|---:|",
            ]
        )
        for name, n in Counter(r["status"] for r in rows).most_common():
            amount = sum(abs(r["net"]) for r in rows if r["status"] == name)
            text.append(f"| {name} | {n} | {amount:,} |")
        anchored = [r for r in rows if r["steps"]]
        if anchored:
            text.extend(
                [
                    "",
                    f"Video anchors cover {len(anchored)} wallet changes with at least "
                    f"{sum(r['steps'] for r in anchored)} visible counter changes. "
                    f"Net gold in these intervals came to {sum(r['net'] for r in anchored):,}.",
                ]
            )
        text.extend(
            [
                "",
                "Absolute gold sums the size of each net change. Opposing movements can cancel inside a reading. A check on one balance cannot establish the number of individual transactions.",
                "",
                "| Recorded evidence | Automatic matches | Cases |",
                "|---|---:|---:|",
            ]
        )
        basis = defaultdict(Counter)
        for row in rows:
            if row["status"] not in ("No review", "Source unresolved in review"):
                basis[row["basis"]][row["status"]] += 1
        for name, counts in sorted(basis.items()):
            text.append(f"| {name} | {counts['Same source']} | {counts.total()} |")
        flagged = [
            r
            for r in rows
            if (r["steps"] or 0) > 1 or r["status"] in ("Source conflict", "Offset within one reading")
        ]
        queue = [
            r
            for r in rows
            if r["status"] in ("No automatic source", "No review", "Source unresolved in review")
            and not r["recording"]
        ]
        queue.sort(key=lambda r: -abs(r["net"]))
        text.extend(
            [
                "",
                "### Splits, conflicts and largest unverified changes",
                "",
                "Times are local to the desktop. Find the opening and closing gold amounts in the game footage before assigning an action. Recording offsets are approximate.",
                "",
                "| Event | Read | Gold path | Automatic | Reviewed | Result | Unreadable s | Recording / seek |",
                "|---|---|---|---|---|---|---:|---|",
            ]
        )
        for r in flagged + queue[:8]:
            reason = r["status"] + (f" · {r['steps']} visible steps" if (r["steps"] or 0) > 1 else "")
            split = ", ".join(f"{k} {v:,}" for k, v in r["reviewed"].items()) or "—"
            text.append(
                f"| #{r['seq']} | {datetime.fromtimestamp(r['utc']):%H:%M:%S} | "
                f"{r['balance']-r['net']:,} → {r['balance']:,} | {r['automatic']} | {split} | {reason} | "
                f"{r['unreadable']:.2f} | {r['recording']} {r['seek']} |"
            )
        text.append("")
    return "\n".join(text)


def refresh(db, path):
    """Update the private audit only on new reviews or changes to inference."""
    sessions = db.execute(
        """SELECT league, session, max(captured)
                           FROM review_revisions GROUP BY league, session ORDER BY league, session"""
    ).fetchall()
    if not sessions:
        return False
    stamp = digest(encode(sessions) + Path(__file__).read_bytes() + Path(history.__file__).read_bytes())
    if path.is_file() and db.execute("SELECT value FROM bookmarks WHERE key='audit'").fetchone() == (
        stamp,
    ):
        return False

    def bundles():
        for session in reversed(sorted(sessions, key=lambda s: s[2])):
            key, blob = db.execute(
                """SELECT packet, content FROM review_revisions
                  WHERE league=? AND session=? AND captured=?""",
                session,
            ).fetchone()
            if digest(blob) != key:
                raise ValueError("Changed audit packet")
            [(revision, parts)] = review_archive.revisions(review_archive.unpack_rows(blob))
            if revision[:3] != session:
                raise ValueError("Unexpected audit revision")
            yield revision, review_archive.extract(revision, parts)

    atomic(path, report(bundles()).encode())
    with db:
        db.execute("INSERT OR REPLACE INTO bookmarks VALUES('audit', ?)", (stamp,))
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dump", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if not args.out:
        args.out = review_archive.LOCAL / ("backup-audit.md" if args.dump else "audit.md")
    if args.out.suffix.lower() != ".md":
        parser.error("Choose a Markdown file for the audit")
    latest = {}
    rows = review_archive.dump_rows(args.dump) if args.dump else review_archive.local_rows()
    for key, parts in review_archive.revisions(rows):
        latest[key[:2]] = key, parts
    if not latest:
        parser.error("No archived review revisions found")
    bundles = (
        (key, review_archive.extract(key, parts))
        for key, parts in sorted(latest.values(), key=lambda pair: pair[0][2], reverse=True)
    )
    atomic(args.out, report(bundles).encode())
    print(args.out.resolve())


if __name__ == "__main__":
    main()
