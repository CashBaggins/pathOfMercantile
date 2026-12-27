# Partial wallet shadow consumer

**Passive evaluation only.** The [cell and ownership contract](PARTIAL_WALLET.md) is unchanged. Desktop startup can enroll a private profile after approval. There is no second screen reader, OCR pass, recording dependency, UI, financial output or extra launch.

## Normal session

`session.py start` already starts desktop ascan. In its wallet window, `partial_runtime.create_source` checks for a local `live/partial-wallet/enabled.json` containing exactly `{"schema":"partial-wallet-shadow/v1","enabled":true}` in the active league profile. Keep the pinned private `objects-reviewed.npz` beside it. The pack is checked once at startup. Missing or mismatched bytes disable exclusions. An absent opt-in, disabled diagnostic collection, missing scanner ID or startup exception leaves the ordinary source in place. Provision only after approval, with both files on fixed local disk. Removing the opt-in from the active path before a future authorized startup disables the shadow.

The existing guarded read supplies the [raw decisions](PAIRED_CELLS.md). After BalanceSync, feed publication and the independent quantity diagnostic callback, the adapter transfers a detached frame, a copy of any eligible bag tiles, and a snapshot of the check outcome. No desktop images or tiles are journaled. The worker queue holds at most six jobs. The worker resolves recorder identity at capture time, checks complete object footprints, serializes the packet and replays the same reducer used offline. A missing heartbeat or failed publication produces a gap. The worker has no reference to the live reader, balance writer, quantity study, GUI or trading code. Shutdown waits at most 750 ms for this worker.

A single read snapshot must show one open session started by capture with a heartbeat within five seconds either side. Stale crash rows can stay open. Competing current heartbeats, a later session, a missing writer claim on a recorder with claims, or an explicit unobserved interval covering capture all break continuity. A changed writer claim starts a new visit on same-session resume. An inherited heartbeat cannot establish a fresh writer until its own checkpoint. Legacy stores without writer claims use session ID and start. Only the worker waits on a busy recorder, for up to one queue idle interval (500 ms). A persistent lock produces a gap.

In private health, `identity_gaps` counts polls without reliable linkage in this scanner run. Such packets can retain diagnostic cell facts with `session="unresolved"`, `guarded=false`, a veto and an unknown comparison. They cannot confirm anything. A linkage failure does not establish a gap in gameplay. Check recorder coverage and `unobserved` ranges including their start and excluding their stop.

Each uninterrupted visit uses a private `visit/` identifier. The configured character watch supplies no proof of who owns the bag. A clean close resets repeats and permits only a session-level measure of the delay to the next overlapping complete check. No cross-visit quantity attribution follows. Uncertain gaps, queue losses, scanner or session changes and manual edits censor timing. The companion control uses `start` for the first repeat and `closed` for a clean departure. Both are outside the attempt denominator. Only an actual unchanged or changed third check produces a full control. Other dedicated checks can be deferred.

The desktop plan asks what could be confirmed **within Currency plus the simultaneous bag** for the 37 locked names. It includes the 14 flexible locations. Known conflicts, portability, manual edits, other pages and deferred holdings subtract specific names. Unresolved free objects can block the pair. The previous positive wallet amount is a floor with no assumed time or bag split. An edit can start a new revision and hold affected names. A revision or restart never establishes movement. No location census or exclusive storage certificate exists in this protocol. Account confirmations therefore remain zero even if a recorded total agrees with the conditional read.

Inspect the private `health.json` for scanner, session, pack status, committed pairs, last control, interruptions, queue peak and drops. A waiting worker has seen no pair. Health updates on events and shutdown, with sampling updates throttled. Expect silence while the tab is closed. After shutdown run `python -B partial_report.py <private-journal-folder>` to verify stored receipts. The report has latest-revision counters and retained session counts across revisions. Evicted records cannot be independently adjudicated. Compare against fresh native visits outside the reference set before any promotion.

## Producer boundary

The consumer expects immutable UTF-8 bytes for one existing `partial-wallet-plan/v1` followed by separate `paired-cells/v1` objects. Use one scanner-specific sequence and a distinct ID on reload. The initial plan supplies the complete owner perimeter, revision, immutable seed and prior coverage. Send all outcomes for each guarded pair including missing cells and positive gear exclusions. An ignored object is insufficient. Unsupported scope, missing evidence, unobserved tabs, unresolved identities, declines and global guards retain the conservative behavior of the pilot.

The companion `whole-wallet-control/v1` belongs to the **consumer**. It is an optional, separate argument. The paired schema does not encode what BalanceSync decided. A failed attempt cannot be inferred from a missing wallet write. A successful unchanged read can have no write and a dedicated read may already defer items.

For offline reproduction with producer bytes, the consumer API is

```python
from partial_consumer import Consumer
from partial_evaluation import whole_check

sink = Consumer(private_local_directory, plan_bytes, mode="automatic")
# After the existing guarded poll and official publication, using the same reading
control = whole_check(capture_id, reading, sync, previous_stamp)
sink.offer(paired_bytes, control)
# A changed authoritative seed, ownership assertion or edit requires a fresh revision
sink.offer(next_paired_bytes, next_control, revised_plan=next_plan_bytes)
# At normal shutdown, outside the UI callback
drained = sink.close(timeout=2)
```

- Do not reuse the quantity study's buffers, cohort assignment, labels or work queue. Never feed a return value back into production. A failed enqueue is evidence loss. Avoid waiting or retrying on the UI thread.
- Use one submitting thread and close from it. Take previous_stamp before the existing observation. Only the third matching view gets an attempt outcome. Later ticks are sampling. Accurate omissions, loss of focus and interruptions must break the evidence sequence. No attempt is fabricated for a closed panel. Do not enqueue idle frames. A lost control, source discontinuity, changed character/session/layout or worker reload censors pending timing comparisons.
- Full compares only the visible audited Currency split matching checked amounts and excludes known unresolved ownership. Deferred, manual, unknown and sampling are separate. Additional whole-check safeguards veto the proposed observation. Manual review or a revision mismatch freezes the old projection. Resend the certified replacement on a new poll if a plan handoff was dropped. Reusing a revision with another seed is an error. Carry protected and missing baselines conservatively. Creating a new revision starts new statistics. Earlier retained revisions can still be replayed.
- Use a dedicated directory on fixed local storage. Separate enrollment modes and leagues. An automatic stream must contain only machine observations. Reconstructed, simulated or reviewed inputs belong in their own directories. This provenance is a caller responsibility. An ownership plan is a claim by the producer, never inferred by the consumer from the last view.

## Limits and recovery

`Consumer.offer` is a bounded nonblocking handoff. Default capacity is 12 jobs. Inputs and optional revised plans are capped at 192 KiB each. Startup plan limit is 2 MiB. Pressure drops the incoming frame. The next accepted event carries the loss count and clears the streak. Closing records trailing drops where possible. A crash can lose uncommitted jobs. On reopen a reload boundary prevents the pre-crash streak or stopwatch continuing.

One worker owns the local SQLite journal. Each transaction saves compressed, versioned poll facts, control, decision receipt and transport status. Every 32 events and after reopen or revision change a segment starts with its own plan, manifest, ownership holds, prior confirmations, streaks and evaluation state. Retention evicts whole segments in the same transaction as the new event. The limit is 16 MiB of compressed payloads and 8,192 database pages (32 MiB with default 4 KiB pages), plus a transient rollback journal. A storage failure stops this observer. Never relax limits to keep a broken stream alive.

Use `sink.health()` for queue pressure, drops, worker state, last commit and recent service and enqueue-to-commit times. A live thread alone does not establish coverage. Check the poll, unknown, failed, full, invalid, rejected, gap and recovery counters. A quiet stream between tab visits is expected. Inspect the producer alongside a worker reporting only gaps or unscored observations. No live GUI connection is provided.

## Offline tests and reports

Run from the isolated checkout. Use private local input paths and keep terminal output private.

```powershell
python -B -m unittest test_partial_wallet test_partial_consumer
$env:POM_PAIRED_EXPORT = $PrivateProducerJsonl
python -B -m unittest test_partial_consumer.Pilot.test_capture_export
python -B partial_report.py $PrivateProducerJsonl --controls $PrivateControlJsonl
python -B partial_report.py $ClosedJournalDirectory
```

The optional producer fixture starts with the plan and contains at least three newline-terminated polls. The check requires a full guarded manifest, explicit missing positions, distinct IDs, matching versions and valid receipt boundaries. The optional parallel controls file contains one `Control` per poll in order. A producer-only run leaves comparisons unscored. Do not infer a change in either shared contract from a rejected export.

The journal report replays each retained segment, checks digests and compares rebuilt receipts. Counts cover the latest revision including its checkpoint history. Independent grading only covers retained failed-check evidence for that revision. Rotated evidence cannot be graded. Read the closed journal locally. Copy only a consistent closed snapshot to private durable storage if authorized.

A recovered attempt is a failed whole check with at least one independently confirmed positive amount in the same poll. Report the number of confirmed item observations separately from distinct names. Breakdowns show stale and carried observations, unresolved classes, clutter and comparable control-only amounts. For each recovered attempt, measure time until the next complete authoritative Currency check with overlapping coverage. Pending attempts beyond 64 are censored. Lead times can overlap and cannot be summed as saved playtime. Agreement and differences, simultaneous or subsequent, are comparisons. Changes alone cannot identify an OCR error or transaction.

For offline adjudication only, `--labels` accepts a private JSON array. Each `wallet-independent-label/v1` entry needs poll_digest (digest of the parsed Poll), exact item name including tier, quantity, reviewer, source reference and independent set to true. Link only genuinely independent evidence with the same scope and time. Assisted exclusions, later balances and workload fixtures cannot certify accuracy. Duplicate labels are rejected. Missing labels yield null accuracy. No labels are consumed during observation.

## Promotion gate

Verify native visits with clutter, unknown and positive exclusions, transfers, manual edits and reloads. Check for false releases as well as missed recoveries. Review the simultaneous official check and retained blockers by item. Require independent evidence of storage scope before proposing an account balance. Keep the existing reader authoritative throughout. Require separate decisions for any display, accounting, settlement or funding use.
