# Per-currency checks

## Production Currency checks

Desktop ascan automatically checks Currency and inventory together. The
guarded reader supplies its original slot decisions to `wallet_scope`. A
stable pair needs the normal three matching samples. No OBS, extra OCR,
private calibration pack, evaluation worker or manual approval is required.
Automatic saving must be enabled. A cursor veto, interrupted read, obscured
cell, invalid scope or unrecognized panel cannot authorize a partial update.

The unit of authority is one currency across the current bag and Currency
tab, with the same normal equipment classification as a clear check. It
does not establish ownership across all characters or unobserved locations.
Only publish exact sums. A failed locked socket blocks its own name. A
recognized stack with unreadable digits blocks that identity across all
locations. A proven family with an uncertain badge blocks all its tiers.
An unrestricted free slot still prevents complete totals. Existing quest
aliases stay held. Manual holdings, corrections, known portable items,
hidden owner pages and conflicting storage do not receive partial updates.
Ordinary clear checks and dedicated page reconciliation remain authoritative
for resolving those cases. A partial visit never replaces the last full
page view or adds a saved split to a newer one.

### Integration contract

* `BalanceSync.observe` returns true only for a changed official wallet.
  `pending` can coexist with a save. It prevents publishing a complete bag
  or refreshing the last-clear clock. Use `display_status` and the warning
  list. Keep the partial caption ahead of any general alias badge.
* The existing guarded writer saves the wallet and a normal Inventory
  receipt with `BalanceRead.source = currency_partial`. Unchanged visits
  also persist one receipt per stable visit for per-item clocks and holds.
  They produce no movement, no full checkpoint and no price-history row
  in the display. Retain them when exporting or replaying the history.
* The receipt's `stash` and `bag` are restricted to `coverage.confirmed`.
  `coverage.partial_at` applies only to those names. `coverage.unresolved`
  stores earlier confirmation times where known, or null. `last_clear`
  preserves the prior full clock. `visible` contains positive subtotals
  only. Never interpret an absent key as a zero, use a partial bag as a
  later comparison baseline, or add visible subtotals to the saved wallet.
* Funding must use `stash_coverage.latest` and `funding_counts` before order
  reservations. Recheck coverage even if the wallet file has not changed.
  Partial receipts retain warnings and cannot prove exchange settlement.
* Earnings replay uses the confirmed set for opening capital and matching
  earlier sightings. Other sightings can still settle on a later check.
  A partial check cannot establish a whole-bag transition or narrow the
  location window for a later recovery. No source of income is inferred.

Run `python -B -m unittest test_wallet_scope test_wallet_review test_partial_runtime`
for offline regression checks. Use only disposable profiles for experiments.

## Separate observational study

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
