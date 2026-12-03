"""Card recap: every token that got a Telegram card in the last few hours, as one markdown table.

Runs on the VPS inside the tracker image. .github/workflows/card-report.yml uploads this file
every 4 hours, runs it with the image's own package and config, and commits the markdown it
prints to the `reports` branch. The database is opened in read-only transactions; nothing is
written, sent or signed. Only the markdown goes to stdout; diagnostics go to stderr.

    python card_report.py [--hours 4] [--until 2026-12-01T08:00:00Z | --until boundary]

`--until boundary` (the default) ends the window at the last 4-hour mark in UTC (00, 04, 08 ...),
so scheduled windows join up even when GitHub starts the job late.
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import sqlalchemy as sa

log = logging.getLogger("card_report")
UTC = timezone.utc
LOCAL = timezone(timedelta(hours=7), "UTC+7")      # the owner's time zone (Bangkok)
STALE_S = 30 * 60                                   # a "now" snapshot older than this is marked
NEAR_S = 20 * 60                                    # card-time snapshot search radius
MONTRA = "https://montramarkets.xyz/token/{}"
JSON_MARK = "<!-- card-report-json -->"        # after the markdown: one line of JSON for the analyst
ALIAS = (0x1111 << 144) + 0x1111               # bridge address alias (funder = creator + ALIAS)
CARD_BUDGET_S = 90.0
WATCH_MAX = 120         # analyst picks still being scored (72 h at up to ~5 per window is ~90)                           # Montra card reads per run


@dataclass
class Row:
    token: str
    symbol: str = "?"
    launchpad: str | None = None
    launched_at: datetime | None = None
    first_at: datetime | None = None
    first_label: str = ""
    cards: Counter = field(default_factory=Counter)
    mc_card_usd: float | None = None
    ath_usd: float | None = None
    now_usd: float | None = None
    now_age_s: float | None = None
    holding: int = 0
    bought: int = 0
    timeline: list = field(default_factory=list)     # card events for the analyst (JSON only)


TIMELINE_MAX = 40
_HEX40 = re.compile(r"0x[0-9a-fA-F]{40}")


def _round2(x: float) -> float:
    """Two significant figures: enough to read size, too coarse to match one transaction."""
    if not x:
        return 0.0
    from math import floor, log10
    return round(x, 1 - int(floor(log10(abs(x)))))


def card_event(when: datetime, lab: str, p: dict[str, Any], alias: dict[str, str]) -> dict[str, Any]:
    """One card, as the analyst sees it. The wallet becomes a per-window alias (w1, w2 ...),
    the time is rounded to 5 minutes and the HYPE size to 2 significant figures, so the JSON
    on the public branch cannot be matched back to a tracked wallet's transaction."""
    ev: dict[str, Any] = {"t": (when - timedelta(minutes=when.minute % 5, seconds=when.second,
                                                 microseconds=when.microsecond)
                                ).astimezone(LOCAL).strftime("%H:%M"), "card": lab}
    w = str(p.get("wallet") or "").lower()
    if w:
        ev["w"] = alias.setdefault(w, f"w{len(alias) + 1}")
    try:
        if p.get("hype_wei"):
            ev["hype"] = _round2(int(p["hype_wei"]) / 1e18)
    except (TypeError, ValueError):
        pass
    rank = p.get("rank")
    if isinstance(rank, int):
        ev["rank"] = "top10" if rank <= 10 else "top30" if rank <= 30 else "top100" if rank <= 100 else "ranked"
    perf = p.get("perf") if isinstance(p.get("perf"), dict) else {}
    try:
        if perf.get("closes"):                    # 30-day record of the wallet
            ev["win_rate_30d"] = round(int(perf.get("wins") or 0) / int(perf["closes"]), 2)
            ev["closes_30d"] = int(perf["closes"])
        if perf.get("rank"):
            ev["perf_rank"] = f"{int(perf['rank'])}/{int(perf.get('of') or 0)}"
    except (TypeError, ValueError, ZeroDivisionError):
        pass
    for k in ("is_new", "strong", "independent"):
        if k in p and isinstance(p[k], (bool, int)):
            ev[k] = p[k]
    notes = [_HEX40.sub("0x…", str(n))[:90] for n in (p.get("notes") or [])[:3] if n]
    if notes:
        ev["notes"] = notes
    return ev


def card_label(p: dict[str, Any]) -> str:
    """BUY, SELL, CLUSTER, PAPER OPEN ... for one card payload."""
    ty = str(p.get("type") or "card")
    if ty == "trade":
        return str(p.get("kind") or "TRADE").upper()
    if ty == "paper":
        return ("PAPER " + str(p.get("kind") or "")).strip().upper()
    if ty == "cluster":
        return "STRONG CLUSTER" if p.get("strong") else "CLUSTER"
    return ty.upper()


def fill_price_hype(p: dict[str, Any]) -> float | None:
    """HYPE per whole token from a trade card's own fill, when it carries one."""
    try:
        q, hw = int(p.get("qty") or 0), int(p.get("hype_wei") or 0)
        dec = int(p.get("decimals") if p.get("decimals") is not None else 18)
    except (TypeError, ValueError):
        return None
    if q <= 0 or hw <= 0:
        return None
    return (hw / 10**18) / (q / 10**dec)


def window_end(until: str | None, now: datetime) -> datetime:
    if until in (None, "", "boundary"):
        return now.replace(minute=0, second=0, microsecond=0, hour=now.hour - now.hour % 4)
    if until == "now":
        return now
    return datetime.fromisoformat(until.replace("Z", "+00:00")).astimezone(UTC)


def tracked_wallets(c: sa.Connection, chain_id: int, blocked: set[str]) -> set[str]:
    rows = c.execute(sa.text(
        "SELECT address FROM wallet_enrollment WHERE chain_id = :c AND status = 'active' "
        "UNION SELECT address FROM wallet_watchlist WHERE chain_id = :c AND removed_at IS NULL "
        "AND status = 'active'"), {"c": chain_id})
    return {r[0] for r in rows} - blocked


def collect(c: sa.Connection, chain_id: int, since: datetime, until: datetime,
            tracked: set[str], watch: tuple[str, ...] = ()) -> list[Row]:
    """One Row per token that got at least one delivered card in [since, until), plus a
    card-less Row for each `watch` token (the analyst's open picks, scored in the JSON only)."""
    rows: dict[str, Row] = {}
    firsts: dict[str, dict[str, Any]] = {}
    alias: dict[str, str] = {}          # wallet -> w1, w2 ... (this window only)
    for when, p in c.execute(sa.text(
            "SELECT coalesce(sent_at, created_at), payload FROM notification_outbox "
            "WHERE status = 'sent' AND coalesce(last_error, '') NOT LIKE 'suppressed%' "
            "AND coalesce(sent_at, created_at) >= :s AND coalesce(sent_at, created_at) < :u "
            "AND payload ? 'token' ORDER BY coalesce(sent_at, created_at), id"),
            {"s": since, "u": until}):
        tok = str(p.get("token") or "").lower()
        if not tok.startswith("0x"):
            continue
        r = rows.setdefault(tok, Row(token=tok))
        lab = card_label(p)
        r.cards[lab] += 1
        if len(r.timeline) < TIMELINE_MAX:
            r.timeline.append(card_event(when, lab, p, alias))
        if p.get("symbol"):
            r.symbol = str(p["symbol"])
        if r.first_at is None:
            r.first_at, r.first_label = when, lab
            firsts[tok] = p
    for w in watch:
        rows.setdefault(w.lower(), Row(token=w.lower()))
    if not rows:
        return []
    toks = list(rows)
    q = lambda sql, **kw: c.execute(sa.text(sql), {"c": chain_id, "a": toks, **kw})  # noqa: E731
    for a, sym, pad, launched in q(
            "SELECT address, symbol, launchpad, launched_at FROM token_profiles "
            "WHERE chain_id = :c AND address = ANY(:a)"):
        r = rows[a]
        r.launchpad, r.launched_at = pad, launched
        if r.symbol == "?" and sym:
            r.symbol = sym
    rate_now = q("SELECT hype_usd::float FROM hype_usd_rates ORDER BY observed_at DESC LIMIT 1").scalar()
    # MONTRA-quoted pools: Agora's snapshots carry the market cap in MONTRA, not HYPE (seen on
    # SENDU and MONTRA itself, 2026-11-28), so a token with Montra snapshots uses only those.
    ms = [r[0] for r in q("SELECT DISTINCT token FROM token_market_snapshots WHERE chain_id = :c "
                          "AND token = ANY(:a) AND source = 'montra'")]
    src = "AND (source = 'montra' OR NOT (token = ANY(:ms)))"

    def rate_at(t: datetime) -> float | None:
        v = q("SELECT hype_usd::float FROM hype_usd_rates WHERE observed_at <= :t "
              "ORDER BY observed_at DESC LIMIT 1", t=t).scalar()
        return v if v is not None else rate_now

    # latest snapshot (now), and the supply ratio mcap / price from it
    for tok, m, p, at in q(
            "SELECT DISTINCT ON (token) token, mcap_hype::float, price_hype::float, captured_at "
            "FROM token_market_snapshots WHERE chain_id = :c AND token = ANY(:a) "
            f"AND mcap_hype > 0 {src} ORDER BY token, captured_at DESC", ms=ms):
        r = rows[tok]
        if rate_now:
            r.now_usd = m * rate_now
        r.now_age_s = (until - at).total_seconds() if at <= until else 0.0
        fp = fill_price_hype(firsts.get(tok, {}))
        if fp and p:
            mc = fp * m / p
            rt = rate_at(r.first_at) if r.first_at else rate_now
            if rt:
                r.mc_card_usd = mc * rt
    # robust all-time high: the best level held for three snapshots in a row (about 30 min),
    # valued at the HYPE rate of its time. One or two bad prints cannot make it.
    for tok, m, at in q(
            "SELECT DISTINCT ON (token) token, held, captured_at FROM ("
            " SELECT token, captured_at, least(mcap_hype, lag(mcap_hype) OVER w, lead(mcap_hype) OVER w)::float held"
            " FROM token_market_snapshots WHERE chain_id = :c AND token = ANY(:a) AND mcap_hype > 0"
            f" {src} WINDOW w AS (PARTITION BY token ORDER BY captured_at)) x "
            "WHERE held IS NOT NULL ORDER BY token, held DESC", ms=ms):
        rt = rate_at(at)
        if rt:
            rows[tok].ath_usd = m * rt
    for r in rows.values():                 # the high is at least where it trades now
        if r.now_usd is not None and (r.ath_usd is None or r.ath_usd < r.now_usd):
            r.ath_usd = r.now_usd
    # market cap at the first card when it was not a fill (sells carry one too; clusters do not)
    for r in rows.values():
        if r.mc_card_usd is None and r.first_at is not None:
            s = q("SELECT mcap_hype::float, captured_at FROM token_market_snapshots "
                  "WHERE chain_id = :c AND token = :t AND mcap_hype > 0 "
                  "AND (source = 'montra' OR NOT (:t = ANY(:ms))) AND captured_at BETWEEN :f - make_interval(secs => :n) AND :f + make_interval(secs => :n) "
                  "ORDER BY abs(extract(epoch FROM captured_at - :f)) LIMIT 1",
                  t=r.token, f=r.first_at, n=NEAR_S, ms=ms).first()
            rt = rate_at(r.first_at)
            if s and rt:
                r.mc_card_usd = s[0] * rt
    # tracked wallets: still holding, out of those that ever bought or held it
    tl = sorted(tracked)
    held: dict[str, set[str]] = {}
    seen: dict[str, set[str]] = {}
    for tok, w in q("SELECT token, wallet FROM wallet_positions WHERE chain_id = :c "
                    "AND token = ANY(:a) AND qty > 0 AND wallet = ANY(:w)", w=tl):
        held.setdefault(tok, set()).add(w)
    for tok, w in q("SELECT DISTINCT token, wallet FROM trades WHERE chain_id = :c "
                    "AND token = ANY(:a) AND kind = 'BUY' AND wallet = ANY(:w)", w=tl):
        seen.setdefault(tok, set()).add(w)
    for tok, r in rows.items():
        r.holding = len(held.get(tok, ()))
        r.bought = len(held.get(tok, set()) | seen.get(tok, set()))
    return list(rows.values())


# ---------------------------------------------------------------- analyst sidecar (JSON)
def extras(c: sa.Connection, chain_id: int, since: datetime, until: datetime,
           tracked: set[str], rows: list[Row]) -> dict[str, dict[str, Any]]:
    """Per-token facts for the 4-hourly analysis: tracked flows in the window, tracked buyers in
    the token's first hour (the strongest outcome signal in the 2026-12-01 study), market cap
    at the window's start, and the serial-launcher record."""
    toks = [r.token for r in rows]
    out: dict[str, dict[str, Any]] = {t: {} for t in toks}
    if not toks:
        return out
    tl = sorted(tracked)
    q = lambda sql, **kw: c.execute(sa.text(sql), {"c": chain_id, "a": toks, "w": tl, **kw})  # noqa: E731
    for tok, kind, n, hype in q(
            "SELECT token, kind, count(DISTINCT wallet), coalesce(sum(hype_wei), 0)::float / 1e18 "
            "FROM trades WHERE chain_id = :c AND token = ANY(:a) AND wallet = ANY(:w) "
            "AND kind IN ('BUY', 'SELL') AND block_time >= :s AND block_time < :u GROUP BY token, kind",
            s=since, u=until):
        k = "buy" if kind == "BUY" else "sell"
        out[tok][f"tracked_{k}ers_window"] = n
        out[tok][f"tracked_{k}_hype_window"] = round(hype, 2)
    for tok, n in q(
            "SELECT t.token, count(DISTINCT t.wallet) FROM trades t JOIN token_profiles p "
            "ON p.chain_id = t.chain_id AND p.address = t.token WHERE t.chain_id = :c AND t.token = ANY(:a) "
            "AND t.wallet = ANY(:w) AND t.kind = 'BUY' AND p.launched_at IS NOT NULL "
            "AND t.block_time < p.launched_at + interval '1 hour' GROUP BY t.token"):
        out[tok]["tracked_buyers_first_hour"] = n
    ms = [r[0] for r in q("SELECT DISTINCT token FROM token_market_snapshots WHERE chain_id = :c "
                          "AND token = ANY(:a) AND source = 'montra'")]
    rate = q("SELECT hype_usd::float FROM hype_usd_rates WHERE observed_at <= :s "
             "ORDER BY observed_at DESC LIMIT 1", s=since).scalar()
    for tok, m in q(
            "SELECT DISTINCT ON (token) token, mcap_hype::float FROM token_market_snapshots "
            "WHERE chain_id = :c AND token = ANY(:a) AND mcap_hype > 0 "
            "AND (source = 'montra' OR NOT (token = ANY(:ms))) "
            "AND captured_at BETWEEN :s - interval '30 minutes' AND :s ORDER BY token, captured_at DESC",
            s=since, ms=ms):
        if rate:
            out[tok]["mc_window_start_usd"] = round(m * rate)
    recs = {k[len("launchfund:"):]: v for k, v in q(
        "SELECT key, value FROM service_state WHERE key = ANY(:k)", k=["launchfund:" + t for t in toks])}
    funders = sorted({v.get("funder") for v in recs.values() if isinstance(v, dict) and v.get("funder")})
    creators = sorted({v.get("creator") for v in recs.values() if isinstance(v, dict) and v.get("creator")})
    fn = dict(q("SELECT value->>'funder', count(*) FROM service_state WHERE key LIKE 'launchfund:%' "
                "AND value->>'kind' = 'transfer' AND coalesce((value->>'service')::boolean, false) = false "
                "AND value->>'funder' = ANY(:f) GROUP BY 1", f=funders).all()) if funders else {}
    cn = dict(q("SELECT value->>'creator', count(*) FROM service_state WHERE key LIKE 'launchfund:%' "
                "AND value->>'creator' = ANY(:f) GROUP BY 1", f=creators).all()) if creators else {}
    for tok, v in recs.items():
        if not isinstance(v, dict):
            continue
        f, cr = v.get("funder"), v.get("creator")
        alias = bool(f and cr and int(f, 16) - int(cr, 16) == ALIAS)
        delay = ((v["launched_at"] - v["funded_at"]) / 60
                 if v.get("launched_at") and v.get("funded_at") else None)
        out[tok]["launch_funding"] = {
            "kind": v.get("kind"), "funder": f, "creator": cr, "service_funder": bool(v.get("service")),
            "self_bridged": alias, "funded_min_before_launch": round(delay) if delay is not None else None,
            "funder_launches": 0 if (alias or v.get("service") or not f) else fn.get(f, 0),
            "creator_launches": cn.get(cr, 0) if cr else 0}
    return out


def montra_facts(cfg: Any, rows: list[Row], budget_s: float = CARD_BUDGET_S) -> dict[str, dict[str, Any]]:
    """Launch setup from Montra's token card (fees, fee recipient, anti-snipe, graduation,
    links). Montra tokens only, within a time budget; a failure just leaves the facts out."""
    out: dict[str, dict[str, Any]] = {}
    try:
        from agora_tracker.market import AgoraMarket
        montra = AgoraMarket(cfg.market).montra
    except Exception:  # noqa: BLE001
        log.warning("card report: no Montra client", exc_info=True)
        return out
    if montra is None:
        return out
    t0 = time.monotonic()
    for r in rows:
        if (r.launchpad or "").lower() != "montra":
            continue
        if time.monotonic() - t0 > budget_s:
            log.info("card report: Montra budget spent after %d cards", len(out))
            break
        try:
            card = montra.card(r.token)
        except Exception:  # noqa: BLE001
            card = None
        if not card:
            continue
        pool, meta = card.get("pool") or {}, card.get("metadata") or {}
        pips = pool.get("totalFeePips") or card.get("totalFeePips")
        out[r.token] = {
            "fee_pct": float(pips) / 10_000 if pips else None,
            "fee_recipient": str(card.get("recipientKind") or "").lower() or None,
            "anti_snipe": bool(pool.get("earlyBuyFeeStartPips")),
            "graduation": (card.get("graduation") or {}).get("stage"),
            "holders": card.get("holders"),
            "website": bool(str(meta.get("website") or "").strip()),
            "x": bool(str(meta.get("twitter") or "").strip()),
            "telegram": bool(str(meta.get("telegram") or "").strip()),
            "description": str(card.get("description") or meta.get("description") or "")[:240]}
        time.sleep(0.15)
    return out


def paper_state(c: sa.Connection, cfg: Any, since: datetime, until: datetime) -> dict[str, Any] | None:
    """The simulated paper book: its rules, open positions and trades closed in the window."""
    import dataclasses
    book_cfg = getattr(cfg, "paper", None)
    if book_cfg is None:
        return None
    raw = c.execute(sa.text("SELECT value FROM service_state WHERE key = :k"),
                    {"k": f"paper:{book_cfg.book}"}).scalar()
    try:
        book = json.loads(raw["v"]) if isinstance(raw, dict) and "v" in raw else (raw or None)
    except (TypeError, ValueError):
        book = None
    rules = {k: v for k, v in dataclasses.asdict(book_cfg).items()
             if not isinstance(v, (dict, list))} if dataclasses.is_dataclass(book_cfg) else {}
    if not isinstance(book, dict):
        return {"enabled": getattr(book_cfg, "enabled", False), "rules": rules, "book": None}
    s, u = since.timestamp(), until.timestamp()
    keep = ("id", "token", "symbol", "rank", "tier", "opened_at", "entry_px", "last_px", "peak_px",
            "cost", "cost_open", "realized", "tp_done", "mcap_usd", "warning")
    return {"enabled": getattr(book_cfg, "enabled", False), "rules": rules,
            "bankroll": book.get("bankroll"), "cash": book.get("cash"), "stats": book.get("stats"),
            "open": [{k: p.get(k) for k in keep} for p in (book.get("open") or {}).values()],
            # no leader wallet: the reports branch is public and the tracked list is not
            "closed_in_window": [{k: v for k, v in x.items() if k not in ("leader", "label")}
                                 for x in (book.get("closed") or [])
                                 if isinstance(x, dict) and s <= float(x.get("closed_at") or 0) < u],
            "opened_in_window": sum(1 for p in (book.get("open") or {}).values()
                                    if s <= float(p.get("opened_at") or 0) < u)}


def to_json(rows: list[Row], since: datetime, until: datetime, ext: dict[str, dict[str, Any]],
            mf: dict[str, dict[str, Any]], paper: dict[str, Any] | None) -> str:
    iso = lambda d: d.astimezone(UTC).isoformat() if d else None  # noqa: E731
    toks, watch = [], []
    for r in sorted(rows, key=lambda r: (r.now_usd is None, -(r.now_usd or 0))):
        dd = (1 - r.now_usd / r.ath_usd) if (r.now_usd and r.ath_usd) else None
        (toks if r.cards else watch).append({
            "token": r.token, "symbol": r.symbol, "launchpad": r.launchpad,
            "launched_at": iso(r.launched_at),
            "new_in_window": bool(r.launched_at and r.launched_at >= since),
            "first_card": {"at": iso(r.first_at), "type": r.first_label},
            "cards": dict(r.cards), "mc_card_usd": r.mc_card_usd and round(r.mc_card_usd),
            "ath_usd": r.ath_usd and round(r.ath_usd), "now_usd": r.now_usd and round(r.now_usd),
            "now_snapshot_age_min": None if r.now_age_s is None else round(r.now_age_s / 60),
            "drawdown_from_ath": None if dd is None else round(dd, 3),
            "tracked_holding": r.holding, "tracked_ever": r.bought,
            **ext.get(r.token, {}), "montra": mf.get(r.token), "timeline": r.timeline})
    return json.dumps({"window": {"since": iso(since), "until": iso(until)}, "tokens": toks,
                       "watch": watch, "paper": paper}, separators=(",", ":"), default=str)


# ---------------------------------------------------------------- rendering
def usd(v: float | None) -> str:
    if v is None:
        return "–"
    for d, s in ((1e6, "M"), (1e3, "K")):
        if v >= d:
            x = v / d
            return f"${x:.1f}{s}" if x < 100 else f"${x:.0f}{s}"
    return f"${v:.0f}"


def age(launched: datetime | None, until: datetime) -> str:
    if launched is None:
        return "–"
    s = (until - launched).total_seconds()
    if s < 3600:
        return f"{max(s, 0) / 60:.0f} m"
    if s < 2 * 86400:
        return f"{s / 3600:.0f} h"
    return f"{s / 86400:.0f} d"


def token_cell(r: Row) -> str:
    sym = r.symbol.replace("|", "/").replace("[", "(").replace("]", ")")[:16] or "?"
    short = f"`{r.token[:6]}…{r.token[-4:]}`"
    if (r.launchpad or "").lower() == "montra":
        return f"[{sym}]({MONTRA.format(r.token)}) {short}"
    return f"{sym} {short}"


def cards_cell(c: Counter) -> str:
    b, s = c.get("BUY", 0), c.get("SELL", 0)
    other = sum(c.values()) - b - s
    return f"{b} / {s}" + (f" (+{other})" if other else "")


def render(rows: list[Row], since: datetime, until: datetime) -> str:
    hours = (until - since).total_seconds() / 3600
    rows = [r for r in rows if r.cards]          # watch-only tokens live in the JSON only
    lt = lambda d: d.astimezone(LOCAL)  # noqa: E731
    end = f"{lt(until):%H:%M}" if lt(until).date() == lt(since).date() else f"{lt(until):%d %b %H:%M}"
    head = f"# Card recap · {lt(since):%d %b %Y %H:%M}–{end} (UTC+7)\n"
    # Hidden on GitHub; the workflow names the file after the window's end.
    marker = f"<!-- window-end {lt(until):%Y-%m-%d/%H%M} -->\n"
    if not rows:
        return head + "\nNo card was sent in this window.\n" + marker
    total = Counter()
    for r in rows:
        total.update(r.cards)
    b, s = total.get("BUY", 0), total.get("SELL", 0)
    new = sum(1 for r in rows if r.launched_at and r.launched_at >= since)
    rows = sorted(rows, key=lambda r: (r.now_usd is None, -(r.now_usd or 0)))
    out = [head,
           f"**{len(rows)} tokens** got **{sum(total.values())} cards**: {b} BUY, {s} SELL, "
           f"{sum(total.values()) - b - s} other. {new} of the tokens launched inside the window.\n",
           f"| Token | Age | First card in last {hours:g} hours | Market cap at the card | ATH | Now "
           "| Wallets still holding | Cards: buy / sell |",
           "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        first = f"{lt(r.first_at):%H:%M} {r.first_label}" if r.first_at else "–"
        now = usd(r.now_usd)
        if r.now_usd is not None and (r.now_age_s or 0) > STALE_S:
            now += f" ({(r.now_age_s or 0) / 3600:.0f} h old)"
        hold = f"{r.holding} of {r.bought}" if r.bought else str(r.holding)
        new_mark = " · new" if r.launched_at and r.launched_at >= since else ""
        out.append(f"| {token_cell(r)} | {age(r.launched_at, until)}{new_mark} | {first} | "
                   f"{usd(r.mc_card_usd)} | {usd(r.ath_usd)} | {now} | {hold} | {cards_cell(r.cards)} |")
    out.append("")
    out.append("Times are UTC+7. **Market cap at the card** comes from the card's own fill (else the "
               "nearest snapshot within 20 min). **ATH** is the highest market cap that held for three "
               "snapshots in a row (about 30 min; bad prints cannot make it), and never below now. **Now** is the latest snapshot at the end of the "
               "window. **Wallets still holding** counts tracked wallets with a balance, out of the tracked "
               "wallets that ever bought or held the token. **Cards** counts BUY / SELL cards in the window; "
               "other card types are in brackets.")
    return "\n".join(out) + "\n" + marker


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--hours", type=float, default=4.0)
    ap.add_argument("--until", default="boundary", help="boundary (default), now, or an ISO time")
    ap.add_argument("--config", default="/config/config.yaml")
    ap.add_argument("--no-json", action="store_true", help="markdown only (no analyst sidecar)")
    ap.add_argument("--watch", default="", help="comma-separated token addresses to report in the "
                    "JSON even without cards (the analyst's open picks; at most 120)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(message)s")
    if not 0 < args.hours <= 72:
        ap.error("--hours must be in (0, 72]")
    watch = tuple(dict.fromkeys(w.strip().lower() for w in args.watch.split(",") if w.strip()))
    if len(watch) > WATCH_MAX or any(not re.fullmatch(r"0x[0-9a-f]{40}", w) for w in watch):
        ap.error(f"--watch takes up to {WATCH_MAX} token addresses")

    from agora_tracker.config import load_config
    from agora_tracker.dburl import resolve_database_url

    cfg = load_config(args.config)
    until = window_end(args.until, datetime.now(UTC))
    since = until - timedelta(hours=args.hours)
    eng = sa.create_engine(resolve_database_url(), pool_size=1, max_overflow=0,
                           connect_args={"options": "-c default_transaction_read_only=on",
                                         "application_name": "card-report"})
    with eng.connect() as c:
        tracked = tracked_wallets(c, cfg.chain.chain_id, set(cfg.tracking.blocked_wallets))
        rows = collect(c, cfg.chain.chain_id, since, until, tracked, watch if not args.no_json else ())
        if not args.no_json:
            ext = extras(c, cfg.chain.chain_id, since, until, tracked, rows)
            paper = paper_state(c, cfg, since, until)
    log.info("card report: %d tokens (%d watch-only), %s to %s", sum(1 for r in rows if r.cards),
             sum(1 for r in rows if not r.cards), since.isoformat(), until.isoformat())
    sys.stdout.write(render(rows, since, until))
    if not args.no_json:
        mf = montra_facts(cfg, sorted(rows, key=lambda r: not r.cards))   # card rows first
        sys.stdout.write(JSON_MARK + "\n" + to_json(rows, since, until, ext, mf, paper) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
