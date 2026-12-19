"""Atomic delivery of the existing archive CSV format, shared by both producers."""
import csv
import gzip
import hashlib
import io
import json
import os
from datetime import datetime, timezone
from uuid import uuid4


def now():
    return datetime.now(timezone.utc)


def atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(uuid4().hex + ".partial")
    try:
        with tmp.open("xb") as out:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def encode(obj):
    return json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def save(path, obj):
    atomic(path, encode(obj))


def read(path):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def pack(rows):
    buf = io.StringIO(newline="")
    csv.writer(buf).writerows(rows)
    return gzip.compress(buf.getvalue().encode(), mtime=0)


def record(league, source, key, stamp, data):
    if datetime.fromisoformat(stamp).tzinfo is None:
        raise ValueError(f"Missing time zone for {source} {key}")
    # Retain v1 key formatting, including spaces in composite keys.
    return league, source, json.dumps(key), stamp, json.dumps(data, allow_nan=False)
