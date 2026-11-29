# Token theses, 2026-11-30: nine Montra tokens checked by hand

The owner asked for an evidence-based thesis on each of nine Montra tokens, for posting on Fomo, and then for alerts to carry the same kind of case automatically. This page records what was checked and how it became the alert's 🧠 block (`docs/OPERATIONS.md`, "Alert thesis").

**Sources.** Data was read on 2026-11-29 between 17:30 and 17:45 UTC (HYPE = $65.93), all read-only:
- our database (tracked wallets, alerts, market snapshots);
- Montra token cards and Agora token details;
- the chain (launch transaction receipts, `balanceOf`, event logs);
- each project's own site and, where linked, its GitHub repository.

Tracked wallets are given as counts only.

## What each one is, and what the chain says

| Token | Its pitch (own words) | Launch transaction | Creator now | Fee · recipient | Holders | Market cap: robust peak → low after → last | Tracked wallets (traded / hold) |
|---|---|---|---|---|---|---|---|
| Troy `0x597e…6b2a` | Uniswap v4 hooks that pay the pool; Hermes live, the rest with the HyperCore upgrade | 26.0% into 5 wallets; the 4 non-creator wallets hold 0% | 1.33% | 3% · splitter | 1,043 | $362K → $361K → $363K | 11 / 6 |
| M10 `0xb97b…a3e2` | Fees buy the top 10 Montra coins every 30 min and drop them to holders | 3.5% to the creator only | 0% | 5% · wallet | 610 | $220K → $84K → $214K | 3 / 1 |
| Klash `0x13d3…9373` | Ranked trading duels on real Hyperliquid prices, settled on Elysium | 55.1% into 28 wallets; all but the creator sold | 5.05% | 3% · creator | 248 | $201K → $87K → $152K | 7 / 4 |
| Pantheon `0x8927…73a3` | Perps on Elysium-born tokens plus an Elysium Top 5 index | none | 0% | 5% · splitter | 1,892 | $494K → $222K → $357K | 23 / 11 |
| Oculyx `0xf61c…ed9a` | Terminal for Montra: scores, copy check, fees, Dev DNA, live trades | 1.6% to the creator only | 1.58% | 3% · creator | 111 | $39K → $29K → $33K (9 h old) | 3 / 3 |
| Bythos `0x7fb1…ae15` | Borrow HYPE or MONTRA against any Elysium token, limit = what the book absorbs | 1.0% to the creator only | 0% | 3% · splitter | 236 | $111K → $15K → $39K | 6 / 2 |
| NanaByte `0x3666…448e` | Hold $NANA to unlock an AI trading agent and the NanaScan bundle/honeypot scanner | 4.4% to the creator only (99% anti-snipe fee for 60 s) | 0% | 3% · splitter | 110 | $42K → $16K → $19K; still "graduating" after 20 days | 3 / 0 |
| ISLE `0xa531…200f` | OHM-style (3,3) reserve: stake, bond, treasury | 35.1% into 4 wallets; all sold | 0.16% | 2% · creator | 424 | $144K → $41K → $54K; 24 h volume $648K (12× market cap) | 3 / 2 |
| butterfly `0x1711…8ac9` | none (meme; no site) | 1.0% to the creator only | 0.33% | 1% · holders | 248 | $172K → $7K → $19K | 19 / 1 |

Peaks are the 3rd-highest snapshot, so one bad print cannot make a peak.

## Checks beyond the card

- **Troy, Hermes hook `0x36c0…a0c0`.**
  - **Events:** 697 `Captured` events from 2026-11-27 09:11 to 11-29 17:46 UTC, 320 of them in the last 24 h, from 79 traders across 12 pools.
  - **Value:** 4.0155 HYPE in native HYPE, split on-chain 50% to LPs, 40% to Troy and 10% cashback, plus 2.68 in token `0xe45a…acf0`.
  - **Verdict:** the mechanism works; the amounts are small so far.
  - **Repo:** says "Unaudited … use small amounts". It was published about 2 h before the token, as one commit of 8,134 lines.
- **M10.**
  - **Fees:** 531 HYPE earned and 525 claimed.
  - **Drops:** the wallet that claims them sends the top-10 drops about every 33 min, through `0xd15f…`, and the payouts were checked.
- **ISLE's own repo (5 commits, 504 lines).**
  - **Staking:** a stake or bond is a transfer to one treasury wallet. A server credits it in its ledger file, so sISLE is not a token on chain.
  - **Admin key routes:** pause, choose the staking token (the route is called "mint" but mints nothing), re-verify stakes, fix or boost the APY, and export withdrawals, i.e. who is owed what.
  - **Withdrawals:** paid by the operator.
  - **Correction:** this corrects an earlier note that said the key "can mint".
- **Bythos:** its site has an app, docs and a live "sounding" demo. No loan volume was checked on chain.
- **NanaByte:** the site's bots exist (Telegram). Nothing was verified beyond the links.

## Verdicts used for the posts

| Grade | Tokens | Why |
|---|---|---|
| Strongest evidence | Troy, M10, Pantheon | live, verifiable mechanisms (Hermes captures, M10 drops) or a clean launch that has lasted (Pantheon) |
| Good, with flags | Klash, Oculyx | real products and clean or flushed launches. Klash's creator still holds 5%; Oculyx is hours old |
| Design bet or tools | Bythos, NanaByte | no on-chain usage verified; NanaByte has no tracked holder and is not graduated |
| Meme | butterfly | 1% fee paid to holders, but 87% below its day-one peak |
| No bull case | ISLE | its own code contradicts the pitch (off-chain ledger, operator-paid withdrawals), on 12× churn |

## What became alert rules

| Hand check | Rule in `thesis.py` |
|---|---|
| Who the launch tx bought for, and whether they still hold | `no_bundle`, `bundle_gone` / `bundle_held`, `dev_bag` |
| Tracked wallets still holding, and their 24 h flow | `tracked_hold` / `tracked_exit`, `tracked_inflow` / `tracked_outflow` |
| Robust peak, drawdown, survival, speed to $50K | `survivor` / `drawdown`, `fast_start` |
| Fee level and recipient, holders, graduation, burn, outside LPs, anti-snipe | `low_fee` / `high_fee`, `fees_to_holders`, `holders` / `few_holders`, `not_graduated`, `burned`, `outside_lp`, `anti_snipe` |
| Volume against market cap (ISLE) | `churn` |
| Site lists the CA, or says "CA soon" (Yutori) | `site_ca` / `ca_soon` |
| Repo age against launch (Yutori's repo came 1.5 h after its token) | `repo_old` / `repo_new` |

**Not automated, and not visible to the alert:** reading a repo's code (ISLE), verifying that a product's mechanism runs (Troy's Hermes, M10's drops), and who the team is.
