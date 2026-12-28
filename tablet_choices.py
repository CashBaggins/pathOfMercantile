"""Only user choices persist here. All observations and counts come from recorder replay."""
from contextlib import closing
from pathlib import Path
import json
import sqlite3

from ascan_settings import PROFILE

SLOT_LIMIT = 2


def choices_file(profile):
    """Keep decisions beside character history, separate from recorder writes."""
    return Path(profile) / "live" / "character" / "slot-answers.sqlite3"


CHOICES_FILE = choices_file(PROFILE)


def ticket(league, row, slots):
    # A changed incumbent or corrected earlier event must invalidate stale answers.
    def fingerprint(c):
        return [c.key, c.profile, c.name, c.remaining]

    return json.dumps(
        [
            league,
            fingerprint(row),
            [[t.slot, fingerprint(t.copy), t.left] for t in slots],
        ],
        separators=(",", ":"),
    )


class Choices:
    def __init__(self, path):
        self.path = Path(path)

    def read(self, league, player):
        if not self.path.exists():
            return {}
        with closing(
            sqlite3.connect(
                self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.15
            )
        ) as db:
            return {
                k: (a, s)
                for k, a, s in db.execute(
                    "SELECT ticket,action,slot FROM decisions WHERE league=? AND player=?",
                    (league, player),
                )
            }

    def save(self, league, pending, action, slot):
        if (action, slot) not in pending.options:
            raise ValueError("Unavailable choice")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=0.15)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS decisions(league TEXT, player TEXT, ticket TEXT PRIMARY KEY, action TEXT, slot INTEGER)"
            )
            db.execute(
                "INSERT INTO decisions VALUES(?,?,?,?,?)",
                (league, pending.row.key[1], pending.ticket, action, slot),
            )
