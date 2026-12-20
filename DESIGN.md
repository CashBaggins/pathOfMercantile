# Teleprompter design decisions

The gameplay display should answer three questions in a glance. **What do I have? Where did the time go? Which areas are paying off?** It has to work while both hands are busy playing.

This is the December 19, 2026 decision record for the [implemented display](https://github.com/CashBaggins/pathOfMercantile/commit/d9c20a47366ce32a8012ba59a3932abd2f7f2519). The preceding UI is tagged `previous-ui-v1`.

## Read the display from the top

| Region | Decision and reason |
| --- | --- |
| Gold and currency | Mirror the balances and keep their status lights together. Their observation clocks are independent. A fresh check can leave the balance unchanged. Keep both session nets visible when the period range changes. |
| Experience | One thin, segmented strip across the display keeps the panels aligned. Level, estimated progress and ETA justify a glance. A full level history would crowd out area comparisons. |
| Zone and session | Give focused minutes the strongest emphasis. Keep start, current time, elapsed minutes and uptime beside them. The zone tells the player where they are. It cannot establish what produced a gain. |
| Time statement | Deduct background and unobserved time from elapsed time, then account for hub time and any unclassified focus. The reader can reconcile the result down to field time. A minute grid made the same arithmetic harder. |
| Areas or intervals | Keep the left-hand statement in place. Switch just the right table between comparing places and inspecting a sequence of time blocks. |
| Periods | Keep the full-width table in both views. Compare recent pace with longer windows. These rows overlap and should never be added together. |

## Why the three tables differ

- **Areas ask “Where was my time productive?”** Pair gross gold, Divine value and XP with each hourly rate alongside zone and hideout time. These pairs replace the original comparison bars so a short burst and a sustained return are distinguishable. A brief hideout visit on a direct return costs time. Earnings there stay separate. Town remains in the statement and interval view. Brief and active visits are provisional. Mark estimates derived from the XP strip with ≈.
- **Intervals ask “When did the change occur?”** Read distinct consecutive windows. A loss beside substantial hideout time suggests where to investigate. It does not prove that a trade occurred.
- **Periods ask “How is my pace changing?”** Compare the same measures over rolling windows, a session or a calendar boundary. The top balances retain their session context.

The visual choice combines Study II’s Run Log typography and spacing with Minute Grid’s balance panels. Study V’s Efficiency A supplies the main layout and period table. Intervals B supplies the alternate middle table. These choices apply to this display.

## Layout and notation

The 1,024 × 600 teleprompter has a 1,024 × 560 work area. Seven movable panels occupy a centered 1,008 × 548 layout. Use DIN 2014 for figures and Source Sans 3 for labels, with Segoe UI as the installed-font fallback. Keep headings and figures on the same right edge. Leave a stronger break between metric groups than between a total and its rate.

Muted gold identifies gold, cyan identifies Divine value and pale pink parentheses mark losses. Positive numbers need no plus sign. Distinguish an unavailable value from a measured zero. Show minutes in the middle, hours below and scale factors in the column headings. The [renderer](gold_monitor.py) owns pixel sizes and palette values.

## Before changing the display

1. Compare both views at the actual work area, including a long zone name, an active area, missing evidence, a loss and a stale reader. Verify the fallback fonts fit.
2. Trace a pickup through its later deposit, a gap through net and hourly gold, and a boundary observation through adjoining intervals. Compare pooled rates with the raw durations. Check the [projection tests](test_monitor_data.py) and [wallet tests](test_inventory_value.py).
3. Keep the existing recorder and session intact during display-only changes. Follow the [teleprompter runbook](GOLD.md#teleprompter) for controls and the [measurement rules](GOLD.md#reading-the-numbers) for definitions. Use the [wallet guide](ASCAN.md#wallet-estimate) for balance reconciliation and [session review](GOLD.md#reports) for individual observations.

**Open questions.** Five-bin arrows, alternative ways to group town visits and how to compare long histories remain exploratory. The existing review supports inspection of a session. Historical analysis across sessions needs its own design work. A useful first question is whether faster runs came from better field performance or shorter town stops.

## For future design work

The private CashBaggins handbook has [shared design guidance](https://github.com/CashBaggins/cashbaggins-dev/blob/main/docs/interface-design.md) and [six annotated examples](https://github.com/CashBaggins/cashbaggins-dev/blob/main/docs/visual-references.md). In a sibling checkout, start at `../cashbaggins-dev/docs/interface-design.md`. Keep screenshots containing balances and personal session data in the private collection. This page records the project decisions so the public implementation can be understood on its own.
