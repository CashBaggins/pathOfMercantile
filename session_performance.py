"""Private completed-session index. Always rebuild from the original evidence."""
from html import escape
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from archive_wire import atomic
import session_eligibility
import gold_coverage


def report(db, folder, *, checkpoint=None):
    from session_review import trade_sources

    cohort = session_eligibility.assess(db, folder, detailed=True, trades=trade_sources(folder)[0])
    if checkpoint:
        checkpoint()
    folder = Path(folder)
    wallets = {}
    for sid, at, balance, net in db.execute(
        "SELECT session, observed_utc, balance, net FROM gold_events ORDER BY session,observed_utc,seq"
    ):
        wallets.setdefault(sid, []).append(dict(observed_utc=at, balance=balance, net=net))
    clocks = dict(db.execute(
        """SELECT session, sum(CASE focus WHEN 'foreground' THEN stop-start
                   WHEN 'background' THEN 0 END) FROM gold_states GROUP BY session"""
    ))
    completed, excluded, open_sessions = [], [], []
    for sid, start, seen, ended in db.execute(
        "SELECT id,start,seen,ended FROM gold_sessions ORDER BY start DESC,id DESC"
    ):
        eligibility = cohort[sid]
        window = gold_coverage.from_events(start, seen, wallets.get(sid, ()))
        row = dict(id=sid, start=start, elapsed=seen-start, focus=clocks.get(sid),
                   reads=window["count"], net=window["net"], gold_coverage=window, **eligibility)
        if ended is None:
            open_sessions.append(row)
        elif eligibility["included"]:
            # The full review checks the original evidence and the linked
            # wallet IDs. Never use an unchecked cached total for the index.
            if (folder / "live" / "reviews" / (sid + ".enrichment.json")).exists():
                from session_review import review

                if checkpoint:
                    checkpoint()
                detail = review(db, folder, sid, checkpoint=checkpoint)
                if detail and detail.get("enrichment"):
                    e = detail["enrichment"]
                    row.update(gross=detail["history"]["cash"]["receipts"],
                               gain=e.get("ex"), grind=e["pace"]["grind"]["seconds"],
                               progress=e["pace"]["progress"])
            completed.append(row)
        else:
            excluded.append(row)

    def values(key):
        return [r[key] for r in completed if r[key] is not None]

    def mean(key):
        sample = values(key)
        return sum(sample) / len(sample) if sample else None

    return dict(completed=completed, excluded=excluded, open=open_sessions,
                count=len(completed), elapsed=sum(values("elapsed")) if completed else None,
                mean_elapsed=mean("elapsed"), mean_net=mean("net"), measured=len(values("net")))


def render(data):
    def duration(seconds):
        if seconds is None:
            return "—"
        if 0 < seconds < 0.6:
            return "&lt;0.01"
        return f"{seconds / 60:,.2f}"

    def focus_seconds(row):
        return "Focus unknown" if row["focus"] is None else f'{row["focus"]:,.3f} s focused'

    def gold(n):
        if n is None:
            return "—"
        return f'<span class="loss">({-n:,.0f})</span>' if n < 0 else f"{n:,.0f}"

    def date(row):
        return datetime.fromtimestamp(row["start"]).strftime("%b %d · %H:%M:%S")

    def link(row):
        return f'<a href="reviews/{quote(row["id"], safe="")}.html">{date(row)}</a>'

    def interval(row):
        span = row["gold_coverage"]
        if span["status"] == "break":
            return "—<br><small>Check readings</small>"
        if span["net"] is None:
            return "—"
        def stamp(k):
            return datetime.fromtimestamp(span[k]).strftime("%H:%M:%S")
        scope = "Full" if span["status"] == "bounded" else "Partial"
        return (gold(span["net"]) + f'<br><small>{scope} · {stamp("first")}–{stamp("last")}</small>')

    def notes(row):
        lines = list(row["issues"])
        if row["missing"]:
            labels = {"XP": "XP bar", "currency": "currency check", "gold": "gold reading"}
            lines.append("Missing · " + ", ".join(labels[k] for k in row["missing"]) + ".")
        if row["reads"] == 1:
            lines.append("Opening balance only.")
        if not lines:
            return "—"
        return ('<details><summary>Coverage</summary>' + escape(" ".join(lines)) + '</details>')

    def money(n):
        return "—" if n is None else gold(n)

    def estimate(n, scale):
        if n is None:
            return "—"
        return f"({-n/scale:,.2f})" if n < 0 else f"{n/scale:,.2f}"

    rows = "".join(
        f'<tr><td>{link(r)}</td><td>{duration(r["elapsed"])}</td>'
        f'<td>{duration(r["focus"])}</td><td>{duration(r.get("grind"))}</td>'
        f'<td>{estimate(r.get("progress"), 1e6)}</td><td>{estimate(r.get("gain"), 1)}</td>'
        f'<td>{r["reads"]}</td><td>{money(r.get("gross"))}</td>'
        f'<td>{interval(r)}</td><td>{notes(r)}</td></tr>'
        for r in data["completed"]
    )
    skipped = "".join(
        f'<section><strong>{link(r)} · {r["status"].capitalize()}</strong>'
        f'<p>{escape(r["reason"])}</p><small>{r["elapsed"]:,.3f} s elapsed · '
        f'{focus_seconds(r)} · {escape(r["id"])}</small></section>'
        for r in data["excluded"]
    )
    pending = "".join(
        f'<p>Open at snapshot · {date(r)} · Outside completed totals. '
        + escape(" ".join(r["issues"])) + '</p>' for r in data["open"]
    )
    stats = [
        ("Sessions", data["count"]),
        ("Elapsed · hrs", f'{data["elapsed"]/3600:,.2f}' if data["elapsed"] is not None else "—"),
        ("Mean · min", duration(data["mean_elapsed"])),
        ("Mean recorded net", gold(data["mean_net"])),
    ]
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    return template.format(
        updated=datetime.now().strftime("%b %d, %Y · %H:%M"),
        replay=('<a href="replay.html">Replay coverage &amp; earlier progression ↗</a>' if data.get("replay") else ""),
        stats="".join(f'<div><small>{k}</small><b>{v}</b></div>' for k, v in stats),
        rows=rows or '<tr><td colspan="10">No completed activity yet.</td></tr>',
        measured=data["measured"], count=data["count"], pending=pending,
        hidden="" if skipped else "hidden", excluded=len(data["excluded"]), skipped=skipped,
    ).encode("utf8")


def publish(db, folder, *, save=None, checkpoint=None):
    path = folder / "live" / "performance.html"
    data = report(db, folder, checkpoint=checkpoint)
    data["replay"] = (path.parent / "replay.html").is_file()
    (save or atomic)(path, render(data))
    return path
