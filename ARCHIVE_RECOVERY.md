# Interpreting desktop archive recovery

The scheduled desktop sync remains the sole owner. No new process, path configuration, database mode change or NAS upgrade is required. No gameplay or screen reader depends on this work.

## What proves completion

In the existing local archive directory, progress.json is a replaceable diagnostic checkpoint. It records stage start, elapsed milliseconds and, on long copies, sampled progress about every five seconds **when SQLite returns control**. A stalled system call can leave the last sample old. A new cycle carries an incomplete predecessor into status.json as previous_unfinished. A missing final progress write alone does not prove an interrupted sync. Compare the run start to the last completed status. Diagnostic publication is best effort. Each checkpoint uses a small local atomic write, so its cost is included in the containing stage.

status.json still represents a completed cycle. Check errors even if the last phase is finished. Child stages are included in parent timings. A packet leaves pending only for a matching committed digest receipt. A journal failure can coexist with successful ordinary delivery, review and character work. Those run before the journal. Status counters in progress.json never authorize deletion, restore or acknowledgment.

execution-backup.json names the last restore-verified journal file. Its checked/epoch values retain the prior scheduling clock. New receipts also include verified_at after restore. An unchanged signature is a scheduling heuristic covering the existing six tables. It cannot prove transient queue, editor or image coverage. Keep source retention independent.

## Reading the copy diagnostics

- copies records callback count, successful page position, remaining pages and SQLite result codes. busy and locked count explicit callbacks. Source open and query errors can occur before a callback. Consult stages and errors.
- regressions counts backwards progress, consistent with recopied work. It can miss early restarts and cannot identify a writer. Neither a timeout nor progress regression alone proves lock contention.
- Only the WAL execution journal uses an explicit short read transaction around a local copy. The recorder and fallback rollback journal use unpinned steps. The 30-second limit is cooperative. An incomplete copy at the limit fails the attempt. A late final DONE releases the reader and still requires full verification. A blocking OS operation and the overall four-minute scheduler cap are separate.
- The WAL guard samples file growth on the first and every eighth subsequent nonfinal callback. A 16 MiB growth limit (roughly 4,096 additional 4 KiB frames) bounds additional pressure in the trial. It is a conservative review parameter, not an observed workload threshold. Existing bytes, reused frames and changes between samples are not measured as growth. No forced checkpoint. A pressure abort keeps the previous receipt and retries under the normal schedule.
- Snapshot signature and run closure come from the same copied database. A newer close triggers another backup on a subsequent check. The source is closed before hashing, upload or restore. A partial upload is never a verified backup. Hash, quick check, foreign keys and restored signature remain required.

## Integration checks

Use python -B -m unittest test_archive_recovery test_execution_performance.Bridge for isolated checks. The scheduled worker loads the files at its next launch after approved integration. Avoid overlapping a running sync. No game restart. Observe ordinary active writes, then a close and the following cycle. Check for an advancing verified receipt, delivery ACKs, the read duration and WAL growth, ordinary recorder continuity and overall run margin. Compare with normal runs at similar sizes. If writes stall, WAL growth is excessive or the job cap recurs, retain the last good receipt and roll back the desktop changes together. Do not remove pending artifacts. This increment does not shorten a slow individual disk or network call or change the archive record format.
