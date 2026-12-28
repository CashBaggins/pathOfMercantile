# Gold recorder persistence

On ordinary `--watch` startup the recorder claims the local `observations.sqlite3` before sampling. A single worker opens its own write connection after that claim commits. The existing gold mutex is the single-recorder guarantee. The GUI, launcher and other processes should never drain its queue. No extra service, key binding, network path or game recording is involved.

## Guarantees

- A checkpoint includes the original state boundaries, trace, bag, last read, confirmed wallet movement if any, and end marker if closing. The movement keeps its original UUID, sample time, previous time, location, visibility and net. The acknowledgement in `gold_recorder` commits in the same transaction. No new wallet or archive record type is required.
- The owner token changes on resume. The gameplay ID and opening row do not. A saved sequence number prevents duplicate wallet rows after a crash between commit and queue retirement. A stale owner, damaged packet or out-of-order replay fails closed. Recovery requires the original database and matching queue.
- Startup retries a busy schema, recovery or ownership claim in short, interruptible attempts. Time before the first usable poll stays unobserved. During capture the SQLite busy handler waits zero milliseconds. The worker retries in order after 40–500 ms, at most 32 checkpoints per transaction. Short offline callers and in-memory tests retain the synchronous path by default.
- Only blocked packets and pending shutdown work use the independent `observations.sqlite3.pending` SQLite file. It is a local outbox, never a source of balances, freshness or funding. Its live backlog is bounded by 8,192 packets or 16 MiB of serialized data plus one reserved terminal packet. SQLite page overhead, reusable free pages and rollback journals are additional. A side-write failure leaves a bounded RAM copy and reports it. While a primary write is still in flight, the worker cannot also spool new arrivals. Abrupt exit can lose that entire RAM suffix even with zero lock retries. The next recovery starts from the last saved sequence, never a later in-memory timestamp.
- Queue admission freezes the complete checkpoint and returns immediately. It does not establish a balance or refresh the heartbeat. The in-flight prefix remains charged to both limits until the primary transaction commits. Only an acknowledged side transaction protects a pending packet on restart. No caller waits for normal file I/O on admission.
- On overflow, subsequent unsupported time is explicitly unobserved. The next confirmed gold reading compares to the last accepted balance and is interrupted. A zero-duration trace at the gap boundary retains its own key. The gap starts at the next representable timestamp in this case, without extending measured play.
- On orderly stop the final checkpoint uses the last actual observation time. Drain retries for up to 750 ms plus local I/O. The recorder waits for the current write and final outbox attempt before releasing ownership. An OS hang can therefore delay shutdown. If still blocked, leave the terminal packet for the next recorder startup, before new session creation or resume. After recovery the next successful recorder close retries pending reports for completed sessions. The explicit review command remains available. See [GOLD.md](GOLD.md) for report status. A hard process failure without a terminal packet is still an interrupted session. Never infer a clean stop from queue presence.
- Preserve the shared database's existing journal mode. The private queue can reuse a rollback journal because it has one owner. Do not enable shared WAL without verifying every writer's SQLite build, recovery tooling and local filesystem. Backups should use SQLite backup on a quiescent database and include any pending outbox. Never copy a changing database as a plain file.

## Supervisor handoff

Read `observations.sqlite3.health.json` beside the database. It is best-effort diagnostic output, separate from financial evidence. Validate version `v=1`, `session` and epoch seconds `at`. In healthy operation expect transition reports and approximate 15-second summaries. During contention expect updates around once per second or five seconds while starting. A best-effort reporter owns publication and the last 64 pending log messages, independently of sampling and commits. Shutdown allows it 100 ms. Slow output can delay or lose diagnostics. Continue checking the process and committed heartbeat.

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

During live capture `owner` identifies the recorder run. `peak_queued` and `peak_bytes` include spooled and in-flight packets. `peak_memory_only` counts admitted packets without a known durable copy at the high point. `oldest_ms` measures age of the oldest outstanding primary write. `timing.stages` contains counts, totals and maxima in milliseconds with UTC epoch `peak_at` at the end of the longest stage. Wait includes ordinary sleep. Commit age measures the oldest admission in a committed batch. Inventory arrival measures source to receipt. `timing.counts` includes lock phase, errors, tick gaps and reported inventory overruns or late arrivals when observed. These summaries are run-local and best effort. No extra per-frame log is written.

Closed reviews can include `gold_coverage.tentative` from foreground, visible, unconfirmed observation runs, including points between gaps. Fields include run, first/at/last UTC, receipt epoch, value, observed count, reason and evidence_only. Keep them scoped to the review session. They add no elapsed time, transaction, funding eligibility or freshness.

Run `python -B -m unittest test_gold_persistence test_gold_writer test_gold_timing test_gold_sightings test_gold_coverage` on disposable databases. The tests exercise reader locks at commit, competing writers, exclusive startup, overflow, interruption between commits, stale replay, independent cleanup, WAL compatibility and deferred resume.
