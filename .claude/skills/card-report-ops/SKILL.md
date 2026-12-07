---
name: card-report-ops
description: Run, backfill, debug or change the card-report workflow and its AI analyst stage (recap markdown/JSON, Telegram summaries, analysis/ memory). Use for "run the report", "why didn't the briefing post", "backfill windows", "the analyst failed".
---

# Card-report operations

**Workflow:** `.github/workflows/card-report.yml`. It is manual dispatch only; GitHub's cron skipped every slot in this repo, so it was removed. The owner runs it from Actions › card-report. Cloud sessions can't dispatch workflows (403), so ask him.

| Input | Use |
|---|---|
| `hours` / `until` | Window. Backfill with `until=2026-12-01T16:00:00Z` and so on, one run per window, oldest first |
| `analyst` | Off to publish the recap only |
| `effort` | `medium` by default; `high` for a deep read |
| `ask` | A message to the analyst. It always pings Telegram |
| `consolidate` | Memory consolidation pass (also automatic every 8 runs) |
| `dashboard` / `dashboard_days` | Rebuild the ECharts market dashboard (`dashboard/` on `reports`), window 1–30 days |
| `telegram` | Off to skip both Telegram posts (trial runs) |

## Steps

1. **Build:** SSH to the VPS, run `scripts/card_report.py` read-only in a throwaway tracker container, and split stdout into `report.md` and `report.json`.
2. **Publish:** write `reports/<date>/<HHMM>.{md,json}`, `latest.*` and `README.md` to the `reports` branch, retrying a push race 3 times.
3. **Recap to Telegram:** the Consensus bot posts the top rows and buttons.
4. **Market dashboard:** `scripts/market_metrics.py` read-only on the VPS → `scripts/render_dashboard.py` → `dashboard/index.html`, `metrics.json`, `history/`. It also attaches the `market-dashboard` artifact. A failure here doesn't block the analyst.
5. **AI analyst** (`scripts/market_analyst.py`):
   - push events into the inbox;
   - Claude works through the memory-tool rounds and returns its JSON answer;
   - write `analysis/`;
   - commit, even after a failure, so events stay pending.
6. **Briefing to Telegram:** only if the analyst chose to ping, or he asked something.

**Quickest view:** each run's **Summary** page (Actions › the run) shows the recap and the analyst's briefing in full, plus a collapsed analyst log. The `reports` branch keeps the permanent copies.

## Debugging

- **Job log.** It shows counts and token usage only, never content. Look for `run #N`, `answer after K rounds`, and `notify=`.
- **"window already analysed and nothing new in the inbox":** expected on a re-run. Use `ask` or `--force`.
- **HTTP 400 mentioning format/schema or the memory tool:** the script falls back automatically. A 401 means the `ANTHROPIC_API_KEY` secret is wrong. A 429 or 529 is retried with backoff.
- **State to inspect** (`analysis/session/`): `inbox.jsonl` (pending events), `outbox.jsonl` (ping decisions), `turns.jsonl` (usage per run), `consolidations.jsonl`.
- **Changing the JSON sidecar.** Update `card_report.to_json`, `market_analyst.compact_tokens`, the field list in `docs/ANALYST.md`, and the tests. Keep tracked-wallet addresses out of the JSON: timeline wallets are per-window aliases, times are rounded to 5 minutes, sizes to 2 significant figures.
- **Dashboard panel empty:** the page lists failed sections at the top; the job log has `WARNING market_metrics: <section> failed: <ErrorType>`. Adding a metric means changing `market_metrics.collect`, `render_dashboard.chart_data` or the tables, and `tests/test_market_dashboard.py`. Keep it aggregates plus token addresses only.
- **Tests:** `pytest -q tests/test_card_report.py tests/test_card_report_tg.py tests/test_market_analyst.py tests/test_market_dashboard.py`.
