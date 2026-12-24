# Inventory observations for area research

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
- `panel_at_receipt` and `visibility_at_receipt` are recorder context, including gold UI visibility, not the capture instant. `area` and `seed` are context hints only. Both are null unless the original observation falls between two valid foreground recorder ticks less than or equal to 1.5 seconds apart with the same log revision. The log can lag. Do not borrow the enclosing state's area when these are null.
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
