"""Optional offline summary of a private gold shadow trial. No database or runtime imports."""
from collections import Counter
import json
import math
from pathlib import Path


def distribution(values):
    if not values:
        return None
    values = sorted(values)
    return {key: round(values[math.ceil(p*len(values))-1], 3)
            for key, p in (("p50", .5), ("p95", .95), ("worst", 1))}


def summarize(rows):
    stages, baseline, verdicts = Counter(), Counter(), Counter()
    gaps, closed, publishers = {}, [], {}
    sql, probe = [], []
    protected = 0
    for row in rows:
        stage = row["stage"]
        key = (row["scan"], stage)
        stages[stage] += 1
        baseline[row["baseline"]] += 1
        verdicts[row["verdict"]] += 1
        sql.append(row["sql_ms"])
        probe.append(row["probe_ms"])
        if row["baseline"] != "ok":
            gaps.setdefault(key, row["at"])
        elif key in gaps:
            elapsed = row["at"] - gaps.pop(key)
            if elapsed >= 0:
                closed.append(elapsed)
        s = row["sample"]
        if not s:
            continue
        if (row["verdict"] == "pending_amount" and row["db_amount"] is not None
                and row["db_amount"] > s["amount"]):
            protected += 1
        if s["publish_count"]:
            publishers[s["owner"]] = s
    n = sum(s["publish_count"] for s in publishers.values())
    return dict(stages=dict(stages), baseline=dict(baseline), comparison=dict(verdicts),
                pending_lower_than_sql=protected, closed_holds=len(closed), open_holds=len(gaps),
                next_success_seconds=distribution(closed), sql_ms=distribution(sql),
                probe_ms=distribution(probe), publications=n,
                publish_mean_us=round(sum(s["publish_us"] for s in publishers.values())/n, 2) if n else None,
                publish_peak_us=max((s["peak_us"] for s in publishers.values()), default=None),
                interpretation="No failed reads observed. Inconclusive." if not gaps and not closed else
                "Candidates require independent validation. Durations span sampled calls only.")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    args = parser.parse_args()
    observed, damaged = [], 0
    for path in dict.fromkeys(args.files):
        with path.open("rb") as fh:
            for line in fh:
                try:
                    observed.append(json.loads(line))
                except ValueError:
                    damaged += 1
    print(json.dumps(dict(summarize(observed), damaged_lines=damaged,
                          max_reported_loss=max((r["lost"] for r in observed), default=0)), indent=2))
