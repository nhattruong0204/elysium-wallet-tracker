# Eleos launch farm (2026-11-29): Eleos tokens and 32 flipper wallets muted

**Owner's observation (2026-11-29):** wallets launch or snipe tokens on Eleos and dump them on bots and copy traders a few minutes later; no Eleos token is healthy. **Verdict: confirmed.** Telegram no longer alerts on any Eleos token (`ALERTS_TELEGRAM_MUTE_LAUNCHPADS=eleos`), and the 32 wallets below are muted (`TRACKING_MUTED_WALLETS`). Eleos itself (eleos.fun) also shut down that day; its links were removed in #153.

## Evidence (production database and Agora, read-only, 2026-11-29 ~12:00 UTC)

**Supply.** Of the tokens launched on Elysium in the 14 days to 11-29, 5,832 were Eleos, against 567 Montra and under 130 on every other launchpad.

**Alert share.** In the last 7 days, 7,008 of 11,044 queued trade alerts (63%) were Eleos tokens. Of those actually sent in the last 72 h, 1,237 of 4,412 trade alerts (28%) and 102 of 108 burst cards were Eleos; after the launcher filter and the 0x4a9c block, 96 of about 580 in the last 24 h.

**What a follower got.** These are the tokens tracked wallets bought in the 7 days, priced on Agora at 12:00 UTC. The follower entry is the median price tracked wallets paid 3 minutes or more after launch, i.e. a price an alert-follower could get.

| Launchpad | Tokens priced | No trade for 6 h+ | Market cap under 100 HYPE | Follower entry to now (median) | Below -90% | Above entry |
|---|---|---|---|---|---|---|
| **Eleos** | 220 | **91%** | **98%** | **-97%** | **98%** | 2% |
| Montra | 100 | 17% | 42% | -42% | 5% | 31% |
| Other launchpads | 59 | 24% | 34% | -10% | 0% | 33% |

The Eleos follower measure covers 49 tokens, because most Eleos positions were opened and closed inside the first 3 minutes. That is the pattern itself.

## The wallets

**Rule:** in 7 days, at least 5 Eleos tokens, at least 70% of the first buys within 10 minutes of launch, and at least 70% of positions sold within 15 minutes. 32 of the 39 tracked wallets that touched Eleos match. `0x4a9c6c5c` was already blocked, which leaves 31. `0x1035548d` is added: 59 tokens, every entry within 10 minutes, median hold 2.8 minutes, 145 Eleos alerts, but only 58% sold within 15 minutes.

Together the 32 queued 6,693 of the 7,008 Eleos alerts in the 7 days. Their measured profit is real: rank 1 `0x95fa70ef` made about +37,500 HYPE on 875 launches. But it is made in the launch block or seconds after it (`entry ≤60s` mostly 100%). A follower arrives at the dump.

| # | Wallet | Eleos tokens | Eleos share of its buys | First buy ≤10 min | ≤60 s | Sold ≤15 min | Median hold | Realized HYPE (7 d) | Eleos alerts (7 d) |
|---|---|---|---|---|---|---|---|---|---|
| 1 | `0x95fa70efcb193961d3c0a7e6889616643a0c5576` | 875 | 99% | 100% | 100% | 100% | 0.6m | +37,505 | 1550 |
| 2 | `0x0641315fda9935624bbb014a38b7a30e6b1e6e46` | 210 | 100% | 100% | 94% | 100% | 1.8m | +9,616 | 1308 |
| 3 | `0x4945280027ffced153401d699f1621a46b1adb46` | 126 | 100% | 100% | 100% | 100% | 0.4m | +8,356 | 661 |
| 4 | `0x0b57a6900479eb5e0f991e2e7da43629563b2f7b` | 365 | 97% | 100% | 100% | 100% | 0.3m | +17,978 | 615 |
| 5 | `0x134e50aafd9fe4e8525092ec0ee2b97218298f6a` | 225 | 100% | 100% | 100% | 99% | 1.4m | +7,453 | 426 |
| 6 | `0xa98ca0cdddbb239af17d4480230abd191a89221e` | 242 | 100% | 100% | 100% | 96% | 0.8m | +10,715 | 335 |
| 7 | `0x556c89cc2b3f33002576fed06873d84ca164ce62` | 379 | 100% | 100% | 100% | 99% | 1.2m | +17,467 | 269 |
| 8 | `0xc66d9fdbee720693026234c47c63311476b97321` | 50 | 100% | 100% | 100% | 100% | 0.9m | +3,455 | 243 |
| 9 | `0x7e9020380c608bcba4e47b6ccffa22c09387486d` | 45 | 100% | 100% | 100% | 98% | 0.8m | +2,448 | 228 |
| 10 | `0x88e79da7b98e7eb4b7917a5bfcc14fe399ba813c` | 45 | 100% | 98% | 89% | 100% | 0.9m | +605 | 223 |
| 11 | `0x6712cc10003a6d231781188dc040e7fa89126c5e` | 36 | 100% | 100% | 100% | 94% | 0.6m | +1,321 | 142 |
| 12 | `0x4838326a8aac6f82eb8e445a5c352afcc46f7bc1` | 28 | 100% | 100% | 100% | 96% | 0.6m | +1,755 | 98 |
| 13 | `0xaeaa327a6fb6ee8ca0d97469118e8609c980c7a9` | 34 | 100% | 100% | 100% | 100% | 2.3m | +1,377 | 87 |
| 14 | `0xd1fef0eab1eb3694c28a6403e0a63af5b5ff0f93` | 15 | 100% | 100% | 100% | 100% | 0.9m | +676 | 80 |
| 15 | `0xf88fd850a47974b40d7bcf8fa89ec0af48b163c1` | 12 | 100% | 100% | 100% | 100% | 0.4m | +113 | 80 |
| 16 | `0xe3b36bbcb510e085dfd8b8930ba326656344b0ec` | 10 | 100% | 100% | 100% | 100% | 0.9m | +363 | 65 |
| 17 | `0xad9c6bc581921ca2dc5bd1a53b679d8f94960300` | 19 | 100% | 100% | 100% | 100% | 0.6m | +363 | 56 |
| 18 | `0xd082b21c1d87bb21afdc3da53351b05d6610dc3b` | 18 | 100% | 100% | 100% | 100% | 1.5m | +1,309 | 47 |
| 19 | `0xb9fbb483e581b6e19d81cc47cabd5a4b8af791c9` | 13 | 100% | 100% | 100% | 100% | 0.3m | +591 | 34 |
| 20 | `0x39cb0c2825e96f240d64b7a747355bf44fa49ce1` | 5 | 100% | 100% | 100% | 100% | 0.5m | +413 | 30 |
| 21 | `0x5aee19c1cad037ba032ce2ccbb7fdac2a0ee89f3` | 7 | 100% | 100% | 100% | 86% | 2.5m | +153 | 25 |
| 22 | `0xdb2ecffc66f9b32ecace4046f9a2f34a0cc72a8f` | 41 | 100% | 100% | 100% | 85% | 1.3m | +1,526 | 17 |
| 23 | `0x16c6421d221dba6b1623b6d59d376c9fe69afd16` | 178 | 100% | 100% | 100% | 93% | 0.7m | +6,458 | 1 |
| 24 | `0x0720db19e6666f475259361a182538c1dd2be939` | 40 | 100% | 100% | 100% | 78% | 3.6m | +2,070 | 1 |
| 25 | `0x804e34929e347d34c5f821e4619e9c2d562eeb81` | 37 | 100% | 100% | 100% | 97% | 2.2m | +2,290 | 1 |
| 26 | `0x0f42b083169e8550e56d5569318e77edef9e0561` | 13 | 100% | 100% | 100% | 100% | 0.5m | -107 | 1 |
| 27 | `0xe1e0e0512795f05cc8b39a38107e7063fb49e99b` | 7 | 100% | 100% | 100% | 100% | 4.4m | +269 | 1 |
| 28 | `0xe4b67b54cd9d11c262403bd505d8634e52585bc1` | 166 | 100% | 100% | 100% | 100% | 0.7m | +5,695 | 0 |
| 29 | `0xfe061988a94f43ccd598ffd74a94cd9459f3d2fd` | 47 | 100% | 100% | 100% | 100% | 0.7m | +2,350 | 0 |
| 30 | `0xd6a4cd66f573b8f3609f63bf5ac9e5501b4e4e77` | 32 | 100% | 100% | 100% | 100% | 0.9m | +1,692 | 0 |
| 31 | `0xd088ff7efd364bc31f3e2e38065ad7649c609a8d` | 10 | 100% | 100% | 90% | 100% | 1.1m | +79 | 0 |
| 32 | `0x1035548d24662e5bf5ab6e7d902ee87d2a4cd1ce` | 59 | 100% | 100% | - | 58% | 2.8m | +500 | 145 |

**Muted, not blocked:** they stay indexed, scored and visible on the leaderboard (flag `muted`), and Consensus treats them as cohort wallets. They get no Telegram alerts and never count as independent buyers. To reinstate one, delete its line in `docker-compose.yml`.

**Not muted:** the other 7 wallets that touched Eleos (3-4 tokens each, or slower exits). The launchpad mute already silences their Eleos trades, and their other trades still alert.
