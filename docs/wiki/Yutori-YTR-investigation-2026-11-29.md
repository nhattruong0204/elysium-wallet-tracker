# Yutori ($YTR): who launched it, who bought it, and what Montra runners have in common (2026-11-29)

**Token:** `0x5ebd8efb0ff0387702365ec0baccda20621f54eb`, Yutori (YTR), a Montra token in a Uniswap v4 pool against native HYPE.

**Sources:**
- The production database, in read-only transactions.
- Montra and Agora public APIs.
- Elysium JSON-RPC: transfer logs, v4 `Swap` events, transactions and code.
- The project's website and public GitHub repository.
- Probes ran 2026-11-29 between 12:20 and 14:30 UTC. HYPE was $62.5-62.8.

Nothing here identifies the people behind any wallet. Wallets are described by what they did on-chain.

## Verdict

- **A product-narrative token, not a pure meme.** It has a working website, docs and an 8,400-line open-source engine. The pitch is "options on Hyperliquid, built from perps": delta-replicated calls and puts with a max-loss floor, with the token as fuel and staking.
- **A dirty launch.** The launch transaction itself bought **33.8% of supply for 21.6 HYPE**. A three-level wallet tree sold it into the first 30 minutes of demand, for about **+159 HYPE** net.
- **Anonymous team, built fast.** The team is not doxxed. The code's first commit came **1.5 hours after the token launched**, and the official site still showed **"CA: soon"**.
- **It ran anyway, on a narrative that fits the Hyperliquid ecosystem.** It reached about **$700-780K** within 36 hours, with 1,600 holders and no wallet above 2.9%.
- **Nobody "knew" anything we can see.** The first tracked buys came 25 minutes in, after the bundle had sold. Our first alert went out at about $29K market cap, roughly 20× below today.

## Token facts (Montra, 2026-11-29 ~12:22 UTC)

| | |
|---|---|
| Launched | 2026-11-27 23:10:11 UTC (block 11,845,082); graduated 9.6 min later |
| Creator | `0x05f13441f87aad4e386f0c9aa08ae8067122fc0a` (EOA, 248 transactions sent, 48.6 HYPE) |
| Fee | 1% per swap: 0.5% creator, 0.4% protocol, 0.1% LP. No anti-snipe (early-buy fee 0). Fee fixed. |
| Creator fees | ~106 HYPE accrued, 109.6 HYPE claimed to recipient `0xc962f8253a367cf78082b41f813677c2b15e3d50` (EOA, holds ~110 HYPE) |
| Market cap | $621K (9,937 HYPE); peak in our snapshots 12,415 HYPE on 11-29 11:43 UTC (~$780K) |
| 24 h | $654K volume, 4,892 buys / 4,811 sells overall |
| Holders | 1,595 (Montra), 1,586 reconstructed from transfers; top non-pool holder 2.85%; top 10 including the pool 24.4% |
| Path (market cap) | ~$29K at +17 min, $14K dip at +2 h, ~$100K at +4-5.5 h, $260-460K on 11-28, $500-780K on 11-29 |

## The launch: one transaction, a third of the supply

One transaction from the creator created the pool and made three buys:

| Swap | HYPE paid | Supply bought | Recipient |
|---|---|---|---|
| 1 | 0.43 | 1.01% | creator `0x05f13441` |
| 2 | 8.93 | 17.12% | `0xfa7e0e2781d69db75cd49260e9b582464448bb9f` |
| 3 | 12.23 | 15.68% | `0x17d104bb5dd6901192dc68cef4f17c0e1768963d` |

That is 33.8% of supply at an average implied market cap of **~64 HYPE (~$4K)**.

Within 133 blocks (~17 s at 7.8 blocks/s), the two big wallets passed the tokens down a tree, each step sent by the parent wallet itself:
- Two wallets fed four (`0xcb8c1bfa…`, `0x40d99944…`, `0xa7ae35b2…`, `0x46eee5ac…`).
- Those four fed 15 more, each holding 1.2-3.1% of supply.
- The middle layers sold and bought back the same amounts (in ≈ out), so the tree was **58% of all volume in the first 5 minutes** (187 of 321 HYPE).
- The 15 end wallets sold everything for ~181 HYPE. Net for the 21-wallet tree over 6 hours: **paid 105.1 HYPE, received 264.3 HYPE, +159.2 HYPE (~$10K)**.

The creator then bought another 0.29% at +24 min, and at +24.5 min moved all of its 1.30% to a fresh wallet. That wallet, **`0x39bdfa92fecefd2d92c6233ce99632ab18bc25e3`** (nonce 0), still holds it, ~$7.5K today.

**Dev side so far:** ~159 HYPE from the tree, plus ~110 HYPE of creator fees, plus a 1.3% bag. That is about **$17K realized and $7.5K held, on ~23.6 HYPE (~$1.5K) put in.**

No other wallet received YTR straight from the tree in the first 4 hours, and the fee recipient is not part of it. Today's top holders are not linked to the bundle by direct transfers. Elyscan has no public API, so the wallets' HYPE funding sources could not be traced.

## Who bought

- **The first 30 minutes:** 158 wallets outside the tree paid **687.6 HYPE (~$43K)**. This was the bundle's exit liquidity. The largest was `0x67337a62…`, at 117 HYPE.
- **Tracked wallets** (first alert 23:35 UTC, +25 min, at ~$29K market cap):

| Wallet | What it did |
|---|---|
| `0x775256e6…` | 14.8 HYPE in six buys from +25 min; sold at +6.7 h for 42.7 HYPE (**2.9×**) |
| `0xbc4398d0…` | 15 HYPE at +25.5 min; **still holds 1.81% (~$10.5K, ~11×)** |
| `0x645459fa…` | swing trader: 70.8 in, 86.1 out (+15.3 HYPE) |
| `0xf86a7c85…` (Agora #75) | 34.9 HYPE in at +7.5 h; holds 1.04% |
| `0x99038bb6…` | 40 HYPE at 11-29 ~12:00 UTC, near the top |
| Paper book `life-1` | copied `0x645459fa` 11-28 14:46-15:45; **+4.9%**, out on the leader's sell; the token then roughly doubled |

**Did anyone know something?** Nothing on-chain shows informed accumulation by outsiders before the move. The edge was taken by the insiders' launch bundle. What came after was buyers reacting to a strong narrative, a real-looking product and promotion: a 2026-11-29 thread by @Bullrun_Gravano, reposted by KuCoin, called $YTR a "first mover" and floated "9 figures?".

## The project

- **Site** (yutori.trade): "yutori — Room for your conviction"; Trade, Stake, Docs, Stats; contact hello@yutori.xyz; X @yutori_trade. **Contract address: "CA: soon"**. The site does not publish the token contract, and Agora marks it unverified.
- **Code** (github.com/Yutoritrade/yutori-engine):
  - One anonymous committer, **4 commits** from 2026-11-28 00:37 UTC (1.5 h after the token launch) to 11-29 11:36 UTC.
  - TypeScript engine (Black-Scholes, delta replication with Hyperliquid perps, sealed agent keys, decision hashes anchored on Elysium) and 628 lines of Solidity: vault, fuel, flywheel, cover guard, reward stream.
  - It targets the same Montra PoolManager `0xe2e105d3…`, but the token address is configured at deploy time, not in the code.
- **Trust points in the contracts:**
  - The creator-fee reward stream lets the owner `pull` HYPE that has not yet streamed to stakers. This is documented in the contract.
  - Mainnet budgets default to $20 per position.
  - No audit is mentioned.
- **Team:** anonymous. No names on the site, the repository or the token metadata.

**Read:** plausibly a real product in its first 48 hours, from a capable anonymous builder who launched and bundled the token first and published code after. Before treating it as the project's own token, check that the official site or X publishes this exact contract.

## Is the run the same pattern as other Montra runners?

**Sample:** Montra tokens launched in the 30 days to 11-29, HYPE-quoted (KNTQ-quoted history is mispriced about 320× before #143 and was excluded), 100+ holders today, and above $50K for 2+ consecutive snapshots: **64 tokens**. "Peak" is the third-highest snapshot, to drop one-print spikes. Odds are from the $50K checkpoint.

| Group | n | → $100K | → $250K | → $500K | → $1M | Price 24 h after $50K (median) |
|---|---|---|---|---|---|---|
| All | 64 | 61% | 33% | 20% | 5% | 0.77× |
| **Fee ≤ 1%** | 21 | 67% | **48%** | **29%** | 10% | **1.49×** |
| Fee > 1% | 43 | 58% | 26% | 16% | 2% | 0.56× |
| **$50K within 30 min of launch** | 17 | **82%** | 47% | 35% | **18%** | 1.20× |
| $50K after 30 min-6 h | 23 | 61% | 35% | 17% | 0% | 1.13× |
| $50K after 6 h | 24 | 46% | 21% | 12% | 0% | 0.52× |
| Launch bundle ≥ 20% | 27 | 70% | 33% | 22% | 4% | 1.13× |
| Launch bundle < 5% | 30 | 60% | 33% | 23% | 7% | 0.62× |
| X + website | 46 | 61% | 33% | 17% | 2% | 0.75× |
| ≥ 2 tracked wallets before $50K | 42 | 67% | 36% | 21% | 2% | 0.78× |
| Anti-snipe fee on | 9 | 22% | 22% | 11% | 0% | 0.52× |

What separates runners on Montra:
- **A low fee.** It is the strongest single feature. 2-5% creator-fee tokens are volume harvesters and trade worse.
- **Speed.** All three $1M+ tokens (EACCAT, LiquidV, CHAMELEON) held $50K within 12 minutes.

What does *not* separate them:
- **Socials.** 72% of these tokens have X and a website.
- **Launch bundles.** Insiders bundle winners and losers alike. Tesera 32%, TOKOS 29%, UNSEEN 40%, AGI 80% and LiquidV 67% all ran.
- **Counting our tracked wallets.**

**Yutori:** fee 1%, no anti-snipe, X + website + description + code, bundle 33.8%, reached $50K at +200 min. That puts it in the middle bucket, which made it a strong but not extreme case: **6.0× in 24 hours from the $50K checkpoint.**

**Runners give it back.** Of the 13 tokens that peaked at or above $500K, six are now under 35% of their peak: Tesera 1%, HYPEPE 13%, CHAMELEON 16%, TESTICLES 20%, AGI 30%, EACCAT 33%.

**Wallets early (before $50K, not in the first minute) in several $250K+ runners.** This is in-sample, against a 33% base rate:

| Wallet | $250K+ runners / tokens bought early |
|---|---|
| `0xe17b2c7a32feee41a71663d428475f7b5be6a01e` | 4 / 7 |
| `0xbc4398d08c5345ebfde58325a8fc3ebc9fade86b` | 3 / 5 (incl. Yutori) |
| `0xfd7e55a555555c2f25053a38ec744de1afea4fa4` | 5 / 14 |
| `0x0314453c820f0a43b45e10d07d58254194be9745` | 4 / 11 |

These are too few tokens to call skill yet. Re-measure as more runners come in.

## Limits

- Snapshot cadence is about 10 minutes for active tokens. Thresholds use the HYPE/USD rate of the hour.
- Holder counts are today's, so a token that rugged to under 100 holders drops out of the sample.
- Native HYPE transfers have no logs, and there is no explorer API. Wallet funding, and whether the creator funded the tree with HYPE before the launch, could not be traced.
- X could not be read from here, so only the KuCoin repost of the thread was seen.
