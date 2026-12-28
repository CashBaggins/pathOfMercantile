"""Single-order route choices. The tracker owns all order state and settlement."""
from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3
from uuid import uuid4

import desk_assessment
import desk_observer
import execution_evidence
import execution_shadow
import scan_planner
import scan_protocol


def supported(record):
    return (
        scan_planner.planned(record.get("session"))
        and record.get("execution_model") == 2
        and desk_assessment.official(record)
        and record["plan"]["mode"] == "refresh"
    )


def read(profile, current, displayed):
    """Load original terms and tracker state in one snapshot, across desk sessions."""
    path = execution_shadow.folder(profile) / "journal.sqlite3"
    if not path.is_file():
        return {}
    scope = execution_evidence.key("local", str(profile.resolve()).casefold())
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.05)) as db:
        if db.execute("pragma application_id").fetchone()[0] != 0x45455831:
            raise ValueError("Wrong order journal")
        rows = db.execute(
            """
            SELECT id, alert, result FROM latest JOIN attempts ON attempts.id=latest.attempt
            WHERE scope=? AND json_type(result,'$.route')='object' AND
              (id IN (?,?) OR json_extract(result,'$.route.open')=1 OR json_extract(result,'$.route.watch')=1)
            ORDER BY json_extract(result,'$.alert_utc') DESC, id
        """,
            (scope, current, displayed),
        )
        result = {}
        for key, alert, body in rows:
            original, view = json.loads(alert), json.loads(body)
            if not supported(original):
                continue
            route = view["route"]
            if (
                view.get("schema") != "execution-shadow/v1"
                or key != desk_observer.attempt(profile, original)
                or view["attempt_id"] != key
                or view["scan"] != original["scan_id"]
                or execution_evidence.utc(view["alert_utc"]) != execution_evidence.utc(original["timestamp"])
                or not route["plan_id"]
                or [leg["terms"] for leg in route["legs"]] != original["best_loop"]["orders"]
                or len({leg["post_id"] for leg in route["legs"]}) != len(route["legs"])
                or route["disposition"] not in ("offered", "selected", "passed", "abandoned", "completed")
                or not isinstance(route["open"], bool)
                or not isinstance(route["watch"], bool)
                or route["open"] != (route["disposition"] in ("offered", "selected"))
                or not isinstance(route.get("outstanding"), list)
                or not isinstance(view.get("orders"), list)
                or "selection" not in route
                or not view.get("status")
                or any(not leg.get("leg_id") or not leg["post_id"] for leg in route["legs"])
            ):
                raise ValueError("Route identity conflict")
            result[key] = (original, view)
        return result


def recheck_source(original, view):
    return dict(session=original["session"], scan_id=original["scan_id"], timestamp=original["timestamp"],
                attempt_id=view["attempt_id"], plan_id=view["route"]["plan_id"])


def verify_recheck(profile, request):
    """Rebind New prices to the journal at launch. Only route intent is reusable."""
    source = request["recheck"]
    key = source["attempt_id"]
    try:
        original, view = read(profile, key, key)[key]
        route = view["route"]
        if (source == recheck_source(original, view) and original["scan_id"] <= request["previous"]
                and route["open"] and pending(profile, original, route) not in ("pass", "abandon")
                and not original.get("coverage") and not original.get("problem")
                and original["plan"]["candidates"] == [request["selected"]]
                and [[o["give"], o["take"]] for o in original["best_loop"]["orders"]]
                == request["selected"]["legs"]):
            return
    except (sqlite3.Error, OSError, TypeError, KeyError, ValueError, IndexError, AttributeError) as exc:
        raise ValueError("Cannot verify the saved plan. Check the order journal.") from exc
    raise ValueError("Saved plan changed or closed. Review the plan before rechecking.")


def directory(profile, original):
    return scan_planner.path(profile, original["session"], original["scan_id"]).with_suffix(".intent")


def pending(profile, original, route):
    # The producer files only describe choices awaiting acknowledgment. On a
    # restart do not emit another choice or infer a posting from these files.
    if not route["open"]:
        return None
    events = list(directory(profile, original).glob("*.json"))
    for path in events:
        event = scan_protocol.read(path)
        if (
            event["version"] != 1
            or event["id"] != path.stem
            or event["alert"] != original["timestamp"]
            or event["session"] != original["session"]
            or event["scan_id"] != original["scan_id"]
        ):
            raise ValueError("Unmatched route choice")
        if event["decision"] in ("pass", "abandon") or not route["selection"]:
            return event["decision"]
    # Every immutable file is ingested once. A pending reaffirmation must
    # not produce a second event on restart or repeated clicks.
    if len(events) > len(route.get("decisions", ())):
        return "resume"
    return None


class Plans:
    def __init__(self):
        self.rows = {}
        self.queued = {}
        self.key = None
        self.problem = ""
        self.profile = None
        self.restored = False

    @staticmethod
    def snapshot(profile, current, displayed):
        try:
            rows = read(profile, current, displayed)
            queued = {
                k: choice
                for k, (original, v) in rows.items()
                if (choice := pending(profile, original, v["route"]))
            }
            return rows, queued
        except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
            return None

    def poll(self, desk, profile):
        self.apply(desk, profile, self.snapshot(profile, desk.attempt_key, self.key))

    def apply(self, desk, profile, snapshot):
        self.profile = profile
        if snapshot is None:
            self.problem = "Journal unavailable or inconsistent. Last reading only."
            return
        rows, queued = snapshot
        if ((desk.attempt_key in rows and rows[desk.attempt_key][0] != desk.record)
                or (self.key and self.key in self.rows and self.key not in rows)):
            self.problem = "Journal unavailable or inconsistent. Last reading only."
            return
        self.rows, self.queued, self.problem = rows, queued, ""
        if not self.restored and self.rows:
            # Opening a window is not a decision. An offer alone cannot take over the desk.
            key = next((k for k in self.available() if self.pinned(k)), None)
            if (key and desk.view == "main" and desk.edit is None and not desk.active
                    and not desk.discovery_selected and desk.shelf is None):
                desk.view, self.key, desk.offset = "route", key, 0
            self.restored = True

    def pinned(self, key):
        route = self.rows[key][1]["route"]
        return bool(
            key in self.queued
            or route["selection"]
            or route["outstanding"]
            or self.rows[key][1]["status"] == "review"
        )

    def reference_only(self, key):
        return key in self.rows and (
            not self.rows[key][1]["route"]["open"]
            or self.queued.get(key) in ("pass", "abandon")
            or bool(self.problem)
        )

    def available(self):
        return sorted(
            (k for k, (_, v) in self.rows.items() if v["route"]["open"] or v["route"]["watch"]),
            key=lambda k: not self.pinned(k),
        )

    def choose(self, key, decision):
        """Dispatch only on an explicit click bound to the displayed attempt."""
        if self.problem or key not in self.rows or key in self.queued:
            return False
        original, view = self.rows[key]
        route = view["route"]
        if not route["open"] or decision not in ("select", "resume", "pass", "abandon"):
            return False
        if decision in ("resume", "abandon") and route["disposition"] != "selected":
            return False
        if decision == "select" and route["disposition"] != "offered":
            return False
        try:
            folder = directory(self.profile, original)
            if pending(self.profile, original, route):
                return False
            at = datetime.now(timezone.utc)
            if at < datetime.fromisoformat(original["timestamp"]):
                raise ValueError("Quote time is ahead of the desk")
            event = dict(
                version=1,
                id=uuid4().hex,
                session=original["session"],
                scan_id=original["scan_id"],
                alert=original["timestamp"],
                at=at.isoformat(),
                decision=decision,
            )
            folder.mkdir(parents=True, exist_ok=True)
            scan_protocol.write(folder / (event["id"] + ".json"), event)
        except (ValueError, OSError, TypeError, KeyError):
            self.problem = "Could not save choice. Check journal and clock."
            return False
        self.queued[key] = decision
        return True
