# Execution evidence v1

This is an **offline** journal and passive capture prototype. It is separate from the official [trade ledger](trade_log.py). It never edits an alert, balance, order or trade. Use a new private SQLite file outside the checkout. An existing non-journal database is refused.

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
- `observations.posting_hints` finds a possible fee sequence, starting within five minutes of the actual alert, using the original sizing join when present. A new scan or edit interrupts that heuristic only. Hints cannot assign a payment or fill. `confirmed_refunds` counts only positively attributed gold credits. Zero confirmed refunds does not prove forfeiture. An unresolved cancellation stays open until there is evidence of fee disposition.
- `observations.observed_fill_net` is the vector of supported currency conversions, including uncollected quantities. It is neither available capital nor profit. `realized_net` stays null until all legs and collections, charges and any cancellation disposition are supported. Value that vector and gold separately in the engine. Preserve failed attempts and censored waits in research.
- `context_seconds` and `open_context_seconds` give interval unions, with gaps or conflicting coverage marked unknown. Foreground exchange time is an upper-level context measure. It cannot identify attention, active management or passive wait. Only explicit activity evidence can assign `managing` or `waiting`. Do not extrapolate exposure past the last observation.

## Independent recovery replay

[`Journal.replay`](execution_replay.py) reduces only the saved forecast and raw observations. It neither consumes nor creates reviewed claims. The result uses `execution-replay/v1` and always sets `requires_review`. A `corroborated_candidate` includes proof IDs, UTC bounds, posted and realized rates, cumulative partials, collections, gold movements and a net currency vector. A `review` result gives the first unresolved reason and no totals. The underlying journal still holds the incomplete evidence.

The reducer requires the exact sizing wallet, a recent paired baseline and the first subsequent full paired inventory. An intervening specialty tab cannot refresh that baseline. It pairs visible charges with nearby unique card terms, requires positive terminal labels, and checks independent bag movements, visible badge upper bounds, gold continuity and the closing vector. A hidden counter remains unknown on its source frame. A smaller badge during withdrawal can be the balance still on the card. The reducer never credits a missing card, a market depth change or a commentary transcript.

Each distinct posting gets its own ID. A completed order may return unspent input. A new post of the collected remainder uses `relisted_from`. A correction after explicit cancellation uses `replaces`, even if the old currency is collected later. A pickup credit needs an observed positive gold change near the first withdrawal and a matching unused request fee. `cancelled_no_credit_seen` records the observation window only. It cannot establish a general forfeiture rule. The optional `integer_test` compares a capped remainder with the smallest whole lot at the exact limit. It never determines order status.

This first reducer deliberately supports a limited recovery pattern. It requires a matching first order, a single continuous gold segment in the hideout, supported bag changes, linear request fees and clean wallet boundaries. Ambiguous identical orders, partial manual cancellations, intervening edits or scans, mixed transactions and cross-session gaps need separate attribution. Retain pending attempts across these events. Never require the player to wait in the exchange to preserve an identity.

Run `python -B -m unittest test_execution_evidence test_execution_replay` for synthetic coverage. To include a trusted private case set `EXECUTION_REPLAY_CASE` to an absolute path to its `case.json` outside the checkout. The test pins the adjacent claim-free `raw-report.json` by SHA-256 and checks the closing cutoff, totals, ordered outcomes and review boundary. Keep both files, calibration and source material private.

## Activation boundary

Use the existing [merchant worker](merchant_capture/runtime.py) from the normal session launch. No OBS, new gameplay hotkey, input control or separate service is required by the prototype. Nothing is wired into that worker in this change.

1. Have the existing desk alert owner enqueue immutable actionable alerts to a single private writer. Restore pending attempts across all desk sessions for the same scope. Add the journal to the established private archive and backup flow before deployment.
2. In the guarded low-priority child only, pass its validated capture callback to [Sampler.poll](execution_capture.py). The prototype checks the exchange heading and native geometry again, caps polling at two samples per second by default, and keeps a three-packet queue. Identical crops have a ten-second heartbeat. An ineligible surface causes no grab. A full queue drops work and records a gap. Flush `close_gap()` at shutdown.
3. A consumer must durably spool eligible changed crops under a bounded retention budget, record interruptions and then call Data Capture's `Reader.read(sample, session=...)`. Pass the returned `order-card/1` packet to [import_panel](execution_sources.py). Retain the layout, individual field visibility and confidence, displayed counters, session, calibration and digest. Do not infer a fill from the market hover or an empty grid.
4. Use `card_candidates` for review hints only. A persistent identity or reviewed evidence is required across discontinuities. Continue linking new readings while ordinary play and other scans proceed. Leave existing [automatic reconciliation](trade_log.py) and the authoritative ledger unchanged.
5. Before enabling, validate both native layouts, field-level recognition, disk retention, queue pressure and resource use on the target host. A recording replay validates the interface, not native accuracy. Production hook-up needs a normal worker reload after review.
