"""Offline inspection of a producer JSONL export or a closed private shadow journal."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path

from partial_evaluation import Control
from partial_journal import MAX_HEADER, MAX_INPUT, Study, digest, parse, verify


def _line(stream, limit):
    line = stream.readline(limit + 1)
    if len(line) > limit or line and not line.endswith(b"\n"):
        raise ValueError("oversized or incomplete record")
    return line


def check(stream, controls=None):
    """Producer acceptance gate. Input is the original plan plus paired-cells/v1 JSONL."""
    plan = json.loads(_line(stream, MAX_HEADER))
    study = Study(plan, "simulated")
    seen = set()
    count = 0
    layouts = Counter()
    while raw := _line(stream, MAX_INPUT):
        p = parse(raw)
        slots = study.shadow.grids.get((p.panel, p.layout))
        if p.league != plan["league"] or p.revision != plan["revision"] or not slots:
            raise ValueError("plan mismatch")
        if p.guarded and (len(p.cells) != len(slots) or {x.key for x in p.cells} != slots.keys()):
            raise ValueError("guarded integration fixture requires explicit cells, including missing")
        if p.capture in seen:
            raise ValueError("duplicate producer capture")
        seen.add(p.capture)
        ctrl = (
            Control(**json.loads(_line(controls, MAX_INPUT)))
            if controls
            else Control(p.capture, "unknown")
        )
        r = study.apply(p, ctrl)
        if r.kind == "gap" and p.guarded and not (p.veto or ctrl.veto or study.invalidated):
            raise ValueError(f"rejected guarded poll: {r.guard}")
        count += 1
        layouts[(p.panel, p.layout)] += 1
    if controls and controls.read(1):
        raise ValueError("extra control")
    if not count:
        raise ValueError("no producer frames")
    return dict(
        polls=count,
        layouts={f"{k[0]}/{k[1]}": v for k, v in layouts.items()},
        sidecar=controls is not None,
        invalidated=study.invalidated,
        report=study.metrics.report(),
    )


def report(root, labels=()):
    """Labels can only score exact retained failed-check evidence, never update recognition."""
    pending = {}
    for row in labels:
        key = (row["poll_digest"], row["item"])
        q = row["quantity"]
        if (
            row["schema"] != "wallet-independent-label/v1"
            or row["independent"] is not True
            or not row["source"]
            or not row["reviewer"]
            or key in pending
            or not isinstance(q, int)
            or isinstance(q, bool)
            or q < 0
        ):
            raise ValueError("ambiguous independent adjudication")
        pending[key] = row
    stats = Counter()
    sessions = {}
    errors = []

    def score(study, p, c, r):
        summary = sessions.setdefault(p.session, Counter())
        summary["polls"] += 1
        summary[c.status] += 1
        if c.status != "failed":
            return
        visible = {name: d for name, d in r.items.items() if d.status != "stale"}
        if any(d.retained.total for d in visible.values()):
            summary["conditional_recoveries"] += 1
            summary["confirmed_visible"] += len(visible)
            for d in visible.values():
                if not d.previous:
                    summary["no_prior_total"] += 1
                elif d.retained.total == d.previous.total:
                    summary["same_as_prior"] += 1
                else:
                    summary["different_from_prior"] += 1
        ref = digest(p)
        for name, d in r.items.items():
            if d.status == "stale":
                continue
            stats["retained_item_checks"] += 1
            label = pending.pop((ref, name), None)
            if label is None:
                continue
            stats["independently_reviewed"] += 1
            if label["quantity"] != d.retained.total:
                errors.append(
                    dict(
                        capture=p.capture,
                        item=name,
                        observed=d.retained.total,
                        verified=label["quantity"],
                        source=label["source"],
                    )
                )

    result = verify(root, score, all_revisions=True)
    result["retained_sessions"] = {k: dict(v) for k, v in sessions.items()}
    reviewed = stats["independently_reviewed"]
    result["accuracy"] = dict(
        retained_item_checks=stats["retained_item_checks"],
        independently_reviewed=reviewed,
        unmatched_labels=len(pending),
        incorrect=len(errors) if reviewed else None,
        accuracy=(reviewed - len(errors)) / reviewed if reviewed else None,
        errors=errors,
    )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Closed journal folder or private producer JSONL")
    parser.add_argument("--controls", type=Path, help="One companion control per exported poll")
    parser.add_argument("--labels", type=Path, help="Offline independent adjudication JSON array")
    args = parser.parse_args()
    if args.source.is_dir():
        if args.controls:
            parser.error("controls apply to producer exports")
        result = report(args.source, json.loads(args.labels.read_bytes()) if args.labels else ())
    else:
        if args.labels:
            parser.error("labels apply to journal folders")
        with args.source.open("rb") as stream:
            if args.controls:
                with args.controls.open("rb") as controls:
                    result = check(stream, controls)
            else:
                result = check(stream)
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
