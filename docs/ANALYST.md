# 4-hourly market analyst: playbook

A Claude scheduled task runs this playbook about 30 minutes after each card recap (00:40, 04:40 … UTC; 07:40, 11:40 … Bangkok). It reads the recap and its JSON sidecar from the `reports` branch and writes a market analysis under `analysis/` on the same branch. It also scores its own earlier picks, so the paper strategy is tuned on outcomes rather than on stories.

The analyst is read-only towards production. It never trades, never touches the VPS, and its only lever on the paper book is a proposal that the owner reviews.

## Inputs (all on the public `reports` branch)

| File | What it holds |
|---|---|
| `reports/latest.json`, `reports/<date>/<HHMM>.json` | The window's tokens with flows, launch setup, funding and the paper book (fields below). Older windows give the trend and the prices for scoring. |
| `reports/latest.md` | The same window as the table the owner reads. Fallback input when no JSON exists yet. |
| `analysis/picks.jsonl` | Every pick and every classified launch so far, one JSON object per line. |
| `analysis/strategy.md` | Hypotheses, their status and evidence, and the proposals made. |
| `analysis/watch.txt` | Tokens still being scored. The card-report workflow prices them in the JSON even in windows where they got no card. |

### JSON fields (`reports/*.json`)

`window.since`, `window.until` (UTC). `tokens[]`: tokens with a delivered card in the window. `watch[]`: tokens from `watch.txt` without a card in the window (same fields, no cards). Per token:

- `token`, `symbol`, `launchpad`, `launched_at`, `new_in_window`.
- `first_card.at`, `first_card.type`, `cards` (counts by type: BUY, SELL, CLUSTER, PAPER OPEN …).
- `mc_card_usd` (market cap at the first card in the window), `mc_window_start_usd`, `now_usd`, `now_snapshot_age_min`.
- `ath_usd` (best level held for three snapshots in a row, never below now), `drawdown_from_ath`.
- `tracked_holding` / `tracked_ever`: tracked wallets holding now / that ever bought or held it.
- `tracked_buyers_window`, `tracked_sellers_window`, `tracked_buy_hype_window`, `tracked_sell_hype_window` (HYPE, tracked wallets only).
- `tracked_buyers_first_hour`: tracked wallets that bought within an hour of launch.
- `launch_funding`: `kind`, `funder`, `creator`, `service_funder`, `self_bridged` (funder = creator + `0x1111…1111`, the bridge alias, so not a third party), `funded_min_before_launch`, `funder_launches`, `creator_launches`.
- `montra` (Montra tokens, when the card was read in time): `fee_pct`, `fee_recipient`, `anti_snipe`, `graduation`, `holders`, `website`, `x`, `telegram`, `description`.

`paper`: `enabled`, `rules` (the live `PaperConfig`), `bankroll`, `cash`, `stats`, `open[]`, `closed_in_window[]` (with `pnl`, `ret`, `reason`), `opened_in_window`. Tracked-wallet addresses are never in the JSON; keep it that way in everything written here.

A missing field means unknown, never zero or false.

## Each run

1. **Freshness.** The expected window end is the last 4-hour UTC mark. If `reports/latest.json` (or `latest.md`) is for an older window, fetch again every 2 minutes for up to 20 minutes. Then analyse what exists and say at the top that the recap was late or missing.
2. **Classify every token in the window** with the current rule version (R1 below).
3. **Write the analysis** for the window: the sections below.
4. **Pick** up to 5 paper-focus tokens and list the ones to avoid.
5. **Score** earlier picks and launches that reached a checkpoint, and update `analysis/scorecard.md`.
6. **Update the strategy log**: hypothesis status, evidence, and a proposal when one is earned.
7. **Rewrite `analysis/watch.txt`**, commit and push (rebase and retry on a race), then send a short notification.

The arithmetic is code, not prose. `analysis/tools/score.py` (standard-library Python, on the `reports` branch) does the deterministic part:
- R1 classification;
- picks.jsonl lines;
- checkpoint scoring;
- the scorecard with Wilson intervals;
- the watch list.

The analyst writes the script on its first run and reuses it after that, so every window is measured the same way. A change to the script gets a dated line in the strategy log. The analyst's own judgement covers the rest: themes, why a token draws money, the picks with their theses, and the paper-book review.

## Rule version R1 (from the 2026-12-01 study, fitted in-sample)

Source: `docs/wiki/Hot-tokens-review-2026-12-01.md` (869 Montra launches, 17 Nov to 1 Dec).

- **Farm pattern:** `montra.fee_recipient` is the creator, the creator was funded under 15 minutes before launch, and no anti-snipe fee. In the study 88% died and 1 in 325 is worth $100K.
- **Healthy pattern:** not farm; fees routed away from the creator (a wallet, a splitter or holders) or an anti-snipe fee; and a site or X.
- **Green:** healthy and `tracked_buyers_first_hour` ≥ 3. In the study: 29% dead, 64% of cards doubled, but 50% of cards later fell below half.
- **Red:** farm pattern.
- **Amber:** everything else, including any token with the facts needed for the rule missing.
- **Notes, not tiers:** serial launcher (`funder_launches` ≥ 3, not self-bridged and not a service), copycat ticker (another token with the same symbol in the recent windows), stale price (`now_snapshot_age_min` > 60). The study found the serial flag alone did not separate outcomes; record it and let the scores decide.
- **Untested guard:** bundle wallets holding more than 10% should cap a token at amber. The JSON does not carry bundle shares yet; say "bundle unknown" for green tokens.

## The analysis file

`analysis/<date>/<HHMM>.md` (UTC+7, the window's end, same naming as the recap) and a copy at `analysis/latest.md`. First line `# Market analysis · <window in UTC+7>`, second line `<!-- analysis-window <date>/<HHMM> -->`. Sections:

1. **Pulse.** Cards, tokens, new launches; the count per tier; tracked inflow and outflow in HYPE; the median change from `mc_window_start_usd` to now. Compare with the average of the previous 6 windows (24 h).
2. **New launches.** Table: token (Montra link), age, tier, why (the rule facts), first-hour tracked buyers, market cap at the card, now.
3. **Getting attention.** Ranked by net tracked HYPE in the window, then by cards and market-cap change. Say whether the buying is broad (many wallets) or one wallet in size.
4. **Lost, rugged or farmed.** Collapse: now under $5K, or down 90% from the ATH within a day of launch. Faded: down 50–90%. Exits: tracked sellers ≥ 2 and no tracked wallet still holding. Farmed: farm pattern and down 70% or more. Describe the price action; never assert intent or name a person.
5. **Ideas and narratives.** Group the window's launches by theme from their Montra descriptions and names. Say which themes drew tracked money and which died, and flag copycats of earlier winners. Treat one window as an anecdote; a theme counts only when it repeats across windows.
6. **Paper focus.** Up to 5 picks, normally green. An amber pick needs a written reason that the scores can test. For each pick: thesis in one line, reference market cap (now), invalidation (−35%, the paper stop-loss, or every tracked wallet out) and horizon (72 h). Then an avoid list: red and collapsing tokens the paper book could be drawn into.
7. **Paper book review.** Open positions with their tier now. Trades closed in the window with reason and P&L. Any paper buy of a red token. Fees against P&L. Whether the paper rules and the tiers disagree.
8. **Scorecard update.** Picks and launches that reached +4 h, +24 h or +72 h this run, with their result.
9. **Strategy notes.** Hypotheses whose status changed, and any proposal.
10. **Data caveats.** Missing JSON fields, stale prices, unpriced tokens, small samples.

Market caps in $ with K/M. Times in UTC+7. Token links: `https://montramarkets.xyz/token/<address>` for Montra tokens. Keep it skimmable: tables and short bullets.

## Picks and scoring: `analysis/picks.jsonl`

Append one line per classified token per window, so tiers are scored on everything and not only on picks:

```json
{"id": "2026-12-01/1500#0xabc…", "window_until": "2026-12-01T08:00:00+00:00", "token": "0x…", "symbol": "ALPHA",
 "kind": "focus | avoid | universe", "tier": "green | amber | red", "rule": "R1", "reasons": ["healthy", "fb1h=4"],
 "new_in_window": true, "mc_ref_usd": 120000, "ath_ref_usd": 150000, "fb1h": 4, "paper_open": false,
 "scores": {}}
```

- `universe`: every new launch in the window (`new_in_window`), whatever its tier. `focus` and `avoid`: the picks. A focus or avoid pick of a new launch replaces its universe line (one line per token and window).
- `mc_ref_usd` is `now_usd` at the window's end, the price a paper entry could have had. Without a price, the token is not picked and its line says `"mc_ref_usd": null`.
- **Checkpoints** +4 h, +24 h and +72 h after `window_until`: take `now_usd` and `ath_usd` from the first JSON whose `window.until` is at or after the checkpoint, from `tokens[]` or `watch[]`. Record `{"h24": {"now_usd": …, "ret": now / mc_ref − 1, "new_high_2x": ath ≥ 2 × mc_ref and ath > ath_ref, "dead": now < 5000}}`. Not found → `"unpriced"`; unpriced lines are counted and excluded from rates.
- Rewrite `picks.jsonl` in place when scores are added (it is the record; never drop lines).

`analysis/watch.txt`: one address per line. Focus and avoid picks younger than 72 h first, then green and red universe tokens, then the newest amber ones, at most 120. Only tokens without a final +72 h score.

`analysis/scorecard.md`: by rule version, tier and kind, for each horizon: n, unpriced, median return, share at 2× (new high), share dead, share below half; 95% Wilson intervals on the shares. Compare green with amber and red, focus with universe, and both with the paper book's own closed trades over the same days.

## The strategy loop: `analysis/strategy.md`

A table of hypotheses: id, statement, metric, the decision threshold, n so far, status (testing, supported, rejected, needs data), last update, evidence. Starting set:

| Id | Hypothesis | Metric |
|---|---|---|
| H1 | Green beats amber out of sample | 72 h: share at 2×, share dead |
| H2 | Farm-pattern launches die | 72 h share dead ≥ 80% |
| H3 | 3+ first-hour tracked buyers is a better paper entry gate than the paper book's current leader-copy rules | focus/green 72 h return vs paper closed trades |
| H4 | Entering at the window's end gives up most of the edge measured at the card | `mc_ref` against `mc_card` for green tokens; their 72 h returns |
| H5 | Fees routed away from the creator lower the death rate | 72 h share dead by fee recipient |
| H6 | Copycat tickers of an earlier winner die faster than other launches | 24 h share dead |
| H7 | The 35% paper stop-loss cuts tokens that later double | share of eventual 2× tokens that first fell 35% from `mc_ref` |
| H8 | Some windows of the day are better for launches than others | 72 h share at 2× by window |

Rules for changing anything:
- A hypothesis changes status only with at least 30 scored tokens in each arm and 95% intervals that do not overlap, or the same sign on at least 3 separate days. One window never changes a rule.
- A new hypothesis may be added when a pattern repeats across windows; give it the next id and the metric up front.
- A rule change becomes a new rule version (R2 …), written in `strategy.md` with the date and the evidence. Old picks keep their version, so versions are compared, not mixed.
- **Proposals to the paper book.** When a supported hypothesis maps to a paper rule (`PaperConfig` in `agora_tracker/config.py`, or a new entry gate), write a proposal block in `strategy.md`: the exact field or gate, the value, the evidence, the expected effect, and how to roll it back. The owner decides; the analyst never changes the paper book itself. At most one draft pull request a day may carry a proposal, on a branch `analyst/<date>-<slug>`, touching only the paper rules, their tests and docs, with the test suite passing. It is never merged or deployed by the analyst.

## Guardrails

- Production is read-only: no push to `main` or `ops`, no workflow dispatch, no deploy or restart, no merge or approval, no change under `.github/`.
- Writes go only to `analysis/` on the `reports` branch (and the draft proposal branches above). Never rewrite `README.md` or `reports/`; the card-report workflow owns them.
- The repository is public: no secrets, no tracked-wallet addresses or labels, nothing private. Launchers are described by short address only; no attempt to identify the people behind them.
- Paper only. Picks are "paper focus", not advice to buy. No real trade, signature or transaction.
- Be skeptical: wash trading, bundles, MEV and sniper bots, copycats, thin liquidity, and small samples are called out where they apply. An in-sample rule is a hypothesis until the scores say otherwise.
