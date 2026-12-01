"""Turn a card recap (scripts/card_report.py markdown) into one short Telegram HTML message.

    python card_report_tg.py report.md https://github.com/.../reports/2026-12-01/1500.md > msg.html

The full table is too wide for a phone, so the message carries the summary line, the top rows
(the report is already sorted by market cap now) and a link to the full report on GitHub.
Pure text in, text out: no network, no secrets.
"""
from __future__ import annotations

import html
import re
import sys

TOP = 12
LIMIT = 3900           # Telegram allows 4096 characters per message


def parse(md: str) -> tuple[str, str, list[list[str]]]:
    lines = md.splitlines()
    title = lines[0].lstrip("# ").strip() if lines else "Card recap"
    summary = next((x for x in lines[1:] if x.startswith("**") or x.startswith("No card")), "")
    rows = []
    for x in lines:
        if x.startswith("| ") and not x.startswith("| Token") and not x.startswith("|---"):
            rows.append([c.strip() for c in x.strip().strip("|").split(" | ")])
    return title, summary, rows


def plain(cell: str) -> str:
    """Markdown cell -> plain text: links to their label, code spans and bold dropped."""
    cell = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", cell)
    return cell.replace("`", "").replace("**", "")


def message(md: str, url: str, top: int = TOP) -> str:
    title, summary, rows = parse(md)
    out = [f"<b>🗂 {html.escape(title)}</b>", html.escape(plain(summary))]
    for r in rows[:top]:
        if len(r) < 8:
            continue
        tok, age, first, at_card, ath, now, hold, cards = (plain(c) for c in r[:8])
        sym = tok.split(" ")[0]
        out.append(f"\n<b>{html.escape(sym)}</b> · {html.escape(age)} · now {html.escape(now)} "
                   f"(ATH {html.escape(ath)})\n"
                   f"  first {html.escape(first)} at {html.escape(at_card)} · holding "
                   f"{html.escape(hold)} · buy/sell {html.escape(cards)}")
    if len(rows) > top:
        out.append(f"\n…and {len(rows) - top} more tokens.")
    tail = f'\n<a href="{html.escape(url, quote=True)}">Full report on GitHub</a>'
    body = "\n".join(out)
    if len(body) + len(tail) > LIMIT:
        body = body[:LIMIT - len(tail) - 2].rsplit("\n", 1)[0] + "\n…"
    return body + tail


def main(argv: list[str]) -> int:
    if len(argv) != 3 or not argv[2].startswith("https://github.com/"):
        print("usage: card_report_tg.py report.md https://github.com/...", file=sys.stderr)
        return 2
    sys.stdout.write(message(open(argv[1], encoding="utf-8").read(), argv[2]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
