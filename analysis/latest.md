# Market analysis · 02 Dec 2026 03:00 – 07:00 (UTC+7)
<!-- analysis-window 2026-12-02/0700 -->

> **Recap missing, third window in a row.** This run expected the 03:00–07:00 window (recap due 07:07 UTC+7). Polling `origin/reports` every ~2 minutes from 07:41 to 08:01 UTC+7 found no `reports/2026-12-02/0700.*` (nor the missing 2300 / 0300 files). The newest recap is still **15:00–19:00 (01 Dec)**, already analysed in [1900](../2026-12-01/1900.md). **No new window could be analysed, classified or picked.**

## Why the recap is missing (public workflow metadata, read-only)

| Check | Result |
|---|---|
| `card-report` workflow | `active`, cron `7 */4 * * *` UTC on `main` |
| Scheduled runs expected | 23:07, 03:07, 07:07 UTC+7: **none appears**, not even a failed or queued run |
| Last run of any workflow | deploy, 01 Dec 22:34 UTC+7; `card-report` has only the two manual dispatches of 01 Dec |

- Three consecutive scheduled firings skipped is no longer "first-run jitter". GitHub cron is best effort; a schedule that has not fired once in 12 h usually needs a nudge (a new push to the default branch re-registers schedules) or an external trigger.
- Owner's fix (the analyst does not dispatch workflows): dispatch `card-report` with `until=boundary` for 07:00, and backfill 19:00–23:00, 23:00–03:00 and 03:00–07:00 with explicit `until` values (16:00Z, 20:00Z, 00:00Z on 01–02 Dec) so scoring has prices at the +4 h / +24 h checkpoints. Longer term: an external cron (VPS or a scheduled task) calling `workflow_dispatch`.

## Sections 1–7

**Not available.** Pulse, new launches, attention, losses and farms, narratives and the paper-book review all need a recap for the window. Nothing here is inferred from older data.

### 6. Paper focus

**No pick.** The 1900 avoid list stands (SAGGITA, JAW, WHITTLE, GEL) and is still being scored. PORTED stays a candidate for the first window with JSON facts, not a logged pick.

## 8. Scorecard update

| Lines logged | Due a checkpoint by now | Scored this run | Why |
|---|---|---|---|
| 11 (4 avoid, 7 universe) | 9 lines from 1900 at +4 h (due 23:00 UTC+7, 01 Dec) | 0 | no recap at or after the checkpoint exists |

- `score.py score` re-ran: 0 scored, watch list unchanged at 11 addresses. The +24 h checkpoint for the 1900 lines falls at 19:00 UTC+7 today; if recaps resume before then, the +4 h scores will be taken from a much later price and labelled with the recap they came from.

## 9. Strategy notes

- No hypothesis changed status (n = 0 on R1 facts everywhere). R1 unchanged. No proposal, no draft PR.
- Process note: the feedback loop has produced zero scored lines in 12 h. Until the recap runs reliably, the strategy loop is stalled, not just slow.

## 10. Data caveats

- 19:00–23:00, 23:00–03:00 and 03:00–07:00 are all missing, so the next analysis cannot make a 24 h comparison.
- No recap has yet carried the JSON sidecar; every logged line is `source: md`, tier amber "facts missing".
