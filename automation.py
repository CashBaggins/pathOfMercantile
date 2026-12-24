"""Desktop launcher for the Mercantile price, archive and recovery jobs."""
import argparse
import json
import math
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import archive_export as archive
import archive_sync
import wealth
import market_store
from market_signals import HUBS
from archive_wire import digest, encode, now, read, save
from ascan_settings import PROFILE, ROOT, WALLET_CATEGORIES, get_settings, read_json

WORKERS = archive.BUNDLE / "automation"


def configuration():
    from currency_tab import SAMPLE_ICONS, TIER_SLOTS
    profile = read_json(PROFILE / "league.json")
    extras = read_json(ROOT / "currency_extras.json")
    names = set(SAMPLE_ICONS) | set(TIER_SLOTS) | set(read_json(PROFILE / "my_currency.json"))
    for group, items in extras.items():
        if group != "Unquoted":
            names.update(items)
    return {**profile, "profile": profile, "categories": list(WALLET_CATEGORIES),
            "names": sorted(names - set(extras.get("Unquoted", {})))}


def release(config):
    paths = [WORKERS / name for name in
             ("compose.yaml", "install.sh", "Dockerfile", "collector.py", "maintenance.py", "003_reference.sql",
              "004_reviews.sql", "005_markets.sql", "markets.py")]
    paths += [archive.BUNDLE / "import.sql", ROOT / "archive_wire.py", ROOT / "market_reference.py",
              ROOT / "market_store.py", ROOT / "market_signals.py"]
    files = {p.name: p.read_bytes().replace(b"\r\n", b"\n") for p in paths}
    files["config.json"] = encode(config)
    files["manifest"] = "".join(f"{digest(data)}  {name}\n" for name, data in sorted(files.items())).encode()
    return files


def stage(target, files):
    archive.check_scripts(target)
    key = digest(files["manifest"])
    dest = target / "automation" / "releases" / key
    if not dest.exists():
        tmp = dest.with_name(uuid4().hex + ".partial")
        tmp.mkdir(parents=True)
        for name, data in files.items():
            (tmp / name).write_bytes(data)
        tmp.rename(dest)
    if {p.name for p in dest.iterdir()} != set(files) or any(
            (dest / name).read_bytes() != data for name, data in files.items()):
        raise ValueError(f"Release content mismatch at {dest}")
    return key


def remote_command(key, action):
    root = archive.REMOTE_SCRIPT.rsplit("/", 1)[0]
    command = (f"cd {root}/automation/releases/{key} && "
               f"echo '{key}  manifest' | sha256sum -c - && sha256sum -c manifest && "
               f"sudo bash ./install.sh {action}")
    return [*archive.SSH, command]


def scheduler(mode):
    subprocess.run(["powershell.exe", "-NoProfile", "-File",
                    str(ROOT / "schedule_sync.ps1"), "-Mode", mode,
                    "-Python", str(Path(sys.executable).with_name("pythonw.exe"))], check=True)


def research_report(jobs, config, detail=False):
    folder = market_store.series(jobs / "markets", config)
    state = read(folder / "status.json")
    if not state:
        print("Markets awaiting activation. Run python .\\automation.py markets")
        return int(detail)
    at = now()
    current = market_store.interval(config, at).stop
    stale = (at - datetime.fromisoformat(state["heartbeat"])).total_seconds() > 900
    slot = state.get("forecast")
    issue = any(state.get(k) for k in ("missing", "error", "catalog_error")) or slot != current
    archive_state = read(jobs / "results" / "maintenance.json")
    committed = archive_state.get("markets", {})
    issue |= bool(archive_state.get("errors", {}).get("markets") or not committed)
    print("Markets", "STALE" if stale else "CHECK" if issue else "OK",
          f"| Hours {state['downloaded']}/{state['expected']} | Forecast through",
          market_store.stamp(slot) if slot else "waiting")
    partial = state.get("partial") or {}
    if not stale and slot != current and partial.get("slot") == current:
        print("  Partial discovery only | 23/24 hours through", market_store.stamp(current),
              "| Missing", market_store.stamp(partial["missing_hours"][0]))
    if committed and committed["hours"] < state.get("downloaded", 0):
        print("  Awaiting archive import of", state["downloaded"] - committed["hours"], "hour(s)")
    print("  Archived hours", committed.get("hours", "waiting"), "| Forecasts", committed.get("forecasts", 0),
          "| Pending", committed.get("pending", "waiting"), "| Unmapped names", state.get("unknown", 0))
    for field in ("oldest_gap", "error", "catalog_error", "retry_at"):
        if state.get(field):
            print(" ", field, state[field])
    if detail and slot == current and not stale:
        board = market_store.load(folder / "forecasts" / f"{slot}.json.gz")
        if board["league"] != config["league"] or board["start_utc"] != config["start_utc"]:
            raise ValueError("Wrong research profile")
        print("  Research only. Signed hourly gaps are not executable returns. Published", board["seen"])
        hubs = dict(zip(HUBS, ("D", "E", "C")))
        selectors = read_json(ROOT / "game_config.json")["currency_name_templates"]
        for title, existing in (("Template on disk", True), ("Exploration", False)):
            print(title, " | pair | 6h gap | 24h gap | typical weaker flow (D/h)")
            shown = set()
            for row in board["rows"]:
                x = row["name"]
                if (not x or x in shown or not row["priority"] or row["flow"] < 50
                        or (x in selectors and (ROOT / selectors[x]).is_file()) != existing):
                    continue
                shown.add(x)
                print(f"  {x} | {hubs[row['a']]}/{hubs[row['b']]} | {math.expm1(row['gap6']):.1%}"
                      f" | {math.expm1(row['gap24']):.1%} | {row['flow']:,.0f}")
                if len(shown) == 6:
                    break
    return int(stale or issue)


def report(local, jobs):
    def local_time(stamp):
        return datetime.fromisoformat(stamp).astimezone().strftime("%b %d %H:%M") if stamp else "waiting"

    failed = False
    try:
        view = wealth.report(PROFILE)
        mark = view.mark
        print(f"Wallet {mark['Priced']}/{mark['Held']} priced | Reference", local_time(view.reference_stamp))
        if mark["missing"]:
            print("  No wallet price for", ", ".join(mark["missing"]))
            failed = True
    except (OSError, KeyError, ValueError, sqlite3.Error) as error:
        print("Wallet unavailable", error)
        failed = True
    for title, path, stamp, minutes in [
            ("Desktop", local / "status.json", "finished", 15),
            ("Prices", jobs / "prices" / "collector.json", "heartbeat", 15),
            ("Archive", jobs / "results" / "maintenance.json", "heartbeat", 20)]:
        try:
            state = read(path)
            if not state:
                print(title, "awaiting first cycle")
                failed = True
                continue
            stale = (now() - datetime.fromisoformat(state[stamp])).total_seconds() > minutes * 60
            if title == "Prices" and state.get("current"):
                stale |= (now() - datetime.fromisoformat(state["current"])).total_seconds() > 3600
            if title == "Desktop" and state.get("oldest"):
                stale |= (now() - datetime.fromisoformat(state["oldest"])).total_seconds() > 1200
            if title == "Archive" and state.get("published"):
                stale |= (now() - datetime.fromisoformat(state["published"])).total_seconds() > 4500
            catalog_mismatch = title == "Prices" and set(state.get("categories", ())) != set(WALLET_CATEGORIES)
            issue = bool(state.get("error") or state.get("errors") or state.get("missing") or stale or catalog_mismatch)
            failed |= issue
            print(title, "STALE" if stale else "CHECK" if issue else "OK", "|", local_time(state[stamp]))
            if title == "Desktop":
                print("  New rows", state.get("new"), "| Awaiting receipt", state.get("pending"),
                      "| Local backup", state.get("recovery") or "waiting")
                if state.get("book", "").startswith("Laptop"):
                    print(" ", state["book"])
                if info := state.get("reviews"):
                    print("  Review revisions", info["total"], "| Awaiting receipt", info["pending"])
                    if info.get("template"):
                        print(" ", info["template"])
                    if backup := info.get("backup"):
                        print("  Rebuilt from backup", backup["verified"], "| Awaiting next dump", backup["waiting"])
                    if info.get("staged"):
                        print("  Reviews staged. Run python .\\automation.py reviews once to enable imports.")
            elif title == "Prices":
                items = state.get("catalog", {})
                done = sum(state.get("done", {}).get(name) == now().date().isoformat() for name in items)
                if catalog_mismatch:
                    print("  Full price catalog not confirmed. Check deployment with python .\\automation.py prices")
                else:
                    print(f"  Categories {len(state['categories'])}/{len(WALLET_CATEGORIES)}")
                print("  Latest", local_time(state.get("current")), "| Prices", state.get("prices", 0),
                      "| Daily histories today (UTC)", f"{done}/{len(items)}")
                unquoted = set(state.get("unpriced", ())) - set(state.get("unlisted", ()))
                if unquoted:
                    print("  Listed without prices", ", ".join(sorted(unquoted)))
                if state.get("unlisted"):
                    print("  Unlisted watch items (may be unowned)", ", ".join(state["unlisted"]))
            else:
                print("  Desktop commit", local_time(state.get("desktop_commit")),
                      "| Published prices", local_time(state.get("published")))
                print("  Backup", state.get("backup", "waiting"),
                      "| Restore verified", local_time(state.get("verified")))
            for key in ("errors", "error", "retry_at", "missing"):
                if state.get(key):
                    print(" ", key, state[key])
        except (OSError, KeyError, ValueError) as error:
            print(title, "unavailable", error)
            failed = True
    try:
        failed |= bool(research_report(jobs, read_json(PROFILE / "league.json")))
    except (OSError, ValueError, KeyError) as error:
        print("Markets unavailable", error)
        failed = True
    return int(failed)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install", "prices", "status", "sync", "reconcile", "disable",
                                           "reviews", "markets", "market-report"])
    action = parser.parse_args(argv).action
    target = get_settings().archive_share
    if action == "market-report":
        return research_report(target / "automation", read_json(PROFILE / "league.json"), True)
    if action == "status":
        scheduler("status")
        try:
            from currency_validation import status
            print(status(PROFILE))
        except Exception as error:
            print(f"Currency validation report unavailable: {error}")
        return report(archive_sync.LOCAL, target / "automation")
    if action in ("install", "disable", "reviews", "prices", "markets"):
        if action in ("install", "disable"):
            scheduler("check")
        config = configuration()
        if action in ("prices", "markets") and read(target / "automation" / "active.json").get("profile") != config["profile"]:
            raise ValueError("Upgrade requires an existing installation for this league")
        files = release(config)
        key = stage(target, files)
        print(f"Verified release {key[:12]}. Connecting to the NAS.", flush=True)
        subprocess.run(remote_command(key, action), check=True)
        if action == "markets":
            print("Market collection and archive import started. Check python .\\automation.py market-report")
            return 0
        if action == "prices":
            print("Collector replaced. Check python .\\automation.py status after the next archive and sync cycles.")
            return 0
        if action in ("install", "disable"):
            scheduler(action)
        if action == "disable":
            return 0
    try:
        result = archive_sync.sync(reconcile=action == "reconcile")
    finally:
        if action == "sync":
            # Local diagnostics continue even when the share is unavailable.
            # Keep their outcome separate from the archive result.
            try:
                from currency_validation import scheduled
                scheduled(PROFILE)
            except Exception as error:
                print(f"Currency validation paused: {error}")
    print(json.dumps(result, indent=2))
    if action == "install":
        print("Check python .\\automation.py status after the first two five-minute cycles.")
    return int(bool(result["errors"]))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as failure:
        if sys.argv[1:] == ["sync"]:
            save(archive_sync.LOCAL / "status.json", dict(finished=now().isoformat(),
                 errors={"fatal": str(failure)}))
        raise
