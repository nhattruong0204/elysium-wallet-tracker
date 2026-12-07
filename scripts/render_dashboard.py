"""Render the market dashboard: metrics.json (scripts/market_metrics.py) -> one static HTML page.

Runs on the GitHub runner after the VPS step. The page draws its charts with Apache ECharts,
loaded from a file next to it (the workflow vendors a pinned build into the same folder), so
the page needs no server and calls no third party when it is opened. Tables are rendered here,
in Python, so the numbers are readable even with scripts off.

    python render_dashboard.py --metrics metrics.json --tiers docs/wiki/Product-evidence-tiers.md \
        --out dashboard/index.html [--echarts echarts-5.6.0.min.js] [--summary-md summary.md]

Everything from the API (symbols, names) is escaped: the page is public.
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("render_dashboard")
LOCAL = timezone(timedelta(hours=7), "UTC+7")
MONTRA_URL = "https://montramarkets.xyz/token/{}"
LAUNCHPAD_SERIES = ("montra", "eleos", "ascend")     # stacked launches: these, then "other"
TIER_LABEL = {"A": "A · live", "B": "B · partial", "C": "C · claims", "": "unrated"}
_ADDR = re.compile(r"^0x[0-9a-fA-F]{40}$")


@dataclass(frozen=True)
class Tier:
    symbol: str
    tier: str
    evidence: str
    checked: str


def parse_tiers(markdown: str) -> dict[str, Tier]:
    """address -> Tier from the wiki table rows whose Token column is a full address."""
    out: dict[str, Tier] = {}
    for line in markdown.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 5 or not _ADDR.match(cells[1]):
            continue
        tier = cells[2].upper()
        if tier not in ("A", "B", "C"):
            log.warning("tier row %s: unknown tier %r, skipped", cells[0], cells[2])
            continue
        out[cells[1].lower()] = Tier(cells[0], tier, cells[3], cells[4])
    return out


# --- formatting ------------------------------------------------------------------------------

def usd(v: float | None) -> str:
    if v is None:
        return "–"
    a = abs(v)
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if a >= div:
            return f"${v / div:,.{1 if a < div * 100 else 0}f}{suf}"
    return f"${v:,.0f}"


def num(v: float | None) -> str:
    return "–" if v is None else f"{v:,.0f}"


def signed_pct(v: float | None) -> str:
    if v is None:
        return "–"
    if v >= 10_000:
        return f"{v / 100 + 1:,.0f}×"          # since-launch moves read better as multiples
    return f"{'+' if v > 0 else '−' if v < 0 else ''}{abs(v):,.1f}%"


def delta_cell(v: float | None, note: str = "") -> str:
    cls = "up" if (v or 0) > 0 else "down" if (v or 0) < 0 else "flat"
    mark = f'<sup title="{html.escape(note)}">†</sup>' if note else ""
    return f'<td class="n {cls}">{signed_pct(v)}{mark}</td>'


def esc(s: Any) -> str:
    return html.escape(str(s if s is not None else ""), quote=True)


def sparkline(values: list[float], w: int = 88, h: int = 22) -> str:
    if len(values) < 2:
        return '<span class="muted">–</span>'
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1.0
    pts = [(round(i * (w - 4) / (len(values) - 1) + 2, 1), round(h - 3 - (v - lo) / span * (h - 6), 1))
           for i, v in enumerate(values)]
    poly = " ".join(f"{x},{y}" for x, y in pts)
    x, y = pts[-1]
    return (f'<svg class="spark" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" '
            f'aria-label="market cap trend, {len(values)} days"><polyline points="{poly}"/>'
            f'<circle cx="{x}" cy="{y}" r="2.2"/></svg>')


def token_cell(r: dict) -> str:
    sym, name, lp = esc(r.get("symbol")), esc(r.get("name")), esc(r.get("launchpad"))
    label = f'<b>{sym}</b> <span class="muted">{name}</span>' if name and name != sym else f"<b>{sym}</b>"
    if r.get("launchpad") == "montra":
        label = f'<a href="{esc(MONTRA_URL.format(r["address"]))}" rel="noopener noreferrer">{label}</a>'
    return f'<td class="tok">{label}<span class="chip">{lp}</span></td>'


def tier_badge(t: Tier | None) -> str:
    key = t.tier if t else ""
    title = esc(f"{t.evidence} (checked {t.checked})") if t else "not rated yet"
    return f'<span class="tier t{key or "x"}" title="{title}">{TIER_LABEL[key]}</span>'


# --- tables ----------------------------------------------------------------------------------

def top_table(rows: list[dict], tiers: dict[str, Tier]) -> str:
    head = ("<tr><th>#</th><th>Token</th><th>Product</th><th class=n>Market cap</th><th class=n>24h</th>"
            "<th class=n>7d</th><th>7d trend</th><th class=n>Vol 7d</th><th class=n>Holders</th>"
            "<th class=n title='tracked wallets that bought / sold in the window'>Tracked b / s</th>"
            "<th class=n title='tracked HYPE bought minus sold'>Tracked net</th><th class=n>Cards</th></tr>")
    body = []
    for i, r in enumerate(rows, 1):
        t = r.get("tracked") or {}
        net = t.get("net_hype")
        body.append(
            f"<tr><td class=n>{i}</td>{token_cell(r)}<td>{tier_badge(tiers.get(r['address']))}</td>"
            f"<td class=n>{usd(r.get('mcap'))}</td>{delta_cell(r.get('ch24'))}"
            f"{delta_cell(r.get('ch7'), 'since launch (younger than the window)' if r.get('young') else '')}"
            f"<td>{sparkline(r.get('spark') or [])}</td><td class=n>{usd(r.get('vol7'))}</td>"
            f"<td class=n>{num(r.get('holders'))}</td>"
            f"<td class=n>{num(t.get('buyers'))} / {num(t.get('sellers'))}</td>"
            f"<td class='n {'up' if (net or 0) > 0 else 'down' if (net or 0) < 0 else 'flat'}'>"
            f"{'' if net is None else ('+' if net > 0 else '') + format(net, ',')} HYPE</td>"
            f"<td class=n>{num(t.get('cards'))}</td></tr>")
    return f'<table class="grid sortable"><thead>{head}</thead><tbody>{"".join(body)}</tbody></table>'


def new_table(rows: list[dict]) -> str:
    head = ("<tr><th>Token</th><th class=n>Age</th><th class=n>Market cap</th><th class=n>Peak</th>"
            "<th class=n>From peak</th><th class=n>Tracked b / s</th><th class=n>Tracked net</th></tr>")
    body = "".join(
        f"<tr>{token_cell(r)}<td class=n>{r.get('age_d', '–')} d</td><td class=n>{usd(r.get('mcap'))}</td>"
        f"<td class=n>{usd(r.get('peak'))}</td>{delta_cell(r.get('from_peak'))}"
        f"<td class=n>{num((r.get('tracked') or {}).get('buyers'))} / {num((r.get('tracked') or {}).get('sellers'))}</td>"
        f"<td class=n>{num((r.get('tracked') or {}).get('net_hype'))} HYPE</td></tr>" for r in rows)
    return f'<table class="grid"><thead>{head}</thead><tbody>{body}</tbody></table>'


def tier_table(tiers: dict[str, Tier], by_addr: dict[str, dict]) -> str:
    out = []
    for key in ("A", "B", "C"):
        rows = [(a, t) for a, t in tiers.items() if t.tier == key]
        rows.sort(key=lambda at: -((by_addr.get(at[0]) or {}).get("mcap") or 0))
        body = "".join(
            f"<tr><td><b>{esc(t.symbol)}</b></td><td class=n>{usd((by_addr.get(a) or {}).get('mcap'))}</td>"
            f"{delta_cell((by_addr.get(a) or {}).get('ch7'))}"
            f"<td class=n>{num(((by_addr.get(a) or {}).get('tracked') or {}).get('net_hype'))}</td>"
            f"<td>{esc(t.evidence)}</td><td class=muted>{esc(t.checked)}</td></tr>" for a, t in rows)
        out.append(f'<h3>{tier_badge(Tier("", key, "", ""))} <span class="muted">{len(rows)} tokens</span></h3>'
                   f'<table class="grid"><thead><tr><th>Token</th><th class=n>Market cap</th><th class=n>7d</th>'
                   f'<th class=n>Tracked net (HYPE)</th><th>Evidence</th><th>Checked</th></tr></thead>'
                   f"<tbody>{body}</tbody></table>")
    return "".join(out)


# --- page ------------------------------------------------------------------------------------

def kpis(m: dict) -> list[tuple[str, str, str]]:
    """(label, value, sub) for the stat tiles; full days only where a day is the unit."""
    td = m.get("tracked_daily") or []
    full = td[:-1] if len(td) > 1 else td                  # the last day is still running
    bought = sum(d["buy_hype"] for d in full)
    sold = sum(d["sell_hype"] for d in full)
    ratio = f"{sold / bought:.1f}×" if bought else "–"
    wallets = [d["wallets"] for d in full]
    launches: dict[str, int] = {}
    for r in m.get("launches_daily") or []:
        launches[r["d"]] = launches.get(r["d"], 0) + r["n"]
    ldays = [launches.get(d["d"], 0) for d in full]
    sv = m.get("survival") or {}
    obs = sv.get("observed") or 0
    hy = m.get("hype") or {}
    return [
        ("HYPE", f"${m.get('hype_usd', 0):,.2f}", f"{signed_pct(hy.get('change_pct'))} over {m.get('window_days')} d"),
        ("Chain DEX volume, 24h", usd((m.get("chain") or {}).get("volume24h_usd")), "all launchpads, Agora"),
        ("Tracked sold ÷ bought", ratio, f"{num(sold)} vs {num(bought)} HYPE, full days"),
        ("Active tracked wallets", num(wallets[-1]) if wallets else "–",
         f"last full day; peak {num(max(wallets))}" if wallets else ""),
        ("Launches per day", num(ldays[-1]) if ldays else "–",
         f"last full day; window avg {num(sum(ldays) / len(ldays))}" if ldays else ""),
        ("Launches now > $100K", f"{(sv.get('now_gt_100k') or 0) / obs * 100:.1f}%" if obs else "–",
         f"{num(sv.get('now_gt_100k'))} of {num(obs)}; {(sv.get('now_lt_10k') or 0) / obs * 100:.0f}% under $10K" if obs else ""),
    ]


def chart_data(m: dict) -> dict:
    """The arrays the page's script draws, already shaped per chart."""
    days = [d["d"] for d in m.get("tracked_daily") or []]
    labels = [datetime.fromisoformat(d).strftime("%b %-d") for d in days]
    if labels:
        labels[-1] += "*"
    lp_by_day: dict[str, dict[str, int]] = {s: {} for s in (*LAUNCHPAD_SERIES, "other")}
    for r in m.get("launches_daily") or []:
        key = r["launchpad"] if r["launchpad"] in LAUNCHPAD_SERIES else "other"
        lp_by_day[key][r["d"]] = lp_by_day[key].get(r["d"], 0) + r["n"]
    by_addr = {r["address"]: r for r in m.get("top") or []} | (m.get("tokens") or {})
    mover = lambda a: {"sym": by_addr[a]["symbol"], "v": by_addr[a]["ch7"], "mcap": by_addr[a]["mcap"]}  # noqa: E731
    sv = m.get("survival") or {}
    return {
        "hype": [[h["t"], h["usd"]] for h in (m.get("hype") or {}).get("hourly") or []],
        "padVol": [[p["launchpad"], p["usd"]] for p in (m.get("chain") or {}).get("volume24h_by_launchpad") or []][:8],
        "days": labels,
        "buyHype": [d["buy_hype"] for d in m.get("tracked_daily") or []],
        "sellHype": [d["sell_hype"] for d in m.get("tracked_daily") or []],
        "wallets": [d["wallets"] for d in m.get("tracked_daily") or []],
        "launches": {k: [v.get(d, 0) for d in days] for k, v in lp_by_day.items()},
        "cards": {k: [c.get(k, 0) for c in m.get("cards_daily") or []] for k in ("trade", "paper", "other")},
        "survival": [["Under $10K", sv.get("now_lt_10k") or 0], ["$10K–100K", sv.get("now_10k_100k") or 0],
                     ["Over $100K", sv.get("now_gt_100k") or 0]],
        "gainers": [mover(a) for a in m.get("gainers") or [] if a in by_addr],
        "losers": [mover(a) for a in m.get("losers") or [] if a in by_addr],
    }


def safe_json(obj: Any) -> str:
    """JSON that cannot close the <script> element it sits in."""
    return (json.dumps(obj, separators=(",", ":"))
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


def render(m: dict, tiers: dict[str, Tier], *, echarts_src: str, links: dict[str, str] | None = None) -> str:
    gen = datetime.strptime(m["generated_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    by_addr = {r["address"]: r for r in m.get("top") or []} | (m.get("tokens") or {})
    tiles = "".join(f'<div class="tile"><div class="lab">{esc(a)}</div><div class="val">{esc(b)}</div>'
                    f'<div class="sub">{esc(c)}</div></div>' for a, b, c in kpis(m))
    notes = "".join(f"<li>{esc(n)}</li>" for n in m.get("notes") or [])
    excluded = "".join(f"<li><b>{esc(e['symbol'])}</b> ({esc(e['launchpad'])}, {usd(e.get('mcap'))}): "
                       f"{esc(e['excluded'])}</li>" for e in m.get("excluded") or [])
    nav = " · ".join(f'<a href="{esc(u)}" rel="noopener noreferrer">{esc(k)}</a>' for k, u in (links or {}).items())
    sv = m.get("survival") or {}
    new_rows = [by_addr[a] for a in m.get("new") or [] if a in by_addr]
    panels = [
        ("hype", "HYPE price (USD, hourly)", "Every Elysium token is priced in HYPE, so this moves all of them."),
        ("padvol", "Chain DEX volume by launchpad, last 24 h", "Agora's per-launchpad totals, in USD."),
        ("flow", "Tracked wallets: HYPE bought vs sold per day", "Sales include profit-taking on earlier buys."),
        ("wallets", "Active tracked wallets per day", "Tracked wallets with at least one decoded trade."),
        ("launches", "New launches per day", "By launchpad; Eleos launches in bulk."),
        ("cards", "Alert cards sent per day", "Trade cards and paper-book cards."),
        ("survival", f"Launch survival: {num(sv.get('observed'))} launches in the window, market cap now",
         f"{num(sv.get('peaked_gt_100k'))} peaked above $100K; {num(sv.get('down_80_from_peak'))} are down 80%+ from their peak."),
        ("movers", "Biggest 7-day moves, tokens older than the window", "Market cap ≥ $50K; change from our own snapshots."),
    ]
    cd = chart_data(m)
    heights = {"movers": max(300, 24 * len(cd["gainers"] + cd["losers"]) + 60)}   # one label per bar
    panel_html = "".join(f'<section class="card"><h2>{esc(t)}</h2><p class="sub">{esc(s)}</p>'
                         f'<div class="chart" id="c-{k}" role="img" aria-label="{esc(t)}" '
                         f'style="height:{heights.get(k, 300)}px"></div></section>'
                         for k, t, s in panels)
    return PAGE.format(
        days=m.get("window_days"), gen_utc=gen.strftime("%Y-%m-%d %H:%M UTC"),
        gen_local=gen.astimezone(LOCAL).strftime("%d %b %H:%M UTC+7"), nav=nav, tiles=tiles,
        notes=f'<ul class="notes">{notes}</ul>' if notes else "", panels=panel_html,
        top=top_table(m.get("top") or [], tiers), top_n=len(m.get("top") or []),
        new=new_table(new_rows) if new_rows else '<p class="muted">No new launches in the ranking.</p>',
        tiers=tier_table(tiers, by_addr), excluded=excluded or "<li>None.</li>",
        universe=num(m.get("universe_size")), echarts=esc(echarts_src), data=safe_json(cd),
        hype=f"{m.get('hype_usd', 0):,.2f}")


def summary_md(m: dict, page_url: str | None) -> str:
    lines = [f"### 📊 Market dashboard · last {m.get('window_days')} days"]
    if page_url:
        lines.append(f"[Open the dashboard]({page_url})")
    lines += ["", "| Metric | Value | |", "|---|---|---|"]
    lines += [f"| {a} | **{b}** | {c} |" for a, b, c in kpis(m)]
    if m.get("notes"):
        lines += ["", "Missing panels: " + "; ".join(m["notes"])]
    return "\n".join(lines) + "\n"


PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Elysium market · last {days} days</title>
<style>
:root {{
  color-scheme: dark;
  --page:#0b0b0b; --surface:#191919; --ink:#efefef; --ink2:#9c9c9c; --grid:#303030; --axis:#474747;
  --ring:rgba(255,255,255,0.10); --up:#53c556; --down:#eb6263;
  --s1:#338ced; --s2:#e76624; --s3:#00a888; --s4:#d28e05; --s5:#e24d8b;
  --pos:#338ced; --neg:#eb6263; --o1:#1757ac; --o2:#338ced; --o3:#84b9f3;
  --tA:#338ced; --tB:#1b64be; --tC:#0e3d7e;
}}
@media (prefers-color-scheme: light) {{
  :root {{
    color-scheme: light;
    --page:#f9f9f9; --surface:#ffffff; --ink:#191919; --ink2:#666666; --grid:#e7e7e7; --axis:#c2c2c2;
    --ring:rgba(11,11,11,0.10); --up:#006c10; --down:#c73536;
    --s1:#257de0; --s2:#f47230; --s3:#00b894; --s4:#f2a600; --s5:#ee7fac;
    --pos:#257de0; --neg:#ec4647; --o1:#84b9f3; --o2:#338ced; --o3:#1757ac;
    --tA:#1b64be; --tB:#519ced; --tC:#9dc8f7;
  }}
}}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--page); color:var(--ink); font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif; }}
main {{ max-width:1280px; margin:0 auto; padding:24px 20px 48px; }}
header h1 {{ font-size:22px; margin:0 0 4px; font-weight:650; }}
.muted, .sub {{ color:var(--ink2); }}
.sub {{ font-size:12.5px; margin:2px 0 10px; }}
a {{ color:var(--s1); text-decoration:none; }} a:hover {{ text-decoration:underline; }}
.tiles {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:12px; margin:20px 0; }}
.tile, .card {{ background:var(--surface); border:1px solid var(--ring); border-radius:10px; }}
.tile {{ padding:14px 16px; }}
.tile .lab {{ color:var(--ink2); font-size:12px; text-transform:uppercase; letter-spacing:.04em; }}
.tile .val {{ font-size:26px; font-weight:650; margin:4px 0 2px; }}
.tile .sub {{ margin:0; }}
.charts {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,560px),1fr)); gap:16px; }}
.card {{ padding:16px 18px; }}
.card h2, section > h2 {{ font-size:15px; margin:0; font-weight:620; }}
.chart {{ height:300px; width:100%; }}
section.wide {{ margin-top:16px; overflow-x:auto; }}
table.grid {{ border-collapse:collapse; width:100%; font-size:13px; }}
.grid th, .grid td {{ padding:7px 8px; border-bottom:1px solid var(--grid); text-align:left; white-space:nowrap; }}
.grid td:nth-last-child(2):not(.n) {{ white-space:normal; }}
.grid th {{ color:var(--ink2); font-weight:560; position:sticky; top:0; background:var(--surface); }}
.sortable th {{ cursor:pointer; }} .sortable th:hover {{ color:var(--ink); }}
.n {{ text-align:right !important; font-variant-numeric:tabular-nums; }}
.up {{ color:var(--up); }} .down {{ color:var(--down); }} .flat {{ color:var(--ink2); }}
.tok b {{ color:var(--ink); }}
.chip {{ margin-left:6px; font-size:11px; color:var(--ink2); border:1px solid var(--ring); border-radius:999px; padding:0 6px; }}
.tier {{ display:inline-block; font-size:11.5px; font-weight:600; border-radius:999px; padding:1px 8px; color:#fff; }}
.tA {{ background:var(--tA); }} .tB {{ background:var(--tB); }} .tC {{ background:var(--tC); }}
.tC {{ color:var(--ink); }} .tx {{ background:transparent; color:var(--ink2); border:1px solid var(--ring); }}
.spark polyline {{ fill:none; stroke:var(--s1); stroke-width:1.6; }} .spark circle {{ fill:var(--s1); }}
.notes {{ background:var(--surface); border:1px solid var(--s4); border-radius:8px; padding:10px 28px; }}
h3 {{ font-size:14px; margin:18px 0 8px; }}
details {{ margin-top:16px; }} summary {{ cursor:pointer; color:var(--ink2); }}
footer {{ margin-top:28px; color:var(--ink2); font-size:12.5px; }}
</style>
</head>
<body>
<main>
<header>
  <h1>Elysium market · last {days} days</h1>
  <div class="muted">Generated {gen_utc} ({gen_local}) · HYPE ${hype} · {nav}</div>
</header>
{notes}
<div class="tiles">{tiles}</div>
<div class="charts">{panels}</div>

<section class="card wide">
  <h2>Top {top_n} tokens by market cap</h2>
  <p class="sub">Chosen from Agora's {universe} busiest and largest tokens, minus stale or distorted marks (listed at the bottom).
  7d: change over the window from our own snapshots; † = the token is younger than the window, so it's the change since launch.
  Tracked = the wallets this bot follows. Click a column to sort.</p>
  {top}
</section>

<section class="card wide">
  <h2>New launches in the ranking</h2>
  <p class="sub">Younger than the window. "From peak" is the drawdown from the highest market cap we recorded.</p>
  {new}
</section>

<section class="card wide">
  <h2>Product evidence tiers</h2>
  <p class="sub">How much evidence there is that the product works, not a price call. Maintained by hand in the wiki page "Product evidence tiers".</p>
  {tiers}
</section>

<details><summary>Left out of the rankings, and why</summary><ul>{excluded}</ul></details>

<footer>
  Data: Agora's public token API and this tracker's read-only database. Market caps are indicative, not executable.
  "Tracked" covers only the wallets this bot follows. * = the day is still running. Not financial advice.
</footer>
</main>
<script id="data" type="application/json">{data}</script>
<script src="{echarts}"></script>
<script>
(function () {{
  "use strict";
  // Sortable top table: numbers sort by value, text by text.
  document.querySelectorAll("table.sortable").forEach(function (tbl) {{
    tbl.querySelectorAll("th").forEach(function (th, i) {{
      th.addEventListener("click", function () {{
        var rows = Array.prototype.slice.call(tbl.tBodies[0].rows);
        var dir = th.dataset.dir === "desc" ? 1 : -1; th.dataset.dir = dir === 1 ? "asc" : "desc";
        var key = function (r) {{
          var t = r.cells[i].textContent.trim(), m = t.replace(/[,$†HYPE\\s]/g, "").match(/^([+−-]?)([\\d.]+)([KMB×%]?)/);
          if (!m) return t.toLowerCase();
          var v = parseFloat(m[2]) * ({{K:1e3, M:1e6, B:1e9, "×":100}}[m[3]] || 1);
          return m[1] === "" || m[1] === "+" ? v : -v;
        }};
        rows.sort(function (a, b) {{ var x = key(a), y = key(b); return (x > y ? 1 : x < y ? -1 : 0) * dir; }});
        rows.forEach(function (r) {{ tbl.tBodies[0].appendChild(r); }});
      }});
    }});
  }});
  if (!window.echarts) {{
    document.querySelectorAll(".chart").forEach(function (el) {{
      el.innerHTML = '<p class="muted">Charts need the ECharts file next to this page; the tables below still work.</p>';
      el.style.height = "auto";
    }});
    return;
  }}
  var D = JSON.parse(document.getElementById("data").textContent);
  var charts = [];
  function css(n) {{ return getComputedStyle(document.documentElement).getPropertyValue(n).trim(); }}
  function usd(v) {{
    var a = Math.abs(v);
    if (a >= 1e9) return "$" + (v / 1e9).toFixed(1) + "B";
    if (a >= 1e6) return "$" + (v / 1e6).toFixed(1) + "M";
    if (a >= 1e3) return "$" + (v / 1e3).toFixed(a >= 1e5 ? 0 : 1) + "K";
    return "$" + v.toFixed(0);
  }}
  function n0(v) {{ return Math.round(v).toLocaleString("en-US"); }}
  function draw() {{
    charts.forEach(function (c) {{ c.dispose(); }}); charts = [];
    var ink = css("--ink"), ink2 = css("--ink2"), grid = css("--grid"), axis = css("--axis"), surf = css("--surface");
    var S = [css("--s1"), css("--s2"), css("--s3"), css("--s4"), css("--s5")];
    var base = {{
      textStyle: {{ fontFamily: 'system-ui,-apple-system,"Segoe UI",sans-serif', color: ink2 }},
      grid: {{ left: 8, right: 16, top: 36, bottom: 8, containLabel: true }},
      tooltip: {{ backgroundColor: surf, borderColor: grid, textStyle: {{ color: ink }} }},
      legend: {{ top: 0, left: 0, textStyle: {{ color: ink2 }}, itemWidth: 12, itemHeight: 8 }},
      toolbox: {{ right: 0, top: -4, iconStyle: {{ borderColor: ink2 }},
                  feature: {{ dataView: {{ readOnly: true, title: "Table", lang: ["Data", "Close", "Refresh"],
                                          backgroundColor: surf, textColor: ink, textareaColor: surf, textareaBorderColor: grid,
                                          buttonColor: S[0] }} }} }},
      animationDuration: 300
    }};
    function cat(data, extra) {{ return Object.assign({{ type: "category", data: data, axisLine: {{ lineStyle: {{ color: axis }} }},
      axisTick: {{ show: false }}, axisLabel: {{ color: ink2 }} }}, extra || {{}}); }}
    function val(fmt, extra) {{ return Object.assign({{ type: "value", splitLine: {{ lineStyle: {{ color: grid }} }},
      axisLabel: {{ color: ink2, formatter: fmt }} }}, extra || {{}}); }}
    function bar(name, data, color, stack) {{ return {{ name: name, type: "bar", data: data, stack: stack, barMaxWidth: 26,
      itemStyle: {{ color: color, borderRadius: stack ? 0 : [4, 4, 0, 0], borderColor: surf, borderWidth: stack ? 1 : 0 }} }}; }}
    function mk(id, opt) {{
      var el = document.getElementById(id); if (!el) return;
      var c = echarts.init(el, null, {{ renderer: "canvas" }});
      c.setOption(Object.assign({{}}, base, opt)); charts.push(c);
    }}
    mk("c-hype", {{
      legend: {{ show: false }},
      tooltip: Object.assign({{}}, base.tooltip, {{ trigger: "axis", axisPointer: {{ type: "line" }},
        valueFormatter: function (v) {{ return "$" + v.toFixed(2); }} }}),
      xAxis: {{ type: "time", axisLine: {{ lineStyle: {{ color: axis }} }}, axisLabel: {{ color: ink2 }}, splitLine: {{ show: false }} }},
      yAxis: val(function (v) {{ return "$" + v; }}, {{ scale: true }}),
      series: [{{ name: "HYPE", type: "line", data: D.hype, showSymbol: false, lineStyle: {{ width: 2, color: S[0] }},
                 itemStyle: {{ color: S[0] }}, areaStyle: {{ color: S[0], opacity: 0.08 }} }}]
    }});
    mk("c-padvol", {{
      legend: {{ show: false }},
      tooltip: Object.assign({{}}, base.tooltip, {{ trigger: "item", valueFormatter: usd }}),
      grid: Object.assign({{}}, base.grid, {{ top: 28, right: 64 }}),
      xAxis: val(usd), yAxis: cat(D.padVol.map(function (p) {{ return p[0]; }}).reverse()),
      series: [{{ name: "24h volume", type: "bar", barMaxWidth: 18, data: D.padVol.map(function (p) {{ return p[1]; }}).reverse(),
                 itemStyle: {{ color: S[0], borderRadius: [0, 4, 4, 0] }},
                 label: {{ show: true, position: "right", color: ink2, formatter: function (p) {{ return usd(p.value); }} }} }}]
    }});
    mk("c-flow", {{
      tooltip: Object.assign({{}}, base.tooltip, {{ trigger: "axis", valueFormatter: function (v) {{ return n0(v) + " HYPE"; }} }}),
      xAxis: cat(D.days), yAxis: val(function (v) {{ return v >= 1000 ? (v / 1000) + "K" : v; }}),
      series: [bar("Bought", D.buyHype, S[0]), bar("Sold", D.sellHype, S[1])]
    }});
    mk("c-wallets", {{
      legend: {{ show: false }},
      tooltip: Object.assign({{}}, base.tooltip, {{ trigger: "axis" }}),
      xAxis: cat(D.days), yAxis: val(null),
      series: [bar("Active tracked wallets", D.wallets, S[0])]
    }});
    var lpNames = ["montra", "eleos", "ascend", "other"];
    mk("c-launches", {{
      tooltip: Object.assign({{}}, base.tooltip, {{ trigger: "axis" }}),
      xAxis: cat(D.days), yAxis: val(null),
      series: lpNames.map(function (k, i) {{ return bar(k, D.launches[k] || [], S[i], "lp"); }})
    }});
    mk("c-cards", {{
      tooltip: Object.assign({{}}, base.tooltip, {{ trigger: "axis" }}),
      xAxis: cat(D.days), yAxis: val(null),
      series: [bar("Trade cards", D.cards.trade, S[0], "c"), bar("Paper cards", D.cards.paper, S[1], "c"),
               bar("Other", D.cards.other, S[2], "c")]
    }});
    var ord = [css("--o1"), css("--o2"), css("--o3")];
    var svTotal = D.survival.reduce(function (a, b) {{ return a + b[1]; }}, 0) || 1;
    mk("c-survival", {{
      legend: {{ show: false }},
      tooltip: Object.assign({{}}, base.tooltip, {{ trigger: "item",
        formatter: function (p) {{ return p.name + ": " + n0(p.value) + " launches (" + (p.value / svTotal * 100).toFixed(1) + "%)"; }} }}),
      grid: Object.assign({{}}, base.grid, {{ top: 28, right: 96 }}),
      xAxis: val(null), yAxis: cat(D.survival.map(function (s) {{ return s[0]; }})),
      series: [{{ type: "bar", barMaxWidth: 24, data: D.survival.map(function (s, i) {{
                  return {{ value: s[1], itemStyle: {{ color: ord[i], borderRadius: [0, 4, 4, 0] }} }}; }}),
                 label: {{ show: true, position: "right", color: ink2,
                          formatter: function (p) {{ return n0(p.value) + " (" + (p.value / svTotal * 100).toFixed(1) + "%)"; }} }} }}]
    }});
    var movers = D.losers.slice().reverse().concat(D.gainers.slice().reverse())
      .filter(function (m, i, a) {{ return a.findIndex(function (x) {{ return x.sym === m.sym; }}) === i; }});
    movers.sort(function (a, b) {{ return a.v - b.v; }});
    var pos = css("--pos"), neg = css("--neg");
    mk("c-movers", {{
      legend: {{ show: false }},
      tooltip: Object.assign({{}}, base.tooltip, {{ trigger: "item",
        formatter: function (p) {{ var m = movers[p.dataIndex]; return m.sym + ": " + (m.v > 0 ? "+" : "") + m.v.toFixed(1) + "% · " + usd(m.mcap); }} }}),
      grid: Object.assign({{}}, base.grid, {{ top: 28 }}),
      xAxis: val(function (v) {{ return v + "%"; }}),
      yAxis: cat(movers.map(function (m) {{ return m.sym; }}), {{ axisLabel: {{ color: ink2, interval: 0 }} }}),
      series: [{{ type: "bar", barMaxWidth: 14, data: movers.map(function (m) {{
                  return {{ value: m.v, itemStyle: {{ color: m.v >= 0 ? pos : neg, borderRadius: m.v >= 0 ? [0, 4, 4, 0] : [4, 0, 0, 4] }} }}; }}) }}]
    }});
  }}
  draw();
  window.addEventListener("resize", function () {{ charts.forEach(function (c) {{ c.resize(); }}); }});
  var mq = window.matchMedia("(prefers-color-scheme: light)");
  if (mq.addEventListener) mq.addEventListener("change", draw);
}})();
</script>
</body>
</html>
"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--metrics", required=True, type=Path)
    ap.add_argument("--tiers", type=Path, help="wiki page with the product evidence table")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--echarts", default="echarts.min.js", help="ECharts script path, relative to the page")
    ap.add_argument("--summary-md", type=Path, help="also write the stat tiles as markdown (run summary)")
    ap.add_argument("--page-url", help="public URL of the page, for the summary link")
    ap.add_argument("--link", action="append", default=[], metavar="LABEL=URL", help="header link (repeatable)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")

    m = json.loads(args.metrics.read_text(encoding="utf-8"))
    if m.get("schema") != 1:
        log.error("unsupported metrics schema %r", m.get("schema"))
        return 2
    tiers = parse_tiers(args.tiers.read_text(encoding="utf-8")) if args.tiers and args.tiers.exists() else {}
    links = {}
    for item in args.link:
        label, _, url = item.partition("=")
        if url.startswith("https://"):
            links[label] = url
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render(m, tiers, echarts_src=args.echarts, links=links), encoding="utf-8")
    if args.summary_md:
        args.summary_md.write_text(summary_md(m, args.page_url), encoding="utf-8")
    log.info("dashboard: %d top tokens, %d tiers, %d bytes", len(m.get("top") or []), len(tiers), args.out.stat().st_size)
    return 0


if __name__ == "__main__":
    sys.exit(main())
