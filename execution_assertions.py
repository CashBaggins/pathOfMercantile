"""Private user declarations. Execution authority is independent of receipt ownership.

Only a trusted caller may supply reviewed, explicit player statements. No text
inference, transcript import, payment, order, balance or settlement side effects.
The immutable input is the correction record. All views are derived from it
and the existing desk marks, never another set of editable completion flags.
"""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from execution_evidence import identity, key, pack, utc


def _identity(profile, record):
    if (not isinstance(record.get("session"), str) or not record["session"].strip()
            or type(record.get("scan_id")) is not int or record["scan_id"] < 1
            or record.get("replay") or record.get("problem") or record.get("modeled_only")
            or record.get("comparison_only") or (record.get("plan") or {}).get("mode", "refresh") != "refresh"):
        raise ValueError("Need a specific real attempt")
    scope = key("local", str(Path(profile).resolve()).casefold())
    aid = identity(scope, record)
    orders = record.get("best_loop", {}).get("orders")
    if orders:
        import desk_observer
        aid = desk_observer.attempt(profile, record) or aid
    return dict(session=record["session"], scan_id=record["scan_id"], alert=record["timestamp"],
                gameplay=(record.get("gold_read") or {}).get("session"), attempt_id=aid,
                plan_id=key("single-plan/v1", aid, orders) if orders else None, count=len(orders or ()))


def _directory(profile):
    return Path(profile) / "live" / "trade-reports"


def _save(profile, name, item):
    folder = _directory(profile)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (name + ".json")
    body = pack(item).encode("utf8")
    with NamedTemporaryFile(dir=folder, suffix=".tmp", delete=False) as stream:
        tmp = Path(stream.name)
        stream.write(body)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.link(tmp, path)  # Publish once without replacing a concurrent declaration.
    except FileExistsError:
        if path.read_bytes() != body:
            raise ValueError("Reference already used. Correct individual facts by ID.") from None
    finally:
        tmp.unlink(missing_ok=True)


def _facts(facts, target):
    if not isinstance(facts, list):
        raise ValueError("Expected reviewed facts")
    for item in facts:
        if (not isinstance(item, dict) or set(item) - {"field", "value", "step", "unit", "qualifier"}
                or not isinstance(item.get("field"), str) or not item["field"].strip()
                or type(item.get("value")) not in (str, int, float, bool)
                or any(not isinstance(item[k], str) for k in ("qualifier", "unit") if k in item)):
            raise ValueError("Supply the stated value and any unit or qualifier")
        if "step" in item and (type(item["step"]) is not int or item["step"] < 1
                               or target and target["count"] and item["step"] > target["count"]):
            raise ValueError("Invalid step for this plan")
        if item["field"] == "completed" and (item["value"] is not True or item.get("qualifier")):
            raise ValueError("Completion must be explicit. Retract the old fact to correct it.")


def report(profile, *, reference, source, at, statement, facts, record=None, retract=()):
    """Attest to reviewed first-person facts only. Use a stable, private source reference.

    record is either the exact focused quote, its session + scan_id + timestamp
    or None for unresolved identity. A retry of the same declaration is safe.
    Retractions name specific earlier fact IDs, never a whole scan by number.
    """
    if (source not in ("desk", "conversation", "recording")
            or not all(isinstance(s, str) and s.strip() for s in (statement, reference))
            or not (facts or retract) or not isinstance(retract, (tuple, list))):
        raise ValueError("Missing reviewed statement, provenance or facts")
    target = _identity(profile, record) if record is not None else None
    _facts(facts, target)
    rid = key("report/v1", source, reference)
    item = dict(id=rid, version=1, source=source, reference=reference, at=utc(at) if at is not None else None,
                statement=statement, facts=facts, target=target, retract=list(retract))
    if retract:
        prior = completion(profile, record) if target else None
        if not prior or not set(retract) <= {x["id"] for x in prior["facts"]}:
            path = _directory(profile) / (rid + ".json")
            if not path.is_file() or path.read_bytes() != pack(item).encode("utf8"):
                raise ValueError("Correction needs active facts for this attempt")
    _save(profile, rid, item)
    return rid


def link(profile, report_id, record):
    """Resolve a previously unattached declaration once, keeping the original intact."""
    target = _identity(profile, record)
    item = next((r for r in _reports(profile) if r["id"] == report_id), None)
    if not item or item["target"] and item["target"] != target:
        raise ValueError("Unknown statement or already assigned elsewhere")
    _facts(item["facts"], target)
    _save(profile, "link-" + report_id, dict(id=report_id, target=target))


def _reports(profile):
    folder = _directory(profile)
    for path in sorted(folder.glob("*.json")):
        if path.name.startswith("link-"):
            continue
        item = json.loads(path.read_bytes())
        if (item["version"] != 1 or item["id"] != path.stem
                or key("report/v1", item["source"], item["reference"]) != path.stem):
            raise ValueError("Inconsistent statement source")
        link_file = folder / ("link-" + path.name)
        if not item["target"] and link_file.is_file():
            linked = json.loads(link_file.read_bytes())
            if linked["id"] != item["id"]:
                raise ValueError("Inconsistent report link")
            item["target"] = linked["target"]
        yield item


def unlinked(profile):
    return [item for item in _reports(profile) if not item["target"]]


def _archived(profile, target):
    import scan_planner

    record = dict(session=target["session"], scan_id=target["scan_id"], timestamp=target["alert"])
    try:
        path = scan_planner.path(profile, target["session"], target["scan_id"])
        saved = json.loads(path.with_suffix(".result.json").read_bytes())
        if _identity(profile, saved)["attempt_id"] == target["attempt_id"]:
            return saved
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        pass
    return record


def _legacy(profile):
    """Version 1 Reported gains are already reviewed. Do not infer a speaker for other rows."""
    p = Path(profile)
    try:
        raw = json.loads((p / "live" / "discovery-outcomes.json").read_bytes())
        meta = json.loads((p / "league.json").read_bytes())
        if raw["version"] != 1 or any(raw[k] != meta[k] for k in ("league", "start_utc")):
            return
        groups = {}
        for r in raw["rows"]:
            groups.setdefault((r["session"], r["scan"], r["alert_utc"]), []).append(r)
        for (session, scan, at), group in groups.items():
            r = group[0]
            if r.get("basis") != "Reported" or not r.get("source") or any(other != r for other in group):
                continue
            target = _identity(profile, dict(session=session, scan_id=scan, timestamp=at))
            saved = _archived(profile, target)
            if r.get("route") not in [x["route"] for x in saved.get("plan", {}).get("candidates", [])]:
                continue
            facts = [dict(field="completed", value=True), dict(field="result", value="profit")]
            if r.get("estimate_div") is not None:
                if type(r["estimate_div"]) not in (int, float) or not r["estimate_div"] > 0:
                    continue
                facts.append(dict(field="profit", value=r["estimate_div"], unit="Div", qualifier="estimate"))
            yield dict(id=key("reviewed", target["attempt_id"], r), source="reviewed",
                       reference=r["source"], at=None, statement="Reported gain", target=target,
                       facts=facts, retract=[])
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return


def _resolve(profile, record, reports):
    import desk_progress

    target = _identity(profile, record)
    read_marks = getattr(desk_progress, "completion", None)
    marks = read_marks(profile, record) if read_marks and target["plan_id"] else None
    if marks and any(marks.get(k) != v for k, v in target.items() if k != "count"):
        marks = None
    reports = sorted((r for r in reports if r["target"] and r["target"]["attempt_id"] == target["attempt_id"]
                      and all(not r["target"].get(k) or not target.get(k) or r["target"][k] == target[k]
                              for k in ("plan_id", "gameplay"))), key=lambda r: (r["at"] or "", r["id"]))
    if not reports and not marks:
        return None
    removed = {fid for r in reports for fid in r["retract"]}
    facts = []
    for r in reports:
        for i, item in enumerate(r["facts"]):
            fid = key("fact/v1", r["id"], i)
            if fid not in removed:
                facts.append(dict(item, id=fid, report_id=r["id"], at=r["at"], source=r["source"],
                                  reference=r["reference"]))
    steps = {e["step"]: e for e in (marks or {}).get("steps", ())}
    whole = []
    for f in facts:
        if f["field"] != "completed" or f["value"] is not True:
            continue
        if "step" in f:
            steps.setdefault(f["step"], dict(f, action="done"))
        else:
            whole.append(f)
    count = target.pop("count")
    step_result = count and all(i in steps for i in range(1, count + 1))
    if marks and marks["complete"]:
        final, via = marks, marks["via"]
    elif whole:
        final, via = whole[-1], "report"
    elif step_result:
        final, via = max(steps.values(), key=lambda x: x["at"] or ""), "all_steps"
    else:
        final, via = {}, None
    return dict(target, source=("mixed" if reports and marks else "user_report" if reports else "user_mark"),
                via=via, complete=bool(final), at=final.get("at"), id=final.get("id"),
                steps=list(steps.values()), revision=(marks or {}).get("revision", 0),
                reports=[{k: r[k] for k in ("id", "reference", "at", "source", "statement", "retract")}
                         for r in reports], facts=facts, completion_ids=[x["id"] for x in whole])


def completion(profile, record):
    """Read current execution assertions, never quoted quantities or inferred profit."""
    try:
        return _resolve(profile, record, [*_reports(profile), *_legacy(profile)])
    except (KeyError, TypeError, ValueError, OSError, AttributeError):
        return None


def history(profile):
    """Return declared attempts even without journal rows, marks, fills or ledger entries."""
    import desk_progress

    reports = [*_reports(profile), *_legacy(profile)]
    records = {}
    for item in reports:
        target = item["target"]
        if target:
            records[target["attempt_id"]] = _archived(profile, target)
    for path in desk_progress.history(profile):
        try:
            aid, record = desk_progress.reopen(profile, path)
            records[aid] = record
        except (KeyError, TypeError, ValueError, OSError, AttributeError):
            continue
    return [(r, state) for r in records.values() if (state := _resolve(profile, r, reports))]

