# Serial launcher 0x0af5…cd69: 26 Montra launches from one funding wallet (2026-11-30)

**Trigger.** A Telegram group posted 21 Montra tokens (28 launches, counting relaunches) as "all by the same dev". We checked the claim against Montra cards, launch receipts and archive state. Two read-only probe runs did this: 46354589436 and 46355399444.

## Finding

**26 of the 28 launches** were made from a fresh creator wallet funded minutes earlier by **`0x0af518dad4da0339aad6870419b0d1126d16cd69`**. 22 of those fundings were exactly 17.840 HYPE.

- **The funder's own funding:** `0xaaaa945f55bd739f0b64c04ea9d783882dc459dd` sent it 115.226 HYPE on 2026-11-14.
- **One WIRE launch** was funded through a contract call, so no funder is named. It shares its site (corewire.app) and X account with the WIRE launch the funder paid for.

| Launches | Tokens |
|---|---|
| Funded by 0x0af5 | LQDS ×2, DEMI, PCOMP ×2, TOKOS ×2, ORAC ×2, ASYNC, PEG, ASPH, HZ, ZERO, SELENE, AGENT, AMPH, TWIN, CURA, CEOS, WIRE, FIX, SCORE, APOGEE, PERP (EL-3) |
| Not linked | RBTQ: funded by `0x6af7…67a9` (3.01 HYPE), no shared launch wallet. PERP "Perpcoin" (26 Nov): a different token, unrelated funder, fees paid to holders |

## Same recipe on every launch
- **A new creator per launch.** The creator is also the fee recipient, at a 2% fee.
- **The launch buys into 6 wallets.** Launch wallets are reused across tokens; `0x9e3a…98c8` appears in LQDS ×2, PCOMP ×2, HZ and TWIN.
- **The pitch** is a polished "HyperCore-native" DeFi product, often named "-ium", each with its own site and X account.
- **Failed launches are relaunched** under the same name and site: LQDS, PCOMP, ORAC, TOKOS and WIRE each launched twice.

## Outcome on 2026-11-30
- **Dead:** most sit at about $2.8–3K market cap, near their launch value.
- **Still trading:** TOKOS ($407K, 2,152 holders), PEG ($126K), SCORE ($37K), FIX ($29K), LQDS ($19K) and EL-3 PERP ($17K).

These facts show one operator funding and launching all of them. They do not show any of them has been pulled.

## Our exposure
- **Paper book:**
  - **Held at the time:** TOKOS and PEG.
  - **Already closed:** TWIN (+$1.87), LQDS (+$1.02) and PERP (+$0.63).
- **Tracked wallet `0xebd7…0188`:** it traded 10 of these tokens (bought 381.5 HYPE, sold 104.9). Not yet classified.

## What changed
`agora_tracker/serial.py` now traces every Montra creator's funder and warns when one wallet funded 3 or more launches (`docs/OPERATIONS.md`, "Serial-launcher warning"). It is a warning only: nothing is skipped, by the owner's choice.
