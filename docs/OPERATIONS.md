# Operations runbook

All commands run from the repository directory on the VPS.

## Services

| Service | Role | Restart |
|---|---|---|
| `postgres` | PostgreSQL 16, data in volume `pgdata`, not exposed to the host | always |
| `migrate` | Applies Alembic migrations, then exits | once per `up` |
| `tracker` | Leaderboard collector + indexer + notifier (one process) | always |
| `ui` | Telegram Intelligence Center (menu, reports, exports; the only `getUpdates` consumer) + market snapshot collector. See [TELEGRAM_UI.md](TELEGRAM_UI.md) | always |
| `backup` | Daily `pg_dump -Fc` into `./backups`, verified, pruned after 14 days | always |

## Deploying without SSH (GitHub Actions)

The `deploy` workflow connects to the VPS from GitHub's runner, so you can deploy, check
status and read logs from a phone. Credentials live only in GitHub secrets.

1. Repo → **Settings → Secrets and variables → Actions → New repository secret**:
   `VPS_HOST`, `VPS_USER`, `VPS_PASSWORD` (or better `VPS_SSH_KEY`), `TG_BOT_TOKEN`;
   optional `TG_CHAT_ID` (if unset, deploy uses the chat of the latest message sent to the
   bot, so send it `/start` first), `VPS_PORT`, `VPS_HOST_KEY`.
2. **Actions → deploy → Run workflow**, choose an action (or push a commit to the `ops`
   branch whose `deploy/OPS_REQUEST` contains `action=<name>`):

| Action | Does |
|---|---|
| `deploy` | Upload code, write `.env` (PostgreSQL password generated once on the VPS), install `deploy/config.yaml` + `deploy/watchlist.txt`, build, migrate, send a Telegram test message, start, wait for healthy |
| `status` / `logs` | `--status`, container states, recent logs |
| `discover` | Find Agora's leaderboard API; paste the result into `deploy/config.yaml` via PR, then `deploy` |
| `dry-run` | Catch up once and print alerts instead of sending |
| `test-telegram` | Send one test message |
| `test-card` | Re-send the latest tracked BUY/SELL as a full alert card with live market data |
| `ui-smoke` | Render every Intelligence Center view on live data, build a complete XLSX and send both to the owner chat (no polling) |
| `restart` / `stop` | As named (`restart` restarts tracker and ui) |
| `web` | Deploy **only** the dashboard: build, migrate, `up -d --no-deps web`, smoke + role checks. Needs `backup_run=<id of a successful off-site backup run, <= 36 h old>`. Never restarts tracker/ui/postgres |
| `web-smoke` / `loadtest` / `web-rollback` | Page and role checks on the loopback port; 5 rps x 5 min load test that aborts if the bots degrade; stop the `web` container |
| `maint` | Allow-listed steps (`steps=a,b`), now also `launch-report`, `install-revival-health`, `caddy-show`, `caddy-backup`, `caddy-switch`, `caddy-rollback` |

Bot settings are config-as-code: change `deploy/config.yaml` or `deploy/watchlist.txt` in a
PR and run `deploy`. The first run prints the server's SSH host key fingerprint; save that
line as `VPS_HOST_KEY` to pin it. Set `install_docker` only if Docker is missing and the SSH
user is root.

## Dashboard (onchainflow.app)

Design, boundary and verification record: [infra/ONCHAINFLOW_DASHBOARD.md](infra/ONCHAINFLOW_DASHBOARD.md).

* `web` is a compose service on `127.0.0.1:8100` (256 MB, read-only rootfs, no `.env` secrets).
  It logs in as `dashboard_ro` using `DASHBOARD_DB_PASSWORD`, generated once on the VPS into
  `.env` (mode 0600, never printed) and preserved by `deploy`.
* Public edge: the existing Caddy container (host network) proxies `onchainflow.app` to
  `127.0.0.1:8100`. Caddyfile backup: `/opt/gmgn-revival-radar/deploy/Caddyfile.pre-elysium`.
* **Schema changes and the bots.** The tracker and ui refuse to start when the database
  schema differs from the one their image expects (`schema at X, code expects Y`). Migration
  0004 advanced the schema, so until `tracker` and `ui` are recreated on the new image their
  Docker health reads *unhealthy* (they keep working) and **a restart of either would fail to
  start**. The `web` action deliberately does not recreate them. Bring them level with
  `action=deploy` (recreates tracker and ui, resumes from the stored cursor, no replay) at a
  moment you accept a few seconds of downtime. Any future migration needs the same step.
* **Migration 0005** (USD market cap, activity monitor) adds `hype_usd_rates`, a never-failing
  trigger on `leaderboard_snapshots`, `public_api.hype_usd_rates`, and skip-scan rewrites of
  `public_api.public_wallets` / `public_tokens`. It is additive; the tracker keeps writing
  normally. The `web` action takes a backup (`backup_run`), runs the migrate image, then
  `up -d --no-deps web`. Rollback of the schema: `alembic downgrade 0004`; of the site:
  `action=web-rollback`. Activity polling cadence: `web.activity_poll_s` (20 s) in
  `deploy/config.yaml`.
* **Recreating tracker/ui (needs explicit owner approval).** Safe procedure: confirm a fresh
  backup, `action=deploy`, then verify `heartbeat` age < 60 s, cursor advancing, `docker ps`
  healthy, and a Telegram test. Impact: a few seconds without notifications; indexing resumes from
  the stored cursor with no replay.
* External check of the public site: push `requested=<time>` to `deploy/SITE_CHECK` on `ops`.
* Revival scan-health monitor: `revival-health.timer` (every 5 min) runs
  `/opt/elysium-ops/revival-health.py`, read-only on the Revival SQLite file. Alerts via
  Telegram (6 h cooldown per condition, recovery notice) for: no finished scan within 20 min,
  all sources down for 3 scans, DB unreadable, disk low (< 15% or < 8 GB), container down.
  Zero candidates is healthy. `systemctl list-timers revival-health.timer`,
  `journalctl -u revival-health.service -n 20`. It replaces the retired `onchainflow-health`,
  which stays disabled.

## First deployment (manual, over SSH)

```bash
cp .env.example .env            # set POSTGRES_PASSWORD (openssl rand -hex 24), TG_*
mkdir -p config && cp config.example.yaml config/config.yaml && cp watchlist.example.txt config/watchlist.txt
docker compose build
docker compose up -d postgres
docker compose run --rm migrate
docker compose run --rm tracker --once --dry-run   # catch up once, print alerts
docker compose up -d
docker compose logs -f tracker
```

## Upgrading from the SQLite version (v0.1 / v0.2)

The old database is in the `tracker-data` volume at `/data/tracker.db`. The import is a
single PostgreSQL transaction, validated row by row with exact integer comparison.

```bash
git pull
docker compose build
docker compose stop tracker                       # nothing may write the SQLite file now
docker compose up -d postgres && docker compose run --rm migrate
# 1. rehearse: validates everything, then rolls back
docker compose run --rm tracker --import-sqlite /data/tracker.db --dry-run
# 2. import for real, keep the report
docker compose run --rm tracker --import-sqlite /data/tracker.db --report /data/import-report.json
docker compose up -d
```

What it guarantees:
* `/data/tracker.db` is opened read-only; a backup copy `/data/tracker.db.bak-<UTC>` is
  written first.
* Delivered alerts stay delivered (never re-sent), pending stay pending, dead stay dead.
* The scan cursor is carried over, so the indexer resumes where SQLite stopped.
* Old trades are labelled `legacy` (or `estimated` if v0.1 flagged them approximate). They
  are never upgraded to `high`.
* Duplicate legs caused by the v0.1 replay bug are listed in the report; the first is kept.
* Any mismatch → exit code 1 and nothing is committed.
* Re-running is safe (rows already present are counted, not duplicated).

### Rolling back the PostgreSQL migration

The SQLite file is never modified, so rolling back means running the previous release:

```bash
docker compose down                       # keeps volumes
git checkout <previous release tag>       # e.g. the last SQLite commit
docker compose up -d --build              # uses /data/tracker.db as before
```

Alerts delivered by the PostgreSQL version after the import are not in SQLite; the old
version may re-send a few of those once. To discard the PostgreSQL data entirely as well:
`docker volume rm <project>_pgdata` (take a backup first, see below).

## Backups

The `backup` service writes `./backups/tracker-<UTC>.dump` daily. Each dump is verified with
`pg_restore --list` before it replaces the partial file. Check it is working:

```bash
docker compose logs backup | tail        # "backup ok: ..." lines
ls -lh backups/
```

On-demand backup: `docker compose exec backup sh -c 'pg_dump -Fc -f /backups/manual-$(date -u +%Y%m%dT%H%M%SZ).dump'`

Copy `./backups` off the VPS (e.g. `rclone` or `rsync` from cron); a backup on the same disk
does not survive losing the disk.

### Restore

```bash
./scripts/restore.sh backups/tracker-20261102T000000Z.dump
```

It stops the tracker, runs `pg_restore --clean --if-exists`, re-applies migrations (no-op
unless the dump is older than the code), and starts the tracker. The tracker resumes from
the checkpoint inside the dump and re-scans forward; replay is idempotent. The procedure is
exercised in CI by `test_backup_and_restore_round_trip`.

## Day to day

```bash
docker compose run --rm tracker --status          # cursor, watchlist, trades by confidence, outbox
docker compose ps                                 # health column
git pull && docker compose up -d --build          # update (migrate runs automatically)
docker compose run --rm tracker --reset-cursor 190000   # replay from a block (safe)
```

## Troubleshooting

| Symptom | Check | Fix |
|---|---|---|
| `tracker` keeps restarting | `docker compose logs tracker` | Read the last error. Common: RPC unreachable at startup, all RPC endpoints on the wrong chain ("QUARANTINED"), database not migrated. |
| "another indexer already holds the lock" | Is a second tracker running (`docker ps`)? | Stop the duplicate. Only one indexer per chain is allowed by design. |
| `unhealthy` in `docker compose ps` | `docker compose exec tracker python -m agora_tracker --health` | "schema at X, code expects Y": run `docker compose run --rm migrate`. "heartbeat age": the loop is stuck or erroring; see logs. |
| Cursor not moving | `--status` → `cursor` vs chain head; logs | "no wallets tracked; holding cursor": configure leaderboard or watchlist. Pre-launch the chain itself only moves per batch (~3 h). |
| "RPC … N blocks behind; skipping it" | `docker compose logs tracker \| grep RPC` | Expected now and then; the node is used again once it catches up. If a node is always behind, remove it from `chain.rpc_urls`. |
| "pinned endpoint … failed" | Same | One node failed mid-range; the range is retried on the next node. Only a concern if it repeats for every node. |
| Many `estimated` / `unknown` trades | `--status` → `trades_by_confidence` | The RPC may not serve historical state (`eth_getBalance` at block N-1). Try another provider. |
| Menu doesn't respond | `docker compose logs ui` | "409": something else polls the bot (another deployment, a webhook). Only one `ui` may run per bot token. "not authorized": add your user id to `TG_ADMIN_IDS`. |
| Gainers/Losers say "no snapshots" | `docker compose logs ui \| grep collector` | History builds from the collector's first run; until then only Agora's rolling windows work. |
| Alerts not arriving | `--status` → `outbox` | `dead` > 0: inspect `SELECT dedup_key, last_error FROM notification_outbox WHERE status='dead'`. Check `TG_*` in `.env`. |
| Leaderboard "degraded" / "failed" | `SELECT captured_at, status, request_meta FROM leaderboard_snapshots ORDER BY id DESC LIMIT 5` | Endpoint changed or blocked: rerun `--discover` or re-import the cURL. Watchlist tracking continues meanwhile. |

Database shell: `docker compose exec postgres psql -U tracker -d tracker`.

## Wallet universe and scan cost

**Policy.** The scanner follows `tracked = every wallet ever in an accepted top list ∪ manual
watchlist ∪ Telegram watchlist` (`tracking.cumulative: true`). "Accepted" means a snapshot with
status `ok`/`imported` **and** `complete` (the collector marks a response with fewer than
`top_n` rows incomplete; a response that shrank by half is `degraded`; errors are `failed`).
Only accepted lists are evidence: incidental senders, recipients and pools never become
tracked. Leaving the Top 100 flips `wallet_enrollment.in_top` and records an EXITED event; it
does not change tracking eligibility. Contracts are the one explicit exclusion
(`status='excluded'`, reason `contract`) and are still counted in the registry.

Three different facts, three records: **membership** (`in_top`, `leaderboard_membership_events`),
**eligibility** (`wallet_enrollment.status`), **coverage** (`wallet_scan_coverage`: the block
intervals in which a wallet was really scanned). A wallet that is enrolled today was not scanned
yesterday, and that gap is stored. Trades in a gap are **not recorded**; history older than the
first interval is unknown. Nothing in the registry says otherwise. (Re-fetching old blocks is not
done automatically: positions and PnL are computed in block order, so inserting old trades after
newer ones would corrupt cost basis. Tracked in #5.)

```
python -m agora_tracker --config /config/config.yaml --tracking-report      # counts only
python -m agora_tracker --config /config/config.yaml --tracking-backfill    # rebuild registry first (idempotent)
```

The report prints: snapshots accepted / not accepted, wallets ever in the list, current, former,
manual, manual-only, scanned now, enrolled-but-not-scanned, excluded by policy (with reasons),
history incomplete (never scanned, gaps, or first scanned after their first appearance),
re-entered. The tracker also runs the rebuild at start-up when the registry is behind.

**Rollback.** `tracking.cumulative: false` in `config.yaml` and restart the tracker: the scan set
is again `latest snapshot ∪ watchlists`. Evidence keeps being recorded; nothing is deleted.
Migration 0008 is additive; `alembic downgrade 0007` drops the three new tables and two views.

**Scan cost.** Per range the filtered strategy issues `2 × ceil(wallets / wallet_chunk)`
`eth_getLogs` calls (Transfer from-side and to-side per chunk) no matter how short the range is,
and the tracker polls every `poll_interval_s`. The full strategy issues **one** unfiltered
Transfer query and filters locally, so its cost does not depend on the wallet count (the response
grows with the chain's Transfer volume instead). `scan_mode: auto` stays filtered until it would
need more than `full_scan_above_calls` calls and then switches; if a node refuses unfiltered
queries the tracker falls back to filters for 10 minutes. Node limits are learned at run time:
a topic OR-list the node rejects ("Too many topic alternatives") halves `wallet_chunk`; a block
range it rejects halves the span (floor `min_block_range`) and doubles back after 20 clean ranges.

`service_state.scan_stats` (public, aggregates only) holds the cost of the last range: HTTP
requests, getLogs calls, seconds, lag in blocks, scan mode, leaderboard-wallet count, and two
flags: `over_capacity` (wallets above `tracking.capacity_warn`) and `falling_behind` (lag above
`tracking.lag_warn_blocks`). Neither flag drops a wallet: they are the signal to add RPC capacity
or move to a dedicated node. `scripts/scan_bench.py` and the `scan-bench` / `scan-density` /
`tracking-baseline` maintenance steps measure the providers (bounded, read-only).

## RPC endpoints

`chain.rpc_urls` is an ordered list. The first healthy node is used; on failure the tracker
moves to the next one and stays there.

* **One node per block range.** The head, logs, transactions and receipts for a range all
  come from the same node. If that node fails partway through, the whole range is retried
  on the next node. Nodes can be a few blocks apart, so mixing them inside one range could
  skip trades.
* **Head-lag guard.** Every `head_check_s` the tracker compares all nodes' heads and skips
  any node more than `max_head_lag` blocks behind (or unreachable) until it catches up.
* **Batch limits** are learned per node; BOXA accepts at most 20 calls per batch.
* Every node's chain id is checked at startup; a node on another chain is never used.

## Delivery semantics (Telegram)

At-least-once. Telegram has no transaction shared with PostgreSQL: if Telegram accepts a
message but the response is lost, or the process dies before the commit, the alert is sent
again. Every attempt is recorded in `notification_deliveries`. Losses are not possible
short of deleting rows; duplicates are possible but rare.

## Telegram-only token mute (USDC, mainnet hotfix 2026-11-09)

`alerts.telegram_mute_tokens` (config) and `ALERTS_TELEGRAM_MUTE_TOKENS` (environment,
comma-separated, set for the **tracker service only** in `docker-compose.yml`) list exact token
contracts whose **Telegram alerts** are not sent: BUY, SELL, TRANSFER_IN/OUT, SWAP/MULTI legs
of that token, and its cluster / independent-buy cards. Everything else is unchanged: the token is
indexed (trades, raw evidence, positions, PnL, cursor), still part of cluster/smart-money
**signals** and paper trades, and still shown on the website. A trade of another token that used
it as the quote asset still alerts (filtering is on the reported token, never `counter_token`),
and look-alike tokens with the same symbol still alert (exact address match only).

It differs from `mute_tokens` (also hides the token on the Activity tab and keeps it out of
cluster signals) and from `ignore_tokens` (dropped before indexing). Neither is used for USDC.

**By launchpad (2026-11-29):** `alerts.telegram_mute_launchpads` / `ALERTS_TELEGRAM_MUTE_LAUNCHPADS`
(tracker only) applies the same Telegram-only mute to every token of a launchpad, by Agora's name
for it. The notifier checks it at send time with the card's own market lookup, falling back to
`token_profiles`. An unknown launchpad or a failed lookup sends the alert, as any missing market
data does. Paper book cards are never muted. Closed alerts read "suppressed: eleos token, not
sent ..." and count as suppressed, not failed. **Muted:** `eleos`, where 7 days of
tracked-wallet buys were at -97% median on Agora by 11-29 (wiki "Eleos launch farm 2026-11-29").

**Muted on mainnet:** `0xb47c4c8f73f009cc0c0d3f92b388d13e293f0b65` (`0xb47c4C8F73F009CC0C0d3f92B388d13E293F0B65`)
— Elysium's bridged USDC (shown as USDC / USDC.e, 6 decimals): the Arbitrum-Orbit-gateway
representation of Circle's HyperEVM USDC `0xb88339CB7199b77E23DB6E890353E22632Ba630f`.
Elysium has no native Circle USDC/CCTP. Evidence (2026-11-09):

* Circle's USDC contract list gives HyperEVM USDC = `0xb88339…630f` and does not list Elysium.
* Hyperlane registry PR #1792 reads on chain (`l1Address()` / both gateways) that the Elysium
  token for that parent is `0xb47c4C8F…F0B65` (6 decimals).
* LI.FI data-types PR #287 (`USDC.e`, chain 99901), ShapeShift web PR #12832 ("HyperEVM USDC
  bridged through the Orbit gateway"), MetaMask contract-metadata PR #2056 (merged icon for
  `eip155:99901/erc20:0xb47c4C8F…F0B65`).
* Kinetiq's docs name WHYPE and USDC as the canonical tokens and warn about look-alikes; their
  contract page had not yet published mainnet addresses when checked.

Operator re-check on the VPS before deploying (read-only):

```bash
R=https://rpc.elysium.kinetiq.xyz; T=0xb47c4C8F73F009CC0C0d3f92B388d13E293F0B65
call() { curl -s -H 'content-type: application/json' -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"eth_call\",\"params\":[{\"to\":\"$T\",\"data\":\"$1\"},\"latest\"]}" $R; echo; }
call 0x95d89b41   # symbol()    -> "USDC" or "USDC.e"
call 0x313ce567   # decimals()  -> 6
call 0xc2eeeebd   # l1Address() -> ...b88339cb7199b77e23db6e890353e22632ba630f (Circle HyperEVM USDC)
```

**Already-queued alerts.** On every drain the notifier closes still-pending (queued or retrying)
outbox rows whose payload token is muted: `status = 'dead'`, `last_error = 'suppressed: not sent
(alerts.telegram_mute_tokens)'`, plus a `notification_deliveries` row (`ok = false`, same text).
Nothing is deleted, nothing is marked `sent`, other rows are untouched, and rows a concurrent
notifier holds are skipped and caught next time. Private health/`--status` counts them as
`suppressed`; the public dashboard's message-free view still counts them under "failed" (changing
that view needs a migration, deliberately not part of a hotfix).

Count them (read-only) on the VPS:

```sql
SELECT status, last_error LIKE 'suppressed:%' AS suppressed, count(*)
FROM notification_outbox
WHERE lower(payload->>'token') = '0xb47c4c8f73f009cc0c0d3f92b388d13e293f0b65'
GROUP BY 1, 2 ORDER BY 1, 2;
```

**Deploy only the tracker** (GitHub Actions > deploy > `tracker`, or `deploy/OPS_REQUEST`
`action=tracker`): uploads the code, rebuilds the image, recreates **only** the tracker
container (no config install, no migration, no postgres/ui/web restart; their containers keep
their current image), tags the previous image `elysium-wallet-tracker:pre-tracker-hotfix`, and
prints the muted queue counts and tracker/ui health before and after.

**Rollback:** action `tracker-rollback` (re-tags the previous image and recreates the tracker).
Suppressed rows stay closed (they are not re-sent). To stop muting without a rollback, remove the
address from `ALERTS_TELEGRAM_MUTE_TOKENS` and run `tracker` again.

## Maestro quick-trade handoff (2026-11-11)

The first row of eligible token alerts is **⚡ Quick Buy / Sell · Maestro**, pointing to the
official [@Maestro](https://t.me/Maestro) Telegram bot. Contract addresses are public and
normalized to lowercase; no tracked-wallet identity, owner details, credentials, or referral
parameters are passed.

- The tracker **does not** place a trade, sign, broadcast, import keys or read Maestro's balance.
  Maestro independently owns its wallet setup, HYPE funding, buy presets and sell controls.
- Normal link: `https://t.me/Maestro?start=<contract-address>`. The owner confirmed
  on a physical iPhone that the official @Maestro token link opens the expected Elysium
  Montra token (2026-11-11). This is a manual smoke test of token handoff, not a full
  security or trading approval. Users should verify the selected chain and contract.
- IMPORTANT: Maestro may automatically buy a pasted/deep-linked token if auto-buy is enabled
  in that wallet's settings. Validate the link first with auto-buy **disabled** and a
  non-funded/small test account. No user funds or transaction can be accessed by our tracker.
- If the start payload opens the wrong token, wrong chain, or only the generic bot menu:
  set `MAESTRO_DEEPLINK=off` **on the tracker service** and recreate only tracker. This
  opens the official Maestro chat, where the user manually pastes the CA shown in the alert.
- `MAESTRO_BUTTON=off` removes the external-trade button altogether after recreating tracker.
  Existing already-delivered Telegram messages keep their old BasedBot buttons; no sent
  message is retroactively edited.
- **Since 2026-11-27 alert cards carry only 📱 Open in Fomo** (owner). This covers trade,
  cluster, burst and DEX-pool cards in the trade bot, and the Consensus group. A card with
  no single valid token (a new launchpad) gets no button.
  `ALERT_BUTTONS=all` on the tracker service brings the full set back after recreating the
  tracker: Maestro, wallet apps, venues, explorer and paper-trading controls. The Consensus
  group always gets the Fomo button only. The Maestro notes above apply to `all` mode.
- In `all` mode the **second row** on the same token alerts is **📱 Open in Fomo**. It uses the public Fomo
  share-link shape `https://fomo.family/coin?address=<lowercase_CA>&chainId=99901`
  (no referral or other parameters). Fomo's official docs confirm Elysium support and
  describe opening shared coin links in the iOS app. The precise Elysium token-address link
  on iPhone was **confirmed by the owner** using the Montra Elysium link (2026-11-11);
  this is confirmation of the handoff only, not execution approval.
  If Fomo opens the wrong asset, a generic page, or fails to hand off to iOS, set
  `FOMO_BUTTON=off` in the tracker service and recreate **only** tracker.
  The token contract is always visible in the original Telegram alert and can be copied
  into Fomo Search manually as a fallback.
- The web Activity tab includes a **Fomo** column immediately after Launchpad. It links to the
  same Elysium coin URL in both server-rendered rows and live/incremental Activity rows.
  The link is constructed only from an exact Elysium contract address, never a token symbol.
  No changes to market analytics, pagination, alert suppression, DB schema or trading flags.
- Trade alert cards now show **💰 MC** immediately below the BUY/SELL headline, reusing the
  existing Agora market cap and HYPE/USD conversion. If no market cap exists, show unavailable;
  do not invent $0. The original MC in the lower link bar is omitted on BUY/SELL alerts to
  avoid duplication; other alert types retain their existing layout.
- Fomo uses its own account/wallet/balance; it does **not** share Maestro's funded wallet.
  The scanner never has access to either wallet and does not execute trades.
- Alerts are rendered at send-time. USDC Telegram suppression and all other alert,
  indexing, cursor and outbox behavior are unchanged. No Stage C execution flags change.
- Manual iPhone acceptance: tap a fresh tracker alert, confirm official @Maestro opens,
  Elysium chain is selected, exact contract is resolved, expected funded Maestro wallet
  appears, and BUY presets / SELL controls are available. Do not execute a funded trade as
  part of the handoff acceptance.

## Automated-wallet filter (2026-11-10)

Some leaderboard wallets are machines (launch snipers, volume farms, arbitrage loops). They are
indexed like any wallet, but their own Telegram trade / transfer alerts are not sent, and they
never count as an independent buyer in the strong signal.

- **Rule** (`IntelConfig.bot_*`, defaults in code): in the last 7 days the wallet sent at least
  100 transactions and at least 15% of the gaps between consecutive transactions were under
  2 seconds. Since 2026-11-11 it must also be transfer-only: at most 5% of its legs decode as a
  real BUY/SELL (`bot_max_trade_share`), so a fast wallet that really trades keeps alerting. Re-judged every 15 minutes from our own `trades` table, so a wallet that slows down
  alerts again once the fast history ages out. The verdict is logged whenever the set changes
  (`automated-wallet filter: N wallet(s) not alerted: ...`).
- **Unchanged:** indexing, positions, PnL, the website, cluster signals in the database, the
  USDC mutes. Cluster alerts for a token still fire; a flagged wallet just counts as "one
  operator" together with bundle wallets.
- **Dry run on production, 2026-11-10:** 5 of 381 wallets flagged (fast share 26-73%); the next
  wallet with enough history sits at 13%. Those 5 produced 4,259 of 25,089 trade alerts in 7 days.
- **Off switch:** `ALERTS_BOT_FILTER=off` in the tracker's environment, then recreate the tracker.
- **Limits:** timing only. A slow bot is not caught; a person firing many transactions through a
  trading bot in bursts could be. Two of the five flagged wallets do make real buys and sells.

Reference case: `0xfffff389…f7d9` (744 transactions, 358 tokens, 26% of gaps under 2 s) trades
through the private contract `0xf045fae5…296e` together with two sibling `0xffff…` wallets that
buy on its behalf; none of it decodes as BUY/SELL because the buys are paid by another address.

## Blocked wallets (operator block list, 2026-11-11)

`TRACKING_BLOCKED_WALLETS` on the tracker service (`docker-compose.yml`; also
`tracking.blocked_wallets`) removes exact addresses from tracking altogether: they leave the
scan set whatever list they are on (current top, former top, manual, Telegram), get no trade,
transfer or leaderboard alerts, and are marked `excluded` / `blocked` in `wallet_enrollment` so
reports show why. Nothing stored is deleted; from then on no new trades, positions or PnL are
recorded for them, and the website shows their history only.

Blocked on 2026-11-11 (owner decision, the five wallets the automated-wallet dry run flagged):
`0xf70da978…dbef`, `0xf8fe0956…24e6`, `0x00c18c85…592e`, `0x75d2ae08…4dfb08`, `0xfffff389…f7d9`.

Blocked on 2026-11-29 (owner request, after Telegram filled with fresh Eleos launches):
`0x4a9c6c5c5b5a4847de4e87375b232c9def3779ae` (Agora #24), an Eleos launch flipper. Record:
wiki "Eleos launch flipper 0x4a9c6c5c".

To reinstate one: delete its line, recreate the tracker (`action=tracker`). It is re-enrolled on
the next leaderboard refresh; the blocks it missed are a recorded coverage gap, not back-filled.

## Airdrop spam filter (2026-11-11)

Anyone can mint a token and send it to every leaderboard wallet; each receipt used to produce a
Telegram alert (197 alerts in 12 minutes for `0x6f0954d9…8af6` on 2026-11-11).

- **Unsolicited receipt:** a `TRANSFER_IN` leg whose wallet did not send the transaction.
- **Rule** (`IntelConfig.airdrop_*`, defaults in code): once 5 or more tracked wallets received
  unsolicited transfers of one token within 24 hours, and the tracked wallets' real BUY/SELL legs
  of that token are at most 10% of that number, further unsolicited receipts of the token are
  not sent to Telegram. The check runs per indexed block range and counts the range itself, so
  a burst is silenced from its first range; a slow drip leaks at most the first four alerts.
- **Still alerted:** buys, sells, and transfers a wallet sends itself (including selling or
  moving a spam token), and receipts of tokens that are really traded.
- **Unchanged:** every leg is still stored; positions, the website and the other mutes are as
  before. The tracker logs each newly flagged token once (`airdrop filter: ...`).
- **Dry run on production, 2026-11-11 (7 days):** 23 tokens, 3,180 receipts out of 26,844 trade
  alerts; every flagged token had one or two senders and at most two real trades.
- **Off switch:** `ALERTS_AIRDROP_FILTER=off` in the tracker's environment.
- **Limits:** Telegram only; the website's Activity feed still lists these rows (its read-only
  views do not expose who sent a transaction). A genuine airdrop of a real token is muted the
  same way until tracked wallets trade it.

### 2026-11-12: launch cohort (16 wallets)

Blocked: 16 Agora-leaderboard wallets (ranks 6-79) that entered 18 new tokens in ~8 hours, a
new token roughly every 29 minutes, 9-16 of them within seconds of each other on every launch,
all through the same private router `0x3e328152…28d4` (used by no other tracked wallet), buying
from the Uniswap v4 pool without paying from the wallet itself, then selling in small pieces
over ~15 minutes. No direct transfers between them were found. Addresses are in
`docker-compose.yml` (`TRACKING_BLOCKED_WALLETS`).

## Launch-cohort detector (2026-11-12)

`agora_tracker/cohorts.py` finds groups of tracked wallets that keep entering new tokens together:

1. **Launch burst** of a token: the wallets whose first trade of it is within 10 s of the first
   tracked trade of it, if at least 5 wallets did so.
2. **Linked wallets:** in the same burst on at least 5 tokens, which is at least 60% of the
   less active wallet's bursts and at least 30% of the busier one's (keeps a sniper that enters
   every launch out of whichever group it happens to share launches with).
3. **Cohort:** a connected group of at least 5 linked wallets (7-day lookback, refreshed every
   15 minutes). Thresholds: `IntelConfig.cohort_*`.

Effect (no database migration; every view computes it from the trades it already reads):

| Where | What happens |
|---|---|
| Telegram trade alerts | a cohort wallet's own alerts are not sent; alerts by others on a token 2+ cohort wallets traded carry a warning line |
| Cluster / strong-signal alerts | cohort wallets count as one operator; the card carries the warning |
| Token page / `GET /api/v1/tokens/{a}` | red banner listing the cohort wallets; `cohort` field |
| `GET /api/v1/cohorts` | every cohort, its wallets and launches, and the rule: the exclusion list for your own trading or bots |
| Consensus page | `⚠️ launch cohort ×N` badge on the card |
| Consensus Telegram channel | a card with 2+ cohort wallets among its traders is not posted |

Still indexed and on the website like any wallet. Off switch: `ALERTS_COHORT_FILTER=off` (tracker
and web read the same setting). A cohort is a flag, not a block: to stop tracking a cohort's
wallets entirely, add them to `TRACKING_BLOCKED_WALLETS`.

Production dry run, 2026-11-12: 64 tokens with a launch burst, 2 cohorts. (1) 14 of the 16
wallets blocked the same morning, 21 launches. (2) 7 active wallets (ranks 25-99), 34 launches,
5-7 of them in the same block on most launches, a contract no other tracked wallet calls, and
13 token transfers between them; unlike (1) they really trade, so this may be one operator or
clients of one copy-trading bot.

## Wallet labels on Wallet intelligence (2026-11-12)

`agora_tracker/web/labels.py` (`labels-v2`; v1 until the `distributor` flag) gives every tracked wallet labels on
https://onchainflow.app/leaderboard: what kind of wallet it is, not only how it performed. All
labels are rule-based, computed by the website from the read-only `public_api` views over a fixed
**30-day lookback** (independent of the page's window), refreshed every 15 minutes with the
cohorts, and each one carries its evidence (hover on the page, `label_reasons` in the CSV). No
database migration, no new table, nothing written.

| Family | Values |
|---|---|
| `label_status` (one per wallet, first match wins) | `blocked` (operator block list) · `contract` · `cohort` (launch-cohort detector) · `bundler` (5+ same-block buys on 3+ tokens with the **same** other tracked wallet) · `farm` (5+ same-transaction transfers with 2+ tracked wallets, 10%+ of its legs) · `automated` (the tracker's machine-timing rule) · `dormant` (no action of its own; airdrop receipts do not count) · `unknown` (active, but < 8 decoded buys/sells: no verdict) · `organic` (enough trading seen, no coordination evidence) |
| `label_flags` | every coordination flag that applies (a cohort wallet is usually a bundler too), plus `muted` for wallets on the operator mute list |
| `relationship` | `launch_cohort` · `bundle_pair` · `transfer_linked` · `none_detected` · `unknown` (too little to say; never the same as none detected) |
| `style` | `sniper` (first buy within 60 s of the token's first tracked trade on 50%+ of 5+ observed launches) · `scalper` (median hold <= 15 min) · `swing` (15 min to 3 days) · `holder` (<= 0.25 sells per buy, or > 3 days) · `mover` (20+ transfers, few decoded trades) · `mixed` · `thin` (< 8 decoded buys/sells) |
| `style_tags` | `high_frequency` (40+ legs per active day, about the top 6% of wallets) · `high_churn` (20+ round trips, median hold <= 5 min, sells about equal to buys: consistent with volume farming, not proof) · `accumulator` (3+ buys per token, few sells) · `early_buyer` · `concentrated` · `diversified` · `linked` |
| `performance_tier` | measured closes in the lookback only, never Agora's PnL: `consistent_winner` (10+ closes, positive, 50%+ wins, profit factor 1.5+) · `emerging` (3-9 closes, positive, 50%+ wins) · `persistent_loser` (10+ closes, negative, < 40% wins) · `mixed` · `insufficient_history` (< 3 closes) |
| `label_confidence` | `confirmed` (operator or chain fact) · `high` · `medium` · `low` · `insufficient`: a heuristic from evidence count, capped at `low` when data quality is `gaps`/`unscanned`. Not a probability. |
| other tiers | `size_tier` by median verified buy (<1 / 1-5 / 5-25 / 25-100 / 100+ HYPE) · `activity` (own leg within 7 d / 30 d / none) |

Page: a label strip (mutually exclusive counts, click to filter), a summary line (classified vs
insufficient evidence, cohorts, same-block pairs, flag-free consistent winners, style mix),
filters `?label= ?style= ?flag= ?tier= ?confidence= ?cohort=` (each accepts several values,
comma-separated = any of them; different filters AND together; `flag=clean` = no coordination
flag), Style / Cohort-flags / Conf. columns, a Labels section with partners and evidence on each
wallet page, and a page per launch cohort at `/cohorts/{id}` (`/api/v1/cohorts/{id}`): members,
their labels, shared launches. Member PnL is never summed.

CSV: **Export CSV** = the filtered wallets across all pages; **Export all wallets** = every
tracked wallet. Both keep the 32 earlier columns and append the label columns, the `lb_*`
metrics behind each rule, and `chain_id`, `label_confidence`, `flag_confidence`,
`style_confidence`, `relationship`, `bundle_partner_wallets`, `label_lookback_days`,
`labels_as_of`, `exported_at`. Lists are `;`-separated; unknown is empty, never 0.

The web service now also receives `TRACKING_BLOCKED_WALLETS` (the same YAML anchor as the
tracker: a public list of addresses, no secret) so blocked wallets are labelled as such.

Production, 2026-11-12 (610 wallets, 0.9 s): 228 classified, 382 insufficient evidence
(206 unknown, 176 dormant); 181 organic; 2 launch cohorts (21 wallets); 25 wallets in same-block
pairs, 18 of them outside any cohort, forming seven small groups (two triangles of high-churn
snipers holding 1-3 minutes); 34 consistent winners, 23 without any flag; 30 persistent losers.
The median wallet has 9 legs in 30 days and 1 decoded buy/sell; the rest are transfers
(including the 0x6f0954 airdrop spam), which is why receipts never count as activity or style.

Deliberately not labelled, because stored rows cannot support them yet: momentum (no entry-time
market history per trade), diamond hands (history starts 2026-11-02), shared funders (native-coin
funding transfers are not indexed), insider and wash-trading labels. Not built in this version
(need a reviewed migration): stored label history ("what was it 7 days ago"), hysteresis,
manual review/override, persistent cluster ids. Cohort ids are the lowest member address and can
change when membership changes. Private (manual/Telegram) wallets are outside `public_api` and
are not classified here by design.

Thresholds live in `LabelRules`; changing one changes what a label means, so bump `VERSION`.
Flags are inferences from on-chain patterns, not proof of common control or misconduct.

## Trader badges on alert cards (2026-11-27)

Every trade card shows how the wallet has done lately, so a reader can decide in a glance whether to tail it (`agora_tracker/performance.py`, rendered by `cards.perf_lines`).

| Our rank | Title line | Banner |
|---|---|---|
| #1-10 | `👑#3 🟢 BUY …` | 👑 ELITE TRADER · #3 of N by 30d PnL |
| #11-30 | `💎#14 …` | 💎 PRO TRADER |
| #31-100 | `🏅#37 …` | 🏅 TOP 100 TRADER |
| unranked | none | one line: `▫️ 30d +3.0 HYPE · 60% win (3/5) · ⬜⬜🟩🟩`, with ⚠️ when losing |

**Banner content:** 30-day and 7-day PnL in HYPE (with a USD estimate), the win rate, and four weekly results, oldest to newest: 🟩 up, 🟥 down, ⬜ no closed trade. Cluster cards list each buyer with their badge and record, and put the best badge first. Agora's own rank stays on the card as "Agora #42"; Agora's PnL is left out when our record is shown.

**What counts:**
- Realized PnL we *measured*, on sells in the last 30 days.
- Wallets that are never alerted are left out: launch cohorts, serial launchers and muted wallets.
- Muted tokens and tokens made by serial launchers are left out.
- Positions a wallet opened within 60 s of the token's launch are left out. A launch snipe cannot be copied: on 2026-11-27 the two wallets on top of the raw list made 99% and 96% of their PnL that way.
- A wallet is ranked when it closed 5+ trades on 2+ tokens and is up. On 2026-11-27, 52 wallets qualified.

**Operation:**
- The ranking is refreshed every 15 min in the tracker; a failed refresh keeps the last one. The record is frozen into the alert payload when the alert is created.
- `ALERTS_PERF_BADGES=off` (tracker env) removes it. `alerts.perf_*` in `config.yaml` tunes the window, minimums, snipe seconds and refresh time.
- The log line `trader ranking: N ranked wallet(s) …` appears whenever the count changes.

## Reply threads: later cards answer the token's first card (2026-12-01)

The full 🧠 thesis, the serial-launcher warning and the due-diligence block appear in full only on a token's first buy card; later cards carry the one-line form. Since 2026-12-01, every later card about a token is sent as a Telegram reply to that first card, so the details are one tap away.

- **Anchor.** The first delivered buy, cluster or new-pool card for a token (`cards.wants_thesis`) becomes the token's anchor. Sells, transfers, splits and paper cards never become anchors.
- **Before an anchor exists.** Cards about the token go out as before, for example the sell of a position opened before the feature.
- **Replies.** Every later card about the token is sent with `reply_parameters` pointing at the anchor: buys, sells, clusters and paper cards. `allow_sending_without_reply` is set, so a deleted anchor never blocks a card.
- **Storage.** The anchor's Telegram message id is kept in `service_state` as `tganchor:<chat>:<token>`, written in the same transaction that marks the card sent. Threads survive restarts and deploys.
- **Lifetime.** A thread lasts `telegram.reply_thread_days` days from its anchor (default 7). After that, the next buy card starts a new thread with a fresh thesis. Expired anchors are pruned hourly. `0` turns threading off.
- **Failures.** A failed anchor lookup or save only loses the threading: the card is still sent.
- **Old alerts.** They are not touched.

Sizing, from the 24 h before the change: 1,083 cards for 205 tokens. Under these rules 171 would have been anchors and 676 replies; 233 went out before any buy card in the window, mostly sells of older positions.

## Card recap (2026-12-01; on demand since 2026-12-02)

`.github/workflows/card-report.yml` runs when started from Actions (it had a 4-hourly schedule until 2026-12-02). It writes one markdown table per window (4 hours by default) to the **`reports` branch**:
- `reports/latest.md`;
- `reports/<date>/<HHMM>.md`, named after the window's end in UTC+7;
- `README.md`, an index, newest first.

The table lists every token that got a delivered Telegram card in the window. Its columns:
- first card (time and type);
- market cap at that card, taken from the card's own fill, else the nearest snapshot;
- ATH: the best level held for three snapshots in a row, never below now;
- now;
- tracked wallets still holding, out of those that ever bought or held it;
- BUY / SELL card counts.

Windows end on the 4-hour mark, so late runs still join up.

How it runs:
- `scripts/card_report.py` is uploaded and run once in a throwaway tracker container (`docker compose run --no-deps`), with the image's package and config. Its database transactions are read-only.
- The job log shows only the report's size, never its content.
- It needs the same `VPS_*` secrets as `deploy`.
- Actions → card-report → Run workflow takes `hours` and `until` (`boundary`, `now` or an ISO time).
- For tokens on MONTRA-quoted pools, the report uses only Montra's snapshots, because Agora's snapshots of those pools carry the market cap in MONTRA units.
- After each published report, the Consensus bot posts a phone-sized summary in its group: the summary line and the top 12 tokens by market cap now, with two one-tap buttons, "Open this report" and "All reports" (the `reports` branch). It uses the `CONSENSUS_TG_BOT_TOKEN` and `CONSENSUS_TG_CHAT_ID` secrets. A Telegram failure is logged with HTTP status only and does not undo the report.

### JSON sidecar and the AI analyst (updated 2026-12-02)

Each run publishes `reports/<date>/<HHMM>.json` next to the markdown. It holds the tokens with flows, launch funding, Montra's setup, an anonymised timeline of every card, and the paper book. The workflow passes `analysis/watch.txt` (the analyst's open calls, up to 120) as `--watch`, so those tokens stay priced in windows where they got no card.

After the recap, the **AI analyst** step wakes Claude (`claude-sonnet-5-5`). It follows the always-on agent pattern: an event inbox, self-set timers, a memory directory behind the Messages API memory tool, consolidation every 8 runs, and a Telegram ping only when it is worth one. It publishes the briefing, the scorecard and its state under `analysis/`. An `ask` input sends it a message. Details: `docs/ANALYST.md`.

- **Manual only.** The workflow has no schedule. GitHub's cron skipped every 4-hour slot here: the daily backup cron also ran 5–13 h late. Start it from Actions › card-report › Run workflow.
- **The key.** It needs the `ANTHROPIC_API_KEY` repository secret (`NTHROPIC_API_KEY` is accepted too). Without it, the step is skipped.
- **Failures.** An analyst failure never undoes the recap.
- **The earlier analyst.** The Claude scheduled task (2026-12-01) is paused. Its files (`analysis/strategy.md`, `analysis/picks.jsonl`, `analysis/tools/`) stay on the branch as history.

### Market dashboard (2026-12-07)

The same run also rebuilds a **static market dashboard**: one HTML page with Apache ECharts, on the `reports` branch at `dashboard/index.html`. It covers the last `dashboard_days` days (7 by default).

- **Collect.** `scripts/market_metrics.py` runs on the VPS exactly like the recap: uploaded over SSH, run once in a throwaway tracker container, database transactions read-only, `statement_timeout` 60 s. Its only network calls are Agora's public token list through the tracker's own market client. It prints one JSON document (`dashboard/metrics.json`, plus `dashboard/history/<date>-<HHMM>.json` per run).
- **Render.** `scripts/render_dashboard.py` runs on the runner and writes the page. Tables and stat tiles are rendered in Python, so the numbers read even with scripts off. Every chart has a "Table" view.
- **Panels.**
  - Stat tiles: HYPE, chain 24 h volume, tracked sold ÷ bought, active tracked wallets, launches per day, share of launches now over $100K.
  - Charts: HYPE hourly; 24 h volume by launchpad; tracked HYPE bought vs sold per day; active tracked wallets; launches per day by launchpad; cards per day; launch survival; the biggest 7-day moves of tokens older than the window.
  - Tables: top 30 by market cap (7-day change, trend, tracked buyers/sellers and net HYPE, cards, product tier), new launches with drawdown from peak, product evidence tiers, and the tokens left out with the reason.
- **Rankings drop distorted marks** (`market_metrics.exclusion`): Eleos tokens at the floor or not trading, any token with no trades in 24 h, holder counts far above trading (airdropped or spam holders), and trade counts driven by tiny bot trades.
- **7-day change** comes from our own snapshots (Montra's when it has them). For a token younger than the window it is the change since launch, marked †.
- **Product tiers** come from `docs/wiki/Product-evidence-tiers.md` (A live, B partial evidence, C claims only). Edit that table by hand; the analyst reads it too.
- **ECharts** is vendored once per version from npm (`npm pack` checks the registry's integrity hash) as `dashboard/echarts-<version>.min.js`. The page loads nothing from third parties.
- **Public by design.** The JSON holds token contract addresses and aggregates only. `assert_public_safe` refuses to print any other address, and API text (names, symbols) has embedded addresses shortened and is HTML-escaped.
- **Viewing.** Turn on GitHub Pages once: Settings → Pages → Deploy from a branch → `reports`, folder `/`. The page is then at `https://<owner>.github.io/<repo>/dashboard/`. A `.nojekyll` file makes Pages serve the branch as plain files. Each run also attaches the page as the `market-dashboard` artifact (14 days) and puts the stat tiles on the run's Summary page.
- **Inputs.** `dashboard` (on by default), `dashboard_days` (1–30), and `telegram` (off skips both Telegram posts, for trial runs).
- **Failures.** The step continues on error: a failed dashboard never undoes the recap or blocks the analyst. A section that fails on the VPS (for example a slow query) leaves its panel empty and is listed at the top of the page.

## Consensus thresholds without a browser: `consensus-settings` (2026-12-01)

`action=consensus-settings` changes the saved Consensus thresholds through the same validated, versioned save the onchainflow.app owner page uses:
- role `consensus_rw`;
- pending deliveries are cancelled;
- a `settings_audit` row is written.

Only `traders=` and `window=` are read (from `deploy/OPS_REQUEST`, or the workflow inputs `consensus_traders` / `consensus_window`); every other saved value is kept. It prints the settings before and after, and no credential.

On 2026-12-01 the saved values were 3 traders in a 30-minute window. The 14-day study in `docs/wiki/Hot-tokens-review-2026-12-01.md` found that launches with 3+ tracked buyers in their first hour had their card double 56% of the time, against 22% with one buyer. The planned change is therefore `traders=3 window=60`. The delivery gate (2+ independent wallets, $10K market cap) is unchanged.

## Alert thesis: the 🧠 block on buy cards (2026-11-30)

BUY, cluster-buy and new-pool cards carry a short case for and against the token (`agora_tracker/thesis.py`), above the market line and the links. Sells, transfers, splits and paper-book cards never get one.

```
🧠 Thesis · checked facts, not advice
📣 “Hold the launchpad. M10 fees buy the top 10 Montra coins every 30 mins and drop them to holders.”
✅ No bundle in the launch transaction
✅ Reached $50K within 9 min of launch
✅ 1 of 3 tracked wallets that bought still holds
⚠️ 5% fee on every trade
```

**Quote block (2026-12-01).** The whole block sits in one Telegram quote block, like the trader banner, so it stands out on the card and can be selected and copied in one piece. The serial-launcher warning sits inside it, as the first ⚠️ line.

**📣** is the project's own description: its site's meta description, else the Montra card's. It is quoted and escaped, never checked, and dropped when it is filler such as "Created on https://…".

**The rules.** Most ✅ rules have a ⚠️ twin that fires on the opposite fact. A block that could only say "buy" would be a pitch: half of the tokens that peaked above $500K later traded below 35% of that peak (runner study, PR #155). Thresholds come from that study and the Eleos and Yutori investigations.

| ✅ | ⚠️ | Source |
|---|---|---|
| N of M tracked wallets that bought still hold | All M tracked wallets that bought have sold (M ≥ 3) | our trades and positions; muted and no-longer-tracked wallets left out |
| Tracked wallets net bought ≥ 10 HYPE in 24 h (2+ buyers) | Tracked wallets net sold ≥ 10 HYPE in 24 h | our trades |
| No bundle in the launch transaction · Launch bundle wallets now hold < 1% | Launch bundle still holds ≥ 5% · The creator holds ≥ 5% | launch tx receipt, then `balanceOf` |
| Project site lists this contract | Project site still says "CA soon" | the token's website |
| Code on GitHub since … (≥ 3 days before launch, or ≥ 20 commits) | GitHub repo created after the launch | GitHub API |
| N days old and within 30% of its peak (≥ 3 days, peak ≥ $100K) | ≥ 50% below its peak (peak ≥ $30K) | our snapshots, HYPE-quoted tokens only; peak = 3rd-highest snapshot |
| Reached $50K within 30 min of launch (first 2 days) | 24 h volume ≥ 5× market cap (after 12 h) | snapshots; Montra/Agora |
| Low fee (≤ 1%) · Trading fees are paid to holders | Fee ≥ 5% on every trade | Montra card |
| ≥ 1,000 holders | < 100 holders after 3 days · Not graduated after 3 days | Montra card |
| ≥ 20 outside LP positions · ≥ 1% burned · anti-snipe fee (first day) | Launched < 1 h ago | Montra card |

At most three of each, strongest first.

**Repeats.** The full block appears in three cases: on a token's first alert in 6 h (`alerts.thesis_repeat_s`), on a retry of that alert, and when a warning appears that has not been shown yet. Otherwise the card gets one line: `🧠 ✅ <strongest> · ⚠️ <strongest>`.

**Cost and safety.**
- **Chain:** reads go through their own RPC client (3 s timeout, no retries, no sleeps on rate limits). They stop once an alert has spent 2.5 s (`alerts.thesis_budget_s`) and are cached for 10 min. A failure pauses chain reads for 60 s.
- **Database:** two indexed read-only queries per token, cached for 2 min. A failure pauses them for 60 s.
- **Web checks:** two background threads with at most 6 checks pending. The first alert of a token waits up to 1.5 s for them (`alerts.thesis_web_wait_s`). Results are cached for 6 h, failures for 30 min.
- **GitHub:** at most 40 API calls an hour (the unauthenticated limit is 60). A 403 or 429 pauses repo checks until GitHub's reset time.
- **SSRF guard** (`agora_tracker/safehttp.py`). The URLs come from token metadata, so whoever launched the token chose them.
  - Only https on port 443, with no credentials in the URL.
  - Every address the host resolves to must be public. That rules out private, loopback, link-local (cloud metadata), CGNAT and multicast addresses, and Docker service names.
  - The connection goes to the address that was checked, so DNS rebinding cannot swap it.
  - Each redirect is checked again, up to 3 redirects.
  - At most 600 KB and 8 s per fetch.
- **Failures:** a card that would pass 3,900 characters with the block gets the one-line form instead, or no block if even that does not fit. Any failure drops the block, never the alert.

**Switches.**
- `ALERTS_THESIS=off` (tracker env) removes the block.
- `ALERTS_THESIS_WEB=off` keeps the block but makes no website or GitHub requests.
- `alerts.thesis_*` in `config.yaml` tunes the repeat window, budget and web wait.

**Limits.** The block reports facts, not intent:
- It cannot see off-chain custody. ISLE's staking runs on a server, which only reading its repo showed.
- It cannot see who the team is or whether the product works.
- A site that renders with JavaScript shows no contract address and no description.

Evidence behind the rules, from the nine tokens checked by hand: `docs/wiki/Token-theses-2026-11-30.md`.

## Serial-launcher warning (2026-11-30)

**What it shows.** When one wallet paid for the creator wallets of many Montra launches, the 🧠 block on alerts and the paper book's BUY card say so:

```
⚠️ Serial launcher: creator funded by 0x0af5…cd69, which funded 26 launches since Nov 26 (20 of 24 now under $5K)
```

- **On alerts:** it is the strongest ⚠️ line, and a new one re-shows the full thesis block.
- **In the paper book:** the warning is printed on the BUY card and kept on the position (the 📂 Open tab shows it). The book still takes the trade (owner's choice).

**How it is traced** (`agora_tracker/serial.py`). A tracker thread takes the card's creator and launch block and walks back through archive state to the first block where the creator had balance or nonce. The plain HYPE transfer in that block names the funder. That is about 20–40 read-only calls per token, one token every 3 s.

**What gets traced:** tokens an alert or the paper book asked about go first, then new Montra launches, then a 14-day backfill. Records are `launchfund:<token>` rows in `service_state`; there is no schema change, and the public dashboard view does not expose them.

**Archive endpoints only.** The trace reads old state, and on 2026-11-30 only Kinetiq's endpoint served it: Agora's prunes it ("missing trie node"), ElysPump 502s and Kleos is gone. The tracer checks every configured endpoint at start and every hour, and uses only the ones that answer an old-block balance read. If none does, it pauses for 5 min and checks again. A failed trace, including a "no Montra card" (the card read can fail transiently), is retried after 30 min, up to 5 times.

**Not counted as serial:**
- Funders that are contracts, or that have a nonce above 5,000, are recorded but never cluster, so a bridge or exchange cannot flag everyone.
- Paid by a contract call: no funder is named.

A creator that launched 3+ tokens itself also counts.

**Switches.** `ALERTS_SERIAL=off` stops the tracer and the lines. `alerts.serial_min_launches` (default 3) and `alerts.serial_backfill_days` (default 14) tune it.

**Evidence and limits.** `docs/wiki/Serial-launcher-0x0af5-2026-11-30.md`. It reports money flow, not intent, and one hop only: a farm that funds creators through a fresh intermediate per launch is not caught.

## PAPER book: $100 copy-trading test (2026-11-28)

**Viewing it in the Telegram bot (2026-11-30).** The 🧪 Paper Book menu button, or `/book`, opens four read-only screens (`agora_tracker/paperview.py`):
- **Overview:** equity against the bankroll, cash, open positions, today's opened/closed trades and realized P&L, the daily loss guard, all-time W/L, fees, best and worst trade, and the top skip reasons.
- **Open:** each position's entry, last price, peak, value, and its exit plan (stop, take-profit or trailing level, time stop), with a Fomo button per token.
- **Today:** every buy and sell since local midnight, in order.
- **History:** closed trades newest first, 10 a page, with realized P&L per day for the last week.

The screens read the book the tracker writes (price marks at most a minute old) and never change it or call Montra.

The tracker runs a **simulated** portfolio (`agora_tracker/paperbook.py`). It never trades: no keys, no signing, no RPC calls, no router calldata, and it does not import the `trading` package. It answers one question: does copying our ranked wallets make money after Montra's fees? The backtest in the wiki (How tracked wallets made money, 2026-11-28) could not settle it, because a third of the exits had no later trade to price.

**Entry:** a buy alert qualifies when all of these hold.
- The wallet is ranked 1-30 on the trader board (Trader badges, above).
- The buy is at least 1 HYPE.
- The alert is less than 2 minutes old.
- The token is not launcher-made and has no launch-cohort wallets on it.

Montra's token detail (`api.montramarkets.xyz/api/tokens/<token>`) must also show:
- a market cap of at least $10k;
- a token at least 3 minutes old;
- a pool fee of at most 2% (pools charge 1-10% on every buy *and* sell);
- no active anti-snipe fee;
- a price no more than 15% above the leader's own fill.

**Fill:**
- Size is 10% of equity (at least $5), with at most 5 open positions, one per token and at most 2 copied from the same wallet. On 11-28 one wallet made most of the qualifying buys.
- Simulated at Montra's pool price, with the pool's fee, 0.5% slippage and $0.02 gas per side.

**Exit:**
- The leader sells. This is also caught when their position halves without a sell alert, for example a sell under the 0.5 HYPE alert minimum.
- Stop at -35%.
- Sell half at +100%, then trail the rest 30% from its peak.
- Time stop at 72 h. After an exit the token has a 24 h cooldown.
- These rules and the leader-position check run every 10 s (`paper.poll_s`; it was 60 s until 2026-11-29), the cadence of a stop-loss bot. Each check is one Montra call per open position, at most 30 a minute. A 429 pauses the book's Montra calls for 5-600 s, and meanwhile only the time stop and the leader check run. A dump inside a single transaction still fills below the stop, as it would for a real bot.

**Risk:**
- Equity down 20% in a UTC day stops new entries until 00:00 UTC.
- Equity at or below **$50 is death**: every position is closed at its last price, and the book stops for good.
- After 30 days the daily card shows whether equity still covers the $100. Cash between trades counts in dollars, so HYPE's own price moves don't count.

**Cards in the alert chat:** each card carries the token's Fomo button.
- `🧪 PAPER BUY` and `PAPER SELL`.
- A daily book at local midnight (`ui.timezone`), with equity, record, fees, the top skip reasons and open positions.
- The daily-limit and death notices.

**Operation:**
- `PAPER_BOOK=on` in the tracker's environment (compose) turns it on; `off` stops it.
- State is one JSON document in `service_state` (`paper:<book>`). It survives restarts and redeploys, and open positions are re-marked on start.
- Entries, exits and every card are written at once. Price updates alone (last price, peak) are written at most once a minute (`paper.save_every_s`), so a restart can lose up to a minute of marks but never a trade or a card.
- `PAPER_BOOK_NAME=life-2` starts a new book. The old one stays readable under its own key.
- Rules live in `paper.*` in `config.yaml`. Defaults are in `PaperBookConfig`, each with the evidence behind it in the module docstring.
- The work runs on its own thread. The engine only hands it committed alert payloads, so a slow Montra answer never delays indexing, and a failing book never blocks an alert.

## Market cap and price: quote assets and Montra's own figures (2026-11-27)

Card market caps, prices, volumes and uPnL are in HYPE internally and shown in dollars at the HYPE rate the card uses. Two sources disagreed with what Montra shows:

- **Agora prices each token in its pool's quote asset** (`base`: HYPE or KNTQ), not always HYPE. KNTQ amounts read as HYPE overstated KNTQ-quoted tokens about 320x (SENDU: $4.89M on our card, $13.7K on Montra). Agora's figures are now converted at its own `kntqHype` rate. An unknown quote leaves the value unknown rather than wrong.
- **For Montra tokens, Agora is not Montra's figure.** Montra defines market cap as the pool price after the last trade x (supply - burned), in the quote asset ([docs](https://montramarkets.xyz/docs/api)). Agora ignores burns (HYPE pools up to 16% high on 11-27; MONTRA itself has burned 77% of its supply), and its numbers for pools quoted in MONTRA were 10-20x off.

So for every token Agora tags `launchpad: montra`, the tracker reads Montra's public API (`api.montramarkets.xyz/api/tokens/<token>` for a card; for list views the 200 busiest tokens by volume plus up to 25 single cards for the rest) and uses Montra's price, market cap, 1h/24h volume, 24h change and holder count:

- For a HYPE pool these are Montra's native HYPE figures.
- For other quotes (KNTQ, MONTRA, xyz:NVDA3L, …) it uses Montra's dollar figure divided by the card's HYPE rate, so the card shows Montra's dollar value.
- Agora's other figures (1h/6h/7d change, 6h/7d volume, buys/trades) are kept only when Agora's market cap is within 25% of Montra's.

Snapshots taken this way are stored with `source = 'montra'`.

Failure handling:

- If Montra is down, unknown or rate limited, the card keeps Agora's (converted) figures.
- A 429 pauses all Montra calls for the server's `Retry-After`, bounded to 5-600 s (default 60 s).
- Cards are cached for `market.cache_s` (60 s), and an unknown token is cached for an hour.
- `market.montra: false` turns this off.

Snapshot rows stored before this change took KNTQ amounts as HYPE. Those rows are not rewritten; correcting them needs a reviewed data migration.

## Buys and sells only (Telegram cards and the Activity tab; 2026-11-27)

**Telegram:** only `alerts.alert_kinds` become trade cards. The default is `[BUY, SELL]`; `ALERTS_KINDS` (tracker env, e.g. `BUY,SELL,TRANSFER_OUT`) overrides it. Cluster buys, leaderboard and health alerts are not affected. Transfer bursts are built from TRANSFER_OUT cards, so they stop too.

**Website:** the Activity tab and `/api/v1/activity` list BUY and SELL rows only (`action` = all | buy | sell). Old `transfer_in` / `transfer_out` / `swap` / `other` links open the buy and sell list.

**What is unchanged:** every kind is still indexed. Transfers still move positions (a token sent away takes its cost with it), PnL and wallet pages.

**Why (3 days to 2026-11-27):**
- **Volume:** the 1,085 send/receive cards were 15% of the Telegram cards. After the launcher mute (PR #138) they were three quarters of what was left.
- **Receives:** automatic payouts from distributor contracts. `0x55b72113…` pays the holders of about ten Montra tokens (MONTRA, BLOB, PANTHEON, TAIL, TOKOS, LiquidV…) in one transaction, several times an hour; airdrops make up the rest. One wallet got 360 of them for 15 tokens in 12 hours. None of those transactions was sent by the receiving wallet.
- **Sends:** 96% came from serial launchers spreading supply.
- **No signal:**
  - none of them has a price;
  - after a receive the wallet sold within 24 h only 7% of the time;
  - another tracked wallet bought the token within 6 h after 1% of receives, against 8% after a buy;
  - the token's market cap moved no differently afterwards than after a buy.

## Muted wallets (tracked, never alerted; 2026-11-12)

`TRACKING_MUTED_WALLETS` (`tracking.muted_wallets`) is the middle ground between following a
wallet normally and blocking it. A muted wallet is still scanned, indexed, scored and shown on
Wallet intelligence (flag `muted`, next to whatever it is: `cohort`, `bundler`, ...), but:

| Where | Effect |
|---|---|
| Telegram trade / transfer alerts | none for its own activity |
| Leaderboard rank / PnL alerts | none |
| Cluster and strong-signal alerts | it never counts as an independent buyer; a token 2+ muted wallets traded carries the cohort warning on other wallets' alerts |
| Consensus page and Telegram channel | counted as a cohort wallet: badge on the card, and a card with 2+ of them is not posted |
| Website Activity feed and overview "recent" | left out by default; `?wallet=<address>`, a full-address search, a transaction search, its wallet page and token pages still show its rows |

Unlike the launch-cohort detector (7-day lookback) the list does not expire when the pattern
stops, and it works with `ALERTS_COHORT_FILTER=off`. The same list goes to the tracker, web and
consensus-alerts services by YAML anchor. A wallet on both lists is blocked.

Owner decision 2026-11-12: wallets with no decoded buy or sell (transfer-only) are blocked
instead, and the cohort that really trades (launch cohort 2) is followed as usual, under the
launch-cohort detector.

**Muted since 2026-11-29: 32 Eleos launch flippers** (owner request). Each buys Eleos launches
within minutes, mostly in the first 60 s, and sells within about 1-3 minutes. Evidence and the list
are in the wiki, "Eleos launch farm 2026-11-29". The list is `TRACKING_MUTED_WALLETS: &muted-wallets`
on the tracker, aliased on web and consensus-alerts; redeploy all three after a change.

## Transfer-only wallets (blocked 2026-11-12)

A tracked wallet whose recorded legs are all token transfers (no decoded BUY or SELL) gives us
nothing to follow: no entry, no size, no exit, only transfer alerts. Scan of 2026-11-12 (30
days, 20+ legs, zero decoded trades): 32 leaderboard wallets. Blocked, 26 in all:

| Group | Wallets | Evidence |
|---|---|---|
| Launch cohort 1 | 16 | every transaction goes to router `0x3e328152d399a500a7423a7373ef767a906628d4`; 21 shared launches |
| Same router, not in the cohort | 3 | 22-34 transactions each, all to that router, nothing else |
| Contract `0x1b341fdd55d56f8e08409a2c25ddfad93eb03c1a` | 7 | 28-37 self-sent transactions each to that one contract, last activity in the same two minutes (2026-11-11 12:48 and 12:55 UTC), ranks 28-80 |

Left alone, for the owner to decide (single wallets or pairs, no group evidence): see the wiki
page "Transfer-only scan". Records of every group live in the repo wiki, whose source is
`docs/wiki/` (published by `.github/workflows/wiki.yml` on every push to main).

## Transfer bursts and the `distributor` label (2026-11-12)

Wallet `0xc57bf04f886c7cc754f66fd30fdc39373e6b9947` bought about 60% of two launches (JELLY,
Catbalio) and split each bag over 50 wallets in ~30 seconds: 50 Telegram alerts per launch.

**Alerts** (`agora_tracker/bursts.py`, tracker): the first 3 outgoing transfers of a wallet and
token alert as usual. The 4th within 120 s starts a burst: one `SPLITTING` summary replaces it,
later transfers of the burst are counted silently, and after 90 s without another one a
`SPLIT DONE` summary reports the totals (transfers, recipients, quantity, share of what the
wallet held). 50 transfers become 5 alerts. Everything is still indexed. State is in memory: a
tracker restart mid-burst starts counting again. Thresholds: `intel.burst_min`,
`burst_window_s`, `burst_quiet_s`. Off: `ALERTS_TRANSFER_BURST=off` on the tracker.

**Label** (`labels-v2`): flag and status `distributor` when, in the 30-day lookback, a wallet
bought a token and sent it out 10+ times within an hour of that first buy. Medium confidence on
one token, high on two or more. It ranks below `bundler` and above `farm`. CSV: `lb_split_tokens`,
`lb_split_max_transfers`.

The wallet itself is on the block list (32 addresses now). Record: wiki page
"Launch distributor 0xc57bf04f".

## Indexer stall on RPC rate limits (2026-11-14 to 11-17)

**What happened:** from about 01:20 UTC on 2026-11-14 the tracker stopped advancing: no new
trades, no alerts, website data frozen, container `unhealthy` (heartbeat). Both nodes were
rate-limiting our address (BOXA: HTTP 429; the other: "Too many requests from this address this
minute" on single receipts inside a batch). One refused receipt failed the whole block range,
the range was retried in full every 2 minutes, and each retry used up the quota again.

**Fix:**
- `RpcClient.batch` re-asks only the rate-limited items, after 3, 10, 30 and 65 s; answers
  already received are kept.
- An HTTP 429 on the pinned endpoint waits 5 s then 20 s before the range is given up.
- A range that fails for rate limiting or partial data is retried at half the size (floor
  `chain.min_block_range`); it grows back after 20 clean ranges.
- `alerts.max_alert_age_s` (default 2 h, `ALERTS_MAX_AGE_S`, 0 = off): while catching up,
  older events are indexed but not alerted; one "catching up" notice per day says so.

**If it happens again:** `docker inspect elysium-wallet-tracker` shows `heartbeat age`; the log
repeats the same transaction hash. The website's scanner indicator turns red, but nothing pages
the owner yet.

## Serial token launchers and the Consensus quality gate (2026-11-27)

Review of 2026-11-19..26 (wiki "Weekly review 2026-11-26"):
- **Launchers:** 41 tracked wallets created 2,573 tokens through the eleos launch contract. Each bought in the creation transaction and sold to the first buyers about a minute later. They made 97% of all measured profit, sent 68% of the Telegram trade alerts, and hold about half of Agora's top 100.
- **Consensus:** every bad card came from one coordinated group or sat at a tiny market cap.

**Launchers** (`agora_tracker/launchers.py`):

| Where | Rule |
|---|---|
| Tracker, real time | The buy's receipt mints the token in the same transaction (`ScanResult.creator_legs`). That leg is never alerted, and the token counts as launched. |
| Tracker, website, sender (stored rows) | The wallet's first buy lies within 2 s of Agora's `launched_at` and is the token's first tracked trade, on 3+ tokens in 7 days. This rule matched the receipt evidence exactly on the review week (41 of 41 wallets, none extra). |
| Alerts | Launcher wallets: no alerts of their own, and never independent buyers in cluster/strong signals. Other wallets' alerts on tokens a launcher created: muted by default (`intel.launcher_tokens: mute`), or sent with a warning line (`warn`). Everything is still indexed. |
| Wallet intelligence | Label `launcher` (status and flag, ranked after blocked/contract; `labels-v3`). |

Settings:
- `intel.launcher_min` (3), `launcher_lookback_days` (7), `launcher_window_s` (2), `launcher_tokens`.
- Off switch: `ALERTS_LAUNCHER_FILTER=off`; `ALERTS_LAUNCHER_TOKENS=warn|mute` (tracker).

**Consensus quality gate** (`consensus_delivery.skip_reason`, sender only; the website's Consensus tab still shows every card):
1. **Coordinated groups:** skip when a launch cohort is in (2+ cohort or muted wallets), or when the token was created by a launcher.
2. **Independent wallets:** skip when fewer than `CONSENSUS_MIN_INDEPENDENT` (2) remain after removing launchers. This applies even when the channel's "independent only" setting is off.
3. **Market cap:** skip when the market cap at the signal is below `CONSENSUS_MIN_MCAP_USD` ($10k). With no market data at all, 3 independent wallets are required.
4. **Same-size buys:** 3+ wallets whose net buys are within 1% of each other and whose first buys fall within 2 minutes count as one operator (cohort 2 bought 5 x 1.30 HYPE).

On the 14 cards posted between 11-17 and 11-26, the gate keeps the 7 winners (1.9x-7.9x) and SMOOR twice (-45%). It drops the 5 bad cards and one card driven by a single trio whose token later rose. On a 30-day replay (wiki: *Launcher tokens and a 30-day Consensus replay*) it keeps 212 of 439 judged cards: 30% reached 2x within 24 h and 33% were trash, against 22% and 45% without it.

**Log-only rules** (`CONSENSUS_EXTRA_RULES`: `log` by default, `enforce`, or `off`; consensus-alerts service). They are checked only on cards that pass the gate:
- **Repeat consensus:** this is the token's 3rd or later consensus event (same thresholds) within 7 days (`prior_events` ≥ 2 on the card).
- **Falling price:** Agora's 1-hour change is below 0 in the last snapshot taken up to 30 minutes before the signal (`change_1h`). With no such snapshot the rule has no opinion.

In `log` mode the card is still posted, and the sender logs `consensus: shadow rule would skip <token> (<symbol>, trigger <time>): <reasons>`. Read the lines with `docker logs elysium-consensus-alerts 2>&1 | grep "shadow rule"`. After 1-2 weeks, compare those cards' outcomes with the posted ones before setting `enforce`. Replay basis: the two rules together kept 169 cards, 36% winners and 33% trash. They were found on the same data they are scored on, which is why they start in log-only mode.

**Website:** the wallet table, the label refresh and the launcher query run with a 30 s statement timeout (`HEAVY_TIMEOUT_MS`). They are cached, and the role's 5 s default made the CSV export answer 503 once volume grew about 10x.

**Block list:** 13 more transfer-only wallets on router `0x3e328152` (45 addresses in total).
