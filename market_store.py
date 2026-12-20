"""Immutable hourly exchange observations and dated research forecasts."""
import gzip
import json
from datetime import datetime, timezone

from archive_wire import atomic, digest, encode

HOUR = 3600
FIELDS = ("volume_traded", "lowest_stock", "highest_stock", "lowest_ratio", "highest_ratio")
REALM = "poe2"
API = "https://web.poecdn.com/api/currency-exchange/poe2/"


def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def series(root, config):
    # The same league name may be reused with a different start time.
    return root / digest(encode([REALM, config["league"], config["start_utc"]]))[:20]


def boundary(value):
    at = datetime.fromisoformat(value)
    if at.tzinfo is None:
        raise ValueError("League times need UTC offsets")
    return int(at.timestamp()) // HOUR * HOUR


def interval(config, at):
    end = int(at.timestamp()) // HOUR * HOUR
    if config.get("end_utc"):
        # Include a partially active last hour only after the hour closes.
        last = datetime.fromisoformat(config["end_utc"])
        end = min(end, boundary(config["end_utc"]) + (HOUR if last.timestamp() % HOUR else 0))
    return range(boundary(config["start_utc"]), end, HOUR)


def observation(config, hour, data, seen):
    cursor = data["next_change_id"]
    if cursor == hour:
        return None  # GGG has not released this hour yet.
    if cursor != hour + HOUR or hour not in interval(config, seen):
        raise ValueError("Unexpected exchange hour or cursor")
    if not isinstance(data["markets"], list) or not data["markets"]:
        raise ValueError("Empty realm response, cannot confirm league coverage")
    pairs, keys = [], set()
    for market in data["markets"]:
        if market["league"] != config["league"]:
            continue
        a, b = market["market_pair"]
        if not all(isinstance(x, str) and x.startswith("Metadata/") for x in (a, b)) or a == b:
            raise ValueError("Invalid market identifiers")
        key = tuple(sorted((a, b)))
        if market["market_id"] != a + "|" + b or key in keys:
            raise ValueError("Ambiguous exchange pair")
        keys.add(key)
        row = [a, b]
        for field in FIELDS:
            values = market[field]
            if set(values) != {a, b} or any(type(v) is not int or v < 0 for v in values.values()):
                raise ValueError("Invalid market field " + field)
            row.extend([values[a], values[b]])
        if bool(row[2]) != bool(row[3]):
            raise ValueError("One-sided trade volume")
        pairs.append(row)
    return dict(version=1, kind="hours", realm=REALM, league=config["league"],
                start_utc=config["start_utc"], slot=hour, seen=seen.isoformat(),
                end=cursor, pairs=sorted(pairs))


def save_once(folder, obj):
    path = folder / obj["kind"] / (str(obj["slot"]) + ".json.gz")
    if path.exists():
        if load(path) != obj:
            raise ValueError(f"Conflicting research record {path.name}")
        return
    body = encode(obj)
    atomic(path, gzip.compress(body, compresslevel=3, mtime=0))


def load(path):
    with gzip.open(path, "rb") as stream:
        body = stream.read(32 * 1024**2 + 1)
    if len(body) > 32 * 1024**2:
        raise ValueError("Oversize exchange archive record")
    obj = json.loads(body)
    if (obj["kind"] != path.parent.name or obj["version"] != 1 or obj["realm"] != REALM
            or type(obj["slot"]) is not int or obj["slot"] % HOUR
            or path.name != str(obj["slot"]) + ".json.gz"):
        raise ValueError("Unexpected research record")
    seen = datetime.fromisoformat(obj["seen"])
    if seen.tzinfo is None or seen.timestamp() < obj["slot"] + (HOUR if obj["kind"] == "hours" else 0):
        raise ValueError("Invalid observation time")
    return obj
