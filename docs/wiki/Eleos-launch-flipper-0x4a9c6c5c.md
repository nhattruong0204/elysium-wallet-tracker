# Eleos launch flipper 0x4a9c6c5c (blocked 2026-11-29)

**Wallet:** `0x4a9c6c5c5b5a4847de4e87375b232c9def3779ae`, Agora leaderboard #24.

**Why:** on the morning of 2026-11-29 the alert chat filled with buys of brand-new Eleos launches, each about a minute old (Canessa, Tangpoko, devdog, DOCTORdrip, …), at 10-12 HYPE per buy. The owner asked to identify and remove such wallets.

## Evidence (production database, read-only, 2026-11-29 03:20 UTC)

| Measure (last 7 days) | Value |
|---|---|
| Buys | 166, on 34 tokens (about 5 chunks per token) |
| Buys within 5 minutes of the token's launch | 90% |
| Launchpad | 100% Eleos |
| Median buy | 12 HYPE |
| Median hold (first buy to first sell) | 1.6 minutes; every position sold |
| Measured realized PnL, 30 days | +555.5 HYPE, 26 of 46 closes won |
| On the trader board (launch snipes under 60 s excluded) | **-128 HYPE, 0 of 3**: its only profit is the launch-second snipe, which nobody can copy |
| Telegram trade alerts, last 24 h | **69 of 650**, the #3 source, all on 9 Eleos tokens |

**Reading:** it buys Eleos launches seconds to minutes after creation and sells within about two minutes. By the time an alert reaches Telegram it is already selling, into a token the launch farm is dumping. Nothing in it can be followed.

## Not blocked

- **`0x0641315f…6e46`** (Agora #2, the largest Eleos launch sniper): 80 buys in the same 24 hours but **0 alerts**. The launcher and cohort filters already silence it.
- **`0xd088ff7e…8a6d`:** 0 alerts.
- **Serial launchers** (rank 1 `0x95fa70ef…` and about 25 others): one buy per token, in the creation transaction. They are handled by the launcher filter (PR #138).
- **A five-wallet bundle:** `0x8f8952ce…`, `0xd8ba9e58…`, `0x8bfee4f3…`, `0xdd88b3e5…`, `0xb0dc4980…`. Over 7 days it bought 21 tokens, 20 of them shared by at least 3 of the wallets, with 38 same-block buys. It was quiet on 11-29 and is left to the owner: the 11-12 rule follows groups that really trade.

The block removes the wallet from scanning. Its history stays, and it is reinstated by deleting its line in `docker-compose.yml`.
