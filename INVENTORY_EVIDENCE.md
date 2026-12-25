# Inventory observations for area research

## Primary wallet feed

The normal desktop session runs both ends. The wallet poll in ascan publishes the original guarded bag decisions after normal publication. The campaign recorder saves point observations in `gold_states.trace.inventory_v1` (a list in the existing JSON). Archive export already carries the entire trace. No recording, new worker, screenshot, input, extra poll or second OCR pass. The diagnostic opt-out `POM_CAPTURE_EVIDENCE=0` disables publication.

## Historical Analytics handoff

Read rows by gameplay session. Parse trace if stored as text. Use event UTC, even when the enclosing state has already closed the inventory. Deduplicate on session and event ID. Use a gap as a break in evidence. Preserve events with unresolved location. For a new return, inspect the earliest point near the transition and the first point with a corroborated hideout context. Keep both if different. Use independent panel, area-entry, sales and wallet evidence to bound the first possible economic action. A first view already at a vendor does not prove a pre-sale inventory.

```python
for point in trace.get("inventory_v1", []):
    if "gap" in point:
        continue  # record this boundary separately
    for slot, item, quantity, score in point["items"]:
        row, column = divmod(slot, 12)  # zero-based
        if point["mask"][slot] == "+":
            observe(session, point["id"], point["utc"], row + 1, column + 1,
                    item, quantity, score, point["area"], point["seed"])
```

These are observations only. Never sum between views or treat an omitted item as zero. Changes can represent transfers, reordering, hovering, vendor actions or stacking. Neither a repeat nor sixty readable positions establish a wallet or an acquisition. Never use for settlement, trading, deposits, official earnings, freshness or funding. The existing `bag`, `bag_items` and `bag_cells` paths are unchanged. Older sessions have no new points. The old positive-only feed can report the same cells at the same UTC, so avoid counting it as independent evidence.

## Per-point fields

- `id` combines a random publisher run and its sequence. `utc` is the original frame timestamp. `receipt` is recorder Unix time. Recorder-only loss notices may lack an ID and capture UTC.
- `guard` is the original screen status. `panel` is bag, other_stash (recognition failed on the tab), or the specific paired panel. `held` reports a paired warning, unknown or pending review. False never implies confirmation. `warning` can indicate the separate display feed was unavailable.
- `cursor` indicates the existing standalone swept-pointer filter. Only positives that survived that filter are named. A blocked paired view has a gap instead. No mouse coordinates are stored.
- `panel_at_receipt` and `visibility_at_receipt` are recorder context, including gold UI visibility, not the capture instant. `area` and `seed` are context hints only. Both are null unless the original observation falls between two valid foreground recorder ticks less than or equal to 1.5 seconds apart with the same log revision. A delayed source can carry `context_bracket="delayed"` only when both clocks bracket it within that same bound and every intervening recorder tick agrees on the valid revision, area and seed. An interruption clears this history. The log can lag. Do not borrow the enclosing state's area when these are null.
- Both feeds can include `context_gap` when the source context is incomplete. Preserve this reason alongside any remaining area hint. A missing seed is an unknown instance. Older points may lack a reason. The mask still applies to the source frame.
- `items` contains [zero-based cell, catalog name, quantity or null, icon score]. The score measures icon similarity only. `reasons` carries additional digit or highlight details by slot. Only a plus has an observed positive quantity.
- `art` contains [cell, opaque icon key] for unresolved artwork where available. This reuses the reader's cached lower-icon digest. It cannot prove identity, a shared stack, count or transfer. Matching art can belong to two different objects. Hover, occlusion and highlights can change a key.
- `mask` contains 60 row-major positions, five rows of twelve.

| Code | Evidence |
| --- | --- |
| + | Recognized positive stack |
| q | Recognized identity, quantity unresolved |
| h | Highlight warning, quantity withheld |
| i | Unresolved icon |
| s | Shared artwork, ambiguous identity |
| ? | Unclassified object or unresolved evidence |
| g | Reviewed interior of equipment |
| . | Positive empty-cell proof in this frame only |
| o | Obscured |
| u | Unverified vacancy |
| c | Otherwise positive cell withheld by cursor filter |
| ~ | No usable classification during cursor filtering |

## Coverage and cost

The desktop-only mapping holds up to 16 polls within 128 KiB. The consumer skips the pre-start backlog and deduplicates by sequence. It records the first two samples of a stable run, changes and a reminder on a later poll after five seconds. `repeated` counts identical preceding samples in that run, starting at zero. Suppressed repeats can skip IDs. Only explicit overrun notices count known lost packets. Repeated identical gap statuses are collapsed. Gap reasons include panel guards, audit pauses, malformed data, source restart, overrun and delayed or inconsistent clocks. A sample older than eight seconds or inconsistent across clocks by more than one second is withheld. A process exit before delivery can lose the final points. Silence cannot establish visibility, inactivity or an empty inventory.

Activate with matching desktop ascan and campaign recorder code at a coordinated session boundary. No laptop, teleprompter, archive schema or NAS service change. After a natural inventory opening, check recent traces for a current UTC, mask length 60, positive item tuples where visible and gaps on close. Simulate offline with `python -m unittest test_inventory_evidence test_capture_reliability test_partial_runtime`.


## Recorder supplement

The normal desktop gold recorder can see the coin before the ascan poll.
It tries the first visible inventory, then backs off when the wallet feed
is recent. The maximum requested rate is one sample per 115 ms for the
first second, then 430 ms until five seconds and once a second thereafter.
Exchange uses the slow rate. Actual cadence depends on the existing tick
and guard costs. Hidden inventories cost no additional inventory grabs.

The foreground game, resolution, coin and either title or grid rim must pass.
One grab covers the largest clear rectangle of cells. External window
samples are taken before and after the grab. The second guard can narrow
the rectangle. No stitching or borrowing cells from another frame. These are sampled checks, not
a guarantee against in-game tooltips or a small overlay between samples.
A separate worker uses the existing native slot reader. It reuses decisions
only for an exact full-tile match. Without credible leading ink it may skip
a costly body search and mark an object unknown. The ordinary reader is
unchanged. On cells with an extra pixel of pitch along both axes, the
supplement can retry a weak icon with the body resized along each axis
and then both. The native and adjusted candidates must agree with clear
separation from the runner-up. The original count must survive verification
without resizing. This excludes badged families and single-unit aliases.
An unresolved cell stays unknown. The worker holds at most two waiting frames and eight results.

Read `gold_states.trace.inventory_probe_v1` as an optional list of **point
observations**. This list is separate from `inventory_v1`. No merging,
summing, forecasting, attribution or settlement takes place here.

- Sort by capture `utc` and deduplicate by session and `id`. An `opening`
  groups a continuous run of observed inventory visibility within one
  recorder context, including some failed attempts. Do not infer duration
  or ownership from this token. Repeats are suppressed for up to three
  seconds. An omitted sequence number does not signify a dropped item.
- `panel` and `visibility` are recorder hints at capture. A null panel
  does not exclude a transaction. `receipt` is Unix time. `area` and
  `seed` are log hints from the source tick, cleared for invalid context,
  mismatches or a delay beyond 1.5 seconds. A log can lag a transition.
  Do not inherit the receiving state's location. Graceful shutdown drains
  completed results once. An abrupt exit can still lose in-flight work.
- Decode `mask`, `items` and `reasons` as above. Only a `+` at that
  same slot represents an explicit individual count. No totals, negatives
  or inferences from missing observations. A change could equally be a
  transfer, merge, purchase, sale or rearrangement. Do not double-count
  simultaneous ascan and recorder observations as independent proof.
- Extra mask characters are `-` for a cell outside the clear rectangle and
  `!` for a near-pointer region. The `c` code in this stream excludes
  the pointer path plus a 32-pixel buffer without naming any object.
  `candidates` uses the same tuple shape as items but contains only
  near-pointer clues inside the wider 180-pixel exclusion. Never promote
  these into confirmed observations, even if a number is present.
- A `gap` is a discontinuity. Reasons include hidden UI, foreground loss,
  audit, unavailable rows, slow grabs, changed panel, worker pressure and
  exceptions. Results can arrive after a gap with an earlier source UTC.
  A result overrun can include `lost` and only a receipt timestamp.

### Private diagnostics

A separate 256-slot ring under `live/capture-evidence/inventory` retains
individual 68-pixel icon crops for selected identified stacks and rejected
counts. Match on session, UTC and slot origin. Unidentified gear, other
desktop content, raw inventory frames and cursor coordinates are not written.
The existing quantity experiment is independent.

An opportunistic field cue reuses the central play sample (nominally every
two seconds) in supported combat areas. Only a bright horizontal band can
trigger a narrow extra guarded crop. A fully enclosed light label with
red strokes can emit `trace.label_probe_v1` with UTC and context hints.
Its private 128-slot `live/capture-evidence/labels` ring retains only a
binary glyph mask at the matching UTC. No name, quantity, pickup or income
is inferred. A marker means a trigger, not a guarantee that the file was
saved or still exists. Most styles and short-lived or peripheral labels
will be missed. Check the local ring before it rotates. Combined extra
diagnostic limits are 5 MiB plus temporary writes. Trace metadata follows
the normal session archive.

Deploy with the next coordinated desktop recorder start. Existing ascan,
the laptop and the NAS need no new process or database migration.
`POM_INVENTORY_PROBE=0` disables these supplements alone. The existing
`POM_CAPTURE_EVIDENCE=0` also disables them. Test with
`python -m unittest test_inventory_probe test_inventory_evidence test_capture_evidence`.
Check the first natural inventory opening for a source UTC, 60 mask
characters, a distinct opening ID and a subsequent gap. Monitor errors,
queue pressure and capture-to-receipt lag independently of wallet freshness.

## Independent cell history

The desktop scanner now adds an opaque `opening` token to primary points.
It ends at a gap and belongs to this publisher only. The supplemental
stream also carries a `generation` after guard failures and, after queue
loss, a `loss_epoch`. Identical pixels cannot suppress a recovery point
across these boundaries. Repeated frames use an exact comparison of the
bounded grid copy, capture rectangle, pointer mask, opening and panel. The
probe still uses the coin gate, foreground check, post-guard, normal poll
delays and bounded queue. There is no keyboard observer.

For paired Currency views, `inventory_v1` may contain `tab_v1`. It inherits
the parent ID, capture time, receipt, context, guard and hold. Its layout
is 1 or 2. Each of its 51 cells is a tuple in this order.

    [x, y, fixed_name_or_null, kind, item_or_null, count_or_null, issue_or_null, icon_score_or_null]

The first 37 are fixed or tier positions. The final 14 are flexible.
Coordinates are the native upper left point. A fixed name describes a
socket, never an inferred identity. Positive `stack` and verified `empty`
carry counts. `quantity` has identity only. `unknown` resolves neither.
An unverified vacancy cannot clear an earlier holding. Missing data,
`tab_gap`, or a different type of stash cannot establish any tab contents.
The same guard and one-pass slot decisions feed both views. The adapter
does not read the wallet journal, take another screenshot or rerun OCR.

Use `inventory_signals.History` in recorder order for both streams. Create
one per gameplay session and reset it on external breaks. Pass through all
gap rows. The result keeps the original event, zero-based bag slot, one-based
row and column, current facts, previous facts and their timestamps. A null
`changed` means the comparison is unresolved. A previous fact describes
only a point in this stream. A consumer must still check area, time,
visibility, actions and compatible hidden items. Keep the raw trace,
including collisions, warnings and masks. Do not infer a new item from a
different slot, a transfer or a changed badge. The recorder commits a state
after sampling, so a frame can predate the state start or arrive after close.

```python
from inventory_signals import History, tab_samples

history = History()
for trace in session_traces:
    for stream in ("inventory_v1", "inventory_probe_v1"):
        for row in trace.get(stream, ()):
            point = history.push(stream, row)
            # point["event"] retains holds, gaps and near-pointer candidates.
            inspect_cells(point)
            for when, sample in tab_samples(point):
                inspect_tab_point(when, sample)
```

The optional adapter emits ring-shaped tab observations. It carries the
parent hold and never confirms an account balance. A predecessor link
requires adjacent poll IDs within 1.5 seconds in one guarded context on
the same item and slot. Compare this stream separately from the native
diagnostic ring. The same poll can occur in both. Never add them or use one
to fill a gap in the other. A blocked cell still prevents any conclusion
that depends on it. No component here publishes earnings or trade funds.

After integration use the next normal desktop session start to load both
the scanner and recorder changes. No other service needs a restart.
Test with `python -m unittest test_inventory_signals test_inventory_evidence test_inventory_probe`.

## Replaying observations after diagnostic rotation

`capture_history` reads one finite session at a time. Supply the original
ordered `gold_states` mappings with `session, focus, trace` including
zero-duration rows, or one equivalent saved inventory state list. Use one
copy. Include unobserved rows and all gaps. Keep recorder order for
validation. Any later chronological comparison uses the actual capture UTC.

| Read-only view | Fields and limits |
| --- | --- |
| `points(session, states, stream)` | Use `inventory_v1` and `inventory_probe_v1` independently. Deduplicate on session, stream and event `id`. Conflicting IDs become gaps. `event` carries original opening, reader epoch/sequence in ID, capture `utc`, arrival `receipt` in Unix seconds, area and seed or context gap, hold, masks and candidates where supplied. `cells` and `tab` are decoded by the existing History guards. Only explicit empties give zero. |
| `cell_runs(session, states, surface="bag", stream=...)` | Per-slot observed levels in run-end order. `first` and `last` reference the original points. `fact` preserves item, count, kind and issue. `prior` is the last delivered endpoint, even if held. `boundary` describes breaks such as different openings and coalesced sequence numbers. It never certifies continuous ownership. Tab positions use native coordinates per layout, bag indices start at zero. |
| `tab_steps(session, states)` | Alternative input to the tab sample argument of the historical consumer. Use instead of matching ring rows or adjacent-only samples. Sorted `(capture_epoch, metadata)` pairs for initial and changed named observations only. `poll` references the parent source ID. `previous` carries only a same-slot, same-item predecessor with its issue. A different item, unknown or vacant predecessor has no implied numeric value. The full vacancy and hold history remains in `cell_runs`. |

Reader changes, corrupted input and transport losses break comparisons.
A long period between two real observations can still bound a change.
Use the existing time, transfer, context, quantity and competing-source
checks before interpreting it. `bag_hold` flags a known unresolved same-item
quantity. A false flag cannot rule out unknown inventory objects. Use the
full parent mask. The strict adjacent-only helper remains available for
consumers requiring continuity. No change to order-card IDs or posting logic.

On graceful exit the recorder drains the existing queues once under the
normal close budget. Late points keep their original ID and capture time
with `shutdown=true`. `after_last_tick` flags a capture beyond the last
accounted tick. Neither extends play. A cleared location can carry an
unverified `source_hint` for review. Never inherit the containing row's
location. A still-running decoder produces a gap. An abrupt process exit
can lose pending results. This needs only the next recorder start.
