# Paper strategy log

Kept by the 4-hourly market analyst (playbook: `docs/ANALYST.md` on `main`). Every rule change, hypothesis status change and proposal is recorded here with its date and evidence. The paper book is simulated; nothing here trades.

## Current rule version: R1 (2026-12-01)

Fitted in-sample on 869 Montra launches, 17 Nov to 1 Dec (`docs/wiki/Hot-tokens-review-2026-12-01.md`):

- **Farm pattern:** fees to the creator, the creator funded under 15 minutes before launch, and no anti-snipe fee.
- **Healthy pattern:** not farm; fees routed away from the creator or an anti-snipe fee; and a site or X.
- **Green:** healthy and 3+ tracked buyers in the first hour.
- **Red:** farm pattern.
- **Amber:** everything else, including missing facts.

Study baseline, in-sample:

| Tier | Launches | Dead | Card doubled | Card now below half |
|---|---|---|---|---|
| Green | 28 | 29% | 64% | 50% |
| Amber | 489 | 72% | 32% | 51% |
| Red | 352 | 88% | 27% | 65% |

## Hypotheses

| Id | Hypothesis | Metric | Decision bar | n | Status | Updated | Evidence |
|---|---|---|---|---|---|---|---|
| H1 | Green beats amber out of sample | 72 h share at 2×, share dead | ≥30 per arm, 95% intervals apart | 0 | testing | 2026-12-02 | No JSON-classified window yet; md lines are all amber |
| H2 | Farm-pattern launches die | 72 h share dead ≥ 80% | ≥30 scored | 0 | testing | 2026-12-01 | – |
| H3 | 3+ first-hour tracked buyers beats the paper book's leader-copy entries | focus/green 72 h return vs paper closed trades | ≥30 per arm | 0 | testing | 2026-12-01 | – |
| H4 | Entering at the window's end gives up most of the edge measured at the card | mc_ref vs mc_card on green; 72 h returns | ≥30 green | 0 | testing | 2026-12-01 | – |
| H5 | Fees routed away from the creator lower the death rate | 72 h share dead by fee recipient | ≥30 per arm | 0 | testing | 2026-12-01 | – |
| H6 | Copycat tickers of an earlier winner die faster | 24 h share dead | ≥30 per arm | 0 | testing | 2026-12-01 | – |
| H7 | The 35% paper stop-loss cuts tokens that later double | share of eventual 2× that first fell 35% from mc_ref | ≥20 eventual 2× | 0 | testing | 2026-12-01 | – |
| H8 | Some windows of the day are better for launches | 72 h share at 2× by window | ≥30 per window | 0 | testing | 2026-12-01 | – |

## Proposals

None yet.

## Change log

- 2026-12-01: log started with R1 and H1–H8.
- 2026-12-02 00:00 (UTC+7): `analysis/tools/score.py` written (first run): R1 classification, picks.jsonl lines (idempotent per window), checkpoint scoring, scorecard with Wilson 95% intervals, watch.txt. Markdown-only recaps classify as amber "facts missing" and their lines carry `"source": "md"`; exclude them when testing hypotheses on R1 facts. Windows 2026-12-01/1500 and /1900 logged (no JSON sidecar existed for either); the /2300 recap was missing.
- 2026-12-02 04:00 (UTC+7): recaps for 2026-12-01/2300 and 2026-12-02/0300 missing; the card-report cron has never fired (only 2 manual dispatches). No window classified, nothing scored; 9 lines from /1900 await their +4 h checkpoint. score.py unchanged.
