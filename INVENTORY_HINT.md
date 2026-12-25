# Inventory detection during normal play

Both the desktop launcher and `python .\session.py start` use the same recorder. With the game process pinned, acceleration is **on by default**. Inventory can still open from a stash, vendor or any other route. The primary wallet reader and [recorder supplement](INVENTORY_EVIDENCE.md) continue to poll visually even if the hint is disabled or fails. No extra launch, recording, calibration or binding is needed.

## Control

The launcher can supply an explicit saved choice. Otherwise the recorder uses the inherited `POM_INVENTORY_HINT_PILOT` preference. Use `1` to enable or `0` to disable. An invalid explicit value disables the hint. Either `POM_CAPTURE_EVIDENCE=0` or `POM_INVENTORY_PROBE=0` also prevents acceleration. The supervisor preserves the launch environment on worker recovery. A running recorder does not reread shell preferences.

To opt out for one combined command-line session, scope the setting to the launch.

```powershell
$previous = $env:POM_INVENTORY_HINT_PILOT
try {
    $env:POM_INVENTORY_HINT_PILOT = "0"
    python .\session.py start
} finally {
    $env:POM_INVENTORY_HINT_PILOT = $previous
}
```

## Boundaries

- During eligible hidden-inventory waits only, the recorder checks the [current high bit](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getasynckeystate) of [I](https://learn.microsoft.com/en-us/windows/win32/inputdev/virtual-key-codes) at approximately 32 ms intervals with an 80 ms reserve. The foreground window and pinned PID are checked before and after. The initial state and a held key on refocus do not arm it. No hook, other keys, text, input events, keystroke history, keystroke timestamps or synthetic inputs.
- A transient up-to-down change can prompt up to two checks of the inventory heading using the recorder's existing guarded capture. No retry carries into the next sleep. Typing in game chat can look like the same hint. The pilot cannot tell what was typed or infer intent. A hint cannot establish visibility. A heading can disappear before the full guard. False starts are allowed to yield nothing.
- Active inventory, known interactions, audit, overload, interruptions and unsupported layouts retain normal polling. The regular path still sees equipment, stash, vendor, controller and rebound-key openings, closing, and changes while open. Short taps may be missed. The pilot drops out on an exception. Existing visibility and timing guards still apply.
- After a positive heading with time remaining, advance the recorder tick for every eligible match. An early tick repeats the original wallet, visibility, foreground, cursor, coverage, context and post-capture checks. It can sample the normal recorder earlier. It cannot fabricate a point or a confirmation. Keep the scheduled first probe eligible under the same opening, preserve the visible-wallet minimum wait and avoid delaying exchange polls. An early normal tick may acquire an additional grid. The hint code itself only requests the heading.
- A narrow focus race remains possible between Windows calls. No atomic focus-and-key API is assumed. Inactive foreground checks, loss of focus, missing references and API failures must fail closed. If this tradeoff is unsuitable, disable acceleration.

## Checking results

A clean shutdown prints one aggregate line headed "Inventory pilot" for compatibility. Interrupted shutdown can lose it. No key event, trial label or extra timestamp is attached to evidence. The normal source UTC and receipt keep their existing meanings.

The early group counts eligible visual matches and the very next poll. The former normal comparison group stays at zero. Compare opportunities, queued frames, delivered frames and delivered_ahead (processed by the recorder before the original deadline). A positive frame has at least one readable stack, possibly only a scroll. Located means a positive also carried area and instance context. Positive_ahead counts positive frames queued before the deadline. Positive_lead_ms is their combined queue lead in milliseconds. Neither establishes earlier delivery, earned items or correct attribution.

Check faults, late_10ms (eligible waits finishing over 10 ms late), checks per window, probe gaps and later changed stacks. A fault disables acceleration for the run. Pending comparisons are bounded to eight IDs in memory. Delayed observations can be missing from counters. Do not count overlapping views as independent captures of different items.

Offline controls run with `python -m unittest test_inventory_hint test_inventory_probe test_inventory_signals`.
