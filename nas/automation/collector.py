"""Public NAS worker. Only the price queue is writable. All scheduling is UTC."""
import time
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests

from archive_wire import atomic, digest, encode, now, pack, read, record, save
from market_reference import API, daily_rows, league_clock, overview_rates


def publish(folder, rows):
    packet = pack(rows)
    atomic(folder / (digest(packet) + ".csv.gz"), packet)


def history(league, name, response, start, at):
    rows = daily_rows(name, response.json(), start, at, at)
    stamp = at.isoformat()
    result = []
    seen = set()
    for item, day, quote, rate, volume, _ in rows:
        if (day, quote) in seen or not quote:
            raise ValueError("Ambiguous daily price")
        seen.add((day, quote))
        data = dict(item=item, day=day, quote=quote, rate=float(rate),
                    volume_primary=float(volume) if volume is not None else None, fetched_utc=stamp)
        result.append(record(league, "daily", [item, day, quote, stamp], stamp, data))
    result.append(record(league, "fetch", [name, stamp], stamp,
                         dict(item=name, url=response.url, checked_utc=stamp, row_count=len(rows))))
    return result


def cooldown(error, at):
    delay = 300
    if isinstance(error, requests.HTTPError) and error.response.status_code in (429, 503):
        value = error.response.headers.get("Retry-After", "")
        if value.isdecimal():
            delay = max(delay, int(value))
        elif value:
            try:
                delay = max(delay, (parsedate_to_datetime(value) - at).total_seconds())
            except (ValueError, TypeError, OverflowError):
                pass
    return (at + timedelta(seconds=delay)).isoformat()


def tick(folder, config, session, clock=now, sleep=time.sleep):
    path = folder / "collector.json"
    state = read(path)
    league = config["league"]
    if state and state["league"] != league:
        raise ValueError("Price queue belongs to another league")
    at = clock()
    state.update(league=league, heartbeat=at.isoformat())
    save(path, state)
    if state.get("retry_at") and datetime.fromisoformat(state["retry_at"]) > at:
        return
    start = datetime.fromisoformat(config["start_utc"])
    if at < start or (config.get("end_utc") and at >= datetime.fromisoformat(config["end_utc"])):
        state.update(error="Outside league dates")
        save(path, state)
        return
    day = at.date().isoformat()
    signature = digest(encode([sorted(config["categories"]), sorted(config["names"])]))
    changed = state.get("catalog_signature") != signature
    current_due = (changed or not state.get("current") or
                   at >= datetime.fromisoformat(state["current"]) + timedelta(minutes=30))
    daily_due = changed or (state.get("complete_day") != day and (
        not state.get("history_retry_at") or at >= datetime.fromisoformat(state["history_retry_at"])))
    if not current_due and not daily_due:
        return
    try:
        rates, sources, items = {}, {}, {}
        if current_due or not state.get("catalog"):
            for category in config["categories"]:
                response = session.get(API, params=dict(league=league, type=category), timeout=(5, 15))
                response.raise_for_status()
                data = response.json()
                rates.update(overview_rates(data, category))
                sources[category] = dict(url=response.url, http_date=response.headers.get("Date"))
                for item in data["items"]:
                    if item["name"] in config["names"] and item.get("detailsId"):
                        items[item["name"]] = [category, item["detailsId"]]
                sleep(0.5)
            stamp = clock()
            if not items:
                raise ValueError("No tracked items in the price catalog")
            snapshot = {**config["profile"], **league_clock(config, stamp),
                        "producer": "nas", "checked_utc": stamp.isoformat(),
                        "divine_per_unit": rates, "sources": sources}
            publish(folder, [record(league, "reference", stamp.isoformat(), stamp.isoformat(), snapshot)])
            if changed:
                # A completed day for the old catalog says nothing about new names.
                # Keep the per-item receipts so existing histories are not repeated.
                state.update(complete_day=None, history_retry_at=None, missing={})
            state.update(current=stamp.isoformat(), prices=len(rates), catalog=items,
                         categories=sorted(sources), catalog_signature=signature,
                         unpriced=sorted(set(config["names"]) - rates.keys()),
                         unlisted=sorted(set(config["names"]) - set(items)))
            save(path, state)
        if daily_due:
            done = state.setdefault("done", {})
            missing = {}
            for name, (category, key) in sorted(state["catalog"].items()):
                if done.get(name) == day:
                    continue
                sleep(0.6)
                response = session.get(API.rsplit("/", 1)[0] + "/details",
                                       params=dict(league=league, type=category, id=key), timeout=(5, 15))
                if response.status_code in (400, 404, 422, 500, 502, 504):
                    missing[name] = f"Details HTTP {response.status_code}"
                    continue
                response.raise_for_status()
                try:
                    rows = history(league, name, response, start, clock())
                except (KeyError, TypeError, ValueError) as error:
                    missing[name] = str(error)
                    continue
                publish(folder, rows)
                done[name] = day
                state.update(heartbeat=clock().isoformat())
                save(path, state)
            state.update(missing=missing)
            if missing:
                state.update(history_retry_at=(clock() + timedelta(hours=1)).isoformat())
            else:
                state.update(complete_day=day, history_retry_at=None)
        state.update(error=None, retry_at=None)
    except Exception as error:
        state.update(error=str(error), retry_at=cooldown(error, clock()))
        print("Collector retry", state["retry_at"], error)
    finally:
        state["heartbeat"] = clock().isoformat()
        save(path, state)


if __name__ == "__main__":
    with requests.Session() as client:
        client.headers["User-Agent"] = "PathOfMercantile/1 personal league history"
        while True:
            tick(Path("/prices"), read(Path("config.json")), client)
            time.sleep(60)
