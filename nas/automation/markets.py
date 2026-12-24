"""Public hourly collector, isolated from PostgreSQL, wallets and game input."""
import time
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests

from archive_wire import now, read, save
from market_signals import forecast
from market_store import API, HOUR, interval, load, observation, save_once, series, stamp

if __package__:
    from .collector import cooldown
else:
    from collector import cooldown

CATALOG = "https://repoe-fork.github.io/poe2/base_items.json"
AGENT = "OAuth pathofmercantile/1.0.0 (contact: https://github.com/CashBaggins/pathOfMercantile/issues)"


def unavailable(response, slot, previous, at):
    """A first request seconds after close can precede CDN publication."""
    attempts = previous.get("attempts", 0) + 1
    minutes = 1440
    if response.status_code == 404 and at.timestamp() - slot < 24 * HOUR:
        minutes = (5, 15, 60)[min(attempts - 1, 2)]
    retry = at + timedelta(minutes=minutes)
    hint = response.headers.get("Retry-After", "")
    if isinstance(hint, str) and hint:
        try:
            until = at + timedelta(seconds=int(hint)) if hint.isdecimal() else parsedate_to_datetime(hint)
            retry = max(retry, until)
        except (ValueError, TypeError, OverflowError):
            pass
    return dict(error="History unavailable", status=response.status_code, attempts=attempts,
                last_attempt=at.isoformat(), retry=retry.isoformat())


def publish(folder, config, hours, missing, session, at, state, clock):
    end = hours.stop
    gaps = [t for t in missing if t >= end - 24 * HOUR]
    state.pop("partial", None)
    if len(hours) < 24 or len(gaps) > 1 or end - HOUR in gaps:
        return
    gap = gaps[0] if gaps else None
    kind = "partial" if gaps else "forecasts"
    board = folder / kind / f"{end}.json.gz"
    if not board.is_file():
        catalog = labels(folder, session, at, state)
        save_once(folder, forecast(folder, config, end, catalog, clock, gap=gap))
    if gap is not None:
        state["partial"] = dict(slot=end, missing_hours=gaps, observed_hours=23)
    elif state.get("forecast") != end:
        report = load(board)
        state.update(forecast=end, published=report["seen"], signals=len(report["rows"]),
                     unknown=len({r["item"] for r in report["rows"] if not r["name"]}))


def labels(folder, session, at, state):
    path = folder / "catalog.json"
    saved = read(path)
    if not state.get("catalog_retry") or at >= datetime.fromisoformat(state["catalog_retry"]):
        try:
            response = session.get(CATALOG, timeout=(5, 30))
            response.raise_for_status()
            updated = {k: v["name"] for k, v in response.json().items()
                       if isinstance(v.get("name"), str) and v["name"]}
            if not updated:
                raise ValueError("Empty item catalog")
            save(path, updated)
            saved = updated
            state.update(catalog_retry=(at + timedelta(days=1)).isoformat(), catalog_error=None)
        except Exception as error:
            state.update(catalog_retry=cooldown(error, at), catalog_error=str(error))
    return saved


def tick(root, config, session, clock=now, sleep=time.sleep, batch=12):
    folder = series(root, config)
    path = folder / "status.json"
    state = read(path)
    at = clock()
    hours = interval(config, at)
    state.update(league=config["league"], heartbeat=at.isoformat(), expected=len(hours))
    save(path, state)
    missing = [t for t in hours if not (folder / "hours" / f"{t}.json.gz").is_file()]
    delayed = state.setdefault("deferred", {})
    for key in delayed.keys() - {str(t) for t in missing}:
        del delayed[key]  # A verified file may have arrived outside this worker.
    try:
        if not hours or (state.get("retry_at") and datetime.fromisoformat(state["retry_at"]) > at):
            return
        # Catch up recent hours first. A pruned historical page must never pin
        # the cursor and starve current collection or later recoverable gaps.
        due = [t for t in reversed(missing) if str(t) not in delayed or
               at >= datetime.fromisoformat(delayed[str(t)]["retry"])]
        for index, t in enumerate(due[:batch]):
            if index:
                sleep(2)
            response = session.get(API + str(t), timeout=(5, 25))
            if response.status_code in (404, 410):
                delayed[str(t)] = unavailable(response, t, delayed.get(str(t), {}), clock())
                break
            response.raise_for_status()
            try:
                obj = observation(config, t, response.json(), clock())
            except (KeyError, TypeError, ValueError) as exc:
                delayed[str(t)] = dict(error=str(exc), retry=(at + timedelta(hours=1)).isoformat())
                break
            if obj is None:
                delayed[str(t)] = dict(error="Waiting for published digest", retry=stamp(hours.stop + HOUR))
                continue
            save_once(folder, obj)
            missing.remove(t)
            delayed.pop(str(t), None)
            state.update(heartbeat=clock().isoformat(), last_download=t)
            save(path, state)
        state.update(error=None, retry_at=None)
        publish(folder, config, hours, missing, session, at, state, clock)
    except Exception as error:
        state.update(error=str(error), retry_at=cooldown(error, clock()))
        print("Market research retry", state["retry_at"], error)
    finally:
        state.update(heartbeat=clock().isoformat(), downloaded=len(hours) - len(missing),
                     missing=len(missing), oldest_gap=stamp(missing[0]) if missing else None,
                     latest=stamp(hours.stop) if hours and hours[-1] not in missing else None)
        save(path, state)


if __name__ == "__main__":
    with requests.Session() as client:
        client.headers["User-Agent"] = AGENT
        while True:
            tick(Path("/markets"), read(Path("config.json")), client)
            time.sleep(60)
