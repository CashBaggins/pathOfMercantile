"""League reference data shared by the manual wallet and scheduled collector."""
import math
from datetime import datetime, timezone, timedelta

API = "https://poe.ninja/poe2/api/economy/exchange/current/overview"


def league_clock(config, now):
    start = datetime.fromisoformat(config["start_utc"])
    end = config.get("end_utc")
    seconds = int((now - start).total_seconds())
    if seconds < 0 or (end and now >= datetime.fromisoformat(end)):
        raise ValueError("Outside this league's date range. Check league.json.")
    return {"league_day": 1 + seconds // 86400, "elapsed_seconds": seconds,
            "seconds_to_end": int((datetime.fromisoformat(end) - now).total_seconds()) if end else None}


def overview_rates(data, category):
    if data["core"]["primary"] != "divine":
        raise ValueError("Unexpected benchmark currency")
    names = {item["id"]: item["name"] for item in data["items"]}
    rates = {}
    for line in data["lines"]:
        value = line.get("primaryValue")
        if value and value > 0 and math.isfinite(value) and line["id"] in names:
            rates[names[line["id"]]] = value
    if not rates:
        raise ValueError(f"No reference prices for {category}")
    if category == "Currency":
        ex_per_div = data["core"]["rates"]["exalted"]
        if not math.isfinite(ex_per_div) or ex_per_div <= 0:
            raise ValueError("Invalid Exalted rate")
        rates["Divine Orb"] = 1
        rates["Exalted Orb"] = 1 / ex_per_div
    return rates


def daily_rows(name, data, start, end, now):
    if data["item"]["name"] != name or data["core"]["primary"] != "divine":
        raise ValueError("Wrong item or benchmark returned")
    rows = []
    for pair in data["pairs"]:
        for entry in pair["history"]:
            stamp = datetime.fromisoformat(entry["timestamp"]).astimezone(timezone.utc)
            if stamp.time() != datetime.min.time():
                raise ValueError("Expected daily UTC buckets")
            # Keep the launch day's partial bucket without inventing a pre-launch tick.
            if stamp + timedelta(days=1) <= start or stamp >= end:
                continue
            rate, volume = entry.get("rate"), entry.get("volumePrimaryValue")
            if rate is None or rate == 0:
                continue
            if not math.isfinite(rate) or rate < 0:
                raise ValueError("Invalid daily rate")
            if volume is not None and (not math.isfinite(volume) or volume < 0):
                raise ValueError("Invalid daily volume")
            rows.append((name, stamp.date().isoformat(), pair["id"], rate, volume, now.isoformat()))
    if not rows:
        raise ValueError("No daily rates in this league window")
    return rows
