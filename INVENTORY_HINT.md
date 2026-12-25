# Optional inventory timing pilot

**Off by default.** This is an experiment in when to look. The primary wallet reader and [supplemental recorder](INVENTORY_EVIDENCE.md) remain the sources of evidence. Neither relies on a hint. No change to the trace schema, balance rules, earnings, trade eligibility, gold confirmation count or OCR.

## Trial after integration

For an approved trial, use the normal desktop PowerShell window in the integrated checkout. Scope the environment setting to that launch.

```powershell
$previous = $env:POM_INVENTORY_HINT_PILOT
try {
    $env:POM_INVENTORY_HINT_PILOT = "1"
    python .\session.py start
} finally {
    $env:POM_INVENTORY_HINT_PILOT = $previous
}
```

Only the combined launch supplies the pinned game process ID. Ordinary starts without this opt-in are unchanged. Disabling capture evidence or the inventory probe also disables this pilot. No additional process, recording, calibration, log-in step, hotkey binding or OBS dependency. Changing a shell variable does not change an already running recorder.

## Boundaries

- During eligible hidden-inventory waits only, the recorder checks the [current high bit](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getasynckeystate) of [I](https://learn.microsoft.com/en-us/windows/win32/inputdev/virtual-key-codes) at approximately 32 ms intervals with an 80 ms reserve. The foreground window and pinned PID are checked before and after. The initial state and a held key on refocus do not arm it. No hook, other keys, text, input events, keystroke history, keystroke timestamps or synthetic inputs.
- A transient up-to-down change can prompt up to two checks of the inventory heading using the recorder's existing guarded capture. No retry carries into the next sleep. Typing in game chat can look like the same hint. The pilot cannot tell what was typed or infer intent. A hint alone cannot open a trial. A heading can disappear before the full guard. False starts are allowed to yield nothing.
- Active inventory, known interactions, audit, overload, interruptions and unsupported layouts retain normal polling. The regular path still sees equipment, stash, vendor, controller and rebound-key openings, closing, and changes while open. Short taps may be missed. The pilot drops out on an exception. Existing visibility and timing guards still apply.
- After a positive heading with time remaining, alternate an early normal recorder tick and the ordinary wait. An early tick repeats the original wallet, visibility, foreground, cursor, coverage, context and post-capture checks. It can sample the normal recorder earlier. It cannot fabricate a point or a confirmation. Keep the scheduled first probe eligible under the same opening, preserve the visible-wallet minimum wait and avoid delaying exchange polls. An early normal tick may acquire an additional grid. The hint code itself only requests the heading.
- A narrow focus race remains possible between Windows calls. No atomic focus-and-key API is assumed. Inactive foreground checks, loss of focus, missing references and API failures must fail closed. If this tradeoff is unsuitable, leave the pilot off.

## Review

A clean recorder shutdown prints one aggregate `Inventory pilot` summary to the launch console. There is no new file. Interrupted shutdown can lose the summary. No trial labels, key data or new timestamps are attached to evidence. The normal source UTC and receipt keep their existing meanings.

Compare `early` and `normal` at comparable session lengths and gameplay. Each visual opportunity measures only its next poll. Compare `positive / opportunities` and `located / opportunities`. A positive means at least one readable stack and located means it also carried a source hint. Neither measures acquisition or correct economic attribution. A point queued in time can be delivered later. `positive_lead_ms / positive_ahead` estimates the mean conservative capture lead over the scheduled deadline for early positive points. It excludes unconfirmed opportunities and does not estimate UI latency.

Check `faults`, `late_10ms` (eligible waits finishing more than 10 ms late), checks per window, queued versus delivered, existing probe loss, total gaps, and the rate of later changed stacks. A nonzero fault disables the experiment for the run. Delayed observations can be absent from the counters. The pending comparison is bounded to eight point IDs in memory. Do not combine overlapping evidence or compare raw counts of observations as if each were a distinct item.

Keep the default until representative play shows repeatable earlier useful captures or fewer missed short openings without added loss, latency, distracting UI changes or resource pressure. Alternation provides a practical comparison. It cannot establish a complete accuracy rate. For offline controls run `python -m unittest test_inventory_hint test_inventory_probe test_inventory_signals`.
