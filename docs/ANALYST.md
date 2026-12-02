# AI market analyst (card-report workflow)

On demand, after each card recap, Claude reads the window and briefs the owner like a trading partner: how the market moved, a verdict on every coin that got a card, what deserves attention (paper focus) and what to avoid, and how its own earlier calls did.

**Run it:** Actions › card-report › Run workflow.

| Input | Meaning |
|---|---|
| `hours` | Window length (default 4) |
| `until` | Window end: `boundary` (last 4-hour mark), `now`, or an ISO time |
| `analyst` | Run Claude after the recap (default on) |
| `effort` | Thinking effort: `medium` (default), `low` or `high` |

There is no schedule: GitHub's cron ran 5–13 hours late in this repository and skipped every 4-hour slot of the card recap, so runs are started by hand.

## What Claude sees

- **The window (`reports/<date>/<HHMM>.json`).** Per token:
  - cards by type, and a **timeline of every card**. Wallets appear as per-window aliases `w1`, `w2` …; times are rounded to 5 minutes; HYPE size has 2 significant figures; the wallet's leaderboard bucket and 30-day win rate are included.
  - market cap at the card, at the window's start, now, and at the previous recap; ATH and drawdown.
  - tracked buyers in the first hour; tracked flows in the window; tracked wallets still holding.
  - launch funding: timing and counts, no addresses.
  - Montra's fee recipient, anti-snipe, holders, links and description.
  - The window also carries the **paper book**.
- **Research.** The wiki pages from `docs/wiki/` (hot-tokens study, token theses, Eleos farm, serial launcher, launcher replay, weekly review), with wallet addresses cut to 4 hex digits.
- **Its session** (on the `reports` branch, under `analysis/session/`):
  - `memory.md`: its own notebook, rewritten by Claude at the end of every run, at most about 1,500 words. It holds open theses, launchers and setups that recur, narratives, the regime, lessons from its scored calls, and what to check next.
  - `turns.jsonl`: the conversation. The last 6 runs are replayed verbatim (a short digest of each window, then Claude's full answer), so every run continues the same session.
  - `calls.jsonl` and the scorecard: every focus and avoid call with the market cap at its window. Code scores each call at +4 h, +24 h and +72 h (`watch.txt` keeps open calls priced even without cards).

**Why not one endless chat.** The Messages API is stateless. Replaying every past run would grow each request by roughly 20–30K tokens per run: cost and latency would climb run after run until the context window ran out, and quality drops long before that. Recent runs verbatim, plus a memory Claude curates and a track record computed by code, keeps every request bounded (about 40–80K input tokens) while nothing that matters is lost.

The first run has no memory and no record: it is the baseline.

## What it writes (`reports` branch)

| File | Content |
|---|---|
| `analysis/<date>/<HHMM>.md`, `analysis/latest.md` | The briefing |
| `analysis/scorecard.md` | Track record by stance and checkpoint, and every call |
| `analysis/session/*` | Memory, turns, calls |
| `analysis/watch.txt` | Open calls, read by the next recap |

A short Telegram summary goes to the Consensus group, with a button to the briefing.

## Model and cost

- **Model:** `claude-sonnet-5-5` (override with the repository variable `ANALYST_MODEL`).
- **Request:** `output_config.effort` and a JSON-schema answer through structured outputs. If structured outputs are refused, the request falls back to a plain JSON answer.
- **Tokens:** each run is one request, typically 40–80K tokens in and 5–15K out (thinking included). The briefing's footer shows the exact usage.
- **Cache:** runs are hours apart, so prompt caching would not hit and is not used.

## Safety

- **Key.** `ANTHROPIC_API_KEY` (or `NTHROPIC_API_KEY`) is read from repository secrets and never printed. The job log shows counts and token usage only. Set a spend limit on the key in the Claude Console.
- **Public branch.** The prompt carries no tracked-wallet address, and timeline sizes and times are coarsened. Any 0x address in Claude's answer that is not a token of the window is replaced with `[address]` before anything is written.
- **Answers are data.** They are checked against the schema; notes and calls for tokens outside the window are dropped, with at most 8 calls. Token descriptions are marked as untrusted. A cut-off or unusable answer writes nothing.
- **Failures.** Rate limits, overload and network errors are retried with backoff (4 attempts). If the analyst fails, the recap is already published and its Telegram message already sent.
- **Paper only.** The analyst gives no advice to trade real money; it has no tools, keys or write access of its own. The workflow writes its answer.
