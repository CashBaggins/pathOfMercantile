"""Private user declarations. Execution authority is independent of receipt ownership.

Only a trusted caller may supply reviewed, explicit player statements. No text
inference, transcript import, payment, order, balance or settlement side effects.
The immutable input is the correction record. All views are derived from it
and the existing desk marks, never another set of editable completion flags.
"""
import json
import math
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
    gameplay = (record.get("gold_read") or {}).get("session") or record.get("gameplay")
    if gameplay is not None and (not isinstance(gameplay, str) or not gameplay.strip()):
        raise ValueError("Invalid gameplay identity")
    if record.get("gameplay") and record["gameplay"] != gameplay:
        raise ValueError("Conflicting gameplay identities")
    return dict(session=record["session"], scan_id=record["scan_id"], alert=record["timestamp"],
                gameplay=gameplay, attempt_id=aid,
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
                or type(item.get("value")) is float and not math.isfinite(item["value"])
                or any(not isinstance(item[k], str) for k in ("qualifier", "unit") if k in item)):
            raise ValueError("Supply the stated value and any unit or qualifier")
        if "step" in item and (type(item["step"]) is not int or item["step"] < 1
                               or target and target["count"] and item["step"] > target["count"]):
            raise ValueError("Invalid step for this plan")
        if item["field"] == "result" and item["value"] not in ("profit", "loss", "break_even"):
            raise ValueError("Use the stated result or specify the exact movement separately")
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
        path = _directory(profile) / (rid + ".json")
        if path.is_file():
            existing = json.loads(path.read_bytes())
            if {k: v for k, v in existing.items() if k != "subject"} != item:
                raise ValueError("Conflicting correction")
            return rid
        # Corrections made before attribution travel with their one original
        # declaration. Linking that source never revives withdrawn facts.
        candidates = [completion(profile, record)] if target else unlinked(profile)
        prior = [r for r in candidates if r and set(retract) <= {x["id"] for x in r["facts"]}]
        if len(prior) != 1:
            raise ValueError("Correction needs active facts for a single subject")
        if not target:
            item["subject"] = prior[0]["id"]
    _save(profile, rid, item)
    return rid


def link(profile, report_id, record):
    """Resolve a previously unattached declaration once, keeping the original intact."""
    target = _identity(profile, record)
    item = next((r for r in _reports(profile) if r["id"] == report_id and not r.get("subject")), None)
    if not item or item["target"] and item["target"] != target:
        raise ValueError("Unknown statement or already assigned elsewhere")
    if not item["target"]:
        pending = next((r for r in unlinked(profile) if r["id"] == report_id), None)
        if pending is None:
            raise ValueError("Statement changed during assignment")
        _facts([{k: f[k] for k in ("field", "value", "unit", "qualifier", "step") if k in f}
                for f in pending["facts"]], target)
    _save(profile, "link-" + report_id, dict(id=report_id, target=target))


_READ_ERRORS = (KeyError, ValueError, TypeError, AttributeError, OSError, IndexError)


def _files(profile, errors):
    folder = _directory(profile)
    for path in sorted(folder.glob("*.json")):
        if path.name.startswith("link-"):
            continue
        try:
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
            if (item["source"] not in ("desk", "conversation", "recording") or not item["statement"]
                    or "subject" in item and not isinstance(item["subject"], str)):
                raise ValueError("Unknown provenance")
            _facts(item["facts"], item["target"])
            if item["target"]:
                target = item["target"]
                if (not isinstance(target.get("attempt_id"), str) or not isinstance(target["session"], str)
                        or type(target["scan_id"]) is not int or type(target["count"]) is not int
                        or target.get("plan_id") is not None and not isinstance(target["plan_id"], str)
                        or target.get("gameplay") is not None and not isinstance(target["gameplay"], str)):
                    raise ValueError("Incomplete attempt")
                utc(target["alert"])
            if item["at"] is not None:
                utc(item["at"])
            if not all(isinstance(fid, str) for fid in item["retract"]):
                raise ValueError("Unknown correction target")
        except _READ_ERRORS:
            if errors is not None:
                errors.append(path.stem)
            continue
        yield item


def _reports(profile, errors=None):
    rows = {r["id"]: r for r in _files(profile, errors)}
    for r in rows.values():
        if r.get("subject"):
            subject = rows.get(r["subject"])
            if not subject or subject.get("subject"):
                if errors is not None:
                    errors.append(r["id"])
                continue
            r["target"] = subject["target"]
        yield r


def _active(reports):
    removed = {fid for r in reports for fid in r["retract"]}
    for r in reports:
        for i, item in enumerate(r["facts"]):
            fid = key("fact/v1", r["id"], i)
            if fid not in removed:
                yield dict(item, id=fid, report_id=r["id"], at=r["at"], source=r["source"],
                           reference=r["reference"])


def unlinked(profile):
    groups = {}
    for item in _reports(profile):
        if not item["target"]:
            groups.setdefault(item.get("subject", item["id"]), {})[item["id"]] = item
    return [dict(group[rid], facts=list(_active(group.values())), reports=list(group.values()))
            for rid, group in groups.items()]


def _archived(profile, target):
    import scan_planner

    record = dict(session=target["session"], scan_id=target["scan_id"], timestamp=target["alert"])
    if target.get("gameplay"):
        record["gold_read"] = {"session": target["gameplay"]}
    try:
        path = scan_planner.path(profile, target["session"], target["scan_id"])
        saved = json.loads(path.with_suffix(".result.json").read_bytes())
        candidate = _identity(profile, saved)
        if (candidate["attempt_id"] == target["attempt_id"] and
                all(not target.get(k) or not candidate.get(k) or target[k] == candidate[k]
                    for k in ("gameplay", "plan_id"))):
            if target.get("gameplay") and not candidate.get("gameplay"):
                saved = dict(saved, gameplay=target["gameplay"])
            return saved
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        pass
    return record


def _legacy(profile, only=None):
    """Version 1 Reported gains are already reviewed. Do not infer a speaker for other rows."""
    p = Path(profile)
    try:
        raw = json.loads((p / "live" / "discovery-outcomes.json").read_bytes())
        meta = json.loads((p / "league.json").read_bytes())
        if raw["version"] != 1 or any(raw[k] != meta[k] for k in ("league", "start_utc")):
            return
        groups = {}
        for r in raw["rows"]:
            if (not isinstance(r, dict) or not isinstance(r.get("session"), str)
                    or type(r.get("scan")) is not int or not isinstance(r.get("alert_utc"), str)):
                continue
            groups.setdefault((r["session"], r["scan"], r["alert_utc"]), []).append(r)
        for (session, scan, at), group in groups.items():
            if only is not None and (session, scan, at) != (only.get("session"), only.get("scan_id"), only.get("timestamp")):
                continue
            r = group[0]
            if (r.get("basis") != "Reported" or not isinstance(r.get("source"), str)
                    or not r["source"].strip() or any(other != r for other in group)):
                continue
            try:
                target = _identity(profile, dict(session=session, scan_id=scan, timestamp=at))
            except _READ_ERRORS:
                continue
            saved = _archived(profile, target)
            if not r.get("route") or sum(r["route"] == x.get("route")
                                         for x in saved.get("plan", {}).get("candidates", [])) != 1:
                continue
            facts = [dict(field="completed", value=True), dict(field="result", value="profit")]
            if r.get("estimate_div") is not None:
                if (type(r["estimate_div"]) not in (int, float) or not r["estimate_div"] > 0
                        or not math.isfinite(r["estimate_div"])):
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
    try:
        marks = read_marks(profile, record) if read_marks and target["plan_id"] else None
    except _READ_ERRORS:
        marks = None
    if marks and any(marks.get(k) != v for k, v in target.items() if k != "count"):
        marks = None
    reports = sorted((r for r in reports if r["target"] and r["target"]["attempt_id"] == target["attempt_id"]
                      and all(r["target"][k] == target[k] for k in ("session", "scan_id"))
                      and utc(r["target"]["alert"]) == utc(target["alert"])
                      and all(not r["target"].get(k) or not target.get(k) or r["target"][k] == target[k]
                              for k in ("plan_id", "gameplay"))), key=lambda r: (r["at"] or "", r["id"]))
    if not reports and not marks:
        return None
    # A stored plan identity and step count survive loss of the quote file.
    # Never combine steps from two different plan revisions.
    versions = {(r["target"].get("plan_id"), r["target"]["count"]) for r in reports if r["target"].get("plan_id")}
    if not target["plan_id"] and len(versions) == 1:
        target["plan_id"], target["count"] = next(iter(versions))
    sessions = {r["target"]["gameplay"] for r in reports if r["target"].get("gameplay")}
    if len(sessions) == 1 and not target["gameplay"]:
        target["gameplay"] = next(iter(sessions))
    facts = list(_active(reports))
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
        issues = []
        state = _resolve(profile, record, [*_reports(profile, issues), *_legacy(profile, only=record)])
        if state and issues:
            state["read_issues"] = issues
        return state
    except (KeyError, TypeError, ValueError, OSError, AttributeError):
        return None


def history(profile):
    """Return declared attempts even without journal rows, marks, fills or ledger entries."""
    issues = []
    result = _history(profile, [*_reports(profile, issues), *_legacy(profile)])
    if issues:
        for _, state in result:
            state["read_issues"] = issues
    return result


def _history(profile, reports):
    import desk_progress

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
    return [(r, state) for aid, r in records.items()
            if (state := _resolve(profile, r, reports)) and state["attempt_id"] == aid]


def _stamp(path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


class Snapshot:
    """Poll immutable input directories, not every archived plan on each pass."""

    def __init__(self, profile):
        self.profile = Path(profile)
        self.stamp = None
        self.states = {}
        self.unassigned = []
        self.errors = []

    def refresh(self, previous):
        live = self.profile / "live"
        self.errors = []
        try:
            stamp = (_stamp(live / "trade-reports"), _stamp(live / "discovery-outcomes.json"),
                     _stamp(live / "plans"),
                     sorted((p.name, _stamp(p)) for p in (live / "step-marks").glob("*")))
            if stamp == self.stamp:
                return
            items = [*_reports(self.profile, self.errors), *_legacy(self.profile)]
            current = {s["attempt_id"]: s for _, s in _history(self.profile, items)}
            active = {f["report_id"] for f in _active(items)}
            self.unassigned = sorted({r.get("subject", r["id"]) for r in items
                                      if not r["target"] and r["id"] in active})
        except _READ_ERRORS:
            self.errors.append("declaration source unavailable")
            current = {}
        # An older or missing stream is not a player correction. A real Undo
        # advances revision. Report corrections leave prior IDs in the stream.
        for aid, prior in {**previous, **self.states}.items():
            new = current.get(aid)
            if not isinstance(prior, dict) or prior.get("attempt_id") != aid:
                self.errors.append(aid)
                continue
            immutable = {r["id"] for r in prior.get("reports", []) if isinstance(r, dict)
                         and r.get("id") and r.get("source") != "reviewed"}
            if (not new or new["revision"] < prior.get("revision", 0) or
                    not immutable <= {r["id"] for r in new["reports"]}):
                current[aid] = prior
                self.errors.append(aid)
        self.states = current
        self.stamp = None if self.errors else stamp
