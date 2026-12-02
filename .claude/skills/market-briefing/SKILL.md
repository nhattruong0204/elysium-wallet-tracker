---
name: market-briefing
description: Give Truong a trading-partner briefing on the Elysium on-chain market from the card-report data and the AI analyst's memory. Use when he asks what moved, which coins to watch or avoid, how past calls did, or wants to talk to the analyst between workflow runs.
---

# Market briefing (interactive)

The card-report workflow writes everything to the public `reports` branch. Read it instead of guessing:

```bash
git fetch origin reports
git show origin/reports:reports/latest.json > /tmp/window.json         # the last window (tokens, timeline, paper)
git show origin/reports:analysis/latest.md                             # the analyst's last briefing
git show origin/reports:analysis/scorecard.md                          # its scored calls (+4/+24/+72 h)
git show origin/reports:analysis/memory/index.md                       # its memory index
git show origin/reports:analysis/memory/reported.md                    # what he was already told
git ls-tree -r --name-only origin/reports analysis/memory/tokens       # per-token theses
```

To see exactly what the analyst would see (no API call, nothing written):

```bash
git worktree add /tmp/rep origin/reports
python scripts/market_analyst.py --report-json /tmp/rep/reports/latest.json --root /tmp/rep \
  --kb docs/wiki --skills .claude/skills --print-context | less
```

## How to brief

1. Judge every coin with the `token-due-diligence` skill.
2. Write as his partner: direct, numbers first, skeptical. Lead with what changed since `reported.md`.
3. Sections:
   - how the market moved;
   - on the desk (paper focus);
   - stay away;
   - what happened to past calls (from the scorecard);
   - risks.
   Keep it skimmable, with tables for coin lists.
4. Paper only: never "buy", never real money, keys or signing.
5. Write no wallet addresses except token contracts.
6. If he wants the analyst itself to know something, it goes in `analysis/memory/instructions.md` (his file) or into the next run's `ask` input. Don't edit Claude's notes by hand unless he asks.
