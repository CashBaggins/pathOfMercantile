# Native quantity study

Desktop ascan starts one low-priority worker with the normal currency reader. It uses the same guarded 68 × 68 RGB cells at native 2560 × 1440. It has no screen access, balance writer, publisher or return path to the UI. Only the original reader publishes inventory, freshness and confirmed balances. The post-publication callback provides scalar facts about the real three-view checks. A rejected tab without usable cells remains a layout diagnostic. No recording is required.

## Evidence

The private league folder `live/quantity-shadow` contains the audited `controls.json`, session assignments, worker health and two separate rings. No NAS path is read during gameplay. Keep this directory out of Git. Check the UTC epoch heartbeat and state in `health.json`. Expect an update within roughly ten seconds during play. An unknown session waits for an active gold session ID. A missing, untrusted or mismatched calibration permits glyph comparisons only. A stopped worker, stale heartbeat or missing records represent lost coverage. To opt out for a future launch use `POM_QUANTITY_SHADOW=0`. The existing `POM_CAPTURE_EVIDENCE=0` also disables the study.

One launch reads one digest-pinned snapshot. Its reader fingerprint includes local calibration. The worker checks that ID against the installed build, checks native geometry, then replays every reviewed control through a separate reader before allowing any background checks. This lets compatible builds reuse the same audited snapshot. A failed control, metadata mismatch, missing private dependency or changed snapshot retains glyph-only operation. Check calibration_error in the heartbeat. Rebuild and audit privately if the controls no longer hold. Use only independently checked native controls that agree with the original reader and exact count stencils. Never import a proposed correction, a wallet prediction, or a test target into its own support set. There is no online learning. Bound support to four distinct counts per panel, render, layout, name, tier and exact icon body. Verify suffix overlap, require another count exposing the suffix, and explain residual bright pixels against one earlier observation. A pristine replacement of every hidden pixel can defeat the check. An unsupported bag tier is numeric evidence only. Confirm vacancies only against a reviewed interior at the same position and class, with at most 48 single-level channel changes. Dedicated grids without vetted matching controls stay unsupported.

- A changed hold (including a changed rejected pixel digest) enters the challenge set. Controls sample 1 in 24 changed successful stacks and 1 in 80 vacant cells. Visit boundaries restart sampling. Same decisions on accepted stacks are not rehashed each poll. Unnumbered equipment and frames blocked before slot recognition are outside this denominator.
- There are 16 pending tiles at most, with controls limited to the first four places, a separate 32-entry check queue, a five-per-second limit and two-second expiry. Drops, shutdown losses and errors are coverage gaps. No catch-up from other sources.
- Each cohort retains 512 raw RGB cells and 16 rotating 128 KiB journal pages. Total crop budget is under 14 MiB plus bounded metadata and frozen calibration. Verify the RGB digest before reviewing a rotated slot. Keep selected private exceptions on durable storage after review, outside the polling loop.
- Tile records include immutable baseline fields in item, quantity, reason and score order, separate experimental fields, references, glyph coordinates, timestamps, queue lag, cost and provenance. A score describes only the icon. Raw numbers, supported numeric evidence, conflicts and eligible alternatives are different outcomes.

## Review

Run `python -B quantity_report.py` offline for the development cohort. It groups by gameplay session, reader, method and calibration. A three-view pair counts as complete when the actual confirmation advanced without warnings or unknowns. A possible additional complete read requires identical blockers in all three views and a supported alternative for every blocker. Manual review, missing events, other vetoes and unproven tiers cannot rescue a pair. This optical upper bound does not simulate transfer reconciliation, economic effects or the opportunity cost of a later trade. Report interrupted attempts, censored visits and elapsed time until the next complete pair separately. Repeated identical frames count once.

The first subsequent distinct gameplay session is reserved as a whole, even across scanner reloads. Do not tune against it. After freezing the study, use `--sealed --blind NEW_PRIVATE_DIRECTORY` for pixel-only export. Adjudicate independently before opening results. Supply `--sealed --labels PRIVATE_FILE` with a JSON object keyed by decoded RGB SHA-256. Each adjudicated entry carries `reviewers` (at least two), `item` and `quantity` (positive integer, zero for proven vacancy or null if unresolved). Repeated crops and matching item/count combinations across visits are correlated. Keep these groups together and separate previously seen combinations from genuinely novel ones. Break out sources, tiers, alignment, digit length, families and render revisions. Review enriched failures separately from random controls. Retain a future patch for another independent evaluation.

The promotion gate includes no new wrong accepted item, tier, count, vacancy or unsafe truncation across blinded data and damage tests. Require demonstrable complete-pair benefit and a separately agreed error budget. Even 2,995 independent representative recoveries without an error only put the one-sided 95% upper error bound near 0.1%. Synthetic edits, calibration crops and repeated frames cannot support that claim. No automatic promotion exists.

Run `python -B -m unittest test_quantity_shadow` offline. Set `POM_QUANTITY_REGRESSION` to the private extracted study directory with its verified controls to include the native joined-reflection case, the held suffix, the restored-art limit and the leading-seven positive control.

## Production count protection

The desktop count reader now checks the next possible digit for full-height
occlusion and duplicated texture, including the right edge outside the print
band. An isolated high-variance patch with incoherent color channels on
otherwise coherent artwork can veto a prefix where suffix proof is unavailable.
On calibrated native artwork it also checks the exposed suffix and
unpainted rails. A segmentation failure can use a separate exact-stencil
retry with reviewed background witnesses. It requires one continuous native
integer, origin and baseline evidence, no decimal, conflict or abbreviation,
verified exposed reflections and one intact trailing strip supported by two
different prior counts. Even a single exposed reference in a verified group
can veto an obstruction. If the baselines vary, that group is veto-only.
The print cannot change the selected icon, tier,
vacancy, caps or any higher-level wallet decision. No new recovery operates
on dedicated grids or on ambiguous base/second-tier inventory families.

stack_proof_review.propose compiles the pinned count-free verification file
offline. Use only reviewed calibration views with independently checked item,
layout and complete print. Group by panel, exact item, body and render rail.
Keep differing renderings separate and omit inconsistent groups. Check the
compiled digest with LF line endings. Re-test full reads and damaged examples
before changing the pin. Never include the failed reading in its own controls.

The shadow's tolerant printed-pixel comparisons, suggested alternatives and
vacancy experiments remain observational. Production never consults shadow
results, cohorts or the private snapshot. Test with python -B -m unittest
test_stack_proof test_stack_guard test_quantity_shadow. POM_PRINT_CASES
optionally points to a private folder with cases.json and original PNGs.
