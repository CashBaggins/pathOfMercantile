# Paired inventory evidence

This is an opt-in producer for the **private partial-wallet shadow**.
[Desktop integration](PARTIAL_CONSUMER.md) runs through the normal wallet poll
on approved local profiles. It cannot save a balance, resolve a transfer,
credit earnings or fund a trade. No video, additional launch, second screen
copy or additional OCR pass is required. The existing panel guards and
`BalanceSync` remain authoritative.

## Consumer boundary

The wire format remains `paired-cells/v1` as defined in `PARTIAL_WALLET.md`
at 2c4d287. The companion control and worker belong to `PARTIAL_CONSUMER.md`
at 8ccf53b. No new fields, plan inference or reducer changes are required.
The following is the synchronous offline equivalent. The desktop adapter in
`partial_runtime.py` hands detached frames to a single background worker.

```python
from bag_objects import Objects
from paired_cells import PairedSource, Producer, Scope
from partial_evaluation import whole_check

# Resolve private local references and the immutable plan once at startup.
# If loading fails, report degraded coverage and pass objects=None.
objects = Objects.load(local_pack)
producer = Producer(Scope(league, session, character, scanner, calibration, revision), objects)
source = PairedSource(producer, evidence)   # replaces the one ScreenSource

# Existing reader tick. Take the stamp before observation.
previous_stamp = sync.last_read
reading = None if paused else source.poll()
saved = sync.observe(reading)
# Keep the normal official publication path and its exception handling here.

# Isolate this optional handoff AFTER publication, on the same thread.
packet = producer.event(reading, sync, interrupted="paused" if paused else "")
if packet is not None:
    control = whole_check(packet.capture, reading, sync, previous_stamp)
    sink.offer(packet.data, control)
```

- Wrap the optional handoff independently. On a failed poll or failed
  publication use `producer.event(None, sync, interrupted="poll interrupted")`
  and an unknown control. Do not retry or let failures affect the official path.
  Do not supply a full control on a rejected pair or a veto. Treat any such
  conflict as a gap. Record failed offers with the existing sink's loss counter.
- `event` emits the first interruption after a pair, skipping idle ticks.
  `finish` explicitly serializes a single tick for diagnostics. Use one or the
  other, once per tick. An interruption names the interrupted stream, has no
  positive facts and is unguarded. Before any identifiable panel, a standalone
  diagnostic can have panel `unknown`. Omit these idle records from exports.
  An abandoned tick consumes a sequence number. Reused readers never bridge
  gaps by returning the previous pair.
- Require actual session and scanner IDs. Character attribution requires real
  character evidence. For visible-only evaluation an opaque `visit/` token
  occupies the character field and expires at the next interruption. It
  cannot certify account ownership or link two characters. Include the reader, object pack (or its absence) and
  layout calibration in the calibration ID. Supply the consumer's immutable
  seed/ownership revision separately. Use `producer.revise(scope)` between ticks
  on the same scanner to preserve unique IDs. Supply a revised plan with its
  first new poll. A scanner reload needs a new ID. A manual correction or
  changed seed requires a new plan. Keep live and simulated data separate.
- The adapter checks the original returned reading, whole-check stability,
  manual mode, prior manual uncertainty on held reads and additional audit
  warnings. An optical issue can be local. Aggregate vetoes are global.
  Use the optional `veto` argument for additional upstream holds. Do not
  reinterpret the original control from whether the file changed.

## What a cell proves

Keys are panel and native x/y origin. All cells have the same scanner/sequence
capture ID. The actual Currency layout comes from the guarded scan path.
Dedicated pages supply the pre-counter tuple from their read-through cache
only after its digest matches the current tile. The inventory and Currency tap
sees the original tuple directly. Standalone inventory has no access to a
paired observation. The output includes every expected slot, including failed,
ignored and cached results. Missing or obscured cells invalidate the guard.

| Fact | Meaning |
|---|---|
| `stack` | Positive, complete integer and confirmed identity |
| `quantity` | Confirmed identity with a quantity-stage failure, no amount |
| `excluded` | Positive bag evidence for one complete reviewed object |
| `empty` | Positive vacancy for this socket. An equipment interior cannot certify empty |
| `ambiguous` with candidates | Locked socket constraint or advisory icon/family leads. Only a locked constraint is exhaustive |
| `ambiguous` without candidates | Unclassified. A free or unidentified object blocks all plausible balances |
| `missing` | No underlying decision. Never fill from another poll |

The optional score belongs to the original icon reader. Evidence strings carry
the RGB digest (first 128 bits of SHA-256 for bag/Currency, the original
BLAKE2b-128 for dedicated tiles), socket role and cache provenance. An icon
cache hit says nothing about count stability. Exclusion proofs append pack
digest, object class, zero-based bag origin, width and height, and the weakest
component correlation. This is a similarity score, not a probability.

The private reference pack is pinned to its reviewed bytes and currency
catalog. Only eligible unclassified inventory cells or recognized gear
interiors can match. The classifier compares colour structure at a common
scale, local error including the numeral band, and novel bright ink. Require
every piece of an in-bounds rectangular object and reject competing matches.
Only digest-indexed visual comparisons are cached. Membership is recomputed
each frame. Size, a missing numeral, a failed currency lookup, or a dark blue
background cannot establish exclusion. Some exchange assets span cells.
An exclusion applies to this wallet catalog only and says nothing about
the item's value. Unknown skins, glows, tiers and obstructions can still hold
the entire proposal. Use an approved pack on local disk only.

## Ownership limit

The producer certifies physical positions and positive identities **within
the visible pair**. The coordinate map constrains 37 Currency names alongside
14 flexible positions and all 60 carried positions. Essence has locked sockets,
four miscellaneous cells and two unmapped special sockets in its expanded
layout. Ritual and Augments remain positive-only. Unmapped occupancy, a move
to another page or a split between multiple tabs cannot be resolved by
assuming a default owner. Even a perfect empty socket proves only that
location. A confirmed item elsewhere can disprove sole ownership.

No account-wide exclusive owner can be certified from a screenshot. For an
unrestricted portfolio use unresolved owners until an explicit audited
perimeter exists. The pilot's locked-name perimeter is a conditional study
assumption. Preserve coverage exceptions, hidden holdings, manual seeds and
transfer holds in the consumer. An ambiguous cross-page observation is reason
to revisit a plan, never a reason to grant exclusivity.

## Validation

Run `python -B -m unittest test_paired_cells`. Consumer compatibility tests
also run with the companion modules importable. For a private simulated
integration export, use the consumer's producer-acceptance test and paired
control replay. Validate new native art, changed positions, mixed bags and
unseen negatives before considering a wider use. Keep quantity-study holdouts
independent. Never enroll reviewed or simulated examples as live evidence.
