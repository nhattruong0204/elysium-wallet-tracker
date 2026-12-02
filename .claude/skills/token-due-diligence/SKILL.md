---
name: token-due-diligence
description: The house method for judging an Elysium/HyperEVM token (Montra, Agora launches) from tracker data. Use it to grade a token green/amber/red, spot farms, bundles, serial launchers and copycats, or write a thesis with an invalidation. The AI market analyst in card-report loads this file too.
---

# Token due diligence (house method)

Judge a token from evidence, in this order. Cite the numbers you use; say "unknown" when a field is missing. Never write tracked-wallet, launcher or funder addresses: token contract addresses only.

## 1. Who is buying (the strongest signal)

- **Tracked buyers in the first hour after launch** (`tracked_buyers_first_hour`, "fb1h"):

  | Tracked buyers in hour one | Cards that doubled | Dead |
  |---|---|---|
  | 1 | 22% | – |
  | 3+ | 56% | 48% |
  | 5+ | 76% | – |

  Breadth beats size.
- **Breadth versus one whale.** Count distinct wallet aliases (`w1`, `w2` …) in the card timeline. One wallet in size is a pump to examine, not consensus.
- **Wallet quality.** Leaderboard bucket (`top10` / `top30`) and 30-day win rate. A top-10 wallet with a 30% win rate is noise.
- **Exits.** Tracked sellers ≥ 2 and nobody tracked still holding means smart money has left. Treat a later bounce as exit liquidity until proven otherwise.

## 2. How it was launched

- **Farm pattern.** All three of: fees go to the creator, the creator was funded under 15 minutes before launch, and there is no anti-snipe. In the study 88% died and only 1 of 325 is worth $100K. Red.
- **Healthy pattern.** Not a farm, plus fees routed away from the creator (a wallet, a splitter or holders) or anti-snipe on, plus a site or X.
- **Serial launchers.** `funder_launches` / `creator_launches`. A launcher whose 2+ earlier launches all died is red. A self-bridged funder (the bridge alias) is the creator itself, not a team.
- **Bundles and insiders.** If the launch transaction bought most of the supply into many wallets, or the creator holds more than 10%, cap the token at amber.
- **Copycat tickers.** The same symbol relaunched after a winner. Most die within a day.

## 3. Grade

| Tier | Rule |
|---|---|
| 🟢 Green | Healthy pattern and fb1h ≥ 3 (no bundle above 10%) |
| 🔴 Red | Farm pattern, or a launcher whose previous 2+ launches all died |
| 🟡 Amber | Everything else, including missing facts |

These tiers were fitted in-sample on 869 launches (17 Nov–1 Dec 2026). The analyst's scorecard is the out-of-sample test, so trust it over this table once n ≥ 30 per arm.

In the study, green launches had 29% dead and 64% doubled, but 50% of their cards later fell below half. **Green means "worth attention", not "hold".**

## 4. Market-cap path

- Compare the market cap at the card, at the window's start, now and at the previous recap. Drawdown from ATH: above 50% is fading; above 90% is a collapse.
- A market cap is not liquidity. Thin pools move on small size.
- MONTRA-quoted tokens: use Montra's own snapshots (Agora's are in MONTRA units).

## 5. Write it up

- **Verdict:** focus / watch / neutral / avoid, with conviction low / medium / high.
- **Thesis:** one line on why it can work, from the evidence above.
- **Invalidation:** a concrete level or event, e.g. "below $40K", "tracked wallets out", "launcher dumps".
- **Red flags:** list them even on a focus call.
- **Facts versus inference:** never present an inference as fact, and never claim intent about people.
