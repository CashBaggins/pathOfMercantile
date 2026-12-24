"""Ephemeral editor readings for a local GUI. No trade or wallet writes."""

from datetime import datetime, timezone
from fractions import Fraction
import json
import os
import threading

from .archive import capture_folder
from .editor import FIELDS, SCHEMA, Reader, reference
from .reader import validate_crop

# At 2 Hz a missed tick must retire the previous comparison.
LIFETIME = 0.85


def now():
    return datetime.now(timezone.utc)


def path_for(profile):
    return capture_folder(profile) / "editor-latest.json"


def age(at, when):
    return (when - datetime.fromisoformat(at)).total_seconds()


def latest(profile, session, *, when=None):
    """Read once on each refresh. Forget any previous result on None or not ready."""
    try:
        row = json.loads(path_for(profile).read_bytes())
        if (
            not isinstance(row, dict)
            or not session
            or row["session"] != session
            or row["schema"] != SCHEMA
        ):
            return None
        elapsed = age(row["at"], when or now())
        if not 0 <= elapsed <= LIFETIME:
            return None
        return dict(row, age_ms=round(1000 * elapsed))
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return None


def check_args(profile, session, *, when=None):
    """Read immediately before comparison. Empty means no reliable check."""
    row = latest(profile, session, when=when)
    if not row or row.get("ready") is not True or row.get("state") != "stable":
        return None
    observed = row.get("observed")
    if not isinstance(observed, dict) or set(observed) != set(FIELDS):
        return None
    if any(
        not isinstance(observed[k], int)
        or isinstance(observed[k], bool)
        or observed[k] <= 0
        for k in ("requested", "offered", "fee")
    ):
        return None
    if (
        not all(isinstance(observed[k], str) and observed[k] for k in ("give", "take"))
        or observed["give"] == observed["take"]
    ):
        return None
    try:
        if not row["visible"] or not row["highlighted"] or row["gap"]:
            return None
        for key in FIELDS:
            field = row["fields"][key]
            if field["reason"] or field["value"] != observed[key]:
                return None
        rate = row.get("displayed_rate")
        if rate is not None:
            market = row["fields"]["market"]
            want, have = market["value"].split(":")
            if (
                market["reason"]
                or Fraction(want) / Fraction(have) != Fraction(rate)
                or Fraction(rate) <= 0
            ):
                return None
        return dict(observed=observed, displayed_rate=rate)
    except (AttributeError, KeyError, TypeError, ValueError, ZeroDivisionError):
        return None


class Feed:
    """Single latest reading. A gap invalidates even an in-flight decoder."""

    def __init__(self, profile, session):
        self.session = session
        self.path = path_for(profile)
        self.lock = threading.Lock()
        self.reader = None
        self.previous = None
        self.invalid_before = None
        self.pending = None
        self.frames = self.ready = self.failures = 0
        self.state = "waiting"
        self.fault = self.last = None

    def open(self):
        self.reader = None
        try:
            self.reader = Reader(self.path.with_name("editor.npz"))
        except Exception as exc:
            self.error(exc)
        self.clear("waiting" if self.reader else "unavailable")

    def error(self, exc):
        self.failures += 1
        self.fault = type(exc).__name__

    def health(self):
        return dict(
            state=self.state,
            at=self.last,
            frames=self.frames,
            confirmed=self.ready,
            errors=self.failures,
            fault=self.fault,
        )

    def _write(self, data):
        self.last = data["at"]
        self.state = data["state"]
        try:
            path = self.path
            tmp = path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(
                    dict(data, schema=SCHEMA, session=self.session),
                    allow_nan=False,
                    separators=(",", ":"),
                ),
                encoding="utf-8",
            )
            os.replace(tmp, path)
        except Exception as exc:
            self.previous = None
            self.state = "write_failed"
            self.error(exc)

    def invalidate(self, state):
        # The guarded producer never waits for disk. Reject older queued frames
        # even if the reader returns to the panel before the worker wakes.
        with self.lock:
            self.previous = None
            self.invalid_before = now()
            self.pending = dict(
                at=self.invalid_before.isoformat(),
                state=state,
                visible=None,
                ready=False,
            )

    def flush(self):
        with self.lock:
            pending = self.pending
            self.pending = None
        if pending:
            self._write(pending)

    def clear(self, state):
        self.invalidate(state)
        self.flush()

    def consume(self, sample):
        if self.reader is None:
            return
        try:
            at = sample["at"]
            validate_crop(sample)
            view = self.reader.decode(
                reference(sample["pixels"]), pixels=sample["pixels"]
            )
            with self.lock:
                current = now()
                if self.invalid_before and age(at, self.invalid_before) > 0:
                    return
                self.pending = None
                self.frames += 1
                view.update(
                    at=at,
                    layout=sample["layout"],
                    digest=sample["digest"],
                    ready=False,
                    xywh=sample["xywh"],
                    gap=sample.get("gap"),
                )
                prev = self.previous
                self.previous = None
                if not 0 <= age(at, current) <= LIFETIME:
                    view.update(state="late", displayed_rate=None)
                elif view["state"] == "populated":
                    repeated = (
                        prev
                        and not sample.get("gap")
                        and prev["layout"] == view["layout"]
                        and prev["observed"] == view["observed"]
                        and 0.18
                        <= age(prev["at"], datetime.fromisoformat(at))
                        <= LIFETIME
                    )
                    view["first_matching"] = prev["first_matching"] if repeated else at
                    self.previous = view.copy()
                    if (
                        repeated
                        and age(view["first_matching"], datetime.fromisoformat(at))
                        >= 0.4
                    ):
                        view.update(
                            ready=True,
                            state="stable",
                            confirmed_since=view["first_matching"],
                        )
                        if view["displayed_rate"] != prev["displayed_rate"]:
                            view["displayed_rate"] = None
                        self.ready += 1
                    else:
                        view.update(state="changing", displayed_rate=None)
            self._write(view)
            self.flush()
        except Exception as exc:
            self.error(exc)
            self.clear("error")
