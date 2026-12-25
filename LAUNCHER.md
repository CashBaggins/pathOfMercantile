# Path of Mercantile for Windows

Open **Path of Mercantile.pyw** with the desktop Python environment, or run
`pythonw -B -m launcher` from the configured desktop checkout. Use the checkout that owns
the local league profile for actual play. A review clone has no current wallet or gameplay
history. Opening the launcher alone never starts a session, a scan or a collector.

## Playing

- Choose **Start Playing** before or after opening PoE 2. The regular teleprompter,
  Arbitrage Alert, Wallet estimate and passive collection still start together.
  Start Playing waits for the game. Cancel wait releases the claim.
- By default the navigation window hides to the tray on attachment. Minimize keeps it
  on the taskbar. Close hides it to the tray. Click the Divine icon or run the entry
  point again to restore the same launcher. Right-click for session actions and Quit.
  If the tray is unavailable the window minimizes and Settings offers Quit.
- Exit the game normally to save the review. Game process exit also ends the session
  after a game crash. The launcher stays available without coming to the foreground.
- **End session** leaves the launcher open. **Quit** during a launcher-owned session
  asks before stopping tracking and waits for the supervisor to finish. Resolve active
  scans and analysis in Arbitrage Alert first. Save desk edits, check the currency tab,
  and consider any outstanding orders. Posted orders remain live when tracking stops.
  Finish and close launcher-started collectors in their own windows to preserve unsaved work.
- Recovery after launcher failure is to open it again from the same checkout. A session
  started separately remains separate. The launcher never adopts or restarts those tools.

[The command line](ASCAN.md#desktop-sessions) works independently. Keep its terminal open
for command-line sessions. The optional launcher runs a separate windowless process that
uses the claim, game attachment, worker management and shutdown code in session.py.
A private per-run mutex exists only inside that supervisor's session claim. The launcher
pins the stop event and verifies the original run again after confirmation. Old log files
and process IDs alone cannot authorize a stop. No task, shortcut, service, new keyboard
hook, recording dependency or package installation is required.

## Component recovery

**Session status** and `python session.py status` show trade tracking separately
from the wallet. **Running** requires an active journal with a recent order capture
report for this session. Capture can be waiting for the exchange or away from PoE.
When the journal is down, status checks the recorder's local report independently.
**Journal stopped · Order capture connected** means capture is still reporting but
the journal is offline. Individual fills and fees still need supporting evidence.
If the journal remains stopped after a separate recorder start, use the combined
launcher at the next normal startup. Do not start a second session during play.

The supervisor keeps the recorder, ascan and gameplay display independent. An unexpected
nonzero exit or launch failure updates the tray tooltip and requests a silent Windows
notification. This includes a launcher-started supervisor exiting with an error
while hidden. Windows may suppress the notification. The launcher stays in the background.
An open tray menu's session command applies only to the session and phase shown.
Open **Session status** from the footer. **Failed** indicates a known process error,
**Stopped** a clean exit and **Unavailable** an unknown outcome after a separate owner left.
**Degraded** means some functions are affected. **Stale** or **Unverified** readings
alone never trigger a restart. **Unlinked** means the wallet has a reading but the
current gameplay session could not be verified.

While paused, select the offered recovery action and confirm. The supervisor reuses its
original startup environment, including inventory timing. Check fresh readings afterward.
The launcher cannot adopt a separate process. For a command-line session, follow the
[terminal recovery steps](ASCAN.md#recover-one-component-during-play).

## Navigation

Use the arrow keys or Tab and Enter. Gameplay display explains the existing teleprompter
controls. Display layout lists the connected displays without moving any companion.
The optional desk bridge can show the alert, wallet or trade history on the existing
desk thread. It has no search, scan, order or quit command. Saved wallet and trade
reports remain accessible with the desk closed. Scan preferences stay in Arbitrage Alert.

The guide root comes from the existing passive-guide setting. The collectors use the
local GearBatch and MapBatch folders under the private tools root (override with
POM_TOOLS_DIR). Map preparation keeps the current indexed batch, restock instructions
and guide separate. Verify actual play order in the guide. The latest review uses
gameplay start time. Recording Studio and transcripts resolve the private projects
drive only on request. Add links in launcher/links.py and wire specialized actions in launcher/ui.py.

## Checks and experiments

Open Session status from any footer item. Look for these distinctions.

- A recorder mutex means the recorder is running. A current gold session heartbeat
  establishes tracking. The last confirmed gold reading can be older.
  Where available, the recorder's current same-session persistence report can explain
  **Buffering**, **Saving**, **In memory** or **Gap**. Leave a buffering recorder running.
  A persistence report cannot confirm a new balance.
  With the recorder stopped, **Deferred** marks a queued save at the last reported exit.
  **Check save** indicates possible lost readings. Check the session log before resuming.
- The wallet uses the existing currency feed, matching session, confirmation, pricing
  coverage and pending audit. **Review** can appear with a healthy heartbeat. Open the
  tab with inventory visible, or use the existing balance audit for an unresolved reading.
  **Paused** means away or auditing, **Retrying** follows a read error and **Stale**
  reports the last heartbeat separately from the last balance check. **No signal**
  means no sample, **Unavailable** a reported reader failure and **Stopped** a closed
  reader or absent scanner. See [feed diagnostics](ASCAN.md#wallet-estimate).
- The active desk supplies its existing OCR and scan checks. Without a desk signal,
  the visible launcher checks the configured laptop heartbeat and queue in the background
  about every ten seconds. **Check staged files and OCR** runs the read-only preflight.
  A missing share leaves navigation and independent tracking available.
- Archive summarizes the latest local desktop sync report including outstanding receipts.
  Check the scheduled collector and NAS separately with `python automation.py status`.
  The settled hidden launcher does no periodic database or share reads.

**Settings → Faster inventory checks** shows current and next-start [inventory timing](INVENTORY_HINT.md).
**Automatic** inherits `POM_INVENTORY_HINT_PILOT`, just like `python session.py start`.
Unset or `1` makes checks eligible by default. Use `0` for ordinary passive timing.
Saved **On** and **Off** choices override that variable for launcher starts only.
Existing preferences carry over. Changes apply next session and leave running
recorders, component recovery and the shell environment alone.

**Eligible** describes startup settings. With PoE focused, pressing I can prompt
an earlier check. The recorder still verifies the panel and keeps passive timing
when hints are unavailable. Disabling evidence (`POM_CAPTURE_EVIDENCE=0`) or
the inventory probe (`POM_INVENTORY_PROBE=0`) blocks accelerated checks even
with **On** selected. Separately managed recorders have their own settings.

Preferences live under ~/.config/path-of-mercantile/launcher.json. Private launch logs
and ownership receipts live under the league's ignored live/launcher directory.
If shutdown stalls, inspect Session status and the log before taking action. No worker
is force-closed by the launcher. For a launcher-only update wait until the session
ends before using Quit. Desk bridge changes load at the next desktop ascan start.

## Offline acceptance

Run `python -B -m unittest test_launcher test_launcher_windows test_session` on Windows.
The tests use temporary profiles, isolated Windows objects and fake game and worker
signals. The native UI test uses a separate invisible desktop and substitutes the shell
notification and menu selection. In ordinary use verify the real tray, placement,
balance confirmation, collector save dialogs and review after game exit.
