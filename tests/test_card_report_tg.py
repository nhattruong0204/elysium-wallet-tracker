"""scripts/card_report_tg.py: the phone-sized Telegram summary of a card recap."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "card_report_tg.py"
spec = importlib.util.spec_from_file_location("card_report_tg", SCRIPT)
tg = importlib.util.module_from_spec(spec)
sys.modules["card_report_tg"] = tg
spec.loader.exec_module(tg)

URL = "https://github.com/o/r/blob/reports/reports/2026-12-01/1500.md"
ROW = ("| [ALPHA<x>](https://montramarkets.xyz/token/0x{a}) `0xa1a1…a1a1` | 3 h · new | 12:10 BUY | "
       "$50.0K | $150K | $120K | 1 of 2 | 2 / 1 |")
MD = ("# Card recap · 01 Dec 2026 11:00–15:00 (UTC+7)\n\n"
      "**2 tokens** got **4 cards**: 2 BUY, 1 SELL, 1 other. 1 of the tokens launched inside the window.\n\n"
      "| Token | Age | First card in last 4 hours | Market cap at the card | ATH | Now | Wallets still holding "
      "| Cards: buy / sell |\n|---|---|---|---|---|---|---|---|\n"
      + ROW.format(a="a1" * 20) + "\n"
      "| BETA `0xb2b2…b2b2` | 5 d | 14:00 CLUSTER | – | $48K | $48K (72 h old) | 0 | 0 / 0 (+1) |\n\n"
      "Times are UTC+7.\n<!-- window-end 2026-12-01/1500 -->\n")


def test_message_has_summary_rows_and_buttons():
    p = tg.payload(MD, URL, "https://github.com/o/r/tree/reports")
    m = p["text"]
    assert m.startswith("<b>🗂 Card recap · 01 Dec 2026 11:00–15:00 (UTC+7)</b>\n2 tokens got 4 cards")
    assert "<b>ALPHA&lt;x&gt;</b> · 3 h · new · now $120K (ATH $150K)" in m
    assert "first 12:10 BUY at $50.0K · holding 1 of 2 · buy/sell 2 / 1" in m
    assert "<b>BETA</b> · 5 d · now $48K (72 h old)" in m
    assert p["parse_mode"] == "HTML" and "href" not in m
    assert p["reply_markup"]["inline_keyboard"] == [[
        {"text": "📄 Open this report", "url": URL},
        {"text": "🗂 All reports", "url": "https://github.com/o/r/tree/reports"}]]


def test_long_reports_are_capped():
    md = MD.replace(ROW.format(a="a1" * 20), "\n".join(ROW.format(a=f"{i:040x}") for i in range(40)))
    m = tg.message(md)
    assert "…and 29 more tokens." in m and len(m) <= 4096
    assert tg.message(md, top=40).count("ALPHA") <= 40 and len(tg.message(md, top=40)) <= 4096


def test_empty_window():
    m = tg.message("# Card recap · x\n\nNo card was sent in this window.\n<!-- window-end 2026-12-01/1500 -->\n")
    assert "No card was sent in this window." in m
