# Gold recorder persistence

The desktop recorder owns one connection to the league's local `observations.sqlite3`. The existing gold mutex is the single-recorder guarantee. The GUI, launcher and other processes should never drain its queue. No extra service, key binding, network path or game recording is involved.

## Guarantees

- A checkpoint includes the original state boundaries, trace, bag, last read, confirmed wallet movement if any, and end marker if closing. The movement keeps its original UUID, sample time, previous time, location, visibility and net. The acknowledgement in `gold_recorder` commits in the same transaction. No new wallet or archive record type is required.
- The owner token changes on resume. The gameplay ID and opening row do not. A saved sequence number prevents duplicate wallet rows after a crash between commit and queue retirement. A stale owner, damaged packet or out-of-order replay fails closed. Recovery requires the original database and matching queue.
- Startup retries a busy schema, recovery or ownership claim in short, interruptible attempts. Time before the first usable poll stays unobserved. During capture the SQLite busy handler waits zero milliseconds. The recorder retries on ordinary ticks after 40–500 ms, in order, at most 32 delayed checkpoints per pump. No retry loop waits for a lock on the capture path. Local disk I/O still takes time.
- Only blocked packets use the independent `observations.sqlite3.pending` SQLite file. It is a local outbox, never a source of balances, freshness or funding. Its live backlog is bounded by 8,192 packets or 16 MiB of serialized data plus one reserved terminal packet. SQLite page overhead, reusable free pages and rollback journals are additional. A side-write failure leaves a bounded RAM copy and reports it. If both paths remain unavailable through exit, RAM-only data can be lost.
- On overflow, subsequent unsupported time is explicitly unobserved. The next confirmed gold reading compares to the last accepted balance and is interrupted. A zero-duration trace at the gap boundary retains its own key. The gap starts at the next representable timestamp in this case, without extending measured play.
- On orderly stop the final checkpoint uses the last actual observation time. Drain retries for up to 750 ms plus local I/O. If still blocked, leave the terminal packet for the next recorder startup, before new session creation or resume. After recovery the next successful recorder close retries pending reports for completed sessions. The explicit review command remains available. See [GOLD.md](GOLD.md) for report status. A hard process failure without a terminal packet is still an interrupted session. Never infer a clean stop from queue presence.
- Preserve the shared database's existing journal mode. The private queue can reuse a rollback journal because it has one owner. Do not enable shared WAL without verifying every writer's SQLite build, recovery tooling and local filesystem. Backups should use SQLite backup on a quiescent database and include any pending outbox. Never copy a changing database as a plain file.

## Supervisor handoff

Read `observations.sqlite3.health.json` beside the database. It is best-effort diagnostic output, separate from financial evidence. Validate version `v=1`, `session` and epoch seconds `at`. In healthy operation this is a transition report, **not a periodic heartbeat**. Continue checking the process and database heartbeat. During contention the recorder republishes at approximately one second intervals on ticks, or five seconds while starting.

| State | Meaning |
| --- | --- |
| ready | No outstanding writes at the last transition |
| starting | Waiting for the database before capture. Session may be null |
| buffering | Main commit delayed. Evidence queued locally |
| memory only | Some queued evidence lacks a durable copy |
| ack pending | Main data committed. Outbox cleanup delayed |
| gap | Capacity exceeded. Some evidence could not be retained |
| deferred | Postponed finalization saved locally |
| undurable shutdown | Critical. A shutdown left RAM-only evidence |
| ended | Finalization committed |

`queued`, `memory_only`, `bytes`, `retries`, `dropped`, `blocked_since`, `seq` and `persisted` are diagnostic counters scoped to the recorder run. They may be absent during startup. A fresh blocked report with a matching active recorder means storage is delayed. Do not start a second recorder, mark the wallet fresh or advance financial cursors beyond committed evidence. Long backlogs can exceed consumers' normal lookback. Before finalizing an attribution, revisit the interval starting at the last committed observation preceding the delay. Normal scanning still requires its existing gold checks.

Run `python -B -m unittest test_gold_persistence` on disposable databases. The tests exercise reader locks at commit, competing writers, exclusive startup, overflow, interruption between commits, stale replay, independent cleanup, WAL compatibility and deferred resume.
