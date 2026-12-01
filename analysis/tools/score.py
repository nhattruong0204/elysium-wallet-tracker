#!/usr/bin/env python3
"""Deterministic part of the 4-hourly market analyst (docs/ANALYST.md on main).

Standard library only. Run from the root of a `reports` branch checkout:

    python3 analysis/tools/score.py run --window 2026-12-01/2300 \
        [--focus 0xabc,0xdef] [--avoid 0x123] [--dry-run]

It
  1. loads the window's recap (reports/<date>/<HHMM>.json, else the .md table as a fallback),
  2. classifies every token with rule R1 (green / amber / red) and prints a compact summary,
  3. appends one picks.jsonl line per new launch (universe) and per focus/avoid pick,
     idempotently (a re-run of the same window replaces that window's lines),
  4. scores every line whose +4 h / +24 h / +72 h checkpoint has a recap at or after it,
  5. rewrites analysis/scorecard.md (Wilson 95% intervals) and analysis/watch.txt.

Other subcommands: `classify --window ...` (print only), `pulse --window ...` (window stats
and the previous 6 windows), `score` (checkpoints + scorecard + watch only).

Every number that ends up in the analysis comes from here, so every window is measured the
same way. Changes to this file get a dated line in analysis/strategy.md's change log.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import re
import statistics
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

log = logging.getLogger("score")

RULE = "R1"
BKK = timezone(timedelta(hours=7))
HORIZONS = {"h4": 4, "h24": 24, "h72": 72}
DEAD_USD = 5_000
WATCH_MAX = 120
FARM_FUNDING_MIN = 15
GREEN_FB1H = 3
STALE_MIN = 60
SERIAL_LAUNCHES = 3
ADDR_RE = re.compile(r"0x[0-9a-fA-F]{40}")


@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def reports(self) -> Path:
        return self.root / "reports"

    @property
    def analysis(self) -> Path:
        return self.root / "analysis"

    @property
    def picks(self) -> Path:
        return self.analysis / "picks.jsonl"

    @property
    def scorecard(self) -> Path:
        return self.analysis / "scorecard.md"

    @property
    def watch(self) -> Path:
        return self.analysis / "watch.txt"


# ---------------------------------------------------------------- loading recaps
@dataclass
class Recap:
    key: str                     # "<date>/<HHMM>" in UTC+7, the window's end
    until: datetime              # UTC
    since: datetime | None
    source: str                  # "json" | "md"
    tokens: list[dict[str, Any]]
    watch: list[dict[str, Any]] = field(default_factory=list)
    paper: dict[str, Any] | None = None
    header: dict[str, Any] = field(default_factory=dict)

    def find(self, token: str, short: str | None = None) -> dict[str, Any] | None:
        t = token.lower() if token else None
        for row in self.tokens + self.watch:
            if t and (row.get("token") or "").lower() == t:
                return row
        if short:
            for row in self.tokens + self.watch:
                if row.get("short") == short:
                    return row
        return None


def key_to_until(key: str) -> datetime:
    d, hm = key.split("/")
    local = datetime.strptime(f"{d} {hm}", "%Y-%m-%d %H%M").replace(tzinfo=BKK)
    return local.astimezone(timezone.utc)


def until_to_key(until: datetime) -> str:
    loc = until.astimezone(BKK)
    return f"{loc:%Y-%m-%d}/{loc:%H%M}"


def short_addr(a: str | None) -> str | None:
    return f"{a[:6]}…{a[-4:]}".lower() if a and len(a) >= 10 else None


MONEY_RE = re.compile(r"\$([0-9.]+)([KMB]?)")
AGE_RE = re.compile(r"\((\d+)\s*([mhd])\s*old\)")


def parse_money(cell: str) -> float | None:
    m = MONEY_RE.search(cell or "")
    if not m:
        return None
    mult = {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[m.group(2)]
    return float(m.group(1)) * mult


def parse_age_min(cell: str) -> int | None:
    m = AGE_RE.search(cell or "")
    if not m:
        return 0 if MONEY_RE.search(cell or "") else None
    n, u = int(m.group(1)), m.group(2)
    return n * {"m": 1, "h": 60, "d": 1440}[u]


def parse_md(path: Path, key: str) -> Recap:
    """Fallback: the markdown table. Facts needed for R1 are absent, so every token is amber."""
    text = path.read_text(encoding="utf-8")
    until = key_to_until(key)
    head = {}
    m = re.search(r"\*\*(\d+) tokens\*\* got \*\*(\d+) cards\*\*: (\d+) BUY, (\d+) SELL, (\d+) other\. (\d+) of",
                  text)
    if m:
        head = dict(zip(("tokens", "cards", "buy", "sell", "other", "new"), map(int, m.groups())))
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        if not line.startswith("| ") or line.startswith("| Token") or line.startswith("|---"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 8:
            continue
        tok_cell, age, first, mc_card, ath, now, hold, cards = cells[:8]
        full = ADDR_RE.search(tok_cell)
        sym_m = re.match(r"\[?([^\]`]+?)\]?(?:\(|\s+`)", tok_cell)
        sh_m = re.search(r"`(0x[0-9a-fA-F]{4})…([0-9a-fA-F]{4})`", tok_cell)
        hold_m = re.match(r"(\d+) of (\d+)", hold)
        cb = re.match(r"(\d+) / (\d+)", cards)
        rows.append({
            "token": full.group(0).lower() if full else None,
            "short": f"{sh_m.group(1)}…{sh_m.group(2)}".lower() if sh_m else None,
            "symbol": sym_m.group(1).strip() if sym_m else tok_cell[:12],
            "launchpad": "montra" if "montramarkets.xyz" in tok_cell else None,
            "age": age.replace(" · new", ""), "new_in_window": "· new" in age,
            "first_card": {"at": first.split(" ")[0], "type": first.split(" ")[-1]},
            "cards": {"BUY": int(cb.group(1)), "SELL": int(cb.group(2))} if cb else {},
            "mc_card_usd": parse_money(mc_card), "ath_usd": parse_money(ath), "now_usd": parse_money(now),
            "now_snapshot_age_min": parse_age_min(now),
            "tracked_holding": int(hold_m.group(1)) if hold_m else None,
            "tracked_ever": int(hold_m.group(2)) if hold_m else None,
        })
    return Recap(key=key, until=until, since=until - timedelta(hours=4), source="md", tokens=rows,
                 header=head)


def parse_json(path: Path, key: str) -> Recap:
    d = json.loads(path.read_text(encoding="utf-8"))
    w = d.get("window") or {}
    until = datetime.fromisoformat(w["until"]) if w.get("until") else key_to_until(key)
    since = datetime.fromisoformat(w["since"]) if w.get("since") else None
    for row in (d.get("tokens") or []) + (d.get("watch") or []):
        row["short"] = short_addr(row.get("token"))
    return Recap(key=key, until=until, since=since, source="json", tokens=d.get("tokens") or [],
                 watch=d.get("watch") or [], paper=d.get("paper"))


def load_recap(p: Paths, key: str) -> Recap | None:
    base = p.reports / key
    js, md = base.with_suffix(".json"), base.with_suffix(".md")
    try:
        if js.exists():
            return parse_json(js, key)
    except (ValueError, KeyError) as e:
        log.warning("bad JSON %s (%s); trying markdown", js, e)
    if md.exists():
        return parse_md(md, key)
    return None


def all_keys(p: Paths) -> list[str]:
    keys = set()
    for f in p.reports.glob("*/*.*"):
        if f.suffix in (".json", ".md") and re.fullmatch(r"\d{4}", f.stem):
            keys.add(f"{f.parent.name}/{f.stem}")
    return sorted(keys, key=key_to_until)


# ---------------------------------------------------------------- R1 classification
def classify(row: dict[str, Any], recent_symbols: set[str]) -> tuple[str, list[str]]:
    reasons: list[str] = []
    mf = row.get("montra")
    lf = row.get("launch_funding") or {}
    fb = row.get("tracked_buyers_first_hour")
    if fb is not None:
        reasons.append(f"fb1h={fb}")
    # notes, not tiers
    if lf.get("funder_launches") is not None and lf.get("funder_launches", 0) >= SERIAL_LAUNCHES \
            and not lf.get("self_bridged") and not lf.get("service_funder"):
        reasons.append(f"serial({lf['funder_launches']})")
    if (row.get("symbol") or "").upper() in recent_symbols:
        reasons.append("copycat")
    age = row.get("now_snapshot_age_min")
    if age is not None and age > STALE_MIN:
        reasons.append("stale")
    if not mf:
        reasons.append("facts missing")
        return "amber", reasons
    recip = (mf.get("fee_recipient") or "")
    delay = lf.get("funded_min_before_launch")
    anti = mf.get("anti_snipe")
    farm_known = recip and delay is not None and anti is not None
    if farm_known and recip == "creator" and delay < FARM_FUNDING_MIN and not anti:
        reasons.insert(0, "farm")
        return "red", reasons
    away = bool(recip) and recip != "creator"
    social = bool(mf.get("website") or mf.get("x"))
    if not farm_known and not (away or anti):
        reasons.append("facts missing")          # cannot rule the farm pattern out
    healthy = bool((away or anti) and social)
    if healthy:
        reasons.insert(0, "healthy")
        if fb is not None and fb >= GREEN_FB1H:
            reasons.append("bundle unknown")
            return "green", reasons
    else:
        why = []
        if not (away or anti):
            why.append(f"fees→{recip or '?'}")
        if not social:
            why.append("no site/X")
        reasons.extend(why)
    return "amber", reasons


def recent_symbol_set(p: Paths, key: str, windows: int = 18) -> dict[str, set[str]]:
    """Symbols (upper) seen in the previous `windows` recaps, mapped to their addresses."""
    keys = [k for k in all_keys(p) if key_to_until(k) < key_to_until(key)][-windows:]
    seen: dict[str, set[str]] = {}
    for k in keys:
        r = load_recap(p, k)
        for row in (r.tokens if r else []):
            s = (row.get("symbol") or "").upper()
            if s:
                seen.setdefault(s, set()).add(row.get("token") or row.get("short") or "")
    return seen


# ---------------------------------------------------------------- picks
def read_picks(p: Paths) -> list[dict[str, Any]]:
    if not p.picks.exists():
        return []
    out = []
    for n, line in enumerate(p.picks.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            log.error("picks.jsonl line %d is not JSON; keeping it out of this run", n)
    return out


def write_picks(p: Paths, picks: list[dict[str, Any]]) -> None:
    tmp = p.picks.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(x, ensure_ascii=False, separators=(", ", ": ")) + "\n" for x in picks),
                   encoding="utf-8")
    tmp.replace(p.picks)


def classify_window(p: Paths, rec: Recap) -> list[dict[str, Any]]:
    seen = recent_symbol_set(p, rec.key)
    out = []
    for row in rec.tokens:
        addr = row.get("token") or row.get("short")
        sym = (row.get("symbol") or "").upper()
        others = {a for a in seen.get(sym, set()) if a and a != addr}
        tier, reasons = classify(row, {sym} if others else set())
        out.append({"row": row, "tier": tier, "reasons": reasons})
    return out


def build_lines(rec: Recap, classified: list[dict[str, Any]], focus: set[str], avoid: set[str],
                open_tokens: set[str]) -> list[dict[str, Any]]:
    lines = []
    for c in classified:
        row = c["row"]
        tok = row.get("token")
        if not tok:
            continue                                 # no full address → cannot be scored
        kind = "focus" if tok in focus else "avoid" if tok in avoid else "universe"
        if kind == "universe" and not row.get("new_in_window"):
            continue
        mc = row.get("now_usd")
        if kind != "universe" and mc is None:
            log.warning("%s has no price; not picked", tok)
            kind = "universe"
            if not row.get("new_in_window"):
                continue
        lines.append({
            "id": f"{rec.key}#{tok}", "window_until": rec.until.isoformat(), "token": tok,
            "symbol": row.get("symbol"), "kind": kind, "tier": c["tier"], "rule": RULE,
            "reasons": c["reasons"], "new_in_window": bool(row.get("new_in_window")),
            "mc_ref_usd": mc, "ath_ref_usd": row.get("ath_usd"),
            "mc_card_usd": row.get("mc_card_usd"),
            "fb1h": row.get("tracked_buyers_first_hour"),
            "fee_recipient": (row.get("montra") or {}).get("fee_recipient"),
            "source": rec.source, "paper_open": tok in open_tokens, "scores": {}})
    return lines


def merge_lines(existing: list[dict[str, Any]], new: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Idempotent: a line with the same id is replaced but keeps its scores."""
    by_id = {x["id"]: i for i, x in enumerate(existing)}
    out = list(existing)
    for line in new:
        if line["id"] in by_id:
            old = out[by_id[line["id"]]]
            line["scores"] = old.get("scores") or {}
            out[by_id[line["id"]]] = line
        else:
            by_id[line["id"]] = len(out)
            out.append(line)
    return out


# ---------------------------------------------------------------- scoring
def score_all(p: Paths, picks: list[dict[str, Any]], now: datetime) -> list[str]:
    keys = all_keys(p)
    cache: dict[str, Recap | None] = {}
    events = []
    for line in picks:
        wu = datetime.fromisoformat(line["window_until"])
        for h, hrs in HORIZONS.items():
            if h in line["scores"] and line["scores"][h] != "pending":
                continue
            cp = wu + timedelta(hours=hrs)
            k = next((k for k in keys if key_to_until(k) >= cp), None)
            if k is None:
                continue                            # checkpoint not reached / no recap yet
            if k not in cache:
                cache[k] = load_recap(p, k)
            rec = cache[k]
            row = rec.find(line["token"], short_addr(line["token"])) if rec else None
            ref = line.get("mc_ref_usd")
            if not row or row.get("now_usd") is None or not ref:
                # still unpriced; finalise as unpriced only when a later recap exists too
                if any(key_to_until(x) > key_to_until(k) for x in keys) or rec and rec.source == "json":
                    line["scores"][h] = "unpriced"
                    events.append(f"{line['symbol']} {h} unpriced")
                continue
            nowv, ath = row["now_usd"], row.get("ath_usd") or row["now_usd"]
            ath_ref = line.get("ath_ref_usd") or ref
            line["scores"][h] = {
                "at": k, "now_usd": nowv, "ret": round(nowv / ref - 1, 4),
                "new_high_2x": bool(ath >= 2 * ref and ath > ath_ref),
                "dead": nowv < DEAD_USD, "below_half": nowv < 0.5 * ref}
            s = line["scores"][h]
            events.append(f"{line['symbol']} [{line['kind']}/{line['tier']}] {h}: {s['ret']:+.0%}"
                          f"{' 2x' if s['new_high_2x'] else ''}{' dead' if s['dead'] else ''}")
    return events


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    ph = k / n
    den = 1 + z * z / n
    c = (ph + z * z / (2 * n)) / den
    hw = z * math.sqrt(ph * (1 - ph) / n + z * z / (4 * n * n)) / den
    return (max(0.0, c - hw), min(1.0, c + hw))


def fmt_share(k: int, n: int) -> str:
    if n == 0:
        return "–"
    lo, hi = wilson(k, n)
    return f"{k / n:.0%} ({lo:.0%}–{hi:.0%})"


def scorecard(p: Paths, picks: list[dict[str, Any]], now: datetime) -> str:
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for x in picks:
        for g in ((x["rule"], x["tier"], x["kind"]), (x["rule"], x["tier"], "all"),
                  (x["rule"], "all", x["kind"])):
            groups.setdefault(g, []).append(x)
    out = ["# Pick scorecard", "",
           f"Generated by `analysis/tools/score.py` at {now.astimezone(BKK):%Y-%m-%d %H:%M} (UTC+7). "
           "Method: `docs/ANALYST.md` on `main`. Shares carry 95% Wilson intervals. "
           "Returns are from `mc_ref` (market cap at the window's end the token was logged in). "
           "2× means a new high at least twice `mc_ref`; dead means under $5K.", "",
           f"Lines logged: {len(picks)} "
           f"(focus {sum(x['kind'] == 'focus' for x in picks)}, avoid {sum(x['kind'] == 'avoid' for x in picks)}, "
           f"universe {sum(x['kind'] == 'universe' for x in picks)}).", ""]
    for h in HORIZONS:
        out += [f"## +{HORIZONS[h]} h", "",
                "| Rule | Tier | Kind | n | Unpriced | Pending | Median return | 2× | Dead | Below half |",
                "|---|---|---|---|---|---|---|---|---|---|"]
        for g in sorted(groups, key=lambda g: (g[0], g[1] == "all", g[1], g[2] == "all", g[2])):
            xs = groups[g]
            sc = [x["scores"].get(h) for x in xs]
            done = [s for s in sc if isinstance(s, dict)]
            unp = sum(1 for s in sc if s == "unpriced")
            pend = sum(1 for s in sc if s is None or s == "pending")
            n = len(done)
            med = f"{statistics.median(s['ret'] for s in done):+.0%}" if done else "–"
            out.append(f"| {g[0]} | {g[1]} | {g[2]} | {n} | {unp} | {pend} | {med} | "
                       f"{fmt_share(sum(s['new_high_2x'] for s in done), n)} | "
                       f"{fmt_share(sum(s['dead'] for s in done), n)} | "
                       f"{fmt_share(sum(s['below_half'] for s in done), n)} |")
        out.append("")
    out += ["## Paper book comparison", "",
            "The paper book's own closed trades over the same days are summarised in each analysis file "
            "(section 7) from the JSON `paper` block; they are not mixed into the rows above.", ""]
    return "\n".join(out)


def write_watch(p: Paths, picks: list[dict[str, Any]], now: datetime) -> int:
    live = [x for x in picks if not isinstance(x["scores"].get("h72"), (dict, str))
            or x["scores"].get("h72") == "pending"]
    def age_h(x: dict[str, Any]) -> float:
        return (now - datetime.fromisoformat(x["window_until"])).total_seconds() / 3600
    first = [x for x in live if x["kind"] in ("focus", "avoid") and age_h(x) < 72]
    second = [x for x in live if x["kind"] == "universe" and x["tier"] in ("green", "red")]
    third = sorted((x for x in live if x["kind"] == "universe" and x["tier"] == "amber"),
                   key=lambda x: x["window_until"], reverse=True)
    seen, addrs = set(), []
    for x in first + second + third:
        a = x["token"].lower()
        if a not in seen and ADDR_RE.fullmatch(a):
            seen.add(a)
            addrs.append(a)
        if len(addrs) >= WATCH_MAX:
            break
    p.watch.write_text("# Tokens still being scored by the analyst, one address per line "
                       "(the card-report workflow prices them).\n" + "".join(a + "\n" for a in addrs),
                       encoding="utf-8")
    return len(addrs)


# ---------------------------------------------------------------- pulse
def pulse(rec: Recap) -> dict[str, Any]:
    toks = rec.tokens
    cards = {"BUY": 0, "SELL": 0}
    for r in toks:
        for k, v in (r.get("cards") or {}).items():
            cards[k] = cards.get(k, 0) + v
    def chg(r: dict[str, Any], ref: str) -> float | None:
        a, b = r.get(ref), r.get("now_usd")
        return b / a - 1 if a and b else None
    ws = [c for c in (chg(r, "mc_window_start_usd") for r in toks) if c is not None]
    cs = [c for c in (chg(r, "mc_card_usd") for r in toks) if c is not None]
    if rec.header:                                  # markdown header counts other card types too
        cards = {"BUY": rec.header.get("buy", 0), "SELL": rec.header.get("sell", 0),
                 "other": rec.header.get("other", 0)}
    return {
        "key": rec.key, "source": rec.source, "tokens": len(toks), "cards": sum(cards.values()),
        "buy": cards.get("BUY", 0), "sell": cards.get("SELL", 0),
        "new": sum(1 for r in toks if r.get("new_in_window")),
        "in_hype": round(sum(r.get("tracked_buy_hype_window") or 0 for r in toks), 1)
        if rec.source == "json" else None,
        "out_hype": round(sum(r.get("tracked_sell_hype_window") or 0 for r in toks), 1)
        if rec.source == "json" else None,
        "med_win_start_to_now": round(statistics.median(ws), 3) if ws else None,
        "med_card_to_now": round(statistics.median(cs), 3) if cs else None}


# ---------------------------------------------------------------- CLI
def addr_set(s: str | None) -> set[str]:
    return {a.lower() for a in ADDR_RE.findall(s or "")}


def cmd_classify(p: Paths, rec: Recap) -> list[dict[str, Any]]:
    cl = classify_window(p, rec)
    tiers = {"green": 0, "amber": 0, "red": 0}
    for c in cl:
        tiers[c["tier"]] += 1
    print(f"window {rec.key} source={rec.source} tokens={len(cl)} tiers={tiers}")
    for c in cl:
        r = c["row"]
        print(f"  {c['tier']:<5} {(r.get('symbol') or '?')[:10]:<10} {r.get('short') or '?':<14} "
              f"new={int(bool(r.get('new_in_window')))} card={r.get('mc_card_usd')} now={r.get('now_usd')} "
              f"ath={r.get('ath_usd')} hold={r.get('tracked_holding')}/{r.get('tracked_ever')} "
              f"in={r.get('tracked_buy_hype_window')} out={r.get('tracked_sell_hype_window')} "
              f"b/s={r.get('tracked_buyers_window')}/{r.get('tracked_sellers_window')} "
              f"why={','.join(c['reasons'])}")
    return cl


def main(argv: Iterable[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["run", "classify", "pulse", "score"])
    ap.add_argument("--window", help="<date>/<HHMM>, UTC+7 window end (default: newest recap)")
    ap.add_argument("--root", default=".", help="reports branch checkout")
    ap.add_argument("--focus", default="", help="comma-separated token addresses picked as paper focus")
    ap.add_argument("--avoid", default="", help="comma-separated token addresses on the avoid list")
    ap.add_argument("--now", help="ISO time to score against (default: now)")
    ap.add_argument("--dry-run", action="store_true", help="print, write nothing")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format="%(levelname)s %(message)s")
    p = Paths(Path(a.root))
    now = datetime.fromisoformat(a.now) if a.now else datetime.now(timezone.utc)
    keys = all_keys(p)
    key = a.window or (keys[-1] if keys else None)
    rec = load_recap(p, key) if key else None
    if a.cmd in ("run", "classify", "pulse") and rec is None:
        log.error("no recap for window %s", key)
        return 2

    if a.cmd == "pulse":
        prev = [k for k in keys if key_to_until(k) < rec.until][-6:]
        print(json.dumps(pulse(rec)))
        for k in prev:
            r = load_recap(p, k)
            if r:
                print(json.dumps(pulse(r)))
        return 0

    if a.cmd == "classify":
        cmd_classify(p, rec)
        return 0

    picks = read_picks(p)
    if a.cmd == "run":
        cl = cmd_classify(p, rec)
        open_tokens = {(x.get("token") or "").lower() for x in ((rec.paper or {}).get("open") or [])}
        new = build_lines(rec, cl, addr_set(a.focus), addr_set(a.avoid), open_tokens)
        before = len(picks)
        picks = merge_lines(picks, new)
        print(f"picks: {len(new)} lines for {rec.key} ({len(picks) - before} new), total {len(picks)}")
    events = score_all(p, picks, now)
    print(f"scored this run: {len(events)}")
    for e in events:
        print("  " + e)
    if a.dry_run:
        return 0
    write_picks(p, picks)
    p.scorecard.write_text(scorecard(p, picks, now), encoding="utf-8")
    n = write_watch(p, picks, now)
    print(f"watch.txt: {n} addresses")
    return 0


if __name__ == "__main__":
    sys.exit(main())
