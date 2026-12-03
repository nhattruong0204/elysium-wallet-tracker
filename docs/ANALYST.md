# AI market analyst (card-report workflow)

On demand, after each card recap, Claude Sonnet 5.5 reads the window and briefs the owner like a trading partner:
- how the market moved;
- a verdict on every coin that got a card;
- what deserves attention (paper focus) and what to avoid;
- how its earlier calls did;
- a reply to anything the owner asked.

**Run it:** Actions › card-report › Run workflow.

| Input | Meaning |
|---|---|
| `hours`, `until` | The window (default: the 4 hours to the last 4-hour mark) |
| `analyst` | Run Claude after the recap (default on) |
| `effort` | Thinking effort: `medium` (default), `low`, `high` |
| `ask` | A message to the analyst: it answers in the briefing and always pings Telegram |
| `consolidate` | Also run a memory consolidation pass (automatic every 8 runs) |

## Design: an always-on agent that is woken by hand

The design follows Anthropic's [Building always-on agents](https://claude.com/blog/building-always-on-agents). The agent sleeps between runs. A run wakes on events, does the work, writes durable state and goes back to sleep. Here the "worker" is the workflow, and the durable store is the `reports` branch, so git also keeps the history.

The `card-report` concurrency group allows only one run at a time, the article's single worker per inbox.

| Primitive | Here |
|---|---|
| **Event inbox** | `analysis/session/inbox.jsonl` (details below). |
| **Timers** | `analysis/session/timers.jsonl` (details below). |
| **Memory** | `analysis/memory/`, exposed to Claude as `/memories` through the Messages API memory tool (`memory_20250818`). |
| **Permissions** | Claude's only tool is memory (details below). |
| **Outbox** | Claude decides whether a run is worth a Telegram ping (details below). |

### Event inbox

Every run pushes its events into the inbox, deduplicated by id:
- the window;
- the owner's `ask`;
- due timers;
- calls that reached +4/+24/+72 h;
- calls that broke (focus −35% or dead, avoid +50%);
- paper trades closed in the window.

All pending events are batched into one run. They are marked done only after the run succeeds; after a failure the workflow still commits the inbox, so nothing is lost. A window that was already analysed is skipped unless the inbox holds something actionable: an owner message, a timer or a broken call.

### Timers

Claude sets its own follow-ups, for example "re-check ALPHA in 12 h, 1 to 168 h ahead", at most 12 at a time. No clock process runs between runs: each run acts as the scheduler and turns due timers into inbox events. Timer tokens stay priced through `watch.txt`.

### Memory

The rule: store only what cannot be looked up again (judgments, theses, patterns, lessons). Prices, cards and scores stay in the data and the scorecard.

| File | Owner | Loaded |
|---|---|---|
| `instructions.md` | **you** (edit it on GitHub); read-only for Claude | every run |
| `reported.md` | code: what was already said, newest first; read-only | every run |
| `index.md` | Claude: one line per note | every run |
| `notes/*.md` | Claude: regime, launchers, narratives, lessons … | on demand (`view`) |
| `tokens/<address>.md` | Claude: thesis and history per token | preloaded for the tokens in play |

**Consolidation ("dreaming").** Every 8 runs, or when asked, a separate pass reviews all notes, the last 20 runs and the full scorecard. It merges and rewrites notes, writes evidence-backed lessons, and retires dead token files. The result goes to `session/consolidations.jsonl`.

**Expiry.** Token files nobody wrote to for 21 days are dropped (`session/touch.json`).

**Context.** The last 2 runs are replayed verbatim. Older context lives in memory and `reported.md`, which keeps every request bounded. The fixed prefix (persona and research) and the run's main message carry cache breakpoints, so the memory-tool rounds of a run hit the prompt cache.

### Permissions

Claude's only tool is memory, and it is confined:
- paths must stay under `/memories`: no traversal or encoded paths;
- `.md` and `.txt` files only;
- read-only files;
- at most 8,000 characters per file and 250,000 in all;
- any 0x address that is not a known token becomes `[address]`.

Claude never sees the API key. The workflow, not the model, writes the briefing, scorecard, inbox, timers and outbox. Each run is bounded to 12 tool rounds and a 900K-token input budget. At the limit it must answer, with tools disabled.

### Outbox

Claude decides whether the run deserves a Telegram ping. The rule is to start quiet: ping only when something actionable changed against `reported.md`. An `ask` always pings. Every decision and its reason is logged in `session/outbox.jsonl`, and `reported.md` records what was said.

## Shared with Claude Code sessions

- **One house method.** `.claude/skills/token-due-diligence/SKILL.md` is loaded into the analyst's system prompt, and Claude Code sessions in this repository use the same file. Change how tokens are judged there, once. The other project skills are listed in `CLAUDE.md`.
- **Macro context.** BTC, ETH and HYPE price, 24 h change, total market change and BTC dominance come from CoinGecko's public API at run time. A failure is logged and the run continues without them. Turn it off with `--no-macro`.
- **Dry view.** `--print-context` prints the exact prompt a run would send, without calling the API or writing anything. The `market-briefing` skill uses it to brief interactively between workflow runs.
- **Second opinion.** `.claude/agents/token-skeptic.md` is a subagent that argues the bear case against a paper-focus call in a Claude Code session.

## What Claude sees each run

Owner instructions, memory index, the report log, the inbox, token notes, the code-scored track record, the macro snapshot, the house method (skill), the research wiki (the hot-tokens study, theses, Eleos farm, serial launcher, replay, weekly review), and the window. Per token the window holds:
- a timeline of every card: wallets as per-window aliases `w1`, `w2`…, 5-minute times, 2-significant-figure HYPE, leaderboard bucket and 30-day win rate;
- market caps (at the card, at the window's start, now, at the previous recap) and ATH;
- first-hour tracked buyers, tracked flows and holders;
- launch timing and counts, with no addresses;
- Montra's setup.

The window also carries the paper book.

## Output

The run's **Summary** page shows the recap and the briefing in full, plus a collapsed analyst log, so you don't need to open the branch. If a window was already analysed, the summary shows its existing briefing. The permanent copies stay on the `reports` branch:

## Output files (`reports` branch)

| File | Content |
|---|---|
| `analysis/<date>/<HHMM>.md`, `analysis/latest.md` | the briefing |
| `analysis/scorecard.md` | every call, scored at +4/+24/+72 h |
| `analysis/memory/` | the memory above |
| `analysis/session/` | inbox, timers, calls, turns, outbox, consolidations, touch |
| `analysis/watch.txt` | open calls and timer tokens, priced by the next recap |

## Model, cost and failure handling

- **Model.** `claude-sonnet-5-5` (repository variable `ANALYST_MODEL` overrides it), with `output_config.effort` and a JSON-schema answer.
- **Fallbacks.** If structured outputs or the memory tool are refused, the run falls back to plain JSON and to running without tools.
- **Retries.** Rate limits, overload and network errors are retried with backoff.
- **Unusable answers.** A cut-off or unusable answer writes no briefing.
- **Cost.** Each run is typically 1–6 requests: memory rounds plus the answer. Most input after the first request is a cache read. The briefing's footer shows the run's tokens. Set a spend limit on the key in the Claude Console.
- **Key.** `ANTHROPIC_API_KEY` (or `NTHROPIC_API_KEY`) is read from repository secrets and never printed. The job log shows counts and token usage only.
- **Paper only.** No advice to trade real money; the model has no keys and no write access beyond its memory.
