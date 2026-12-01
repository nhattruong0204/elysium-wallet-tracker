# Market analysis · 01 Dec 2026 23:00 – 02 Dec 2026 03:00 (UTC+7)
<!-- analysis-window 2026-12-02/0300 -->

> **Recap missing, second window in a row.** This run expected the 23:00–03:00 window (recap due 03:07 UTC+7). Polling `origin/reports` every ~2 minutes from 03:41 to 04:00 UTC+7 found no `reports/2026-12-01/2300.*` and no `reports/2026-12-02/0300.*`. The newest recap is still **15:00–19:00 (01 Dec)**, which was analysed last run ([1900](../2026-12-01/1900.md)). **No new window could be analysed, classified or picked.**

## Why the recap is missing (from public workflow metadata, read-only)

| Check | Result |
|---|---|
| `card-report` workflow state | active, schedule `7 */4 * * *` UTC (on `main` since 01 Dec 17:56 UTC+7) |
| Runs ever | 2, both `workflow_dispatch` (18:41 and 19:44 UTC+7, 01 Dec), both succeeded |
| Scheduled runs expected | 23:07 and 03:07 UTC+7: **neither appears**, not even as a failed run |
| Other workflows | ci and deploy ran normally until 22:34 UTC+7 |

- The schedule has never fired. GitHub often delays or skips the first cron runs of a newly added workflow, and drops scheduled runs under load. The job did not fail: it never started.
- The owner's fix (the analyst does not dispatch workflows): dispatch `card-report` manually with `until=boundary` to produce the 03:00 window. The missed 19:00–23:00 window can be backfilled with `until=2026-12-01T16:00:00Z`. If the schedule keeps skipping, move the trigger to an external cron (the VPS or a scheduled task) that calls `workflow_dispatch`.

## Sections 1–7

**Not available this run.** Pulse, new launches, attention, losses and farms, narratives and the paper-book review all need a recap for the window. Nothing in this file is inferred from older data.

### 6. Paper focus

**No pick.** The avoid list from the 1900 window stands (SAGGITA, JAW, WHITTLE, GEL), and those four are still being scored. PORTED stays a candidate for the first window that has JSON facts, not a logged pick.

## 8. Scorecard update

| Lines logged | Due a checkpoint this run | Scored this run | Why |
|---|---|---|---|
| 11 (4 avoid, 7 universe) | 9 lines from 1900 at +4 h (due 23:00 UTC+7) | 0 | no recap at or after the checkpoint exists yet |

- A checkpoint takes the first recap at or after it, so these lines will be scored late (at a later price) once recaps resume, not lost. Late-scored lines measure a longer horizon than labelled; the script records the recap they came from.
- Still no JSON-scored line: every line so far is `source: md`, tier amber "facts missing".

## 9. Strategy notes

- No hypothesis changed status (n = 0 on R1 facts for every hypothesis). R1 is unchanged.
- No proposal, no draft PR.

## 10. Data caveats

- Two consecutive windows (19:00–23:00 and 23:00–03:00) are missing, so the next analysis cannot make a 24 h comparison either.
- The JSON sidecar landed on `main` (01 Dec 21:22 UTC+7) after the last recap ran, so no recap so far has carried JSON. The first scheduled or dispatched run should be the first with R1 facts.
