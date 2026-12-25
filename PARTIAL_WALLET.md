# Per-currency checks · shadow

Receipts cannot be booked or spent. Keep all inputs and output private. Run the checks from this checkout with `python -B -m unittest test_partial_wallet`. The offline CLI reads one UTF-8 JSON object per line on stdin and emits one shadow receipt per poll on stdout.

The [passive consumer and evaluation guide](PARTIAL_CONSUMER.md) covers opt-in desktop integration, local retention, comparison with confirmed outcomes, producer acceptance tests and remaining validation gates.

```powershell
Get-Content -Encoding utf8 $PrivateReplay | python -B .\partial_replay.py
```

For large files call `partial_replay.replay(lines)` with a UTF-8 file iterator. Use the same reader and layout revision as the producer. Rebuild in order from the immutable plan and complete records after an interruption. Reject incomplete tails. Keep the input with the receipts. The tuple of league, revision, scanner and sequence identifies a capture in that stream. A rejected duplicate or retired scanner produces a gap, never another confirmation.

## Why the boundary matters

- `Reader._scan` projects counters across its catalog. A failed slot may contribute zero. A sparse diagnostic ring or a positive bag sighting cannot reconstruct all the omissions. Capture the original slot decisions before projection.
- `BalanceSync.observe` confirms repeated paired readings. It checks panel coverage, optical warnings, hidden storage and manual review. It can already defer some Essence cells. Preserve this path as the control. An extra scope or integrity failure vetoes the experiment. Movement size, direction and explanation do not determine observation quality.
- `CurrencyFeed` carries presentation and bag evidence. The wallet CSV audit and SQLite currency checks describe confirmed coverage. Existing inventory, settlement and trade readers can infer broad coverage from a paired Currency check. Publishing a subset there as a clean read would silently change the meaning of absence. The normal funding filter also cannot express all partial exclusions.

## Input contract

1. `partial-wallet-plan/v1` supplies league, unique revision, layouts as panel and layout pairs, owners, coverage, seed and optional last_full_ms. See the runnable round-trip fixture in `test_partial_wallet.py`. Use the same immutable revision for the wallet seed, ownership policy and manifest. Rebuild on a manual edit, revision mismatch or new certified scope.
2. Owners enumerates the evaluation perimeter. Use an explicit sole storage page plus the current character's bag, or null for unresolved storage. Include carried holdings even outside the pilot. Never infer exclusivity from the convenience of a dedicated slot. The coverage adapter can only veto. Manual, held, overlapping, portable, deferred, incompatible and unresolved other-page ownership stay stale. A named stack outside its certified page invalidates that assertion for the rest of the replay, including across scanner restarts. Ritual and Runes remain positive evidence only. No invisible totals get added.
3. Seed maps exact item and tier names to `Confirmed` values. Carry the previous amount and its own timestamp, bag contribution, character and session. Unknown time or split is null. Omit an unobserved amount. A projected zero without affirmative evidence cannot seed a balance.
4. `paired-cells/v1` is a serialized `Poll` with that schema field. Include invalid and interrupted polls too. The producer attests to a guarded visible pair, same capture ID for all cells, exact page and layout, session, character, monotonic clock, UTC milliseconds, scanner instance, calibration, revision and adjacent sequence. A valid pair requires the real focus, pointer, alignment, visibility and obstruction checks. An offline reviewed example is a separate evidence class. Never mark a tab-only image as a paired capture.
5. `partial_replay.describe` translates the stock per-cell result. Feed every position including vacancies, cache hits and ignored equipment. Use `positions` for coordinates. The quantity is an accepted complete integer or absent. An identity score cannot supply it. A free-slot ambiguity can only be narrowed by an exhaustive, independently justified candidate set with provenance. Unclassified equipment remains ambiguous until positively excluded with evidence. `decode` runs existing slot readers on private pre-cut test tiles only.

## Decisions

Require three distinct, adjacent guarded polls with identical per-currency stacks, positions and quantities in one scope. A gap over 1.5 seconds in either clock restarts the streak. This is an experimental limit. A poll includes both bag and stash, never an older complementary panel. A locked hole blocks its item. An unbounded bag or flexible hole blocks the proposal. Unknown tiers block all plausible variants.

New runtime plans carry `observation_policy="paired-evidence/v2"`. Within the declared owner scope, the same proof applies to increases, decreases and confirmed zeros. A zero requires a clear fixed position and coverage of every possible additional stack, including the bag. A missing seed supplies no evidence. Historical plans without this field replay with the original decrease and disappearance rules so their stored receipts remain reproducible. Unknown policies fail closed. The study remains observational.

For failed whole checks, `vacancy_confirmations` counts confirmed zeros without a prior positive observation separately from useful recoveries. A confirmed drop to zero from a positive amount still counts as a recovery. Inspect the individual receipts for the complete set of decisions. These counts describe evidence coverage, not earnings or measured accuracy.

`partial-wallet-shadow/v1` references the input polls and gives previous and retained evidence, visible lower bounds, positions, stale reasons, guard and timestamps. Stale retains the old amount and date. Read the receipt status before displaying anything. First_seen makes no claim about opening capital. Rebase breaks continuity after a gap, character switch or reload. Refreshed is a same-value check. Redistributed records a changed bag split at the same total. Changed is an unattributed difference. No status settles an inventory sighting or credits a transaction.

Full means complete within the certified replay plan. Only full advances the shadow full-check time. It never advances a production clock. Partial, held and gap receipts must remain distinguishable. A changed amount and a fresh unchanged observation are distinct. The command line format favors auditability over size. Avoid putting it in the shared UI buffer or writing a full record every frame during play.

## Proposed rollout and owners

1. **Data Capture** can add a separately approved one-way tap of guarded slot facts with stable IDs, positive non-currency evidence and explicit ownership scope. Preserve all production vetoes. Use bounded changed-cell storage and checkpoints, record dropped sequences as gaps, and discard broken references. Maintain an independent private cohort. No second screen capture, OCR pass or recording dependency. Test new sessions with cluttered bags, real transfers in both directions, hidden pages, manual edits and character switches.
2. **GUI & Scans** can review read-only freshness after calibration. Show last confirmed amount, last attempted check, per-item time, stale reason and last successful full check separately. Preserve original capital and estimates across a scanner reload. No spendable, valuation or earnings side effects.
3. **Historical Analytics** must agree on a versioned atomic receipt in the existing audit and archive before any approved wallet write. Bind amounts, splits, carried and deferred items, timestamps, source IDs and prior revision together. Reject stale writes. Replay the old whole-wallet and proposed scoped paths side by side. Only settle an earlier sighting once by durable ID, character, session, item and proven scope. A transfer, gap, first sighting or disappearance alone cannot identify income or spending. Require separate approval for settlement.
4. **Trade Tracking** must supply a compatible, time-bounded order snapshot with gross versus already-net units, posted, reserved, returned, uncollected and ambiguous amounts. Withhold unresolved units. Never infer settlement from a partial pair or deduct a reservation twice.
5. **Arbitrage Engine** enables funding last, with separate approval. Both opportunity paths and manual quotes need the same authoritative eligible subset. Exclude stale, unresolved, manual, overlapping, provisional, uncollected and reserved units. Missing, expired or mismatched evidence fails closed.

Measure failed attempts rescued, confirmations by item, full versus partial checks, time to the next authoritative pair, false acceptance, held drops, duplicated settlements and any funding overstatement. Count independent visits separately from repeated frames. Require zero demonstrated invented quantities, false zeros, duplicates or overstatements and independent native validation before promotion. A later differing price or quantity alone is insufficient to grade the earlier pixels.
