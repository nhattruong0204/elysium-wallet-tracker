"""Market metrics for the dashboard: one JSON document describing the last N days on Elysium.

Runs on the VPS inside the tracker image, like scripts/card_report.py: the card-report workflow
uploads this file, runs it once in a throwaway container with the image's package and config,
and keeps what it prints. The database is opened in read-only transactions and the only network
calls are Agora's public token list (through the tracker's own market client). Nothing is
written, sent or signed. The JSON goes to stdout; diagnostics go to stderr.

    python market_metrics.py [--days 7] [--top 30] [--config /config/config.yaml]

Public output: the document is published on the public `reports` branch, so it carries token
contract addresses and aggregates only. `assert_public_safe` refuses to print any other address.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

log = logging.getLogger("market_metrics")
UTC = timezone.utc
SCHEMA_VERSION = 1
UNIVERSE_BY_VOLUME = 300        # Agora's top tokens by 7d volume ...
UNIVERSE_BY_MCAP = 200          # ... plus its top by market cap (the API sorts by "mcap")
MIN_MOVER_USD = 50_000          # gainers / losers floor: below this one wallet moves the price
SURVIVAL_LOW_USD = 10_000
SURVIVAL_HIGH_USD = 100_000
SPAM_HOLDERS = 20_000           # many holders, almost no volume: an airdrop list, not buyers
SPAM_MAX_VOL7_USD = 50_000
BOT_CHURN_TRADES = 5_000        # Agora caps trades24 at 5,000
BOT_CHURN_AVG_USD = 10.0        # ... and an average trade this small is a bot, not demand
ELEOS_FLOOR_USD = 5_000
_HEX40 = re.compile(r"0x[0-9a-fA-F]{40}")


# --- pure helpers (unit-tested without a database) -------------------------------------------

def day_range(start: date, end: date) -> list[str]:
    """Every UTC day from start to end inclusive, ISO formatted."""
    n = (end - start).days
    return [(start + timedelta(days=i)).isoformat() for i in range(max(0, n) + 1)]


def zero_fill(days: list[str], rows: dict[str, dict], zero: dict) -> list[dict]:
    """One row per day, in order; missing days get a copy of `zero`."""
    return [{"d": d, **(rows.get(d) or dict(zero))} for d in days]


def pct(now: float | None, then: float | None) -> float | None:
    if not now or not then or then <= 0 or not math.isfinite(now / then):
        return None
    return round((now / then - 1) * 100, 1)


def exclusion(t: dict) -> str | None:
    """Why a token's market figures can't be trusted for the rankings, or None.

    t: the row's market fields in USD (mcap, vol24, vol7, trades24, holders, launchpad)."""
    lp = (t.get("launchpad") or "").lower()
    mcap, vol24, vol7 = t.get("mcap") or 0, t.get("vol24") or 0, t.get("vol7") or 0
    trades24, holders = t.get("trades24") or 0, t.get("holders") or 0
    if lp == "eleos" and (mcap < ELEOS_FLOOR_USD or (vol24 == 0 and trades24 == 0)):
        return "Eleos token at the floor or not trading: its market cap is a stale mark"
    if vol24 == 0 and trades24 == 0:
        return "no trades in 24 h: the market cap is a stale mark"
    if holders > SPAM_HOLDERS and vol7 < SPAM_MAX_VOL7_USD:
        return "holder count far above trading activity (airdropped or spam holders)"
    if trades24 >= BOT_CHURN_TRADES and vol24 / max(trades24, 1) < BOT_CHURN_AVG_USD:
        return "trade count driven by tiny bot trades"
    return None


def assert_public_safe(doc: dict, allowed: set[str]) -> None:
    """Raise if the document holds any 0x… address that is not one of the listed tokens."""
    found = {m.lower() for m in _HEX40.findall(json.dumps(doc))}
    leaked = found - {a.lower() for a in allowed}
    if leaked:
        raise ValueError(f"refusing to print {len(leaked)} address(es) that are not listed tokens")


@dataclass
class Section:
    """Runs one part of the document; a failure is logged and noted instead of aborting."""
    notes: list[str]

    def __call__(self, name: str, fn: Callable[[], Any], default: Any) -> Any:
        t0 = time.monotonic()
        try:
            out = fn()
            log.info("%s: ok in %.1f s", name, time.monotonic() - t0)
            return out
        except Exception as e:  # noqa: BLE001 - one broken panel must not blank the page
            # the message helps debugging; addresses in it are shortened (the log is public)
            msg = _HEX40.sub(lambda m: m.group(0)[:6] + "…", str(e)).replace("\n", " ")[:160]
            log.warning("%s failed: %s: %s", name, type(e).__name__, msg)
            self.notes.append(f"{name} unavailable ({type(e).__name__})")
            return default


# --- market list -----------------------------------------------------------------------------

def universe(mk: Any) -> tuple[dict[str, Any], dict]:
    """address -> TokenInfo from Agora's 7d lists, and the list metadata (chain totals)."""
    pool: dict[str, Any] = {}
    meta: dict = {}
    for sort, n in (("volume", UNIVERSE_BY_VOLUME), ("mcap", UNIVERSE_BY_MCAP)):
        toks, m = mk.top_tokens(n, window="7d", sort=sort)
        log.info("universe: %d tokens by %s", len(toks), sort)
        meta = meta or m
        for t in toks:
            pool.setdefault(t.address, t)
    if not pool:
        raise RuntimeError("Agora token list unavailable")
    return pool, meta


def clean_text(s: str | None, limit: int) -> str:
    """API text with any embedded address shortened (names are attacker-controlled)."""
    return _HEX40.sub(lambda m: m.group(0)[:6] + "…" + m.group(0)[-4:], s or "")[:limit]


def market_fields(t: Any, hype: float) -> dict:
    usd = lambda v: round(v * hype) if v is not None else None  # noqa: E731
    return {"address": t.address.lower(), "symbol": clean_text(t.symbol, 24) or "?", "name": clean_text(t.name, 48),
            "launchpad": (t.launchpad or "other").lower(),
            "age_d": round((time.time() - t.created_at) / 86400, 1) if t.created_at else None,
            "mcap": usd(t.mcap_hype), "vol24": usd(t.vol_24h_hype), "vol7": usd(t.vol_7d_hype),
            "ch24": round(t.change_24h * 100, 1) if t.change_24h is not None else None,
            "ch7_api": round(t.change_7d * 100, 1) if t.change_7d is not None else None,
            "holders": t.holders, "trades24": t.trades_24h}


def chain_block(meta: dict, hype: float) -> dict:
    totals = (meta or {}).get("totals") or {}
    pads = totals.get("padVolume24h") or {}
    by_pad = sorted(((k, round(float(v or 0) * hype)) for k, v in pads.items()), key=lambda kv: -kv[1])
    return {"volume24h_usd": round(float(totals.get("volume24h") or 0) * hype),
            "volume24h_by_launchpad": [{"launchpad": k, "usd": v} for k, v in by_pad if v > 0],
            "tokens_total": totals.get("tokens"),
            "tokens_by_launchpad": totals.get("launchpads") or {}}


# --- database --------------------------------------------------------------------------------

class Db:
    """Read-only queries. `q(sql, **params)` returns rows."""

    def __init__(self, q: Callable[..., list], days: int):
        self.q, self.days = q, days
        self.since = f"{days} days"

    def hype_hourly(self) -> list[dict]:
        rows = self.q("""SELECT date_trunc('hour', observed_at), (array_agg(hype_usd::float ORDER BY observed_at DESC))[1]
                         FROM hype_usd_rates WHERE observed_at > now() - CAST(:span AS interval) GROUP BY 1 ORDER BY 1""", span=self.since)
        return [{"t": r[0].astimezone(UTC).strftime("%Y-%m-%dT%H:00Z"), "usd": round(r[1], 3)} for r in rows]

    def tracked_daily(self) -> dict[str, dict]:
        rows = self.q("""SELECT date_trunc('day', block_time)::date,
                           count(*) FILTER (WHERE kind='BUY'), count(*) FILTER (WHERE kind='SELL'),
                           coalesce(sum(hype_wei) FILTER (WHERE kind='BUY'),0)::float/1e18,
                           coalesce(sum(hype_wei) FILTER (WHERE kind='SELL'),0)::float/1e18,
                           count(DISTINCT wallet), count(DISTINCT token)
                         FROM trades WHERE block_time >= date_trunc('day', now() - CAST(:span AS interval))
                         GROUP BY 1""", span=self.since)
        return {r[0].isoformat(): {"buys": r[1], "sells": r[2], "buy_hype": round(r[3]), "sell_hype": round(r[4]),
                                   "wallets": r[5], "tokens": r[6]} for r in rows}

    def launches_daily(self) -> list[dict]:
        rows = self.q("""SELECT date_trunc('day', launched_at)::date, lower(coalesce(launchpad,'other')), count(*)
                         FROM token_profiles WHERE launched_at >= date_trunc('day', now() - CAST(:span AS interval))
                         GROUP BY 1,2""", span=self.since)
        return [{"d": r[0].isoformat(), "launchpad": r[1], "n": r[2]} for r in rows]

    def cards_daily(self) -> dict[str, dict]:
        rows = self.q("""SELECT date_trunc('day', sent_at)::date, coalesce(payload->>'type','text'), count(*),
                           count(DISTINCT payload->>'token')
                         FROM notification_outbox WHERE status='sent' AND sent_at >= date_trunc('day', now() - CAST(:span AS interval))
                         GROUP BY 1,2""", span=self.since)
        out: dict[str, dict] = {}
        for d, kind, n, toks in rows:
            row = out.setdefault(d.isoformat(), {"cards": 0, "trade": 0, "paper": 0, "other": 0, "tokens": 0})
            row["cards"] += n
            row[kind if kind in ("trade", "paper") else "other"] += n
            row["tokens"] += toks or 0       # per type; a token with two kinds counts twice (upper bound)
        return out

    def survival(self, hype: float) -> dict:
        r = self.q("""WITH l AS (SELECT address FROM token_profiles WHERE launched_at > now() - CAST(:span AS interval)),
                        s AS (SELECT DISTINCT ON (token) token, mcap_hype::float m,
                                     max(mcap_hype::float) OVER (PARTITION BY token) pk
                              FROM token_market_snapshots WHERE token IN (SELECT address FROM l)
                              ORDER BY token, captured_at DESC)
                      SELECT (SELECT count(*) FROM l), count(*),
                             count(*) FILTER (WHERE m*:h < :lo),
                             count(*) FILTER (WHERE m*:h >= :lo AND m*:h <= :hi),
                             count(*) FILTER (WHERE m*:h > :hi),
                             count(*) FILTER (WHERE pk*:h > :hi),
                             count(*) FILTER (WHERE pk > 0 AND m < pk*0.2)
                      FROM s""", span=self.since, h=hype, lo=SURVIVAL_LOW_USD, hi=SURVIVAL_HIGH_USD)[0]
        return {"launched": r[0], "observed": r[1], "now_lt_10k": r[2], "now_10k_100k": r[3], "now_gt_100k": r[4],
                "peaked_gt_100k": r[5], "down_80_from_peak": r[6]}

    def token_history(self, token: str) -> dict:
        """Daily last market cap (HYPE) in the window, preferring Montra's own figures when it has them
        (Agora's are in MONTRA units for MONTRA-quoted pools), plus the window's first/high/low."""
        src = self.q("""SELECT CASE WHEN bool_or(source='montra') THEN 'montra' ELSE min(source) END
                        FROM token_market_snapshots WHERE token=:a AND captured_at > now() - CAST(:span AS interval)""",
                     a=token, span=self.since)[0][0]
        if not src:
            return {"daily": [], "first": None, "hi": None, "lo": None}
        rows = self.q("""SELECT date_trunc('day', captured_at)::date, (array_agg(mcap_hype::float ORDER BY captured_at DESC))[1],
                                max(mcap_hype)::float, min(mcap_hype)::float, (array_agg(mcap_hype::float ORDER BY captured_at ASC))[1]
                         FROM token_market_snapshots WHERE token=:a AND source=:src AND mcap_hype > 0
                           AND captured_at > now() - CAST(:span AS interval) GROUP BY 1 ORDER BY 1""", a=token, src=src, span=self.since)
        if not rows:
            return {"daily": [], "first": None, "hi": None, "lo": None}
        return {"daily": [(r[0].isoformat(), r[1]) for r in rows], "first": rows[0][4],
                "hi": max(r[2] for r in rows), "lo": min(r[3] for r in rows)}

    def tracked_flow(self, token: str) -> dict:
        r = self.q("""SELECT count(DISTINCT wallet) FILTER (WHERE kind='BUY'), count(DISTINCT wallet) FILTER (WHERE kind='SELL'),
                             coalesce(sum(hype_wei) FILTER (WHERE kind='BUY'),0)::float/1e18,
                             coalesce(sum(hype_wei) FILTER (WHERE kind='SELL'),0)::float/1e18
                      FROM trades WHERE token=:a AND block_time > now() - CAST(:span AS interval)""", a=token, span=self.since)[0]
        hold = self.q("SELECT count(*) FROM wallet_positions WHERE token=:a AND qty > 0", a=token)[0][0]
        cards = self.q("""SELECT count(*) FROM notification_outbox WHERE status='sent' AND payload->>'token'=:a
                          AND sent_at > now() - CAST(:span AS interval)""", a=token, span=self.since)[0][0]
        return {"buyers": r[0], "sellers": r[1], "net_hype": round(r[2] - r[3]), "holding": hold, "cards": cards}


def enrich(row: dict, db: Db, hype: float, days: int) -> dict:
    """Adds the window history, the change we trust, and tracked flow to one market row."""
    h = db.token_history(row["address"])
    young = row["age_d"] is not None and row["age_d"] < days
    if young:
        row["ch7"], row["ch7_basis"] = row["ch7_api"], "since launch"
    else:
        row["ch7"] = pct(row["mcap"], (h["first"] or 0) * hype) if h["first"] else row["ch7_api"]
        row["ch7_basis"] = "snapshots" if h["first"] else "agora"
    row["spark"] = [round(v * hype) for _, v in h["daily"]]
    row["peak"] = round(h["hi"] * hype) if h["hi"] else None
    row["from_peak"] = pct(row["mcap"], row["peak"])
    row["tracked"] = db.tracked_flow(row["address"])
    row["young"] = young
    return row


# --- assembly --------------------------------------------------------------------------------

def collect(cfg: Any, mk: Any, q: Callable[..., list], *, days: int, top: int,
            now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    notes: list[str] = []
    sec = Section(notes)
    db = Db(q, days)
    hype = mk.hype_usd()
    if not hype:
        raise RuntimeError("HYPE/USD rate unavailable")
    days_list = day_range((now - timedelta(days=days)).date(), now.date())

    pool, meta = sec("universe", lambda: universe(mk), ({}, {}))
    rows = [market_fields(t, hype) for t in pool.values() if t.mcap_hype]
    excluded, ranked = [], []
    for r in sorted(rows, key=lambda r: -(r["mcap"] or 0)):
        why = exclusion(r)
        (excluded if why else ranked).append({**r, "excluded": why} if why else r)
    top_rows = ranked[:top]
    movers = [r for r in ranked if (r["mcap"] or 0) >= MIN_MOVER_USD]
    detail = {r["address"]: r for r in top_rows}
    for r in movers[:80]:                       # enough to find the week's established movers
        detail.setdefault(r["address"], r)
    for r in list(detail.values()):
        sec(f"token {r['symbol']}", lambda r=r: enrich(r, db, hype, days), None)

    established = [r for r in detail.values() if not r.get("young") and r.get("ch7") is not None
                   and (r["mcap"] or 0) >= MIN_MOVER_USD]
    gainers = sorted(established, key=lambda r: -r["ch7"])[:10]
    losers = sorted(established, key=lambda r: r["ch7"])[:10]
    new = sorted((r for r in detail.values() if r.get("young")), key=lambda r: -(r["mcap"] or 0))[:12]

    hourly = sec("hype", db.hype_hourly, [])
    tracked = sec("tracked flow", db.tracked_daily, {})
    zero_t = {"buys": 0, "sells": 0, "buy_hype": 0, "sell_hype": 0, "wallets": 0, "tokens": 0}
    doc = {
        "schema": SCHEMA_VERSION,
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window_days": days,
        "hype_usd": round(hype, 4),
        "hype": {"hourly": hourly,
                 "change_pct": pct(hourly[-1]["usd"], hourly[0]["usd"]) if len(hourly) > 1 else None},
        "chain": sec("chain", lambda: chain_block(meta, hype), {}),
        "tracked_daily": zero_fill(days_list, tracked, zero_t),
        "launches_daily": sec("launches", db.launches_daily, []),
        "cards_daily": zero_fill(days_list, sec("cards", db.cards_daily, {}),
                                 {"cards": 0, "trade": 0, "paper": 0, "other": 0, "tokens": 0}),
        "survival": sec("survival", lambda: db.survival(hype), {}),
        "top": [detail[r["address"]] for r in top_rows],
        "gainers": [r["address"] for r in gainers],
        "losers": [r["address"] for r in losers],
        "new": [r["address"] for r in new],
        "tokens": {a: r for a, r in detail.items() if a not in {x["address"] for x in top_rows}},
        "excluded": [{k: r[k] for k in ("address", "symbol", "launchpad", "mcap", "excluded")}
                     for r in excluded if (r["mcap"] or 0) >= MIN_MOVER_USD][:40],
        "universe_size": len(rows),
        "notes": notes,
    }
    allowed = {r["address"] for r in rows}
    assert_public_safe(doc, allowed)
    return doc


def make_query(conn: Any, text: Callable[[str], Any]) -> Callable[..., list]:
    """q(sql, **params) -> rows. The SQL is positional-only, so any bind name is allowed."""
    def q(sql: str, /, **params: Any) -> list:
        return conn.execute(text(sql), params).all()
    return q


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--top", type=int, default=30)
    ap.add_argument("--config", default="/config/config.yaml")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    if not 1 <= args.days <= 30 or not 5 <= args.top <= 60:
        ap.error("--days must be 1-30 and --top 5-60")

    import sqlalchemy as sa

    from agora_tracker.config import load_config
    from agora_tracker.dburl import resolve_database_url
    from agora_tracker.market import AgoraMarket

    cfg = load_config(args.config)
    mk = AgoraMarket(cfg.market)
    eng = sa.create_engine(resolve_database_url(),
                           connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=60000"})
    with eng.connect() as c:
        doc = collect(cfg, mk, make_query(c, sa.text), days=args.days, top=args.top)
    json.dump(doc, sys.stdout, separators=(",", ":"))
    sys.stdout.write("\n")
    log.info("metrics: %d top tokens, %d notes", len(doc["top"]), len(doc["notes"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
