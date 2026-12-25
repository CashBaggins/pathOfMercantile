# Character history

The existing desktop gold watcher starts one local background reader. The existing desktop archive task handles delivery after checking the league. Neither depends on recordings, a guide, a game API, or UI automation. No additional launch, task, server, migration, or SQL importer change is needed.

## Scope

- A named level milestone records the configured character, level and role at a point in time. The watcher uses the same character filter as the existing client parser. Login markers are context. The recorder session in `read_in` identifies when a row was processed. Backlog can come from earlier play.
- A passive add or removal is a client observation. It has no confirmed actor, tree or weapon set. Never use proximity to a level, PID, area or login as proof of ownership. The reader makes no allocation confirmations. It does not infer a starting tree, equipment, skills or complete build.
- `character_history.confirm_node` is an independent input for a separately witnessed single-node state with actor, scope, source ID and effective time. There is no automatic witness producer in this release. A new revision needs a new evidence ID. A contradictory reuse raises an error. Conflicts at the latest effective instant remain separate for that property. An unknown node, label or clock does not invalidate the rest of the batch.
- The replay API returns the last witnessed values plus unlinked events and conflicts. Last witnessed does not guarantee current. The order of local receipts is distinct from the order of gameplay. Use `known_through` for an inclusive local sequence cut and `as_of` for an inclusive, offset-aware effective time. Rows without a usable event time remain in the journal and are omitted from time-filtered results. Preserve both cuts in consumers.

## Durability and gaps

Each profile has its own ignored `live/character/history.sqlite3` and random stream ID. It shares no game recorder transaction or connection. The daemon reads the configured local Client.txt about once per second, at most 64 KiB per poll. It waits 50 ms between backlog batches. It retries failures with a capped 60-second backoff. The owner signals stop and waits up to 150 ms on shutdown. A delayed final read resumes at the next launch if the source survives.

The first checkpoint starts within the newest 64 KiB and ignores valid dated records before the observer's starting second. Subsequent launches resume the committed position, including complete matching lines written while the reader was down. Only the original second is available. UTC conversion uses the machine's local timezone at parsing. No timezone or DST correction is inferred. Keep the local stamp, PID, tick, original byte range (zero-based, end exclusive), line checksum and generation for later interpretation. A sequence is local to one stream. To join a separate research release, verify the source generation and positions or a witnessed overlapping range first.

The reader commits observations and cursor together. It omits chat and raw lines. The client key hashes the dated record without its line ending. Repeated copies are physical aliases. Byte-identical signals cannot establish two independent changes. Changing file identity, shrinking below the cursor or changing sampled boundary bytes marks a generation gap. A missing partial tail, a rewrite outside both witnesses, a switch before the reader starts, or a generation that disappears before commit may be unrecoverable. Never fill such an interval with assumed state. Lines over 4 KiB are skipped through their newline. Check local retry warnings, gaps and stream progress.

## Archive and inspection

Only the archive task accesses the share. Its existing lock serializes writers. The new sidecar stores immutable, chained gzip packets under the configured archive root's `automation/character/<profile>/<stream>/`. Each ordinary run exports at most 256 journal rows, verifies the previous tip and reads back the published bytes. No database lock spans network access. A packet published before a failed local acknowledgment is validated and reused. Local rows stay available during disconnection. There is no automatic deletion. Monitor free space.

The desktop automation directory contains `character-backup.json` and the task's `status.json` section `character`. Check `errors.character`, connection health and remaining rows separately from PostgreSQL pending counts. Verified means the exported range matched the local cut, not a fresh audit of every earlier packet. Existing explicit reconciliation also checks the earlier chain. A failed prefix audit remains visible while later deliveries can continue. Preserve both copies on error. Never reset a cursor or replace an old packet to make a check pass.

For recovery, work from a private copy of the stream directory (retaining both profile and stream folder names) and the matching desktop receipt. Choose a fresh local destination. With those paths supplied as Path objects, use:

```python
import json
import sqlite3
from contextlib import closing
from character_archive import restore
from character_history import revisions, reconstruct

receipt = json.loads(receipt_file.read_bytes())
proof = restore(stream_directory, fresh_destination, expected=receipt)
with closing(sqlite3.connect(fresh_destination.as_uri() + "?mode=ro", uri=True)) as db:
    changes = list(revisions(db, known_through=proof["through"]))
    state = reconstruct(db, character_name, known_through=proof["through"])
```

Recovery checks sequence, chain, receipt and SQLite integrity before publishing the fresh file. Without an independent receipt a consistent prefix cannot prove there is no missing tail. A receipt only covers acknowledged rows. A partial catch-up may lack the latest cursor. Use recovered files for inspection, never replace the active store automatically. The chain detects damage relative to a trusted tip, not hostile replacement of both records and proofs.

## Acceptance

Run `python -B -m unittest test_character_history` for isolated checks. After coordinated integration, at the next normal launch verify the local checkpoint, one naturally occurring level or passive line, and the subsequent archive receipt. Recover to fresh scratch and compare the row and its locator. Verify one normal relaunch adds no duplicate. If there is no relevant event, leave the observation check pending. Check actual storage latency, idle cost, archive permissions and real log rotation separately. Do not force rotation or a network interruption during play.
