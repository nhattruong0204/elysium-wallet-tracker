# Hot tokens review, 2026-12-01: the 27 GMGN hot searches, and what separates a healthy launch from a farm

The owner shared GMGN's "Hot Searches 24h" list for Elysium (27 tokens, 05:31 UTC) and asked three things:
- did the bot catch them;
- do they share launch teams or patterns;
- which have a real product.

He also asked what the bot needs so users can hold with conviction instead of running into farms. The full write-up, with charts and the roadmap, is the Claude doc "Elysium hot tokens review and the conviction roadmap"; this page keeps the evidence.

**Sources.** Three read-only probes ran on 2026-12-01 between 05:40 and 06:15 UTC (HYPE = $69.5):
- our database: alerts, tracked-wallet trades, market snapshots, serial-launcher records;
- chain reads: funding traces on the archive endpoint, launch-transaction receipts and balances;
- Montra token cards and its `sort=new` launch list;
- project sites through `safehttp`.

Market caps and ATHs for the 27 are GMGN's. Tracked wallets are given as counts only.

## Coverage

- **Caught:** 26 of 27. Every real token got a tracked-wallet BUY card, at a median $46K market cap and a median 10.5 minutes after launch.
- **The miss:** the second CORPUS (`0x4d84…e9c3`), a copy launched 10 h after the original by an unrelated wallet. No tracked wallet bought it; GMGN shows 3,979 buys against 346 sells.
- **Selection, not detection, is the gap:**
  - 423 Montra launches got a BUY card in the 14 days to 1 Dec; 20 of them are on the list.
  - Of the 423, 56% now trade below half the card's market cap, and 32% doubled after the card at some point.
  - Trade alerts of all kinds ran at about 1,570 a day.
  - No cluster alert was sent in those 14 days.

| Token | First BUY card: minutes after launch | Market cap at the card | GMGN ATH | GMGN now |
|---|---|---|---|---|
| POCKET | 2 | $38.8K | $3.7M | $3.1M |
| TAIL | 58 | $11.8K | $986K | $652K |
| PANTHEON | 1 | $6.7K | $610K | $280K |
| LiquidV | 26 | $73.0K | $4.6M | $2.9M |
| UNSEEN | 3 | $83.9K | $3.9M | $3.3M |
| ICE | 4 | $112K | $4.7M | $3.9M |
| Troy | 18 | $19.0K | $716K | $627K |
| IMG | 10 | $17.6K | $787K | $524K |
| YTR | 25 | $40.4K | $1.7M | $1.1M |
| ARTNOM | 1 | $6.2K | $428K | $123K |
| LEASH | 8 | $23.0K | $458K | $226K |
| PORTED | 2 | $54.3K | $549K | $514K |
| pole | 1 | $11.6K | $340K | $95K |
| CORPUS | 42 | $101K | $922K | $761K |
| TANGENT | 21 | $25.1K | $205K | $181K |
| BASALT | 11 | $18.4K | $151K | $90K |
| BALLAST | 33 | $34.4K | $252K | $163K |
| NUM | 0 | $142K | $1.2M | $667K |
| M10 | 18 | $70.3K | $472K | $277K |
| HYDRA | 75 | $40.6K | $132K | $130K |
| LONGCAT | 5 | $232K | $663K | $431K |
| SENTINEL | 5 | $79.5K | $165K | $133K |
| M9 | 2 | $123K | $258K | $173K |
| NECTAR | 57 | $50.8K | $135K | $71K |
| HYDE | 242 | $200K | $286K | $244K |
| HI | 46 | $1.51M | $2.9M | $1.8M |

The card's market cap is the alert's own fill price times the current supply ratio.

## Launchers

All 24 Montra creators were traced; where a wallet funded the creator, that wallet's own funding was traced too.

- **Shared launchers:** only pole and IMG.
  - pole: `0xa5b6…52fb` funded 8 launches from Nov 26. pole was the first; the seven after it peaked between $7K and $178K. pole peaked at $340K and is 72% off.
  - IMG: `0x9160…c499` also funded FOREVER and VEGITO. Their robust peaks were $1.6M and $2.4M; they now trade at $3.8K and $7.9K. All three creators were funded in their launch minute.
- **No shared parents:** no two funders, among the list's funders and the 16 funder clusters, share a parent wallet.
- **Insider supply still in place:**
  - M9: the launch transaction bought 79% into 61 wallets, which hold at least 42% (40 of them were read).
  - TAIL: the creator holds 22.6%.
- **Bridge alias, not a team link.** M10's and TAIL's funders equal the creator's address plus `0x1111000000000000000000000000000000001111`. That is the bridge's address alias: the creator bridged its own HYPE in from the parent chain.
  - 103 traced launches arrived this way (97 with the exact offset).
  - NUM's creator and YTR's and BALLAST's funders bridged in the same way.
  - The alias address has nonce 0 because it never signs.
  - The serial tracer should subtract the offset before comparing funders.
- **Same minute, no link shown.** YTR's and BALLAST's creators were funded in the same minute (Nov 14 08:40 UTC). So were the funders of the 0x4dd1 cluster (08:40) and of the 0x0af5 farm (08:43). No link is claimed.
- **Ascend:** for ICE, POCKET and HI, `ascend_launches` records the launch escrow as the creator, so the deployer is not traced. Each escrow took a share of the supply seeded into the pool: POCKET's 82%, ICE's 11%, HI's 11%.

**Copycats.** 16 of the 27 have same-ticker tokens launched after them:
- 189 in all, plus 148 after the generic ticker HI; nearly all are Eleos launches.
- 56 of them passed $50K.
- LONGCAT drew 24 in its first day, ICE 11 and Troy 10; NUM has 37 and LEASH 30.

## Healthy vs farm: 869 Montra launches, 17 Nov to 1 Dec

The population is the Montra launches in `token_profiles` (they reached Agora's top-150 by volume or were traded by a tracked wallet). Montra listed 4,000 launches in the 11 hours before the probe; 63 of them (1.6%) were in our database.

Definitions:
- **Dead:** Montra market cap under $5K at 06:15 UTC.
- **Reached $100K:** the third-highest snapshot.
- **Card doubled:** a snapshot after the first BUY card at 2× the card's market cap.

| Group | Launches | Reached $100K | Dead now | Carded | Card doubled | Card now below half |
|---|---|---|---|---|---|---|
| All | 869 | 9% | 77% | 423 | 32% | 56% |
| 0 tracked buyers in the first hour | 500 | 4% | 82% | 68 | 28% | 51% |
| 1 tracked buyer | 225 | 9% | 78% | 213 | 22% | 55% |
| 2 tracked buyers | 65 | 18% | 68% | 64 | 44% | 61% |
| 3+ tracked buyers | 79 | 25% | 48% | 78 | 56% | 56% |
| 5+ tracked buyers | 25 | 36% | 48% | 25 | 76% | 56% |
| Fees to the creator | 665 | 5% | 83% | 307 | 29% | 61% |
| Fees to a wallet or splitter | 86 | 21% | 51% | 55 | 42% | 45% |
| Fees to holders | 118 | 20% | 58% | 61 | 39% | 39% |
| Creator funded <15 min before launch | 410 | 7% | 84% | 193 | 31% | 61% |
| Creator funded 15 min–6 h before | 225 | 9% | 70% | 134 | 34% | 57% |
| Creator funded >6 h before | 204 | 10% | 69% | 83 | 36% | 39% |
| Anti-snipe fee on | 108 | 9% | 68% | 64 | 44% | 52% |
| Site and X linked | 591 | 6% | 78% | 335 | 32% | 61% |
| Launcher's earlier launches all dead (2+) | 28 | 7% | 86% | 4 | – | – |
| Launcher had an earlier $100K launch | 46 | 20% | 63% | 33 | 33% | 73% |
| Card fired below $10K | 178 | 8% | 83% | 178 | 24% | 46% |
| Card fired at $30–100K | 54 | 33% | 31% | 54 | 39% | 54% |
| Farm pattern | 325 | 5% | 88% | 143 | 27% | 65% |
| Healthy pattern | 236 | 16% | 60% | 142 | 42% | 49% |
| Healthy + 3+ tracked buyers in the first hour | 28 | 36% | 29% | 28 | 64% | 50% |

The two patterns:
- **Farm pattern:** fees to the creator, the creator funded under 15 minutes before launch, and no anti-snipe fee. 1 of its 325 launches is worth $100K today.
- **Healthy pattern:** not the farm pattern, fees routed away from the creator or an anti-snipe fee, and a site or X.

The serial flag (from the same day's first probe, 867 launches) did not separate outcomes:
- flagged launches: 69% dead;
- all launches: 77% dead;
- flagged launches' cards doubled 43% of the time, against 32% for all cards.

**A first cut of tiers, fitted in-sample:**

| Tier | Rule | Launches | Carded | Dead now | Card doubled | Now below half the card |
|---|---|---|---|---|---|---|
| Green | Healthy pattern and 3+ tracked buyers in the first hour | 28 | 28 | 29% | 64% | 50% |
| Amber | everything else | 489 | 248 | 72% | 32% | 51% |
| Red | farm pattern, or a launcher whose 2+ earlier launches all died | 352 | 147 | 88% | 27% | 65% |

On the hot list:
- **Green within the first hour:** CORPUS, PORTED, Troy and M9. M9 needs a guard this data could not test: bundle wallets holding more than 10% cap a token at amber.
- **Red:** pole and NECTAR.

## Products

Only Troy (Hermes captures), M10 (drops) and Leash (live tools) had a mechanism or product verified by an earlier check (`Token-theses-2026-11-30.md`). Of the rest:

- **Docs pages that our fetcher could read:** UNSEEN, PORTED, YTR, TANGENT, M9, pole, BALLAST, NUM, HI.
- **App pages:** HYDE, M9.
- **Script shells that render nothing without a browser:** CORPUS, M10, TAIL, HYDRA, NECTAR, PANTHEON.
- **No site at all:** ICE, LONGCAT, IMG, BASALT, ARTNOM, POCKET and the CORPUS copy.
- **No shared template:** no two sites share a page skeleton or a script set.

## Follow-ups found

1. **Bridge alias.** The serial tracer treats the alias as a third-party funder. It should resolve `funder − 0x1111…1111` before clustering.
2. **Wrong drawdown line on IMG.** In the dry run, the thesis printed "97% below its $616K peak" for IMG, which trades near its high. IMG is MONTRA-quoted, so the market-cap units on that path need a check.
3. **Ascend deployer.** Trace the launch transaction's sender instead of the escrow.
4. **Product checks.** These need a headless browser for script-shell sites, and a team-page reader before "doxxed dev" can be scored.
