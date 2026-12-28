# Execution evidence v1

For comparing decisions over time, see [Performance and coverage](#performance-and-coverage) and the [scheduled private snapshot](#scheduled-private-snapshot).

The [combined launcher](session.py) starts a private shadow journal alongside the existing [trade ledger](trade_log.py). It reads saved observations and never edits an alert, balance, order or official trade. The journal also runs offline against preserved inputs. An existing non-journal database is refused.

## Replay

```python
from execution_evidence import Journal
from execution_sources import import_book, import_telemetry, import_wallet, import_panel

with Journal(private_path) as journal:
    aid = journal.start(account_and_league, saved_actionable_alert)
    for metadata, source_reference in archived_books:
        import_book(journal, aid, metadata, archived_market_csv, source_reference)
    import_wallet(journal, aid, archived_wealth_csv, stop_utc)
    import_telemetry(journal, aid, archived_observations_db,
                     saved_actionable_alert.get("scan_timestamp", saved_actionable_alert["timestamp"]),
                     stop_utc)
    import_panel(journal, journal.pending(account_and_league), reader_packet)
    report = journal.export(aid)
    candidate = journal.replay(aid)
```

The example takes preserved inputs. Skip unavailable sources. Use one scope per player and league, stable across sessions. Keep the source files or immutable crop references under the same private retention policy. Discovery previews with no actionable loop may supply earlier books and a source reference. They cannot open an order.

## Contract for the engine and market research

- `schema` is `execution-evidence/v1`. The `attempt_id` uses scope, desk session, scan and original alert UTC. `forecast` retains the input alert. `timestamp` starts the observation window. The optional `scan_timestamp` finds the exact sizing ledger row. Never swap these clocks.
- `evidence[]` retains UTC, precision, kind, source, immutable reference, facts and deterministic ID. A repeated ID must have identical content. A later view or a new calibration needs a new reference. Preserve original readings and any independent reviews separately. Context records carry their start and stop. Empty cards, focus loss, dropped frames, obstructed fields and OCR uncertainty do not close an order.
- `attributions[]` contains claims in review order. Each links a stable order ID and claim ID to its proof IDs and method. A reviewed claim requires positive evidence. A producer claiming a native ID must also confirm that ID. The current pixel reader exposes no proven native order ID. Never substitute a slot, terms, screenshot hash or alert ID. A payment, editor sample or order reading may be used only once, even across attempts. No claim writes back to the trade ledger.
- `orders[]` distinguishes leg, order, and replacement. Allocate a fresh order ID on each post. Link a replacement to a confirmed cancellation on the same leg. An abandoned attempt can still have locked currency. A decline needs a positive decision. Neither a stale quote nor a later scan counts as a decision.
- `placement_utc`, `alert_to_post_s`, `quote_to_post_s`, `first_fill_window` and `wait_s` are bounds. A debit bounds a posting between two reads. It is not an input timestamp. The lower wait bound ends at the last directly observed open state. The upper bound is null until a terminal display. Precision also depends on the input clock, especially for media offsets and second-resolution scan metadata.
- `books.before` and `books.after` retain their individual observation offsets. Rates are units of take per give. Available stock is in take, competing stock in give. Reverse a quote by inverting rates and switching sides. Keep the editor's displayed price in the linked editor evidence. A nearby order book is a sample, never an exact reconstruction of the book at submission.
- For `listed`, `partial`, `completed` and `cancelled`, use cumulative executed quantities. `spent` and `received` describe the last supported fills, with `fill_rate` in take per give. Badges after a withdrawal may differ from cumulative fills. Require distinct withdrawal evidence. A conflicting completion display goes to `terminal_review`. Its literal badges remain in `terminal_display`, previous fills retain their earlier `last_fill_read_at`, and locked, collectible and return quantities stay unknown. A confirmed residual needs reviewed resolution and a separate return observation. Never infer a refund from a sales-side badge.
- `observations.posting_hints` finds a possible fee sequence using the original sizing join when present. A new scan, edit or explicit close interrupts that heuristic. Hints cannot assign a payment or fill. `confirmed_refunds` counts only positively attributed gold credits. Zero confirmed refunds does not prove forfeiture. An unresolved cancellation stays open until there is evidence of fee disposition.
- `observations.observed_fill_net` is the vector of supported currency conversions, including uncollected quantities. It is neither available capital nor profit. `realized_net` stays null until all legs and collections, charges and any cancellation disposition are supported. Value that vector and gold separately in the engine. Preserve failed attempts and censored waits in research.
- `context_seconds` and `open_context_seconds` give interval unions, with gaps or conflicting coverage marked unknown. Foreground exchange time is an upper-level context measure. It cannot identify attention, active management or passive wait. Only explicit activity evidence can assign `managing` or `waiting`. Do not extrapolate exposure past the last observation.

## Independent recovery replay

[`Journal.replay`](execution_replay.py) reduces only the saved forecast and raw observations. It neither consumes nor creates reviewed claims. The result uses `execution-replay/v1` and always sets `requires_review`. A `corroborated_candidate` includes proof IDs, UTC bounds, posted and realized rates, cumulative partials, collections, gold movements and a net currency vector. A `review` result gives the first unresolved reason and no totals. The underlying journal still holds the incomplete evidence.

The reducer requires the exact sizing wallet, a recent paired baseline and the first subsequent full paired inventory. An intervening specialty tab cannot refresh that baseline. It pairs visible charges with nearby unique card terms, requires positive terminal labels, and checks independent bag movements, visible badge upper bounds, gold continuity and the closing vector. A hidden counter remains unknown on its source frame. A smaller badge during withdrawal can be the balance still on the card. The reducer never credits a missing card, a market depth change or a commentary transcript.

Each distinct posting gets its own ID. A completed order may return unspent input. A new post of the collected remainder uses `relisted_from`. A correction after explicit cancellation uses `replaces`, even if the old currency is collected later. A pickup credit needs an observed positive gold change near the first withdrawal and a matching unused request fee. `cancelled_no_credit_seen` records the observation window only. It cannot establish a general forfeiture rule. The optional `integer_test` compares a capped remainder with the smallest whole lot at the exact limit. It never determines order status.

This first reducer deliberately supports a limited recovery pattern. It requires a matching first order, a single continuous gold segment in the hideout, supported bag changes, linear request fees and clean wallet boundaries. Ambiguous identical orders, partial manual cancellations, intervening edits or scans, mixed transactions and cross-session gaps need separate attribution. Retain pending attempts across these events. Never require the player to wait in the exchange to preserve an identity.

Run `python -B -m unittest test_execution_evidence test_execution_replay` for synthetic coverage. To include a trusted private case set `EXECUTION_REPLAY_CASE` to an absolute path to its `case.json` outside the checkout. The test pins the adjacent claim-free `raw-report.json` by SHA-256 and checks the closing cutoff, totals, ordered outcomes and review boundary. Keep both files, calibration and source material private.

## Normal operation

Run `python .\session.py start` as usual. The [supervisor](execution_shadow.py) runs one background thread in the parent after both children launch. It continues when the scanner child restarts, drains after the producers stop, and retries unfinished batches next launch. An exception in shadow processing does not stop either recorder. Standalone ascan does not own this thread. No recording, notification, hotkey or manual Log Trade action is involved.

Open `Mercantile-private/<league>/execution/Journal.md` on the checkout drive. The linked per-attempt JSON gives UTC bounds, proof IDs, rate comparisons, withdrawals, credits and unresolved issues. `health.json` shows the reader check time, source health when available, sequence, backlog, errors and stop status. Confirm a current observer session and advancing sequence during exchange visits. An available database alone does not prove new observations. If a post is missing, retain the evidence and check the producer health and calibration before changing any trade.

The private `journal.sqlite3` uses WAL. The `runs` table keeps session start and clean shutdown checkpoints. `attempts` keeps the immutable forecast. `readings` and `links` preserve shared proofs, `changes` keeps material transitions, and `latest` contains the derived `execution-shadow/v1` views. The existing reviewed claim tables are independent. Use SQLite backup for an open journal. Do not sync the main file alone. No new NAS job is installed. Scope is the local single-player league profile. Do not share a profile between different players.

### Producer and desk interfaces

- The scanner saves actionable desktop results in `live/plans/*.result.json`. The consumer checks file identity, profitability and orders. Discovery and selection alone establish no posting. See [Single-order route choices](#single-order-route-choices) for the read/write boundary.
- Data Capture owns the guarded sampler, calibration and [producer API](order_cards/README.md). Use `spool_path(profile)` and `read_events(path, after=cursor, limit=512)` in read-only mode. Preserve contiguous increasing sequence numbers, UTC, the gold recorder session ID, intact `order-card/1` packets and standalone gaps. Never reuse sequence numbers. A pending decode stops the reader. Missing sequence ranges are evidence gaps. A reset or replacement of the source database needs explicit cursor migration.
- The global cursor commits with private staging, including unlinked packets. Each attempt then commits packet links and its cursor together. The rolling late-alert buffer holds recent events for fifteen minutes after consumption. Links and supporting readings for open attempts persist. Capture owns bounded pixel retention. The journal keeps normalized observations and digests, which do not guarantee a crop remains available.
- A synthetic order identity links an attempt to an observed charge. A slot or matching terms alone cannot establish a unique order. Check for shared debit, card, withdrawal and credit proofs across alerts. A collision withholds both results. A later scan can have its own sizing join while older attempts retain their own baselines.
- The shadow reader observes `observations.sqlite3` and `live/wealth_log.csv` read-only. Bag cells and unpaired glimpses never count as complete pickups. A payment or withdrawal needs contemporaneous evidence in the same recorder session. Open order histories survive absence, a later scan and a new session. A new session cannot bridge an unobserved withdrawal. No strategy assumes that being away means cancellation, or that a player needs to stay in the exchange.

### Reading a result

The [lifecycle reducer](execution_lifecycle.py) reports a last observed listing, partial fill, terminal display, pickup, recovery or unresolved transition even before settlement. It retains a supported prefix when a subsequent transition is missing. `market_wait_s` bounds posting to terminal display, `collection_delay_s` bounds terminal to first pickup, and `recovery_to_post_s` describes return to relist or observed cancellation to replacement. An absent upper bound means the end has not been seen. Delay cannot establish attention or intent.

- **Reconciled** requires the strict replay and a paired wallet, including the first closing cutoff. Repricing and later earnings cannot change that result. The shadow total is a candidate, never permission to book it.
- **Route observed** requires additional independent pickup, badge and wallet agreement when continuity is interrupted. It reports `exchange_only` and keeps `totals` empty. Intermediate paired wallets must equal observed capital posted and withdrawn at each checkpoint. The reducer excludes unrelated non-route changes and separate field activity. An unexplained route delta, edit, local payment, mixed pickup or identity collision withholds the result.
- **Review** keeps unresolved evidence for inspection. Missing cards, currency obscured at collection, unverified baselines and identical competing orders can prevent a result. **No verified post** is a lack of evidence. Only an explicit desk decision supplies a skip. A cancellation can be collected later. An observed credit needs the actual gold movement with matching timing and amount, including on a cancelled order. Absence of a credit is not a universal refund rule.

Run `python -B -m unittest test_execution_shadow test_execution_evidence test_execution_replay test_order_cards test_order_capture test_session test_trade_log`. The private fixture also tests intermediate states and the first closing boundary. Before considering any official writes, audit consecutive native sessions against independent receipts, including skipped alerts, competing routes, interrupted play, partial cancellations and delayed pickups. Require zero false settlements or duplicate evidence use, explain every discrepancy and keep review mandatory on incomplete evidence. The official matcher and its existing automation remain unchanged.

### Collection evidence in shadow mode

The regular recorder import reads optional exchange observations from `gold_states.trace`. The journal stores `inventory_point` readings alongside the original interval revisions and preserves their distinct source IDs. This consumer requires no separate launch, recording or additional player action. Missing trace fields leave the legacy bag and card paths available.

* Preserve the original session, source run and sequence (`id`), `opening`, capture UTC, receipt, panel, area, seed, context gaps and any generation change. Keep the 60-cell mask, individual counts, unknowns, cursor restrictions, reasons and art keys. The journal records host context separately. A host-only location remains provisional. Availability is bounded by capture, receipt and recorder time. A late import can revise a view without moving the observation time.
* A personal order must already be linked by the posting path or the ordered card and paired wallet path. The latter requires independent empty-panel transitions and matching terms. Use consecutive `inventory_v1` samples from one foreground exchange visit, with gaps at most 1.5 seconds and a matching terminal card within two seconds. A source restart requires a fresh pair. Only use `inventory_probe_v1` as a fallback if the primary stream is absent. A visible rise from an explicit vacancy or a smaller stack of the same currency can span several cells. A hidden payout counter also requires a repeated quantity. Never infer returned principal from a missing counter.
* Block ambiguous orders, cursor interference, changing unknowns, moves, unrelated spending, and changes of focus, session, panel or area. Unrelated stable icon evidence can coexist with a clear pickup. An opaque square cannot establish its own count or absence. `bag_cells` is positive-only. In older recordings a single aggregate increase can be supported by two complete exchange totals within five seconds and an exact counter. The last extension of an unchanged recorder interval does not date the original bag sample.
* An optional `collection` projection (`execution-collection/v1`) exposes per-order status, terminal bounds, received and returned amounts, withdrawal observation bounds, evidence IDs, availability, and issues. Reduced counters and positive-only sightings remain separate. Sum only accepted withdrawals once per revision, replacing a prior projection for the same attempt. A claim reserves one source change even when both legs of a return appear together. Competing attempts lose disputed attribution. No change to strict settlement, gold or profitability follows from this projection. Even `complete` means only that all linked legs have collection support. Continue to use the existing accounting gates.

Run `python -B -m unittest test_execution_collection test_execution_acceptance` with disposable profiles. Private replays also accept `EXECUTION_PICKUP_CASE`, a compressed JSON mapping of recorder slices with bounds, states and wallet rows, alongside the existing optional native fixtures. No video or reviewed outcome is supplied to the live-input reducer. Keep the independent card recognition, simulated repeat observations and historical review separate.

### Partial evidence and receipts

An optional `support` object (`execution-support/v1`) keeps evidence for a paired wallet when the strict replay lacks a complete economic receipt. The first eligible comparison must use the verified sizing join and audited stash plus bag. Held, deferred and overlapping route assets cannot establish coverage. Review the following fields independently.

- `wallet` records observation IDs, times, and the measured delta. `wallet_exact` compares it to the entire plan including funding. A match alone carries no execution claim.
- `personal_orders` records the planned leg index, empty-panel anchor, appearance and terminal bounds, readable counters and supporting card IDs. A terminal label alone cannot certify amounts collected. A missing badge is unknown. Inspect the original fields through the linked readings.
- `fee_candidates` contains isolated, ordered, matching debits with their own observation windows. `missing_fees` lists unpaired leg indices. Mixed movements stay in `unassigned_gold_ids`. Candidate debits are not a net cost. Keep the original profit quote and the mark of the entire asset change separate.
- `supported_conversions` requires distinct, newly visible personal cards for every leg in order, exact terms, completion labels and the matching wallet. A tooltip may hide a counter only when the identity fields remain readable and another clear frame supports the identity. The first link needs a fresh alert or renewed selection. A late closing observation by itself does not expire a prior link. Conflicting identities, relists, unexplained activity, expiry and ownership collisions prevent this conclusion.
- `consistent_unconfirmed` means a matching wallet and at least two distinct, ordered fee matches without personal order proof. `unresolved` retains weaker or inconsistent observations. `disputed` indicates a conflicting claim or a pending source check. Never add these amounts across opportunities. The `claims` list is for detecting overlapping evidence within this private projection only.

Supported conversions stay in Review. Read the personal card timeline for the full sequence. The strict `orders` array may stop at the first unresolved pickup. A later pass closes the remaining route while keeping the earlier evidence. Existing strict reconciliation covers partial settlements, better prices, cancellations, credits and relists with sufficient proof. Neither path writes the official ledger.

### Gold and valuation in Review

- `support.fee_receipt` requires supported conversions, a fresh opening balance, one ordered direct debit per leg, overlap between each debit interval and the empty-to-personal-card transition, and an exact balance chain. Its `overlap` fields bound observations, never server timestamps. Recorder `gold_v1` confirmations can tighten the upper bound to the first print of a confirmed run. Single prints and candidates cannot create debits. A mixed movement spanning the opening stays unassigned. Only an independently confirmed endpoint before the first empty panel can seed a new chain in that case.
- `support.verified_net_gold` is the observed decrease through the paired check in that simple, debit-only case. Credits, extra movements, conflicting sightings or shared proof prevent a verified fee receipt. Keep `fee_candidates` visible without adding them to strict order fees. Both projections may refer to the same movement.
- `performance.supported_result` separates the wallet movement at the alert marks from a provisional trading benchmark. Show the latter only when the frozen composition adjustment reconciles the marked movement to the quote. Efficiency also requires verified fees. Missing evidence stays null. Shared ownership or source catch-up withdraws this estimate. Neither this object nor its copy in `cohort.opportunities` contributes to `performance.actual` or settled economics.

### Recovery and component health

The combined launcher must keep exactly one `execution_shadow.Supervisor(profile)` in the parent outside child restart loops and call `close()` after producer shutdown. The parent must remain alive or be resumed through the normal combined launch path. Standalone children cannot restore a lost parent. A dedicated local `owner.sqlite3` lock excludes overlapping supervisors and releases on process exit. Internal errors publish a retry state when possible. No producer database is used for ownership.

GUI consumers can call `execution_health.read_health(profile, session=gameplay_id)`. Check `state`, `age`, `observer_matches` and `recorder_matches` separately. The v1 report identifies the owner PID and heartbeat. States are starting, active, degraded, draining, retrying, stopped, stale (over 30 seconds or a clock anomaly), absent, unreadable or unknown. Only the lease holder publishes `starting`. During the first pass, progress through attempts and readings can refresh this state at most once every five seconds. It carries no producer coverage or financial authority. A blocked worker will still go stale.

After a poll, the report uses the poll start time and includes the observed producer status and timestamp, last sequence, decoder wait, backlog, retry attempts, committed recorder checkpoints and optional measurement errors. Verify producer freshness independently. A live consumer alone is insufficient. A stale heartbeat calls for checking the parent before recovery. Restarting only the scanner does not replace the journal worker.

The exchange feed resumes at a durable sequence per consumer. Preceding expired frames remain gaps. Gold movement and context come only from a read-only snapshot, released before journal writes. The `telemetry` cursor advances atomically with imported evidence to committed context time. Poll time in `consumer.through` never bounds delayed recorder replay. A new cursor rechecks from the scan. Producers must commit context and movements in chronological order. The optional `observations.sqlite3.health.json` v1 transition report signals a possible backlog for the matching recorder. It is neither a heartbeat nor evidence of funds. The observer never reads the recorder outbox. Errors in optional performance calculations remain local to the affected projection.

One read-only wallet tail check per normal poll with consumers wakes pending reconciliation on a new committed movement. Unchanged feeds retain the 30-second periodic fallback. Shutdown forces a final check. Only committed context advances the checkpoint. A missing optional currency-check table does not block wallet import.

Run `python -B -m unittest test_execution_acceptance test_execution_support test_execution_routes test_execution_shadow test_execution_performance` offline. Optional private inputs are `EXECUTION_RECOVERY_CASE` (compressed source slice with original report, plans, events, through time and classic observation), `EXECUTION_ROUTE_CASE` and `EXECUTION_REPLAY_CASE`. The integrated native reader test also needs `EXECUTION_NATIVE_PANELS` (closed standalone SQLite snapshot only), `ORDER_CARD_CONTROLS` and `PRIVATE_GOLD_CASES`. It checks independent one-print and simulated-repeat paths, including a prior balance and a real SQLite lock. Simulation cannot establish historical repeated observations. Validate a real producer interruption, scanner reload and combined resume with the same gameplay ID and advancing observation cursors before adoption.

## Single-order route choices

The shadow runs through the existing combined session. No recording, extra launch or manual Log Trade is required. This checkout only implements the consumer. The GUI producer and live acceptance remain separate. Do not publish schedules through this interface. The consumer ignores results with `execution_schedule`.

**Write.** Preserve the immutable focused result. Write one atomic UTF-8 JSON file per explicit choice at `live/plans/<session>-<scan_id>.intent/<id>.json`. Use a fresh unique filename-safe ID, identical on redelivery. Copy desk session, integer scan ID and exact alert timestamp from the focused result. Use offset-aware UTC for the choice. Example using synthetic values

```json
{"version":1,"id":"c101","session":"desk-example","scan_id":42,"alert":"2025-01-05T09:00:00+00:00","at":"2025-01-05T09:02:00+00:00","decision":"select"}
```

Use `select`, `resume`, `pass` or `abandon`. The original `<session>-<scan_id>.decision.json` skip is still understood. Never issue a choice for hiding, restoring, changing scans, losing focus or shutting down. A resume records real renewed intent on an open route. The first explicit close stops new postings under that choice. Use a new focused result for a new attempt. Pass and abandon leave earlier postings independently observable.

**Read.** Use the private journal's `latest.result` in read-only mode, keyed by attempt ID. Restore selected routes including zero orders, outstanding orders even on closed routes, and review rows. Avoid a status-only visibility filter. Support legacy projections lacking `route`. Existing hidden timeout rows are reprojected from saved facts on startup. An offered, unselected alert may be collapsed. Do not treat visibility as disposition.

- `route` contains `plan_id`, ordered legs with `leg_id`, `post_id` and original terms, `selection` and `decisions` proof IDs, `disposition`, `closed_at` for explicit closure, `open`, `outstanding` and `watch`. A planned post and a physical order have distinct IDs. A recovery has a new debit-backed order ID under the same planned leg. Keep the original forecast.
- Show `orders[].progress`, `partials`, `terminal_bounds`, `pickups`, `withdrawn`, `uncollected` and the performance commitments. Missing quantities and open upper bounds remain unknown. A restored last observation is no guarantee the order is still in that state. Cancellation and collection are separate. `unassigned_cards` preserves literal sightings grouped by terms for review. These groups are neither counts of distinct orders nor receipts. Do not sum conflicts or write projections to the ledger.
- The initial five-minute discovery lookback excludes old unselected files. An intent directory bypasses that lookback. The short spool buffer, idle polling, 15-minute parking of untouched offers and 90-second drain of settled routes regulate work only. Choices wake dormant consumers. An expired spool interval stays a coverage issue.
- Five minutes limits a weak inference from a recent interaction. A direct charge and a matching personal card are independently required. A delayed selected first post can instead use a continuous observed exchange visit, renewed intent or a fresh compatible stable editor before the charge. A competing scan or intervening edit requires renewed linkage. Existing order observations can resume across scans and sessions without that first-post inference. Missing coverage, ambiguous ownership and repeated terms remain reviewable.
- Sparse wallet columns need independent paired coverage at opening and closing. A header change cannot retroactively prove a zero. Wallet agreement cannot replace observed posts. Use `EXECUTION_ROUTE_CASE` to run the optional private paired regression (original evidence and corrected cards) with `python -m unittest test_execution_routes`.

## Performance and coverage

Use the normal combined launcher. Read `cohort.json` beside the private journal or query SQLite `latest(attempt, result)` in one read transaction. Each `<attempt_id>.json` keeps the existing shadow contract and adds `performance` with schema `execution-performance/v1`. The [reader](execution_inputs.py) never supplies input to the game. The [performance calculations](execution_performance.py) never select a recommendation.

| Evidence | Definition and limits |
|---|---|
| Original terms | `attempts.alert` stores the emitted forecast. `decisions.body` retains matched sizing inputs, linked prior discovery and book evidence IDs. The projection's `decision` contains recommended terms, outside funding, frozen rates, gold and available alternatives. A discovery selection expresses which route to refresh. Only the verified card and charge establish a posting. Missing alternatives stay unknown. |
| Books | The desktop archive job caches the league-checked scanner CSV on a source change. A later journal pass, possibly the next launch, joins by scan, oldest timestamp, UTC window and pair. Raw rows retain source orientation. `decision.quotes` follows the recommended legs, with available stock in take units and competing stock in give units. Ages inherit the scanner's second precision. An earlier book and a fresh editor price cannot establish depth at posting. |
| Drafts | Sample Data Capture's [editor feed](order_cards/README.md) about every 150 ms between journal drains. Require a fresh, stable, validated reading from the gold session. Preserve source fields, quote, calibration and digest. `editor_observations` groups stable runs. `commitments[].editor_near_debit` shows same-pair, same-session readings within three seconds leading up to a charge read. Check `before_charge_interval` and `matches_post` separately. A retained draft, repeated terms after posting or a difference from the plan cannot prove intent or a mistake. Fast edits can be missed. |
| Time and capital | Join `commitments` to `orders` by order ID. First observed fill, last open, terminal, pickup and recovery are distinct. UTC bounds cover sampling uncertainty. A null upper bound stays open. Releases identify each observed returned input or output collected. Availability ends the observed lock on that posting, even when the cash was subsequently reinvested. `observed_draw` accumulates outside units and peak gold at read times, with debits first on ties. Asset peaks may occur separately. |
| Effort | `effort` counts charges, partial counter updates, stacks, distinct bag transitions, cancellations, replacements and relists. These counts can overlap. A bag transition can represent several items. Neither frame counts nor bag transitions count clicks. `context_s` measures observed panel and focus coverage. `active_seconds` stays null without direct measurement. Waiting for pickup does not establish active work or a reason for absence. |
| Realization | Only `actual` from an unambiguous paired settlement supplies a realized label. `interrupted` is a separate receipt comparison. Unresolved cases retain individual observations. At the original rates, value each nonzero portfolio movement including residuals. Missing prices withhold the affected mark. Keep raw currency outcomes separate from Div equivalents. `trading_surplus` and `quoted_profit_div` can differ from the comparable portfolio mark when funding changes composition. |
| Variance | For each leg, add `fill_vs_post`, `post_vs_forecast` and `volume_effect` as exact fractions of the output currency. They describe receipts above or below the posted limit on actual spend, the change in limit on actual spend, and the difference in spent quantity at the original limit. Their sum is the change in receipts. Account for the change in input separately. A relist is linked by collected funds. Repeat charges, cancelled fees and relist costs are overlapping descriptions of gross fees. Deduct each observed credit once. |

### Repeated trades

`execution-cohort/v1` includes every saved actionable alert since installation. Use `attempt_id`, never scan number alone. Report counts by category, confidence, strategy version and issue before comparing results. A recorded skip without contrary posting evidence is `declined`. There is no timeout-based abandonment. An explicit matching `abandon` decision after a posting can label an unresolved attempt. The current desk emits skips. Ambiguous signals, unverified starts, open or cancelled attempts, interrupted receipts and missing measurements remain in the denominator. No missing outcome is worth an assumed zero. Conflict rows cannot contribute a realized return.

The aggregate efficiency divides the sum of priced, paired outcomes, including losses, by their total net gold and scales by one million. Never generalize this conditional result to all starts without reporting censoring, outstanding costs and follow-up duration. A later alert overlapping an order includes the later funding requirement for that asset. An overlap can be only possible. It proves neither a blocked trade nor foregone profit. Discovery previews, unselected alternatives and unobserved markets have no fill labels.

For [Arbitrage Engine](EXECUTION_ECONOMICS.md), load one private view and pass only an eligible receipt to the existing reducers.

```python
from execution_performance import receipt
from execution_costs import settlement
from execution_economics import resource_history

candidate = receipt(view)  # raises on a conflict, gap in settlement proof or incomplete attempt
rates = view["performance"]["decision"]["rates"]
observed = settlement(candidate, rates)
# Use independently verified free balances after other commitments.
exposure = resource_history(candidate, rates, free_wallet, free_gold)
```

Keep strategy and forecast versions, the exact alternatives actually shown and a stable selected-variant ID in the desk result when available. GUI can supply explicit abandon or recovery choices with the alert identity and UTC. Data Capture can improve coverage with a durable editor sequence and independent interaction events. Market Intelligence can join simultaneous depth by directed pair and UTC. Until supplied, intent, active time, queue position and counterfactual outcomes remain unknown. Preserve native success and failure examples before comparing policies.

## Interrupted posting and partial wallet checks

For an interrupted next leg, `orders[].continuation` links an independently seen funding stack or pickup, a fresh empty personal order panel and two matching observations of one slot. This path requires the prior completion, exact next terms and a direct debit in the same hideout session. Existing choice, freshness, identity and dispute rules apply. The stack alone proves neither its origin nor collection. Unlinked later card groups retain their sample counts and observed states after a linked prefix. Count unique orders by order ID.

Only a guarded `currency_partial` receipt can bridge to the first full check. `partial_checks` preserves the confirmed route quantities and source IDs. Carried values cannot close a route. Conflicting updates, edits, intervening gameplay or unexplained changes still require review. A clear opening and complete closing coverage remain necessary, including evidence for sparse zeros.

`support.residual_consistent` describes one observed reduction to zero on a completed selling counter that matches the difference in the paired wallet. Keep the original quote separate. The wallet mark is provisional. Use the existing withdrawal evidence and strict settlement fields for actuals, and exclude pending transfers and returned principal from map income. An order panel gap between posts does not invalidate separate direct gold steps. An outage spanning a debit still prevents fee verification.

Run `python -B -m unittest test_execution_continuation` with a disposable test environment. Normal collection uses the existing session worker and requires no additional launch.

### Serial orders collected after an interim wallet

The shadow reader also checks consecutive single-order visits when the strict replay cannot establish the full route. Each order needs an empty-to-occupied transition, one slot, compatible visible terms, a distinct direct debit and the original association checks. The posted request may differ from the quote. The named payout, explicit counts and charge must agree. An unreadable input icon additionally requires an observed pickup from the preceding order, the staged stack and an exact outgoing bag change at posting. Raw card fields remain untouched. An empty panel alone never proves a pickup.

`interim_wallet` describes a check with capital still committed. Original order IDs persist as the last known state progresses from listed or partial to awaiting collection and awaiting wallet. The last open reading and first completed display bound the fill, including any time away. Bag changes must be observed within exchange visits. A transfer to the stash cannot become a withdrawal across visits. Each earlier paired check must independently balance against the commitments and pickups at that time. A subsequent wallet can confirm independently observed proceeds. Never choose an endpoint by matching a forecast.

Successful recovery is `route_observed` with `confidence=linked receipts`, `bounds.interim_ids` when present and `exchange_only` amounts. The mark stays in the interrupted category, outside settled totals. Conflicts revoke the attribution. Extra orders, cancellation, relisting, missing coverage or other activity fall back to the existing strict, partial and review paths. No new timeout or user action is involved.

Where a Log Trade row already exists, the private report, per-attempt JSON and cohort reference the same attempt by scanner session, scan, alert timestamp and prediction. This is a read-only comparison. Keep one outcome per attempt. Do not add shadow amounts to official results. This reader never promotes, edits or verifies a CSV row.

## Scheduled private snapshot

The existing [desktop bridge](archive_sync.py) runs [execution backup](execution_archive.py) after checking the active league. No extra job, game dependency, database credentials or NAS deployment is required. The first eligible journal and subsequent changes are backed up on a connected cycle, with a six-hour interval during play and a check after clean shutdown. A short session between syncs may first appear at the next connected cycle. The archive is a private SQLite recovery file outside the PostgreSQL import queue.

Check `execution` and `errors` in the bridge's local `status.json`. `execution-backup.json` records the last verified file, signature and decompressed SHA-256. Look in the configured NAS archive under `automation/execution/<profile>/`. The source uses the SQLite online backup API, including committed WAL pages, with bounded contention. Compression and upload follow the local snapshot. A fresh download must pass digest, SQLite quick check, foreign keys and journal identity before publication. Interrupted partials have no acknowledgement. Older backups are never replaced or pruned. Monitor capacity.

To verify a recovery independently, call `execution_archive.restore_check(archive_path, new_local_path, digest)` with Path arguments. The destination must be fresh. Keep recovered evidence separate from the active writer. The archive includes linked readings and forecasts. It does not guarantee retention of source pixels, external market files or recordings. The live league still requires a first successful scheduled cycle and restore check.

Run `python -B -m unittest test_execution_performance test_execution_shadow test_order_editor test_automation test_execution_economics` for the integration checks.

## Review evidence across one wallet interval

When individual settlement is incomplete, the shadow journal can expose a
`review_window` on the existing attempt. Read its `wallet.delta` together with
`unobserved`. Missing intermediate balances have no delta. A named stack seen
between two legs can corroborate the direction without establishing either
stash balance. A new personal order needs a separate empty-to-occupied
transition. The UTC pairs `appearance` and `terminal` bound observations.
Counter readings may follow earlier withdrawals. Each has its own evidence ID.

Keep `requested` as displayed and `fee_units` as a separate inference from a
direct debit. A movement across a gap records only the observed difference.
Credits, travel, repeated directions and changed first terms remain visible
for review. A disputed window cannot support attribution. Never add a window
to the same attempt's order totals, trading profit, map earnings or CSV.

### Reported trading earnings

The execution journal and the exchange section of newly generated session reviews
report signed wallet changes at the original alert prices. The published cohort
uses one earnings row per attempt after conflict checks. A settled result takes
precedence. Otherwise only an undisputed `wallet_corroborated` route can contribute.
Personal order evidence, paired balances and net gold including refunds must agree.
The total identifies the corroborated portion separately. Unpriced trades retain
quantities and fees but contribute neither value nor fees to the priced efficiency ratio.
Stale comparisons, quotes and manual progress marks cannot supply an earnings amount.

These are trading attributions within the existing wallet. Settlement-only measures,
the CSV, reservations, order controls and map income stay independent. The session
report uses the latest available journal publication for that gameplay session at
render time. Later corrections appear on regeneration.

Log Trade can queue a Review when a fully funded intermediate has no paired
reading, the measured changes match, and an ordered charge sequence supports
the route. The missing name appears in `Evidence.unobserved`. Confirming
totals is disabled. A pending reservation stays pending. An edited first
charge, travel or a hidden charge can still leave no automatic CSV row.
Independent shadow observations do not authorize settlement or free capital.

### Reading an interrupted trade

`review_window.progress` keeps card counters, partial listings, gap IDs, stack
sightings and bounded bag increases separately. Capture time orders the samples.
A late receipt can add evidence once available. A primary inventory transition
needs guarded samples from one exchange opening. Across a longer interval the
reader also needs consecutive source IDs and a visible counter transition.
Discontinuities break sums. Probe sightings can retain a legible quantity
without adding to a primary increase. Even exact badge agreement is a
comparison only. Never add it to `collection` claims.

A partial currency check during execution can show different quantities from
the closing check. If the strict review is unavailable, `review_fragments`
can preserve the independently measured snapshots from the same attempt. It
requires an anchored first post, witnessed personal displays, a continuous
signed gold series and a validated wallet close. Wide appearance bounds stay
unlinked. A skipped display needs an independently named stack between the
surrounding displays. Its debit stays unpaired. A credit can agree with the
unused request fee without proving its origin. Bag comparisons and returned
amounts cannot establish a missing account balance.

Both paths are private and advisory. A disputed projection yields to existing
claims. Trade history reads the atomic cohort publication and joins the exact
alert and forecast to Pending or Review rows. An unbooked review has no ledger
row. Neither projection establishes settlement, clears a hold or contributes
to income. Run `python -B -m unittest test_execution_progress` for synthetic
controls. No recording or separate launch is required.
