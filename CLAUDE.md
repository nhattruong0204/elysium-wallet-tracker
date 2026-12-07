# CLAUDE.md — elysium-wallet-tracker

Project memory for Claude (Claude Code sessions and the in-workflow analyst). Keep it short and true; details live in `docs/`.

## What this is

A wallet tracker for **Elysium** (HyperEVM, gas token HYPE). It follows the top Agora traders plus a watchlist ("tracked wallets"), decodes their trades from the chain, and sends **Telegram alert cards**: buys/sells, clusters, new pools, the 🧠 thesis, serial-launcher warnings and due diligence. Later cards about a token reply to its first card.

Around it:
- the **Consensus bot** (multi-wallet confirmation, separate group);
- a **simulated PAPER book** that copies leaders;
- the **onchainflow.app** dashboard and a Telegram UI;
- the **card-report** workflow: a recap markdown and JSON per window, then the **AI market analyst** (Claude Sonnet 5.5 via the API, `docs/ANALYST.md`).

Owner: Truong (UTC+7). He trades on-chain and wants a skeptical, numbers-first trading partner, not hype.

## Map

| Path | What |
|---|---|
| `agora_tracker/` | The service (Python 3.12, SQLAlchemy, PostgreSQL 16) |
| `agora_tracker/engine.py`, `classify.py`, `collector.py` | Chain scan → trades → alert payloads |
| `agora_tracker/cards.py`, `notify.py`, `thesis.py` | Card rendering, the outbox → Telegram (reply threads), the 🧠 thesis |
| `agora_tracker/serial.py`, `launchers.py`, `launchintel.py` | Serial launchers, launch funding, launch intel |
| `agora_tracker/paperbook.py`, `config.py` (`PaperConfig`) | The simulated paper book and its rules |
| `agora_tracker/consensus_delivery.py` | Consensus bot delivery |
| `agora_tracker/schema.py`, `migrations/` | Tables (`notification_outbox`, `service_state`, `token_market_snapshots` …) |
| `scripts/card_report.py` | Recap: markdown plus a JSON sidecar, run read-only on the VPS |
| `scripts/market_analyst.py`, `scripts/analyst_memory.py` | The AI analyst: inbox, timers, memory tool, outbox |
| `scripts/market_metrics.py`, `scripts/render_dashboard.py` | Market dashboard: metrics JSON (read-only on the VPS) → static ECharts page at `dashboard/` on `reports` |
| `.github/workflows/card-report.yml` | Recap, then analyst, then Telegram (manual dispatch only) |
| `.github/workflows/deploy.yml`, `scripts/remote.sh` | Deploys and ops actions driven by `deploy/OPS_REQUEST` on the `ops` branch |
| `docs/OPERATIONS.md` | Every feature's runbook, dated. Read the relevant section before changing a feature |
| `docs/wiki/` | Research records (studies, theses, farms, launchers); published to the GitHub wiki |
| `.claude/skills/` | Project skills (token due diligence, market briefing, card-report ops, alert-card dev) |

The `reports` branch holds generated output only: `reports/`, `analysis/`, `dashboard/`, and `README.md`. Never hand-edit `reports/`. `analysis/memory/instructions.md` is the owner's.

## Commands

```bash
pip install -r requirements.txt pytest ruff mypy
ruff check . && mypy agora_tracker
TEST_DATABASE_URL=postgresql+psycopg://tracker:tracker@localhost:5432/tracker_test pytest -q
pytest -q tests/test_market_analyst.py tests/test_card_report.py tests/test_market_dashboard.py   # analyst, recap, dashboard
```

CI (`ci.yml`) runs lint, mypy, pip-audit, the full suite against Postgres 16, and a Docker build. A runner timing out on "install browsers" is infrastructure: push an empty commit to re-run.

## Hard rules (owner's standing constraints)

- **Never**:
  - hold, import or ask for wallet keys;
  - sign or broadcast transactions;
  - execute trades;
  - turn on automatic execution or copy trading.
- **The PAPER book is simulated.** Advice is "paper focus", never "buy".
- **Deploys only after the owner merges and says "deploy".** They go through the `ops` branch (`deploy/OPS_REQUEST`, for example `action=tracker`). No production migration without review. Don't restart PostgreSQL, the dashboard, the Telegram UI or the Revival bot unless asked.
- **Never merge PRs or self-approve.** Keep #95 unsigned and #96 untouched.
- **Never invent test results, evidence or SSH access.** Production checks go through the read-only probe workflow only.
- **The repo and the `reports` branch are public.** Actions logs print sizes and counts only: no secrets, no tracked-wallet addresses or labels. Token contract addresses are fine; describe launchers by short address.
- **Don't unmask pseudonymous devs.** "Rug" describes price action, not intent.
- Research records go in `docs/wiki/`. Feature changes get a dated section in `docs/OPERATIONS.md`.

## Domain rules of thumb (from `docs/wiki/Hot-tokens-review-2026-12-01.md`; in-sample, treat as hypotheses)

- **Strongest signal:** tracked buyers in a token's first hour. With 3 or more, 56% of cards doubled; with a single buyer, 22% did.
- **Farm pattern:** fees go to the creator, the creator was funded under 15 minutes before launch, and there's no anti-snipe. 88% of these are dead, and only 1 in 325 is worth $100K.
- **Healthy pattern:** not a farm; fees are routed away from the creator or anti-snipe is on; and the token has a site or X.
- **Tiers:**
  - Green: healthy, plus 3 or more first-hour tracked buyers.
  - Red: farm pattern, or a launcher whose previous 2+ launches all died.
  - Amber: everything else.
  - A bundle holding over 10% caps a token at amber.
- **Bridge alias:** when the funder equals the creator plus `0x1111…1111`, the creator self-bridged. That is not a team link.
- **MONTRA-quoted pools:** prefer `source='montra'` snapshots, because Agora's are in MONTRA units.

## Conventions

- Production-grade Python: argparse, logging, config-driven design, retries with backoff, idempotent and replay-safe writes, tests for every behaviour change.
- Commits end with the Co-Authored-By and Claude-Session lines. PR bodies end with the Claude Code line.
- Branch names are descriptive, e.g. `ai-market-analyst`, `alert-reply-threads`.
