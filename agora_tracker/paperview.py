"""🧪 PAPER book screens for the Telegram UI (tgui.py): read-only views of the book that
paperbook.py keeps in service_state.

The tracker owns the book and writes it (price marks at most every `save_every_s`, every
card at once); these screens only read that JSON, so they never change it, never call
Montra and cost one indexed row read. Values are the book's own last marks, not live quotes,
and every screen says how old they are.

Callbacks (≤ 64 bytes): pb (overview) · pb|o (open positions) · pb|d (today) · pb|h|<page>
(closed trades).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import tgviews as V
from .cards import Links
from .config import PaperBookConfig
from .paperbook import VERSION, compact, equity, liquidation, money, pct, px_str, short
from .performance import tier_of

HISTORY_PAGE = 10


def pick_book(rows: list[tuple[str, str, datetime]]) -> tuple[dict | None, datetime | None, int]:
    """The book to show: the most recently written one that parses (the live book writes at
    least once a minute). Returns (book, written_at, number of other books)."""
    for _key, raw, at in rows:
        try:
            book = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(book, dict) and book.get("v") == VERSION and "cash" in book:
            return book, at, len(rows) - 1
    return None, None, len(rows)


def _dur(s: float) -> str:
    s = max(0, int(s))
    if s < 3600:
        return f"{s // 60}m"
    if s < 86400:
        return f"{s // 3600}h{s % 3600 // 60:02d}m"
    return f"{s // 86400}d{s % 86400 // 3600}h"


def _ago(s: float) -> str:
    return "just now" if s < 5 else f"{_dur(s)} ago" if s >= 60 else f"{int(s)}s ago"


def _local(ts: float, tz: ZoneInfo, f: str = "%d %b %H:%M") -> str:
    return datetime.fromtimestamp(ts, timezone.utc).astimezone(tz).strftime(f)


def _day_start(now: float, tz: ZoneInfo) -> float:
    d = datetime.fromtimestamp(now, timezone.utc).astimezone(tz)
    return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _sym(p: dict) -> str:
    return "$" + V.e(p.get("symbol") or str(p.get("token") or "")[:8])


def _value(pos: dict, cfg: PaperBookConfig) -> float:
    return liquidation(pos["tokens"], pos["last_px"], pos["pool_fee"], cfg)


def _unreal(pos: dict, cfg: PaperBookConfig) -> float:
    """Return on the whole trade so far: what is left at the last mark plus what any partial
    sell already brought, against the full cost."""
    return (_value(pos, cfg) + pos.get("realized", 0.0)) / pos["cost"] - 1 if pos["cost"] else 0.0


_DANGLING = {"a", "an", "the", "after", "of", "to", "in", "on", "at", "by", "for", "or", "and"}


def _reason(code: str) -> str:
    """A stored skip reason (cut to a fixed length by paperbook.reason_code) as a clean label:
    no half-open bracket, no dangling last word."""
    words = str(code).split("(", 1)[0].split()
    while len(words) > 1 and words[-1].lower() in _DANGLING:
        words.pop()
    return " ".join(words)


def _who(pos: dict) -> str:
    t = tier_of(pos.get("rank"))
    badge = f"{t[1]} #{pos['rank']}" if t else (f"#{pos['rank']}" if pos.get("rank") else "")
    return f"{badge} <code>{short(pos.get('leader') or '')}</code>".strip()


def _status(book: dict) -> str:
    if book.get("status") == "dead":
        return "☠️ dead"
    if (book.get("day") or {}).get("halted"):
        return "⏸ halted for today"
    return "🫀 alive"


def _header(book: dict, written: datetime | None, now: float, title: str) -> list[str]:
    age = f"marks {_ago(now - written.timestamp())}" if written else "marks n/a"
    return [f"🧪 <b>PAPER BOOK · {title}</b> · {V.e(book.get('book'))} · {_status(book)}",
            f"<i>Simulated fills, no keys or orders · {age}</i>"]


def _nav(book: dict, here: str) -> V.Kb:
    n = len(book.get("open") or {})
    tabs = [("📊 Overview", "pb"), (f"📂 Open ({n})", "pb|o"), ("📅 Today", "pb|d"),
            ("📒 History", "pb|h|0")]
    return V.kb([V.btn(("✓ " if cb == here else "") + label, cb) for label, cb in tabs[:2]],
                [V.btn(("✓ " if cb == here else "") + label, cb) for label, cb in tabs[2:]],
                [V.btn("🔄 Refresh", here), V.btn("🏠 Home", "h")])


def empty(others: int) -> tuple[str, V.Kb]:
    lines = ["🧪 <b>PAPER BOOK</b>", "No paper book has been written yet."
             if not others else "No readable paper book found.",
             "<i>The tracker runs it when PAPER_BOOK=on; its first card opens the book.</i>"]
    return "\n".join(lines), V.kb([V.btn("🔄 Refresh", "pb"), V.btn("🏠 Home", "h")])


def _today(book: dict, now: float, tz: ZoneInfo) -> tuple[list[dict], list[dict]]:
    start = _day_start(now, tz)
    opened = [p for p in (book.get("open") or {}).values() if p.get("opened_at", 0) >= start]
    opened += [c for c in book.get("closed") or [] if c.get("opened_at", 0) >= start]
    closed = [c for c in book.get("closed") or [] if c.get("closed_at", 0) >= start]
    return opened, closed


def overview(book: dict, written: datetime | None, cfg: PaperBookConfig, tz: ZoneInfo,
             now: float, others: int = 0) -> tuple[str, V.Kb]:
    st = book.get("stats") or {}
    bank = float(book.get("bankroll") or cfg.bankroll_usd)
    eq = equity(book, cfg)
    opens = list((book.get("open") or {}).values())
    worth = sum(_value(p, cfg) for p in opens)
    cost = sum(p["cost_open"] for p in opens)
    lines = _header(book, written, now, "OVERVIEW")
    lines += ["", f"💼 Equity <b>{money(eq)}</b> ({pct(eq / bank - 1)} on {money(bank)})",
              f"💵 Cash {money(book['cash'])} · {len(opens)}/{cfg.max_open} open worth "
              f"{money(worth)}" + (f" ({pct(worth / cost - 1)} on {money(cost)})" if cost else "")]
    opened, closed = _today(book, now, tz)
    real = sum(c.get("pnl", 0.0) for c in closed)
    wins = sum(1 for c in closed if c.get("pnl", 0.0) > 0)
    lines.append(f"📅 Today ({_local(_day_start(now, tz), tz, '%d %b')}): {len(opened)} opened · "
                 f"{len(closed)} closed · realized {money(real, True)}"
                 + (f" · {wins}W/{len(closed) - wins}L" if closed else ""))
    day = book.get("day") or {}
    if day.get("start_equity"):
        lines.append(f"🛡 Day guard (UTC day): {money(day['start_equity'])} → {money(eq)} "
                     f"({pct(eq / day['start_equity'] - 1)}); entries stop at "
                     f"-{cfg.daily_loss_limit:.0%}" + (" · <b>halted</b>" if day.get("halted") else ""))
    n = int(st.get("trades") or 0)
    if n:
        lines.append(f"📒 All time: {n} closed · {st.get('wins', 0)}W/{st.get('losses', 0)}L "
                     f"({st.get('wins', 0) / n:.0%}) · realized {money(st.get('realized', 0.0), True)}"
                     f" · fees {money(st.get('fees', 0.0))}")
        hist = book.get("closed") or []
        if hist:
            best = max(hist, key=lambda c: c.get("pnl", 0.0))
            worst = min(hist, key=lambda c: c.get("pnl", 0.0))
            lines.append(f"🏆 Best {_sym(best)} {money(best.get('pnl', 0.0), True)} · worst "
                         f"{_sym(worst)} {money(worst.get('pnl', 0.0), True)}")
    else:
        lines.append("📒 No closed trades yet")
    if book.get("created_at") and book.get("renew_at"):
        life = max(1, int((now - book["created_at"]) // 86400) + 1)
        lines.append(f"⏳ Day {life} · renewal check {_local(book['renew_at'], tz, '%d %b')} needs "
                     f"≥ {money(bank)} · dies at {money(cfg.death_equity_usd)}")
    if opens:
        lines += ["", "<b>Open now</b>"]
        for p in sorted(opens, key=lambda p: p.get("opened_at", 0)):
            lines.append(f"• {_sym(p)} {pct(_unreal(p, cfg))} · {money(_value(p, cfg))} · held "
                         f"{_dur(now - p['opened_at'])}" + (" · ✂️ half sold" if p.get("tp_done") else "")
                         + (" · ⚠️ serial launcher" if p.get("warning") else ""))
    sk = (st.get("skipped") or {})
    if sk:
        top = sorted(sk.items(), key=lambda kv: -kv[1])[:3]
        lines += ["", "🚫 Skipped most: " + ", ".join(f"{V.e(_reason(k))} ×{v}" for k, v in top)]
    if others:
        lines.append(f"<i>{others} older book(s) kept; showing the latest.</i>")
    return V.clip(lines), _nav(book, "pb")


def open_positions(book: dict, written: datetime | None, cfg: PaperBookConfig, tz: ZoneInfo,
                   now: float, L: Links) -> tuple[str, V.Kb]:
    opens = sorted((book.get("open") or {}).values(), key=lambda p: p.get("opened_at", 0))
    lines = _header(book, written, now, "OPEN")
    if not opens:
        lines += ["", "No open positions."]
    fomo: list[dict] = []
    for p in opens:
        e, last, peak = p["entry_px"], p["last_px"], p.get("peak_px") or p["last_px"]
        if p.get("tp_done"):
            plan = (f"half sold · trailing {cfg.trail:.0%} from peak {px_str(peak)} → out at "
                    f"{px_str(peak * (1 - cfg.trail))}")
        else:
            plan = (f"stop {px_str(e * (1 - cfg.stop_loss))} (-{cfg.stop_loss:.0%}) · half off at "
                    f"{px_str(e * (1 + cfg.take_profit))} (+{cfg.take_profit:.0%})")
        left = cfg.time_stop_h * 3600 - (now - p["opened_at"])
        lines += ["", f"<b>{_sym(p)}</b> · trade #{p.get('id')} · {pct(_unreal(p, cfg))} · "
                      f"held {_dur(now - p['opened_at'])}",
                  f"Entry {px_str(e)} → last {px_str(last)} ({pct(last / e - 1)}) · peak "
                  f"{pct(peak / e - 1)}",
                  f"Value {money(_value(p, cfg))} of {money(p['cost_open'])} still in"
                  + (f" · realized {money(p.get('realized', 0.0), True)}" if p.get("realized") else ""),
                  f"🛡 {plan} · time stop in {_dur(left)} · out when the leader sells",
                  *([f"⚠️ {V.e(p['warning'])}"] if p.get("warning") else []),
                  f"Copied {_who(p)} · pool fee {p.get('pool_fee', 0):.0%} · MC at entry "
                  f"{compact(p.get('mcap_usd'))} · price {_ago(now - p.get('last_px_at', now))}"]
        url = L.fomo_token(p.get("token"))
        if url:
            fomo.append(V.url_btn(f"📱 {p.get('symbol') or 'token'}"[:30], url))
    kb = _nav(book, "pb|o")
    rows = [fomo[i:i + 3] for i in range(0, len(fomo), 3)]
    return V.clip(lines), {"inline_keyboard": rows + kb["inline_keyboard"]}


def today(book: dict, written: datetime | None, cfg: PaperBookConfig, tz: ZoneInfo,
          now: float) -> tuple[str, V.Kb]:
    opened, closed = _today(book, now, tz)
    lines = _header(book, written, now, f"TODAY {_local(now, tz, '%d %b')}")
    events: list[tuple[float, str]] = []
    for p in opened:
        events.append((p["opened_at"], f"{_local(p['opened_at'], tz, '%H:%M')} 🟢 BUY {_sym(p)} "
                                       f"{money(p['cost'])} @ {px_str(p['entry_px'])} · {_who(p)}"))
    for c in closed:
        icon = "✅" if c.get("pnl", 0.0) > 0 else "🔻"
        events.append((c["closed_at"], f"{_local(c['closed_at'], tz, '%H:%M')} {icon} SELL {_sym(c)} "
                                       f"{money(c.get('pnl', 0.0), True)} ({pct(c.get('ret', 0.0))})"
                                       f" · {V.e(c.get('reason', ''))} · held "
                                       f"{_dur(c['closed_at'] - c['opened_at'])}"))
    real = sum(c.get("pnl", 0.0) for c in closed)
    wins = sum(1 for c in closed if c.get("pnl", 0.0) > 0)
    lines += ["", f"{len(opened)} opened · {len(closed)} closed · realized {money(real, True)}"
              + (f" · {wins}W/{len(closed) - wins}L" if closed else ""), ""]
    lines += [t for _, t in sorted(events)] or ["Nothing yet today."]
    lines.append(f"<i>Times {V.e(V.tz_label(tz))}; take-profit half sales show on the Open tab.</i>")
    return V.clip(lines), _nav(book, "pb|d")


def history(book: dict, written: datetime | None, cfg: PaperBookConfig, tz: ZoneInfo,
            now: float, page: int) -> tuple[str, V.Kb]:
    rows = sorted(book.get("closed") or [], key=lambda c: -c.get("closed_at", 0))
    lines = _header(book, written, now, "HISTORY")
    by_day: dict[str, list[float]] = {}
    for c in rows:
        d = _local(c["closed_at"], tz, "%d %b")
        by_day.setdefault(d, []).append(c.get("pnl", 0.0))
    last7 = [(_local(now - i * 86400, tz, "%d %b")) for i in range(7)]
    days = [f"{d} {money(sum(by_day[d]), True)} ({len(by_day[d])})" for d in last7 if d in by_day]
    if days:
        lines += ["", "<b>By day</b> (realized, trades)", " · ".join(days)]
    chunk = rows[page * HISTORY_PAGE:(page + 1) * HISTORY_PAGE]
    lines.append("")
    if not chunk:
        lines.append("No closed trades yet." if not rows else "No more trades.")
    for c in chunk:
        icon = "✅" if c.get("pnl", 0.0) > 0 else "🔻"
        lines.append(f"{icon} #{c.get('id')} {_sym(c)} {money(c.get('pnl', 0.0), True)} "
                     f"({pct(c.get('ret', 0.0))}) · {_dur(c['closed_at'] - c['opened_at'])} · "
                     f"{V.e(c.get('reason', ''))} · {_local(c['closed_at'], tz)}")
    if len(rows) >= 100:
        lines.append("<i>The book keeps the last 100 closed trades.</i>")
    kb = _nav(book, f"pb|h|{page}")
    pager = V.pager("pb|h", page, len(rows), HISTORY_PAGE)
    return V.clip(lines), {"inline_keyboard": ([pager] if pager else []) + kb["inline_keyboard"]}


def screen(data: str, rows: list[tuple[str, str, datetime]], cfg: PaperBookConfig, tz: ZoneInfo,
           now: float, L: Links) -> tuple[str, V.Kb]:
    """Route a pb… callback to its screen."""
    book, written, others = pick_book(rows)
    if book is None:
        return empty(others)
    p = data.split("|")
    view = p[1] if len(p) > 1 else ""
    if view == "o":
        return open_positions(book, written, cfg, tz, now, L)
    if view == "d":
        return today(book, written, cfg, tz, now)
    if view == "h":
        try:
            page = max(0, int(p[2]))
        except (IndexError, ValueError):
            page = 0
        return history(book, written, cfg, tz, now, page)
    return overview(book, written, cfg, tz, now, others)

