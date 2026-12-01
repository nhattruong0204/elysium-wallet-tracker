# Market analysis · 01 Dec 2026 15:00–19:00 (UTC+7)
<!-- analysis-window 2026-12-01/1900 -->

> **Recap missing.** This run expected the 19:00–23:00 window (recap due 23:07 UTC+7). After 20 minutes of polling (until 00:00 UTC+7) no `reports/2026-12-01/2300.*` existed, and the card-report workflow shows no scheduled run yet (only manual dispatches). This file therefore analyses the newest recap that exists, **15:00–19:00**, which had not been analysed before. **Markdown only, no JSON sidecar** → every token is tier **amber, "facts missing"** under R1; no flows, funding or Montra facts.

## 1. Pulse

| Metric | 15:00–19:00 | 11:00–15:00 (only earlier window) |
|---|---|---|
| Tokens with cards | 52 | 32 |
| Cards (BUY / SELL / other) | 139 (64 / 73 / 2) | 160 (40 / 118 / 2) |
| New launches in window | 9 | 2 |
| Tiers (G / A / R) | 0 / 52 / 0 (facts missing) | 0 / 32 / 0 (facts missing) |
| Tracked inflow / outflow (HYPE) | unknown (no JSON) | unknown |
| Median change, card → now | −0.7% | +9.5% |
| Median change, window start → now | unknown | unknown |

- Activity rotated from selling (118 SELL cards, 74 of them MONTRA) to a more balanced tape (64 BUY / 73 SELL). MONTRA still drew 34 SELL cards and 0 BUY while holding $33.7M, ~1% under its ATH: tracked wallets are distributing into strength, and the market is absorbing it so far.
- Only 2 windows of history exist, so the 24 h comparison asked for by the playbook is not possible yet.

## 2. New launches (9)

| Token | Age | Tier | Why | fb1h | MC at card | ATH | Now |
|---|---|---|---|---|---|---|---|
| [ELYSIO](https://montramarkets.xyz/token/0x30643a47729b3c034e024e39adcafcad9b387b06) | 2 h | amber | facts missing | ? | $7.0K | $13.4K | $13.4K (1 h old) |
| [ELYSUS](https://montramarkets.xyz/token/0x88a2ae9264d8fe43bc3d0b9b521947680b4235b7) | 2 h | amber | facts missing | ? | $11.4K | $18.6K | $10.2K |
| [DRYDOCKRS](https://montramarkets.xyz/token/0xe2bbf18cd9e327ef57bb492aabb900d6fdfe0424) | 3 h | amber | facts missing | ? | $13.2K | $13.2K | $7.5K |
| [0X](https://montramarkets.xyz/token/0x23295699067831e082031ae2322d92dea00cc412) | 4 h | amber | facts missing, stale | ? | $6.9K | $6.6K | $6.6K (4 h old) |
| [GEL](https://montramarkets.xyz/token/0x0c594c04fe78d2b6969f1823535f521b3101b5c3) | 3 h | amber · avoid | facts missing | ? | $11.5K | $9.8K | $6.0K (1 h old) |
| [VLC](https://montramarkets.xyz/token/0x095fc1898d56743cc57ae4bd1f1764802cf2c7eb) | 1 h | amber | facts missing | ? | $4.4K | $7.3K | $6.0K (1 h old) |
| [SAGGITA](https://montramarkets.xyz/token/0x860a15ab07b9948d67901e694c61cd23d648db6b) | 2 h | amber · avoid | facts missing | ? | $35.0K | $5.8K | $3.3K (1 h old) |
| [JAW](https://montramarkets.xyz/token/0xd8c999ab330d99853facc2094dab6a8b9a8c0480) | 3 h | amber · avoid | facts missing, stale | ? | $9.8K | $3.1K | $3.0K (2 h old) |
| [WHITTLE](https://montramarkets.xyz/token/0x7eb9c50d7a1420838ad06428360834616861b394) | 14 m | amber · avoid | facts missing | ? | $5.3K | $3.0K | $3.0K |

- Every new launch had exactly **1 tracked wallet ever** and **0 still holding**; 8 of 9 show a BUY and a SELL card from that one wallet within hours. That is a single tracked wallet round-tripping fresh launches, not smart-money accumulation. No launch this window shows broad tracked interest.
- Best of a weak set: ELYSIO (card $7.0K → $13.4K, +91%) but its last snapshot is 1 h old and the one tracked wallet is out.

## 3. Getting attention

Ranked by BUY cards and holder breadth (HYPE flows unavailable).

| Token | Cards B/S | Holding | Card → now | vs ATH | Read |
|---|---|---|---|---|---|
| [CORPUS](https://montramarkets.xyz/token/0xa0d3c65d7de62931c1a0cf62fb9bbdac7af29215) (21 h) | 8 / 1 | 12 of 15 | $526K → $385K (−27%) | −50% | Broad buying (prior window: 5 / 19 sells) but price still fading. Tracked wallets are buying a dip that keeps dipping. |
| [PORTED](https://montramarkets.xyz/token/0x21436b58f67724025a53c396f796dcd50c6d4f44) (19 h) | 7 / 0 | 13 of 18 | $413K → $474K (+15%) | −9% | Cleanest of the window: broad, one-sided buying, holders 72%, near ATH. Prior window was 1 / 5. |
| AITEKS `0x9275…481a` (24 h, not Montra) | 5 / 0 | 4 of 4 | $73K → $87.5K (+20%) | at ATH | Every tracked wallet that touched it still holds. Small sample (4). |
| [UNSEEN](https://montramarkets.xyz/token/0x6d1523348ad84210ee51d08676618ff5dd2b2819) (4 d) | 3 / 0 | 17 of 24 | $2.2M → $2.5M (+14%) | −24% | Re-accumulation after the prior window's sell. |
| [BALLAST](https://montramarkets.xyz/token/0xb56c064e833f3b24a85a3e7322b6096d19510a41) (4 d) | 3 / 2 (+2) | 6 of 9 | $153K → $132K (−14%) | −35% | Two-way; the +2 other cards (cluster/paper) make it worth checking in the JSON when it exists. |
| MONTRA (21 d) | 0 / 34 | 50 of 94 | $31.0M → $33.7M | −1% | Heavy distribution, but price holds near ATH. Launchpad token; a beta proxy, not a launch play. |

## 4. Lost, rugged or farmed (price action only)

| Bucket | Token | Move |
|---|---|---|
| Collapse (<$5K) | SAGGITA | Card fill $35.0K vs a 3-snapshot ATH of $5.8K → $3.3K. The card filled on a spike that never held; −91% from the fill in ~2 h. |
| Collapse | JAW | $9.8K → $3.0K (−69%), stale 2 h |
| Collapse | WHITTLE | $5.3K → $3.0K within 14 min of launch |
| Collapse | BOOK (prior window) | $3.7K, stale 4 h; flat since |
| Faded 50–90% (older) | Fuel −73%, BASIS −76%, SFUMA −75%, KLASH −58%, TOKOS −57%, PERP −52%, CORPUS −50% from ATH | |
| Long-tail bleed (>90% off ATH) | VOLTA $6.3M → $601K, NMEOWS $705K → $46K, BOZO $232K → $14K | Old tokens still getting a stray card; not new information. |
| Exits | SEED (0 of 1, 2 SELL), ORL (0 of 4), NORCE, RIALTO, FADE, EACC (0 holding, SELL cards) | Tracked wallets fully out. |
| Farmed | not measurable | Farm pattern needs fee recipient + funding delay (JSON only). |

## 5. Ideas and narratives

- **"Elysium/Elysian" name riffs:** ELYSIAN (11 h, $52K, −27% off ATH), ELYSIO, ELYSUS — three near-identical names within ~12 h. Treat as copycat flow around one name; none has more than 1 tracked wallet. If it repeats next window, add a hypothesis that name-riff clusters die faster (it is close to H6 but on names, not exact tickers).
- **Infra/utility-sounding tickers** (PORTED, CORPUS, BASALT, BALLAST, DRYDOCKRS): the two that drew broad tracked buying (PORTED, CORPUS) are ~20 h old, i.e. the money is going into day-old survivors, not fresh launches. That matches the study's finding that most first-hour launches die.
- One window is an anecdote; nothing here counts as a theme yet.

## 6. Paper focus

**No pick.** R1 cannot be applied without the JSON facts, and an amber pick needs a testable reason beyond "it went up". PORTED is the closest candidate (broad one-sided buying, near ATH, 72% of tracked holders still in); it stays on watch as a **candidate for the next window with JSON**, not a logged pick.

**Avoid** (logged as `avoid`, scored at +4/+24/+72 h): SAGGITA, JAW, WHITTLE, GEL — fresh launches already under $6K after a single tracked round-trip. Also avoid chasing CORPUS until price stops making lower lows despite the buying.

## 7. Paper book review

Unavailable: the `paper` block exists only in the JSON sidecar. Open positions, closed trades, fees and red-tier buys cannot be reviewed this run.

## 8. Scorecard update

| Token | Logged | Horizon | Result |
|---|---|---|---|
| NEMESIS | 11:00–15:00 universe, amber | +4 h | $18.0K → $13.6K (−24%) |
| BOOK | 11:00–15:00 universe, amber | +4 h | $3.7K → $3.7K (flat, dead; the price is the same stale snapshot) |

11 lines logged so far (7 universe, 4 avoid; 0 focus). Full table: [`analysis/scorecard.md`](../scorecard.md).

## 9. Strategy notes

- No hypothesis changed status (n = 2 scored; the bar is ≥30 per arm).
- `analysis/tools/score.py` written (first run). It classifies from JSON, or from the markdown table as amber "facts missing" when no JSON exists, and logs those lines with `"source": "md"` so they can be separated from fully classified lines later.
- The 11:00–15:00 window's 2 launches were backfilled as universe lines so their +24 h and +72 h checkpoints are not lost.

## 10. Data caveats

- **The 19:00–23:00 recap was missing** after 20 min of polling; the card-report workflow has no scheduled run on record (manual dispatches at 18:41 and 19:44 UTC+7 only). Worth checking whether the cron trigger is active on `main`.
- No JSON sidecar for either window: no flows, first-hour buyers, funding, Montra facts or paper book. Tiers are placeholders; md-sourced lines must not be pooled with JSON-classified ones when testing H1–H8.
- Stale prices: 0X, JAW (≥2 h), BOOK, IMG, IMP, SFUMA (4 h).
- IMP shows an ATH of **$98.0M** against $149K now: almost certainly a bad price, despite the 3-snapshot rule. Ignore it for any drawdown statistic.
- SAGGITA's card market cap ($35K) is 6× its held ATH: the card fill was a spike print, so "MC at card" overstates what an entry could have had.
- Tokens without a Montra link (ICE, VOLTA, PERP, IMP, AITEKS, NMEOWS, ELX, BOZO) have only a short address in the table and cannot be logged or scored from markdown.
