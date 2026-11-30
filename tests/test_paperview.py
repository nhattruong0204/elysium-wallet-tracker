"""🧪 PAPER book screens in the Telegram UI (paperview.py): read-only views of the book the
tracker writes, routed from the menu, /book and their own buttons."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from test_cards import parse
from test_intel import OWNER, all_callbacks, bot, cb, msg, seeded  # noqa: F401  (fixtures)

from agora_tracker import paperview as PV
from agora_tracker import tgviews as V
from agora_tracker.cards import Links
from agora_tracker.config import LinksConfig, PaperBookConfig
from agora_tracker.paperbook import new_book

TZ = ZoneInfo("Asia/Ho_Chi_Minh")
CFG = PaperBookConfig(enabled=True)
# 2026-11-30 11:00 ICT
NOW = datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc).timestamp()
T1, T2, T3 = ("0x" + c * 40 for c in "123")
LEADER = "0x" + "ab" * 20


def pos(token, sym, opened, entry, last, cost=10.0, tp=False, peak=None, realized=0.0):
    tokens = cost / entry
    return {"id": 7, "token": token, "symbol": sym, "leader": LEADER, "rank": 3,
            "opened_at": opened, "entry_px": entry, "cost": cost,
            "cost_open": cost / 2 if tp else cost, "tokens": tokens / 2 if tp else tokens,
            "fees": 0.2, "pool_fee": 0.01, "quote": "HYPE", "mcap_usd": 25_000,
            "peak_px": peak or max(entry, last), "last_px": last, "last_px_at": NOW - 20,
            "tp_done": tp, "realized": realized}


def closed(i, sym, opened, closed_at, pnl, reason="leader sold"):
    return {"id": i, "token": "0x" + f"{i:040x}", "symbol": sym, "leader": LEADER, "rank": 12,
            "opened_at": opened, "entry_px": 1e-5, "cost": 10.0, "fees": 0.2,
            "closed_at": closed_at, "exit_px": 1.1e-5, "pnl": pnl, "ret": pnl / 10, "reason": reason}


def book():
    b = new_book(CFG, NOW - 2 * 86400)
    b["cash"] = 72.5
    b["open"] = {T1: pos(T1, "ENS", NOW - 3900, 1.6e-5, 1.8e-5),
                 T2: pos(T2, "<b>X", NOW - 90000, 2e-5, 4.6e-5, tp=True, peak=5e-5, realized=9.0)}
    b["closed"] = [closed(1, "OLD", NOW - 100000, NOW - 90000, -3.5, "stop loss (-38.0%)"),
                   closed(2, "ICE", NOW - 3 * 3600, NOW - 2 * 3600, 1.2),       # today, 09:00
                   closed(3, "TAIL", NOW - 30 * 3600, NOW - 5 * 3600, -0.8)]     # closed 06:00
    b["stats"].update(trades=3, wins=1, losses=2, realized=-3.1, fees=0.9,
                      skipped={"chase": 40, "fee": 22, "not a Montra token (or": 10, "age": 1})
    b["day"] = {"date": "2026-11-30", "start_equity": 101.0, "halted": False}
    return b


def rows(b, age_s=12):
    at = datetime.fromtimestamp(NOW - age_s, timezone.utc)
    return [("paper:life-1", json.dumps(b), at), ("paper:old", "not json", at)]


L = Links(LinksConfig())


def test_overview_shows_equity_today_and_open_trades():
    text, kb = PV.screen("pb", rows(book()), CFG, TZ, NOW, L)
    parse(text)
    assert "life-1 · 🫀 alive" in text and "marks 12s ago" in text
    assert "📅 Today (30 Nov): 2 opened · 2 closed · realized +$0.40 · 1W/1L" in text
    assert "📒 All time: 3 closed · 1W/2L (33%)" in text
    assert "🏆 Best $ICE +$1.20 · worst $OLD -$3.50" in text
    assert "• $ENS +10.6% · $11.06 · held 1h05m" in text and "✂️ half sold" in text
    assert "$&lt;b&gt;X" in text                                # symbols are escaped
    assert "🚫 Skipped most: chase ×40, fee ×22, not a Montra token ×10" in text
    assert PV._reason("token in cooldown after an") == "token in cooldown"
    assert "1 older book(s)" in text
    assert all_callbacks(kb) == ["pb", "pb|o", "pb|d", "pb|h|0", "pb", "h"]


def test_open_tab_spells_out_the_exit_plan_and_links_fomo():
    text, kb = PV.screen("pb|o", rows(book()), CFG, TZ, NOW, L)
    parse(text)
    assert "stop $0.000010" in text and "(-35%)" in text and "half off at $0.000032" in text
    assert "half sold · trailing 30% from peak $0.00005 → out at $0.000035" in text
    assert "realized +$9.00" in text and "time stop in" in text
    urls = [b["url"] for row in kb["inline_keyboard"] for b in row if "url" in b]
    assert len(urls) == 2 and all(u.startswith("https://fomo.family/coin?address=") for u in urls)


def test_today_lists_buys_and_sells_in_local_time():
    text, _ = PV.screen("pb|d", rows(book()), CFG, TZ, NOW, L)
    parse(text)
    assert "2 opened · 2 closed · realized +$0.40 · 1W/1L" in text
    body = text.split("\n")
    sells = [ln for ln in body if "SELL" in ln]
    assert sells[0].startswith("06:00 🔻 SELL $TAIL -$0.80") and sells[1].startswith("09:00 ✅ SELL $ICE")
    assert any(ln.startswith("09:55 🟢 BUY $ENS $10.00") for ln in body)


def test_history_pages_newest_first_with_a_by_day_line():
    b = book()
    b["closed"] += [closed(10 + i, f"T{i}", NOW - 7200 - i, NOW - 3600 - i, 0.1) for i in range(12)]
    text, kb = PV.screen("pb|h|0", rows(b), CFG, TZ, NOW, L)
    parse(text)
    assert "30 Nov +$12.00 (13)" not in text and "<b>By day</b>" in text
    assert text.index("$T0") < text.index("$T9") and "$OLD" not in text
    assert "pb|h|1" in all_callbacks(kb)
    text2, _ = PV.screen("pb|h|1", rows(b), CFG, TZ, NOW, L)
    assert "$OLD" in text2
    assert "No more trades." in PV.screen("pb|h|9", rows(b), CFG, TZ, NOW, L)[0]


def test_no_book_and_dead_book():
    text, kb = PV.screen("pb", [], CFG, TZ, NOW, L)
    assert "No paper book has been written yet" in text and all_callbacks(kb) == ["pb", "h"]
    b = book()
    b["status"] = "dead"
    assert "☠️ dead" in PV.screen("pb", rows(b), CFG, TZ, NOW, L)[0]


def test_menu_command_and_buttons_reach_the_book(bot, seeded):  # noqa: F811
    seeded.set_kv("paper:life-1", json.dumps(book()))
    assert ("🧪 Paper Book", "pb") in [x for row in V.MENU for x in row]
    bot.handle(msg("/book"))
    assert "PAPER BOOK · OVERVIEW" in bot.api.of("sendMessage")[-1]["text"]
    for d in ("pb", "pb|o", "pb|d", "pb|h|0", "pb|h|x"):
        bot.handle(cb(d))
        assert "Something went wrong" not in str(bot.api.of("answerCallbackQuery")[-1])
        out = bot.api.of("editMessageText")[-1]
        assert "PAPER BOOK" in out["text"] and len(out["text"]) < 4096
        for c in all_callbacks(out["reply_markup"]):
            assert len(c.encode()) <= 64
    bot.setup()
    assert "book" in {c["command"] for c in bot.api.of("setMyCommands")[0]["commands"]}


def test_the_view_never_writes_the_book(bot, seeded):  # noqa: F811
    raw = json.dumps(book())
    seeded.set_kv("paper:life-1", raw)
    for d in ("pb", "pb|o", "pb|d", "pb|h|0"):
        bot.handle(cb(d))
    assert seeded.get_kv("paper:life-1") == raw


@pytest.mark.parametrize("data", ["pb", "pb|o", "pb|d", "pb|h|0"])
def test_screens_survive_a_minimal_book(data):
    b = new_book(CFG, NOW)
    text, _ = PV.screen(data, rows(b), CFG, TZ, NOW, L)
    parse(text)
