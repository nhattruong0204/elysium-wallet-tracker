"""Config loading. Everything tunable lives in config.yaml; secrets come from env vars."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class ChainConfig:
    rpc_urls: list[str]
    chain_id: int = 99901
    poll_interval_s: float = 5.0
    max_block_range: int = 2000
    confirmations: int = 0
    backfill_blocks: int = 2000
    wallet_chunk: int = 50              # addresses per eth_getLogs topic OR-list
    # How Transfer logs are fetched. "filtered": 2 eth_getLogs per wallet chunk (topic OR-lists,
    # cost grows with the wallet count). "full": ONE unfiltered Transfer query per range,
    # wallets filtered locally (cost independent of the wallet count, response grows with the
    # chain's Transfer volume). "auto": filtered until it would need more than
    # `full_scan_above_calls` calls per range, then full.
    # Measured 2026-11-06: the whole chain emits ~0.35 Transfer logs per block (about 460 KiB per
    # 2,000 blocks), so one unfiltered query is far cheaper than 2 x ceil(wallets / 50) filtered
    # ones, and the Kleos nodes only allow unfiltered queries up to 1,000 blocks.
    scan_mode: str = "auto"
    full_scan_above_calls: int = 2
    full_scan_max_span: int = 1000
    # auto: if the unfiltered scan sees more logs per block than this (a busier chain after
    # mainnet launch), use wallet filters for 10 minutes, then test again.
    full_scan_max_logs_per_block: float = 25.0
    min_block_range: int = 50           # floor when the span is shrunk after a node rejects it
    rpc_timeout_s: float = 15.0
    rpc_max_retries: int = 4
    rpc_batch_size: int = 50           # upper bound; smaller per-endpoint limits are learned
    max_head_lag: int = 50              # skip endpoints this many blocks behind the best head
    head_check_s: float = 60.0          # how often endpoint heads are compared
    wrapped_native: str | None = None   # WHYPE on Elysium; its transfers count as HYPE
    explorer_tx_url: str | None = None  # deprecated: links.explorer is used instead
    explorer_address_url: str | None = None


@dataclass
class LeaderboardConfig:
    enabled: bool = True
    url: str = ""
    method: str = "GET"
    params: dict[str, Any] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    body: Any = None
    items_path: str = ""                # dotted path to the trader list, "" = response is the list
    fields: dict[str, str] = field(default_factory=lambda: {
        "address": "address", "pnl": "pnl", "worth": "totalWorth",
        "volume": "volume", "trades": "trades",
    })
    sort_by: str = "pnl"                # re-sort client side, in case the endpoint doesn't
    value_unit: str = "USD"             # unit of pnl/worth/volume as the source reports them
    top_n: int = 100
    refresh_s: float = 300.0
    timeout_s: float = 20.0


ALERT_KINDS = ("BUY", "SELL", "SWAP", "MULTI", "TRANSFER_IN", "TRANSFER_OUT")


@dataclass
class AlertConfig:
    # Catching up after downtime: events whose block is older than this are indexed (trades,
    # positions, PnL, website) but not alerted, so an outage does not end in a flood of
    # hours-old alerts. 0 = alert everything. ALERTS_MAX_AGE_S overrides (tracker).
    max_alert_age_s: float = 7200.0
    min_trade_hype: float = 0.5
    alert_transfers: bool = True        # wallet moving tokens to another address (rotation, OTC)
    # Trade kinds that become Telegram alert cards. Buys and sells only by default (owner,
    # 2026-11-27): over 3 days the 1,085 send/receive cards were automatic payouts (one
    # distributor contract paying ~10 Montra tokens' holders several times an hour) and serial
    # launchers spreading supply; none carried a price, and the token moved no differently
    # afterwards than after any buy. Every kind is still indexed (positions, PnL, website
    # wallet pages). Transfer bursts are built from TRANSFER_OUT alerts, so they stop too.
    # Kinds: BUY SELL SWAP MULTI TRANSFER_IN TRANSFER_OUT. ALERTS_KINDS overrides (tracker).
    alert_kinds: list[str] = field(default_factory=lambda: ["BUY", "SELL"])
    # Trader performance badge + panel on alert cards (agora_tracker/performance.py): our own
    # 30-day ranking by measured realized PnL, launch snipes and launch-farm tokens left out.
    # ALERTS_PERF_BADGES=off removes it.
    perf_badges: bool = True
    perf_window_days: float = 30.0
    perf_min_closes: int = 5
    perf_min_tokens: int = 2
    perf_snipe_s: float = 60.0
    perf_refresh_s: float = 900.0
    leaderboard_alerts: bool = True     # rank/PnL change alerts (snapshots are always recorded)
    cluster_alerts: bool = True         # cluster-buy alerts (signals are always recorded)
    token_image: bool = True            # show the token's picture above the alert card
    disk_free_pct: float = 0.15         # alert when the host disk has less free space than this
    disk_free_gb: float = 8.0           # ... or less than this many GB
    rank_change: int = 10
    pnl_change: float = 5000.0          # in leaderboard.value_unit
    cluster_window_s: int = 3600
    cluster_min_wallets: int = 3
    hype_dust: float = 0.0005           # |HYPE delta| below this = no HYPE leg (gas noise)
    ignore_tokens: list[str] = field(default_factory=list)   # dropped before indexing
    # still indexed (positions stay right) but never alerted, never part of a cluster, and
    # hidden from the website's Activity tab unless that exact token is filtered
    mute_tokens: list[str] = field(default_factory=list)
    # Telegram-only mute (by exact contract address, never by symbol): the token is still indexed,
    # still in positions/PnL, still part of cluster/smart-money SIGNALS and still shown on the
    # website; only its Telegram alerts (trade, transfer, cluster) are not sent. Alerts already
    # queued for it are closed as 'dead' with last_error "suppressed: ..." (never marked sent).
    # A trade of another token that merely used one of these as the quote asset still alerts.
    telegram_mute_tokens: list[str] = field(default_factory=list)
    # Telegram-only mute by launchpad (Agora's lower-case launchpad name, e.g. "eleos"): same
    # effect as telegram_mute_tokens for every token of that launchpad (indexing, positions,
    # signals and the website unchanged; queued alerts closed as 'dead' with "suppressed: ...").
    # The launchpad comes from Agora at send time, else token_profiles; unknown means sent.
    # Also read from ALERTS_TELEGRAM_MUTE_LAUNCHPADS. Eleos since 2026-11-29: its launches are a
    # snipe-and-dump farm (docs/wiki/Eleos-launch-farm-2026-11-29.md).
    telegram_mute_launchpads: list[str] = field(default_factory=list)
    # "🧠 Thesis" block on BUY, cluster-buy and new-pool cards (agora_tracker/thesis.py): checked
    # facts for and against the token from the Montra card, our database, read-only chain
    # calls and the project's own site and GitHub repo. ALERTS_THESIS=off removes it;
    # ALERTS_THESIS_WEB=off keeps it but never fetches a website or GitHub.
    thesis: bool = True
    thesis_web: bool = True
    thesis_repeat_s: float = 21600.0    # full block once per token per window, then one line
    thesis_budget_s: float = 2.5        # chain reads stop once an alert has spent this long
    thesis_web_wait_s: float = 1.5      # the first alert of a token waits this long for its site
    # Serial-launcher warning (serial.py): trace who funded each Montra creator; when that
    # wallet funded >= serial_min_launches launches, the 🧠 block and the paper book's BUY
    # card say so. Warning only: nothing is skipped. ALERTS_SERIAL=off stops the tracer.
    serial: bool = True
    serial_min_launches: int = 3
    serial_backfill_days: float = 14.0


@dataclass
class TelegramConfig:
    bot_token: str | None = None
    chat_id: str | None = None
    min_interval_s: float = 1.1         # Telegram limit is ~1 msg/s per chat
    timeout_s: float = 15.0
    max_attempts: int = 12              # then the alert is dead-lettered (kept in the DB)
    # Reply threads: the first card about a token that carries its details (a buy, cluster or
    # new-pool card: thesis, serial-launcher warning, due diligence) becomes the token's anchor,
    # and every later card about that token is sent as a reply to it, for this many days from
    # the anchor. 0 turns threading off.
    reply_thread_days: float = 7.0


@dataclass
class LinksConfig:
    """Base URLs used to make every alert detail clickable (formats verified 2026-11-02)."""
    explorer: str = "https://elyscan.live"          # /tx/<hash>, /address/<a>, /token/<a>
    agora: str = "https://www.agoradex.app"         # /token/<a>, /trader/<a>
    kleos: str = "https://www.thekleos.pro"         # unused: Kleos closed 2026-11-28
    boxa: str = "https://boxa.club"                 # /token?address=<a> (any Elysium token)
    elyspump: str = "https://elysp.com"             # /#/token/<a>
    # "Trade in wallet" buttons: open the trade page inside the wallet app's browser.
    # rabby: https://go.rabby.io/mobile/?_cmd=open-dapp&dapp=<url> (Rabby Mobile universal link)
    # okx:   https://web3.okx.com/download?deeplink=okx://wallet/dapp/url?dappUrl=<url>
    wallet_buttons: list[str] = field(default_factory=lambda: ["rabby", "okx"])
    trade_site: str = "agora"                       # page opened: agora | boxa (kleos -> agora)


@dataclass
class MarketConfig:
    """Token market data for alerts and snapshots, in HYPE: Agora's public API, with Montra's
    own figures for Montra tokens (market.py)."""
    enabled: bool = True
    api: str = "https://api.agoradex.app"
    cache_s: float = 60.0
    timeout_s: float = 6.0
    montra: bool = True                                  # Montra's figures for Montra tokens
    montra_api: str = "https://api.montramarkets.xyz"
    montra_list_pages: int = 2                           # 100 busiest per page, for list views
    montra_list_lookups: int = 25                        # list tokens not on those pages


@dataclass
class UiConfig:
    """Telegram Intelligence Center (the `ui` service). See docs/TELEGRAM_UI.md."""
    enabled: bool = True
    timezone: str = "Asia/Ho_Chi_Minh"       # display only; storage and queries are UTC
    admin_ids_env: str = "TG_ADMIN_IDS"      # extra authorized Telegram user ids, comma separated
    admin_ids: list[int] = field(default_factory=list)   # resolved: TG_CHAT_ID + admin_ids_env
    page_size: int = 5
    # Pinned 10-button keyboard under the message box. Off: the menu lives in /menu and in
    # Telegram's Menu button, and the bot clears a keyboard an older version left behind.
    reply_keyboard: bool = False
    poll_timeout_s: int = 25                 # getUpdates long-poll
    workers: int = 4                         # concurrent interactive handlers
    report_workers: int = 1                  # concurrent exports (never starves the indexer)
    report_queue: int = 3                    # exports waiting beyond this are refused
    report_max_rows: int = 50000             # per sheet / CSV
    report_max_bytes: int = 20_000_000       # Telegram bots may send up to 50 MB
    query_timeout_ms: int = 15000            # PostgreSQL statement_timeout for reports
    qualified_min_pnl: float = 0.0           # Agora PnL above this = "qualified" wallet
    min_volume_hype: float = 25.0            # gainers/losers: minimum window volume
    min_mcap_hype: float = 100.0             # gainers/losers/trending: minimum market cap
    min_age_h: float = 1.0                   # gainers/losers: minimum token age
    min_observations: int = 2                # snapshot-based returns need this many points
    candle_fallback_tokens: int = 30         # custom ranges <=7d: tokens checked via candles
    disk_warn_pct: float = 0.15              # health page warns below this free share


@dataclass
class CollectorConfig:
    """Periodic market snapshots (token_market_snapshots) for historical returns."""
    enabled: bool = True
    interval_s: float = 600.0
    top_n: int = 150                         # by 24h volume, chain-wide (Agora)
    tracked_days: int = 7                    # plus tokens traded by tracked wallets lately
    max_details_per_round: int = 20          # per-token requests for tokens outside top_n
    retention_days: int = 30


@dataclass
class ScoringConfig:
    """Explainable wallet scores (agora_tracker/scoring.py). `model()` is what defines a score
    version; the other fields only schedule the job. A version is immutable: change a weight or
    a parameter and you must change `version`, or the job refuses to run."""
    enabled: bool = True
    version: str = "v1"
    interval_s: float = 3600.0
    retention_hourly_h: int = 48             # older rows are thinned to one per day
    lookback_days: int = 30
    min_closes: int = 5                      # measured closing trades needed for the PnL components
    min_snapshots: int = 12                  # accepted lists needed for list persistence
    wilson_z: float = 1.645                  # one-sided lower bound on the win rate
    return_cap: float = 1.0                  # measured return on cost mapped from [-cap, +cap]
    recency_half_life_days: float = 7.0
    top_n: int = 100
    min_weight_available: float = 0.5        # below this share of weight with data: no score
    sufficient_weight: float = 0.8           # ... and both measured components: "sufficient"
    limited_cap: float = 50.0                # a score without measured trade evidence is capped
    weights: dict[str, float] = field(default_factory=lambda: {
        "win_rate_lb": 0.25, "return_on_cost": 0.25, "recency": 0.15,
        "list_persistence": 0.15, "rank_strength": 0.20})

    def model(self) -> dict[str, Any]:
        return {"eligibility": "historical-top-membership-v2",
                "lookback_days": self.lookback_days, "min_closes": self.min_closes,
                "min_snapshots": self.min_snapshots, "wilson_z": self.wilson_z,
                "return_cap": self.return_cap,
                "recency_half_life_days": self.recency_half_life_days, "top_n": self.top_n,
                "min_weight_available": self.min_weight_available,
                "sufficient_weight": self.sufficient_weight, "limited_cap": self.limited_cap,
                "weights": dict(sorted(self.weights.items()))}


@dataclass
class WebConfig:
    """Public research dashboard (the `web` service). See docs/infra/ONCHAINFLOW_DASHBOARD.md."""
    host: str = "127.0.0.1"
    port: int = 8100
    site_name: str = "Elysium Research"
    public_url: str = "https://onchainflow.app"
    page_size: int = 25
    cache_ttl_s: float = 30.0
    cache_max_entries: int = 256
    cache_stale_s: float = 300.0             # serve a stale page this long if the database fails
    query_timeout_ms: int = 5000             # per statement; the role enforces the same default
    db_pool_size: int = 3
    db_max_overflow: int = 1                 # pool + overflow stays below the role's limit of 5
    max_concurrent_builds: int = 3           # page builds that may query at once
    rate_limit_per_ip: float = 10.0          # requests / second / client IP (0 disables)
    rate_burst: int = 40
    stale_after_s: int = 900                 # data older than this is flagged "stale"
    market_max_age_s: int = 1800             # stored market snapshots older than this are not "live"
    max_custom_days: int = 30
    # HYPE/USD rate alignment (see web/usd.py): a snapshot is converted with the stored rate
    # closest in time; the gap decides the provenance label and a hard cut-off.
    fx_exact_s: int = 60                     # |gap| <= this: "exact"
    fx_aligned_s: int = 600                  # <= this: "aligned" (one leaderboard cycle is 300 s)
    fx_max_gap_s: int = 3600                 # beyond this no USD value is produced
    activity_page_size: int = 50
    activity_max_page_size: int = 100
    activity_cache_ttl_s: float = 5.0        # shared by every client polling the same query
    activity_since_limit: int = 100          # most rows one incremental poll returns
    activity_poll_s: int = 20                # browser poll interval while the tab is visible
    activity_hidden_poll_s: int = 120        # ... and while it is hidden (0 = pause)
    # Tokens left out of the DEFAULT Activity feed (page, live since_id poll, count, cursor
    # pagination) and the overview/wallet recent-trade lists, by exact contract address. An
    # explicit token filter, an address search or the token's own page still shows them, and
    # nothing is removed from storage, positions, PnL, rankings or alerts. Merged with
    # alerts.mute_tokens. Also read from WEB_ACTIVITY_HIDDEN_TOKENS, which docker-compose.yml
    # sets on the web service ONLY (the tracker and the Telegram UI never see it).
    activity_hidden_tokens: list[str] = field(default_factory=list)


@dataclass
class TrackingConfig:
    """Which wallets the scanner follows. `cumulative` keeps every wallet that has ever been in
    an accepted, complete top list (wallet_enrollment); turn it off to go back to
    "latest snapshot + watchlists" without touching the database."""
    cumulative: bool = True
    # Wallet count above which a warning is raised (log + health). It is a *signal*, never a
    # cap: nothing is dropped. Set it from measured capacity (scripts/scan_bench.py).
    capacity_warn: int = 1000
    # Wallets the operator removed from tracking for good (exact addresses). They are dropped
    # from the scan set whatever list they appear on (leaderboard, history, manual, Telegram),
    # marked excluded ('blocked') in the registry, and get no leaderboard alerts. Stored history
    # is kept. Also read from TRACKING_BLOCKED_WALLETS on the tracker service; taking an address
    # off the list reinstates it on the next leaderboard refresh.
    blocked_wallets: list[str] = field(default_factory=list)
    # Wallets that stay tracked, indexed and visible on Wallet intelligence, but are never
    # alerted on (exact addresses): no trade/transfer/leaderboard alerts of their own, they never
    # count as independent buyers, tokens 2+ of them traded carry the cohort warning, Consensus
    # treats them as cohort wallets, and the website's default Activity feed leaves them out
    # (their wallet page and an explicit wallet filter still show everything). Unlike the
    # launch-cohort detector this does not expire when the pattern stops. Also read from
    # TRACKING_MUTED_WALLETS (tracker, web and consensus-alerts services). Blocked wins.
    muted_wallets: list[str] = field(default_factory=list)
    # Scanner lag (blocks behind head) that counts as "falling behind" in the health output.
    lag_warn_blocks: int = 3000


@dataclass
class IntelConfig:
    """Launch intelligence (alerts only; nothing here signs or sends a transaction)."""
    # independent-wallet scoring: bundle wallets (same-block multi-wallet buyers) count once
    independent_min: int = 3            # independent wallets that make the strong signal
    independent_window_s: int = 1800
    independent_cooldown_s: int = 86400  # at most one strong signal per token per day
    bundle_lookback_days: int = 14
    bundle_min_wallets: int = 3         # distinct wallets buying one token in one block
    bundle_min_hits: int = 5            # such blocks a wallet must take part in
    bundle_refresh_s: float = 1800.0
    # Automated wallets (launch snipers, volume farms): a wallet that sent at least
    # `bot_min_txs` transactions in the lookback, with at least `bot_fast_share` of the gaps
    # between consecutive transactions shorter than `bot_fast_gap_s`, is judged a machine. Its
    # trades are still indexed (positions, PnL, website, signals); only its own Telegram trade /
    # transfer alerts are not sent, and it never counts as an independent buyer. Re-judged every
    # `bot_refresh_s`, so a wallet that slows down alerts again. Off: ALERTS_BOT_FILTER=off on the
    # tracker (kept out of config.yaml: older ui/web images reject unknown keys).
    bot_filter: bool = True
    bot_lookback_days: int = 7
    bot_min_txs: int = 100
    bot_fast_gap_s: float = 2.0
    bot_fast_share: float = 0.15
    # ... and almost none of its legs decode as a real BUY/SELL (transfer-only machines: launch
    # snipers paid by another address, volume loops). A fast wallet that really trades is kept.
    bot_max_trade_share: float = 0.05
    bot_refresh_s: float = 900.0
    # Airdrop spam: a token pushed into tracked wallets by someone else. A TRANSFER_IN is
    # "unsolicited" when the receiving wallet did not send the transaction. Once at least
    # `airdrop_min_wallets` tracked wallets got unsolicited transfers of one token within
    # `airdrop_window_h`, and the tracked wallets' real BUY/SELL legs of it are at most
    # `airdrop_max_trade_share` of those receipts, further unsolicited receipts of that token
    # are not sent to Telegram. They are still indexed (positions, website); buys, sells and
    # transfers the wallet itself sends still alert. Off: ALERTS_AIRDROP_FILTER=off (tracker).
    airdrop_filter: bool = True
    # Transfer bursts (agora_tracker/bursts.py): when one wallet sends the same token out
    # `burst_min` times within `burst_window_s`, one "split" summary replaces the individual
    # transfer alerts, and a final summary follows after `burst_quiet_s` without another one.
    # Still indexed. Off: ALERTS_TRANSFER_BURST=off (tracker).
    burst_filter: bool = True
    # Serial token launchers (agora_tracker/launchers.py): wallets that bought in the launch
    # second of `launcher_min` tokens within `launcher_lookback_days` (or whose buy minted the
    # token) get no alerts and never count as independent buyers. `launcher_tokens`: what to
    # do with OTHER wallets' alerts on tokens a launcher created: "mute" (default; those
    # tokens are dumped within minutes) or "warn" (alert with a warning line).
    # Off: ALERTS_LAUNCHER_FILTER=off (tracker).
    launcher_filter: bool = True
    launcher_min: int = 3
    launcher_lookback_days: float = 7.0
    launcher_window_s: float = 2.0
    launcher_tokens: str = "mute"
    burst_min: int = 4
    burst_window_s: float = 120.0
    burst_quiet_s: float = 90.0
    airdrop_min_wallets: int = 5
    airdrop_window_h: float = 24.0
    airdrop_max_trade_share: float = 0.1
    # Coordinated launch cohorts (agora_tracker/cohorts.py): wallets that keep entering new
    # tokens together within seconds. Their own alerts are not sent, they count as one operator
    # for independence, and alerts / pages / Consensus cards for tokens they traded carry a
    # warning (Consensus channel: skipped). Still indexed. Off: ALERTS_COHORT_FILTER=off.
    cohort_filter: bool = True
    cohort_lookback_days: int = 7
    cohort_window_s: float = 10.0
    cohort_min_burst: int = 5
    cohort_min_shared: int = 5
    cohort_min_overlap: float = 0.6
    cohort_min_overlap_busy: float = 0.3
    cohort_min_size: int = 5
    cohort_min_members: int = 3
    cohort_warn_min: int = 2         # cohort wallets on a token before an alert gets the warning
    cohort_refresh_s: float = 900.0
    # forward measurement of the strong signal (no orders are ever placed)
    paper_enabled: bool = True
    paper_slippage_pct: float = 10.0
    wrapped_native: str = "0xba876237b0f021a6c6d852d6c26e107997cc5e81"   # WHYPE (WETH9 of the DEX router)
    # read-only due diligence block in alerts
    dd_enabled: bool = True
    dd_budget_s: float = 6.0            # RPC time per token, hard cap
    dd_cache_s: float = 300.0
    dd_log_blocks: int = 18000          # ~1 h of Transfer logs at ~5 blocks/s, read in 5k chunks
    dd_block_time_s: float = 0.2        # for the "in the last N min" wording only
    dd_factories: list[str] = field(default_factory=list)   # DEX factories with getPool()
    # chain-level new pool watcher (venues Agora does not index)
    launch_watch: bool = True
    launch_watch_interval_s: float = 60.0
    launch_factories: list[str] = field(default_factory=list)  # empty = any PoolCreated
    launch_min_liquidity_hype: float = 300.0
    launch_delay_s: int = 120
    # alert when Agora reports a launchpad we have not seen before
    new_launchpad_alerts: bool = True
    # index Ascend launches from its own hook events (venue, pool, fee, pair, dev buy)
    ascend_index: bool = True
    ascend_interval_s: float = 60.0
    ascend_max_chunks: int = 2              # x 5,000 blocks per tick; backfill is gradual


@dataclass
class TradingConfig:
    """PAPER and optional C1 preview launcher. No live execution configuration switch."""
    paper_enabled: bool = False
    paper_order_path: str | None = None
    paper_rpc_url: str = 'https://rpc.agoradex.app'
    miniapp_url: str | None = None

    def __post_init__(self) -> None:
        from urllib.parse import urlsplit
        if not isinstance(self.paper_rpc_url, str) or urlsplit(self.paper_rpc_url).scheme != 'https':
            raise ValueError('paper_rpc_url must use HTTPS')
        if self.paper_order_path is not None and (not isinstance(self.paper_order_path, str) or not self.paper_order_path.strip()):
            raise ValueError('paper_order_path must be a local private file path')
        if self.miniapp_url is not None:
            if not isinstance(self.miniapp_url, str):
                raise ValueError('miniapp_url must be a clean HTTPS URL')
            url = urlsplit(self.miniapp_url)
            if url.scheme != 'https' or not url.hostname or url.username or url.password or url.query or url.fragment:
                raise ValueError('miniapp_url must be a clean HTTPS URL')
        if type(self.paper_enabled) is not bool:
            raise ValueError("trading.paper_enabled must be a boolean")


@dataclass
class PaperBookConfig:
    """PAPER copy-trading book run inside the tracker (paperbook.py). Simulated fills from
    Montra's public pool price only: no keys, no signing, no RPC, no router. Off unless
    `paper.enabled` or PAPER_BOOK=on (tracker env); PAPER_BOOK_NAME starts a new book."""
    enabled: bool = False
    book: str = "life-1"
    bankroll_usd: float = 100.0
    position_pct: float = 0.10          # of equity per entry
    min_position_usd: float = 5.0
    max_open: int = 5
    max_per_leader: int = 2             # one wallet made most of the signals on 11-28
    max_rank: int = 30                  # performance.py board: ELITE 1-10 and PRO 11-30
    min_leader_hype: float = 1.0        # a test-size buy is not a conviction signal
    max_signal_age_s: float = 120.0
    min_mcap_usd: float = 10_000.0
    min_token_age_s: float = 180.0
    max_fee_pips: int = 20_000          # 2% per swap (Montra tiers: 1/2/3/5/10%)
    max_chase: float = 0.15             # pool price above the leader's own fill
    stop_loss: float = 0.35
    take_profit: float = 1.0            # +100%: sell take_profit_fraction, trail the rest
    take_profit_fraction: float = 0.5
    trail: float = 0.30
    time_stop_h: float = 72.0
    cooldown_h: float = 24.0
    daily_loss_limit: float = 0.20      # of the day's starting equity: no new entries
    death_equity_usd: float = 50.0      # at or below: close everything, stop for good
    slippage: float = 0.005             # per side, on top of the pool fee
    gas_usd: float = 0.02               # per swap
    # Stops, take-profit, trail and the leader position check: one Montra call per open
    # position per poll, so at most 5 x 6 = 30 calls a minute (a 429 pauses them, bounded).
    poll_s: float = 10.0
    save_every_s: float = 60.0          # price marks alone are written at most this often
    quote_cache_s: float = 5.0
    life_days: float = 30.0             # renewal check: equity >= bankroll after this

    def __post_init__(self) -> None:
        if not (isinstance(self.book, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", self.book)):
            raise ValueError("paper.book: 1-32 lowercase letters, digits or dashes")
        for name in ("position_pct", "stop_loss", "take_profit_fraction", "trail",
                     "daily_loss_limit", "slippage", "max_chase"):
            v = getattr(self, name)
            if not (isinstance(v, (int, float)) and 0 <= v < 1):
                raise ValueError(f"paper.{name} must be in [0, 1)")
        if not (0 < self.death_equity_usd < self.bankroll_usd):
            raise ValueError("paper.death_equity_usd must be between 0 and the bankroll")
        if not (0 < self.min_position_usd <= self.bankroll_usd):
            raise ValueError("paper.min_position_usd must be between 0 and the bankroll")
        if (self.max_open < 1 or self.max_per_leader < 1 or self.max_rank < 1
                or not (0 < self.max_fee_pips <= 100_000)):
            raise ValueError("paper.max_open, max_rank and max_fee_pips (<= 10%) must be positive")
        num = (int, float)
        if not (isinstance(self.poll_s, num) and self.poll_s >= 1
                and isinstance(self.save_every_s, num) and 0 <= self.save_every_s <= 3600):
            raise ValueError("paper.poll_s must be at least 1 s and paper.save_every_s 0-3600 s")


@dataclass
class Config:
    chain: ChainConfig
    leaderboard: LeaderboardConfig
    alerts: AlertConfig
    telegram: TelegramConfig
    links: LinksConfig = field(default_factory=LinksConfig)
    market: MarketConfig = field(default_factory=MarketConfig)
    ui: UiConfig = field(default_factory=UiConfig)
    collector: CollectorConfig = field(default_factory=CollectorConfig)
    web: WebConfig = field(default_factory=WebConfig)
    intel: IntelConfig = field(default_factory=IntelConfig)
    tracking: TrackingConfig = field(default_factory=TrackingConfig)
    scoring: ScoringConfig = field(default_factory=ScoringConfig)
    trading: TradingConfig = field(default_factory=TradingConfig)
    paper: PaperBookConfig = field(default_factory=PaperBookConfig)
    db_path: str = "tracker.db"
    watchlist_file: str | None = None
    exclude_contracts: bool = True


def _norm_addr(a: str) -> str:
    a = a.strip().lower()
    if not (a.startswith("0x") and len(a) == 42):
        raise ValueError(f"bad address: {a!r}")
    int(a, 16)
    return a


def load_config(path: str | Path) -> Config:
    raw = yaml.safe_load(Path(path).read_text()) or {}
    base = Path(path).resolve().parent

    chain_raw = raw.get("chain") or {}
    if not chain_raw.get("rpc_urls"):
        raise ValueError("chain.rpc_urls is required")
    chain = ChainConfig(**chain_raw)
    if chain.wrapped_native:
        chain.wrapped_native = _norm_addr(chain.wrapped_native)

    lb = LeaderboardConfig(**(raw.get("leaderboard") or {}))
    alerts_raw = dict(raw.get("alerts") or {})
    if "pnl_change_usd" in alerts_raw:  # pre-0.3 key
        alerts_raw.setdefault("pnl_change", alerts_raw.pop("pnl_change_usd"))
    alerts = AlertConfig(**alerts_raw)
    alerts.ignore_tokens = [_norm_addr(t) for t in alerts.ignore_tokens]
    alerts.mute_tokens = [_norm_addr(t) for t in alerts.mute_tokens]
    # Also from the environment (comma/space separated), so the tracker alone can be given the
    # mute without editing the config.yaml that older containers sharing the bind mount parse.
    env_mute = [x for x in os.environ.get("ALERTS_TELEGRAM_MUTE_TOKENS", "").replace(",", " ").split()]
    alerts.telegram_mute_tokens = sorted({_norm_addr(t) for t in [*alerts.telegram_mute_tokens,
                                                                   *env_mute]})
    env_pads = os.environ.get("ALERTS_TELEGRAM_MUTE_LAUNCHPADS", "").replace(",", " ").split()
    alerts.telegram_mute_launchpads = sorted({str(x).strip().lower() for x in
                                              [*alerts.telegram_mute_launchpads, *env_pads]
                                              if str(x).strip()})

    tg_raw = raw.get("telegram") or {}
    tg = TelegramConfig(
        bot_token=os.environ.get(tg_raw.get("bot_token_env", "TG_BOT_TOKEN")),
        chat_id=os.environ.get(tg_raw.get("chat_id_env", "TG_CHAT_ID")),
        min_interval_s=tg_raw.get("min_interval_s", 1.1),
        timeout_s=tg_raw.get("timeout_s", 15.0),
        max_attempts=tg_raw.get("max_attempts", 12),
        reply_thread_days=max(0.0, float(tg_raw.get("reply_thread_days", 7.0))),
    )

    # PostgreSQL comes from DATABASE_URL. db_path only names a legacy SQLite file to import.
    db_path = raw.get("db_path", "tracker.db")
    if not os.path.isabs(db_path):
        db_path = str(base / db_path)
    wl = raw.get("watchlist_file")
    if wl and not os.path.isabs(wl):
        wl = str(base / wl)

    links_raw: dict[str, Any] = {k: v.rstrip("/") if isinstance(v, str) else v
                                 for k, v in (raw.get("links") or {}).items()}
    links = LinksConfig(**links_raw)
    market = MarketConfig(**(raw.get("market") or {}))
    ui = UiConfig(**{k: v for k, v in (raw.get("ui") or {}).items() if k != "admin_ids"})
    ui.admin_ids = _admin_ids(tg.chat_id, os.environ.get(ui.admin_ids_env, ""))
    collector = CollectorConfig(**(raw.get("collector") or {}))
    web = WebConfig(**(raw.get("web") or {}))
    env_hidden = os.environ.get("WEB_ACTIVITY_HIDDEN_TOKENS", "").replace(",", " ").split()
    web.activity_hidden_tokens = sorted({_norm_addr(t) for t in [*web.activity_hidden_tokens,
                                                                 *env_hidden]})
    intel = IntelConfig(**(raw.get("intel") or {}))
    if os.environ.get("ALERTS_BOT_FILTER", "").strip().lower() in ("off", "0", "false", "no"):
        intel.bot_filter = False
    if os.environ.get("ALERTS_AIRDROP_FILTER", "").strip().lower() in ("off", "0", "false", "no"):
        intel.airdrop_filter = False
    if os.environ.get("ALERTS_PERF_BADGES", "").strip().lower() in ("off", "0", "false", "no"):
        alerts.perf_badges = False
    if os.environ.get("ALERTS_THESIS", "").strip().lower() in ("off", "0", "false", "no"):
        alerts.thesis = False
    if os.environ.get("ALERTS_THESIS_WEB", "").strip().lower() in ("off", "0", "false", "no"):
        alerts.thesis_web = False
    if os.environ.get("ALERTS_SERIAL", "").strip().lower() in ("off", "0", "false", "no"):
        alerts.serial = False
    env_kinds = os.environ.get("ALERTS_KINDS", "").replace(",", " ").upper().split()
    alerts.alert_kinds = env_kinds or [str(k).upper() for k in alerts.alert_kinds]
    bad = sorted(set(alerts.alert_kinds) - set(ALERT_KINDS))
    if bad:
        raise ValueError(f"alerts.alert_kinds: unknown kind(s) {bad}; use {list(ALERT_KINDS)}")
    if os.environ.get("ALERTS_MAX_AGE_S", "").strip():
        alerts.max_alert_age_s = float(os.environ["ALERTS_MAX_AGE_S"])
    if os.environ.get("ALERTS_LAUNCHER_FILTER", "").strip().lower() in ("off", "0", "false", "no"):
        intel.launcher_filter = False
    if os.environ.get("ALERTS_LAUNCHER_TOKENS", "").strip().lower() in ("mute", "warn"):
        intel.launcher_tokens = os.environ["ALERTS_LAUNCHER_TOKENS"].strip().lower()
    if os.environ.get("ALERTS_TRANSFER_BURST", "").strip().lower() in ("off", "0", "false", "no"):
        intel.burst_filter = False
    if os.environ.get("ALERTS_COHORT_FILTER", "").strip().lower() in ("off", "0", "false", "no"):
        intel.cohort_filter = False
    tracking = TrackingConfig(**(raw.get("tracking") or {}))
    env_blocked = os.environ.get("TRACKING_BLOCKED_WALLETS", "").replace(",", " ").split()
    tracking.blocked_wallets = sorted({_norm_addr(a) for a in [*tracking.blocked_wallets,
                                                               *env_blocked]})
    env_muted = os.environ.get("TRACKING_MUTED_WALLETS", "").replace(",", " ").split()
    tracking.muted_wallets = sorted({_norm_addr(a) for a in [*tracking.muted_wallets, *env_muted]}
                                    - set(tracking.blocked_wallets))
    scoring = ScoringConfig(**(raw.get("scoring") or {}))
    intel.wrapped_native = _norm_addr(intel.wrapped_native)
    intel.dd_factories = [_norm_addr(a) for a in intel.dd_factories]
    intel.launch_factories = [_norm_addr(a) for a in intel.launch_factories]
    paper_raw = dict(raw.get("paper") or {})
    env_paper = os.environ.get("PAPER_BOOK", "").strip().lower()
    if env_paper in ("on", "1", "true", "yes"):
        paper_raw["enabled"] = True
    elif env_paper in ("off", "0", "false", "no"):
        paper_raw["enabled"] = False
    if os.environ.get("PAPER_BOOK_NAME", "").strip():
        paper_raw["book"] = os.environ["PAPER_BOOK_NAME"].strip().lower()
    paper = PaperBookConfig(**paper_raw)
    return Config(chain=chain, leaderboard=lb, alerts=alerts, telegram=tg, links=links,
                  market=market, ui=ui, collector=collector, web=web, intel=intel,
                  tracking=tracking, scoring=scoring,
                  trading=TradingConfig(**(raw.get("trading") or {})), paper=paper,
                  db_path=db_path,
                  watchlist_file=wl,
                  exclude_contracts=raw.get("exclude_contracts", True))


def _admin_ids(chat_id: str | None, extra: str) -> list[int]:
    """Authorized users: the alert chat (a private chat id is the user's id) plus extras.
    Group/channel ids (negative) are ignored here: authorization is per user."""
    out: list[int] = []
    for part in [chat_id or "", *extra.replace(";", ",").split(",")]:
        part = part.strip()
        if part.lstrip("-").isdigit() and int(part) > 0 and int(part) not in out:
            out.append(int(part))
    return out


def load_watchlist(path: str | None) -> dict[str, str]:
    """`0xaddr  optional label` per line; '#' comments."""
    out: dict[str, str] = {}
    if not path or not os.path.exists(path):
        return out
    for line in Path(path).read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split(None, 1)
        out[_norm_addr(parts[0])] = parts[1].strip() if len(parts) > 1 else ""
    return out
