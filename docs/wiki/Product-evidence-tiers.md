# Product evidence tiers

How much evidence there is that a token's project has a **working product**, as opposed to a description.
This is not a price call and not a safety rating: a tier-A token can still dump, and a tier-C token can still run.

The market dashboard (`scripts/render_dashboard.py`) reads the table below, and so does the AI analyst (the wiki is part of its knowledge base).
Edit rows by hand when evidence changes; keep `Checked` current. Tokens missing from the table show as "unrated".

| Tier | Meaning |
|---|---|
| A | Live and checkable: the product works today and we, or a third party, used or read it |
| B | Partial outside evidence: a third-party listing, published contracts or a public app, not yet verified end to end |
| C | Claims only: a description and socials, with nothing we could check |

<!-- dashboard-tiers: the dashboard parses every row of this table whose Token column is a full address -->
| Symbol | Token | Tier | Evidence | Checked |
|---|---|---|---|---|
| MONTRA | 0x063f7cc5339f92a5fd7baf3d22233044fda1f327 | A | Elysium's main launchpad; about two-thirds of chain DEX volume runs through its pools; our tracker reads its public API | 2026-12-07 |
| AGORA | 0x5e5df82d563fcf36b6f853c4d09f89e2d18825b4 | A | Launchpad aggregator at agoradex.app; our tracker reads its public API every minute | 2026-12-07 |
| POCKET | 0xf0394d1e25be152c9746791f5da3b287743f0e52 | A | Pocket Perps: a live Hyperliquid perps app (trades from the user's own wallet, cannot withdraw), listed by third parties | 2026-12-07 |
| VOLTA | 0x0f79931689af199e7cf868ed1107bba2c83c68f7 | A | Volta launchpad is live; tokens launch through it on Agora's list | 2026-12-07 |
| EVERMOR | 0x7f4f3b9770648262fe5133b9cb8a2155173be0d4 | A | Evermor launchpad is live; tokens launch through it on Agora's list | 2026-12-07 |
| YTR | 0x5ebd8efb0ff0387702365ec0baccda20621f54eb | B | Yutori options (max-loss options built from perps); a third-party listing says its contracts are published on HyperEVM and Elysium | 2026-12-07 |
| TANGENT | 0x5bc7c1f1afc2d1c51a0bdfc241cb525bc4b02fc9 | B | Says it is live at tangent.it.com (hedged liquidity, RFQ, options); not verified from here | 2026-12-07 |
| LiquidV | 0xd12609ddb1cd18280c7c14fb2cb5091cfea37f2d | B | Vault-backed tokens tracking Hyperliquid strategies; listed by a third party | 2026-12-07 |
| HI | 0xc75f783646739542c1e3680fd64424a0c4088d69 | B | Token of the HyperFlow trading and AI ecosystem; listed by a third party | 2026-12-07 |
| PORTED | 0x21436b58f67724025a53c396f796dcd50c6d4f44 | C | "Hyperliquid, ported to Elysium"; description only | 2026-12-07 |
| HERMES | 0x1de6dc5e51967671bbc85244a5ce29aef141b7d9 | C | Claims 500x to 1,000x perps (hermesliquid.xyz); description only, and the leverage claim is a red flag | 2026-12-07 |
| Troy | 0x597e37295e8ee74d55969def5007dd5afb3a6b2a | C | Uniswap v4 hooks that trade on HyperCore; description only | 2026-12-07 |
| TAIL | 0xc6333959d096f151dee397ac56c9259a1127b870 | C | AI trading desk with public agent debates; description only | 2026-12-07 |
| UNSEEN | 0x6d1523348ad84210ee51d08676618ff5dd2b2819 | C | Privacy infrastructure for perps; description only | 2026-12-07 |
| HYDE | 0x594267928a0e4aa76e34ac441b116e01ff231df5 | C | Privacy for Hyperliquid and Elysium trading; description only | 2026-12-07 |
| CORPUS | 0xa0d3c65d7de62931c1a0cf62fb9bbdac7af29215 | C | Network of autonomous agents; description only | 2026-12-07 |
| LEASH | 0x0d442948a8748f0296af853c85ec054d875c010f | C | "Trust-first AI gateway"; the ex-VeChain-dev claim is unverified | 2026-12-07 |
| PANTHEON | 0x892723bf41f2e1af70adb1ff19036810888473a3 | C | Perps on Elysium coins plus TradFi; description only | 2026-12-07 |
| HMT | 0x21beed64a18aebcfa1ef256aaa8b06ed5499a7e6 | C | Pair trading "backed by institutional grade data"; description only | 2026-12-07 |
| NUM | 0xe9c952cd198ff412113a465d34ff2c233f6f4ca1 | C | Phone-number payments; description only | 2026-12-07 |
| AGI | 0x74f811f35134d73221e5491135e4c8f963316953 | C | Inference marketplace; description only; trade count looks bot-driven | 2026-12-07 |
| LETHE | 0x4dc6fb57cd7af23d928b2ab29bd4f43b300ea402 | C | "Post-quantum" private transfers; no contract or code found; name reused from an older Solana project | 2026-12-07 |

Memes with no product claim (LONGCAT, e/acc, EACCAT, CHAMELEON, ICE …) are left unrated on purpose.
