"""🧠 Alert thesis: the case for and against a token, in a few checked lines.

BUY, cluster-buy and new-pool cards carry a short block (alerts.thesis, ALERTS_THESIS=off):

    🧠 Thesis · checked facts, not advice
    📣 “Hold the launchpad. M10 fees buy the top 10 Montra coins every 30 mins and …”
    ✅ 6 of 11 tracked wallets that bought still hold
    ✅ Launch bundle wallets (26% in 4) now hold <1%
    ✅ 1,043 holders
    ⚠️ 5% fee on every trade
    ⚠️ 41% below its $365K peak

Why both sides: the card is a prompt to act, and most ✅ rules have a ⚠️ twin that fires on
the opposite fact. A block that could only say "buy" would be a pitch, and our runner study
(docs/wiki/Yutori-YTR-investigation-2026-11-29.md, PR #155) found half of the tokens that peaked above
$500K later trading below 35% of that peak. The 📣 line is the project's own words, quoted
and HTML-escaped; nothing in it is checked.

Sources, cheapest first. Each is optional: a missing fact drops its line, never the alert.
  Montra card   fee, fee recipient, holders, graduation, burn, outside LPs, anti-snipe fee
                (the card the alert already fetched, from the market cache)
  our database  tracked wallets that bought, still hold, and their net HYPE flow over 24 h
                (muted and no-longer-tracked wallets left out); the robust market-cap peak
                (3rd-highest snapshot) and the first snapshot at $50K
  the chain     the launch transaction's receipt (whom the launch buy went to) and those
                wallets' balances now: read-only calls on a client with a short timeout, no
                retries and no sleeps, cached for chain_cache_s
  the web       the project's own site (does it list this contract? does it still say
                "CA soon"? its description and GitHub link) and that repo's age and commit
                count, fetched in the background through safehttp (SSRF guard), cached 6 h
Repeats: the full block once per token per repeat_s, and again when a new warning appears;
in between, one line with the strongest ✅ and ⚠️.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from html.parser import HTMLParser
from typing import Any

from . import safehttp
from .cards import esc
from .market import TokenInfo, is_montra

log = logging.getLogger(__name__)

WEI = 10 ** 18
TOPIC_TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
POOL_MANAGER = "0xe2e105d3f7209a9da11f83ccf3e7398a753823f1"   # custody of every v4 pool
BALANCE_OF = "0x70a08231"
SINKS = {"0x0000000000000000000000000000000000000000", "0x000000000000000000000000000000000000dead",
         POOL_MANAGER}
HYPE_QUOTES = {"HYPE", "WHYPE"}
MAX_BUNDLE = 40          # launch buyers whose balance is read
NET_HYPE = 10.0          # tracked net flow that earns a line, either way
_ADDR = re.compile(r"^0x[0-9a-f]{40}$")


# --- facts -> lines ---------------------------------------------------------------------------
@dataclass
class Facts:
    token: str
    now: float                              # wall clock, unix seconds
    launched_at: float | None = None
    pitch: str | None = None                # the project's own words, cleaned
    hype_usd: float | None = None
    mcap_hype: float | None = None
    vol24_hype: float | None = None
    # Montra card
    fee_pct: float | None = None
    fee_to: str | None = None               # creator | wallet | splitter | holders
    early_fee_pct: float | None = None
    early_window_s: int | None = None
    holders: int | None = None
    graduated: bool | None = None
    burned_pct: float | None = None
    outside_lps: int | None = None
    # our tracked wallets
    traders: int | None = None              # tracked wallets that ever bought it
    holding: int | None = None              # ... and still hold
    net_24h: float | None = None            # their HYPE bought minus sold, last 24 h
    buyers_24h: int | None = None
    # our market snapshots (HYPE-quoted tokens only)
    peak_hype: float | None = None
    peak_usd: float | None = None
    first_50k_at: float | None = None
    # the launch transaction
    bundle_pct: float | None = None         # supply the launch tx bought, every buyer
    others_n: int | None = None             # launch buyers other than the creator
    others_pct: float | None = None         # what they bought
    others_held_pct: float | None = None    # what they hold now
    others_held_exact: bool = False         # every one of them was checked
    creator_pct: float | None = None        # what the creator holds now
    serial: str | None = None               # serial-launcher warning (serial.py), as worded
    # the project's own pages
    site_lists_ca: bool | None = None
    site_ca_soon: bool | None = None
    repo: str | None = None
    repo_created_at: float | None = None
    repo_commits: int | None = None

    @property
    def age_s(self) -> float | None:
        return None if self.launched_at is None else max(0.0, self.now - self.launched_at)


@dataclass(frozen=True)
class Line:
    key: str            # rule id (repeat logic compares warnings by key, not by text)
    weight: int         # strongest first
    text: str           # plain text; escaped when rendered


def _usd0(v: float) -> str:
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if v >= div:
            x = v / div
            return f"${x:.1f}{suf}" if x < 10 else f"${x:.0f}{suf}"
    return f"${v:,.0f}"


def _hype(v: float) -> str:
    return f"{v:,.0f}" if v >= 100 else f"{v:,.1f}"


def _span(s: float) -> str:
    if s < 5400:
        return f"{max(1, round(s / 60))} min"
    if s < 2 * 86400:
        return f"{s / 3600:.1f} h"
    return f"{s / 86400:.0f} days"


def _pct1(x: float) -> str:
    """One decimal, rounding half up on the value as written (5.05 -> 5.1, not 5.0)."""
    return str(Decimal(str(x)).quantize(Decimal("0.1"), ROUND_HALF_UP))


def _date(ts: float) -> str:
    d = datetime.fromtimestamp(ts, timezone.utc)
    return f"{d:%b} {d.day}, {d.year}"


def compose(f: Facts) -> tuple[list[Line], list[Line]]:
    """(✅ lines, ⚠️ lines) for these facts, strongest first. Pure; thresholds are from the
    2026-11-29 runner study and the Eleos/Yutori investigations (module docstring)."""
    bull: list[Line] = []
    bear: list[Line] = []
    age = f.age_s
    days = None if age is None else age / 86400

    # tracked wallets: what the wallets we follow actually did
    if f.traders:
        if f.holding:
            verb = "holds" if f.holding == 1 else "hold"
            bull.append(Line("tracked_hold", 90 if f.holding >= 3 else 45,
                             f"{f.holding} of {f.traders} tracked wallets that bought still {verb}"))
        elif f.traders >= 3:
            bear.append(Line("tracked_exit", 85,
                             f"All {f.traders} tracked wallets that bought have sold"))
    if f.net_24h is not None:
        if f.net_24h >= NET_HYPE and (f.buyers_24h or 0) >= 2:
            bull.append(Line("tracked_inflow", 80,
                             f"Tracked wallets net bought {_hype(f.net_24h)} HYPE in 24 h"))
        elif f.net_24h <= -NET_HYPE:
            bear.append(Line("tracked_outflow", 80,
                             f"Tracked wallets net sold {_hype(-f.net_24h)} HYPE in 24 h"))

    # who paid for the creator (serial.py): one wallet behind many launches
    if f.serial:
        bear.append(Line("serial_launcher", 97, f.serial))

    # the launch transaction
    if f.others_held_pct is not None and f.others_held_pct >= 5:
        bear.append(Line("bundle_held", 95, f"Launch bundle still holds {f.others_held_pct:.0f}% "
                                            f"({f.others_n} wallets)"))
    elif (f.others_pct is not None and f.others_pct >= 5 and f.others_held_exact
          and f.others_held_pct is not None and f.others_held_pct < 1):
        bull.append(Line("bundle_gone", 60, f"Launch bundle wallets ({f.others_pct:.0f}% in "
                                            f"{f.others_n}) now hold <1%"))
    elif f.others_n == 0 and f.bundle_pct is not None and f.bundle_pct <= 5:
        bull.append(Line("no_bundle", 55, "No bundle in the launch transaction"))
    if f.creator_pct is not None and f.creator_pct >= 5:
        bear.append(Line("dev_bag", 75, f"The creator holds {_pct1(f.creator_pct)}%"))

    # the project's own pages
    if f.site_lists_ca:
        bull.append(Line("site_ca", 65, "Project site lists this contract"))
    elif f.site_ca_soon:
        bear.append(Line("ca_soon", 90, "Project site still says “CA soon”: verify "
                                        "the contract"))
    if f.repo and f.repo_created_at and f.launched_at:
        lead = f.launched_at - f.repo_created_at
        if lead < -600:
            bear.append(Line("repo_new", 60,
                             f"GitHub repo created {_span(-lead)} after the launch"))
        elif lead >= 3 * 86400 or (f.repo_commits or 0) >= 20:
            n = f" ({f.repo_commits:,} commits)" if f.repo_commits else ""
            bull.append(Line("repo_old", 50,
                             f"Code on GitHub since {_date(f.repo_created_at)}{n}"))

    # market-cap path
    if f.peak_hype and f.mcap_hype and f.peak_usd and f.peak_usd >= 30_000:
        r = f.mcap_hype / f.peak_hype
        if r <= 0.5:
            bear.append(Line("drawdown", 55,
                             f"{(1 - r) * 100:.0f}% below its {_usd0(f.peak_usd)} peak"))
        elif r >= 0.7 and days is not None and days >= 3 and f.peak_usd >= 100_000:
            where = ("at its high" if r >= 0.97 else
                     f"within {(1 - r) * 100:.0f}% of its {_usd0(f.peak_usd)} peak")
            bull.append(Line("survivor", 50, f"{days:.0f} days old and {where}"))
    if f.first_50k_at and f.launched_at and days is not None and days <= 2:
        m = (f.first_50k_at - f.launched_at) / 60
        if 0 <= m <= 30:
            bull.append(Line("fast_start", 50, f"Reached $50K within {max(1, round(m))} min "
                                               "of launch"))
    if (f.mcap_hype and f.vol24_hype and f.hype_usd and days is not None and days >= 0.5
            and f.mcap_hype * f.hype_usd >= 10_000):
        x = f.vol24_hype / f.mcap_hype
        if x >= 5:
            bear.append(Line("churn", 55, f"24 h volume is {x:.0f}× market cap: heavy churn"))

    # Montra card
    if f.fee_pct is not None:
        if f.fee_pct <= 1:
            bull.append(Line("low_fee", 45, f"Low {f.fee_pct:g}% fee"))
        elif f.fee_pct >= 5:
            bear.append(Line("high_fee", 50, f"{f.fee_pct:g}% fee on every trade"))
    if f.fee_to == "holders":
        bull.append(Line("fees_to_holders", 40, "Trading fees are paid to holders"))
    if f.holders is not None:
        if f.holders >= 1000:
            bull.append(Line("holders", 50, f"{f.holders:,} holders"))
        elif f.holders < 100 and days is not None and days >= 3:
            bear.append(Line("few_holders", 45,
                             f"Only {f.holders} holders after {days:.0f} days"))
    if f.graduated is False and days is not None and days >= 3:
        bear.append(Line("not_graduated", 35, f"Not graduated after {days:.0f} days"))
    if f.outside_lps is not None and f.outside_lps >= 20:
        bull.append(Line("outside_lp", 30, f"{f.outside_lps} outside LP positions"))
    if f.burned_pct is not None and f.burned_pct >= 1:
        bull.append(Line("burned", 25, f"{f.burned_pct:.1f}% of supply burned"))
    if (f.early_fee_pct is not None and f.early_fee_pct >= 50 and f.early_window_s
            and days is not None and days < 1):
        bull.append(Line("anti_snipe", 30, f"Launched with a {f.early_fee_pct:.0f}% anti-snipe "
                                           f"fee for {f.early_window_s} s"))
    if age is not None and age < 3600:
        bear.append(Line("brand_new", 30,
                         f"Launched {max(1, round(age / 60))} min ago: no track record"))

    def order(xs: list[Line]) -> list[Line]:
        return sorted(xs, key=lambda x: (-x.weight, x.key))
    return order(bull), order(bear)


def quote(lines: list[str]) -> list[str]:
    """Wrap lines in one Telegram quote block, like the trader banner: set apart on the card
    and selectable as one piece, so the thesis is quick to spot and to copy (owner,
    2026-12-01)."""
    if not lines:
        return []
    return [f"<blockquote>{lines[0]}", *lines[1:-1], f"{lines[-1]}</blockquote>"] \
        if len(lines) > 1 else [f"<blockquote>{lines[0]}</blockquote>"]


def render(pitch: str | None, bull: list[Line], bear: list[Line], *, compact: bool) -> list[str]:
    """Telegram HTML lines in a quote block (every external string escaped)."""
    if compact:
        bits = ([f"✅ {esc(bull[0].text)}"] if bull else []) + \
               ([f"⚠️ {esc(bear[0].text)}"] if bear else [])
        return quote([f"🧠 {' · '.join(bits)}"]) if bits else []
    if not (pitch or bull or bear):
        return []
    out = ["🧠 <b>Thesis</b> · <i>checked facts, not advice</i>"]
    if pitch:
        out.append(f"📣 <i>“{esc(pitch)}”</i>")
    out += [f"✅ {esc(x.text)}" for x in bull]
    out += [f"⚠️ {esc(x.text)}" for x in bear]
    return quote(out)


_URL = re.compile(r"https?://\S+|www\.\S+", re.I)
_JUNK = re.compile(r"^(?:created|launched|made|deployed|minted)\s+(?:on|with|via|at)\b", re.I)


def clean_pitch(s: Any, limit: int = 160) -> str | None:
    """The project's description as one printable line, without URLs; None for filler such
    as "Created on https://…" or a bare name."""
    if not isinstance(s, str):
        return None
    s = _URL.sub(" ", s)
    s = "".join(ch if ch.isprintable() else " " for ch in s)
    s = re.sub(r"\s+", " ", s).strip(" -–—·|:,;")
    if len(s) < 12 or _JUNK.match(s):
        return None
    if len(s) > limit:
        s = s[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-–—·") + "…"
    return s


def _num(*vals: Any) -> float | None:
    for v in vals:
        try:
            if v is not None and v != "":
                return float(v)
        except (TypeError, ValueError):
            continue
    return None


def _int(*vals: Any) -> int | None:
    x = _num(*vals)
    return None if x is None else int(x)


def apply_card(f: Facts, card: dict) -> None:
    """Fill `f` from a Montra token card (montramarkets.xyz/docs/api)."""
    pool = card.get("pool") or {}
    stats = card.get("stats") or {}
    grad = card.get("graduation") or {}
    liq = card.get("liquidity") or {}
    meta = card.get("metadata") or {}
    pips = _num(pool.get("totalFeePips"), card.get("totalFeePips"))
    if pips is not None:
        f.fee_pct = pips / 10_000
    if card.get("recipientKind"):
        f.fee_to = str(card["recipientKind"]).strip().lower()
    early = _num(pool.get("earlyBuyFeeStartPips"))
    if early:
        f.early_fee_pct = early / 10_000
        f.early_window_s = _int(pool.get("earlyBuyFeeWindow"))
    holders = _int(card.get("holders"))
    if holders is not None:
        f.holders = holders
    if grad.get("stage"):
        f.graduated = str(grad["stage"]).lower() == "graduated"
    supply = _num(card.get("supply"))
    burned = _num(stats.get("burnedTokens"), card.get("burned"))
    if supply and burned is not None:
        f.burned_pct = 100 * burned / supply
    f.outside_lps = _int(liq.get("outsidePositions"))
    launched = _num(card.get("launchedAt"))
    if launched:
        f.launched_at = launched / 1000 if launched > 1e11 else launched
    f.pitch = f.pitch or clean_pitch(card.get("description") or meta.get("description"))


def card_quote(card: dict | None, info: TokenInfo | None) -> str | None:
    q = ((card or {}).get("quote") or {}).get("symbol") or (info.quote if info else None)
    return str(q).upper() if q else None


# --- the launch transaction -------------------------------------------------------------------
def _pad(addr: str) -> str:
    return addr[2:].rjust(64, "0")


def launch_bundle(rpc: Any, token: str, card: dict, deadline: float,
                  clock: Callable[[], float] = time.monotonic) -> dict | None:
    """Who the launch transaction bought for, and what they hold now.

    Token transfers out of the PoolManager in that transaction are the launch buy; a
    recipient that passed its tokens on in the same transaction (a router, or a creator
    seeding wallets) is replaced by whom it passed them to. Balances come from balanceOf at
    the latest block. None when the card has no launch transaction or supply."""
    supply = _int(card.get("supply"))
    ltx = card.get("launchTx")
    creator = str(card.get("creator") or "").lower() or None
    if not supply or not isinstance(ltx, str) or not ltx.startswith("0x"):
        return None
    receipt = rpc.call("eth_getTransactionReceipt", [ltx]) or {}
    moves: list[tuple[str, str, int]] = []
    for lg in receipt.get("logs") or []:
        tp = [str(x).lower() for x in (lg.get("topics") or [])]
        if str(lg.get("address") or "").lower() != token or len(tp) != 3 or tp[0] != TOPIC_TRANSFER:
            continue
        try:
            moves.append(("0x" + tp[1][-40:], "0x" + tp[2][-40:], int(lg.get("data") or "0x0", 16)))
        except ValueError:
            continue
    got: dict[str, int] = defaultdict(int)
    for frm, to, v in moves:
        if frm == POOL_MANAGER and to not in SINKS:
            got[to] += v
    out: dict[str, int] = defaultdict(int)
    for a, v in got.items():
        fwd = [(to, x) for frm, to, x in moves if frm == a and to not in SINKS and to != a]
        for to, x in fwd:
            out[to] += x
        rest = v - sum(x for _, x in fwd)
        if rest > 0:
            out[a] += rest
    others = sorted((a for a in out if a != creator), key=lambda a: -out[a])
    res: dict[str, Any] = {
        "bundle_pct": 100 * sum(out.values()) / supply, "others_n": len(others),
        "others_pct": 100 * sum(out[a] for a in others) / supply}
    ask = others[:MAX_BUNDLE] + ([creator] if creator else [])
    res["complete"] = not ask             # nothing to read, or set below once balances are in
    if not ask or clock() > deadline:
        return res
    answers = rpc.batch([("eth_call", [{"to": token, "data": BALANCE_OF + _pad(a)}, "latest"])
                         for a in ask])
    bal: dict[str, int] = {}
    for a, r in zip(ask, answers, strict=False):
        if isinstance(r, str) and r.startswith("0x"):
            bal[a] = int(r, 16) if len(r) > 2 else 0
    seen = [a for a in others[:MAX_BUNDLE] if a in bal]
    if others and seen:
        res["others_held_pct"] = 100 * sum(bal[a] for a in seen) / supply
        res["others_held_exact"] = len(seen) == len(others)
    if creator and creator in bal:
        res["creator_pct"] = 100 * bal[creator] / supply
    # every balance read: cacheable. A partial read (a node refusing some batch items) is
    # used for this alert only, and the next alert asks again.
    res["complete"] = len(bal) == len(ask)
    return res


# --- the project's own site and repo ----------------------------------------------------------
_CA_SOON = re.compile(
    r"\b(?:CA|contract(?:\s+address)?)\s*[:：\-–—]?\s*(?:is\s+)?"
    r"(?:coming\s+soon|soon|tba|tbd|tbc|not\s+(?:yet\s+)?live)\b(?!\s+to\b)", re.I)
_GH = re.compile(r"^https?://(?:www\.)?github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})/"
                 r"([A-Za-z0-9._-]{1,100})", re.I)
_GH_RESERVED = {"about", "apps", "collections", "enterprise", "features", "join", "login",
                "marketplace", "orgs", "pricing", "settings", "site", "sponsors", "topics",
                "trending"}


class _Scan(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.hrefs: list[str] = []
        self.text: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        d = {k.lower(): (v or "") for k, v in attrs}
        if tag in ("script", "style"):
            self._skip += 1
        elif tag == "meta":
            k = (d.get("name") or d.get("property") or "").lower()
            if k in ("description", "og:description", "twitter:description") and d.get("content"):
                self.meta.setdefault(k, d["content"])
        elif tag == "a" and d.get("href"):
            self.hrefs.append(d["href"].strip())

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.text.append(data)


@dataclass(frozen=True)
class SiteFacts:
    description: str | None = None
    lists_ca: bool = False
    ca_soon: bool = False
    repo: str | None = None                 # owner/name


def parse_site(html_text: str, token: str) -> SiteFacts:
    """What a project's home page says about this token. Pure."""
    scan = _Scan()
    try:
        scan.feed(html_text)
        scan.close()
    except Exception:  # noqa: BLE001 - a page we cannot parse tells us nothing
        log.debug("thesis: unparsable page", exc_info=True)
    desc = next((clean_pitch(scan.meta[k]) for k in ("og:description", "description",
                                                     "twitter:description") if k in scan.meta),
                None)
    repo = None
    for h in scan.hrefs:
        m = _GH.match(h)
        if m and m.group(1).lower() not in _GH_RESERVED:
            name = re.sub(r"\.git$", "", m.group(2), flags=re.I)
            if name and name not in (".", ".."):
                repo = f"{m.group(1)}/{name}"
                break
    text = " ".join(scan.text)
    return SiteFacts(description=desc, lists_ca=token.lower() in html_text.lower(),
                     ca_soon=bool(_CA_SOON.search(text)), repo=repo)


@dataclass(frozen=True)
class WebFacts:
    site: SiteFacts | None = None
    repo_created_at: float | None = None
    repo_commits: int | None = None


def _iso(s: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


class WebChecker:
    """The project's site and GitHub repo, checked in background threads.

    `get` never waits longer than it is told: a fresh check may be waited for (the first
    alert of a token), a running one never is. Results are cached for cache_s (failures for
    fail_cache_s). GitHub's API allows 60 unauthenticated calls an hour per IP: at most
    gh_per_hour calls are made, and a 403/429 pauses GitHub until its reset time."""

    def __init__(self, *, cache_s: float = 21600.0, fail_cache_s: float = 1800.0,
                 workers: int = 2, max_pending: int = 6, gh_per_hour: int = 40,
                 fetch: Callable[..., safehttp.Page | None] = safehttp.safe_get,
                 clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time):
        self.cache_s, self.fail_cache_s = cache_s, fail_cache_s
        self.workers, self.max_pending, self.gh_per_hour = workers, max_pending, gh_per_hour
        self.fetch, self.clock, self.wall = fetch, clock, wall
        self._jobs: dict[str, tuple[float, Future]] = {}
        self._pool: ThreadPoolExecutor | None = None
        self._lock = threading.Lock()               # GitHub state, shared by the workers
        self._repos: dict[str, tuple[float, tuple[float | None, int | None] | None]] = {}
        self._gh_calls: list[float] = []
        self._gh_paused_until = 0.0

    def _executor(self) -> ThreadPoolExecutor:
        if self._pool is None:
            self._pool = ThreadPoolExecutor(self.workers, thread_name_prefix="thesis-web")
        return self._pool

    def close(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)

    @staticmethod
    def _result(fut: Future) -> WebFacts | None:
        try:
            return fut.result(timeout=0)
        except Exception:  # noqa: BLE001 - unfinished, cancelled or failed: nothing known
            return None

    def _ttl(self, fut: Future) -> float:
        if fut.cancelled() or fut.exception() is not None or fut.result() is None:
            return self.fail_cache_s
        return self.cache_s

    def get(self, token: str, url: str, wait_s: float = 0.0) -> WebFacts | None:
        now = self.clock()
        job = self._jobs.get(token)
        fresh = False
        if job is None or (job[1].done() and now - job[0] >= self._ttl(job[1])):
            if sum(1 for _, f in self._jobs.values() if not f.done()) >= self.max_pending:
                # a burst of new tokens: skip (a stale answer beats none), ask again next time
                return self._result(job[1]) if job is not None else None
            job = (now, self._executor().submit(self._check, token, url))
            self._jobs[token] = job
            fresh = True
            if len(self._jobs) > 2000:
                for k in sorted(self._jobs, key=lambda k: self._jobs[k][0])[:1000]:
                    if self._jobs[k][1].done():
                        del self._jobs[k]
        try:
            return job[1].result(timeout=wait_s if fresh else 0)
        except FutureTimeout:
            return None
        except Exception:  # noqa: BLE001 - logged in _check
            return None

    def _check(self, token: str, url: str) -> WebFacts | None:
        try:
            page = self.fetch(url)
        except safehttp.Blocked as e:
            log.info("thesis: not fetching the site of %s: %s", token, e)
            return None
        if page is None or page.status != 200 or "html" not in page.content_type.lower():
            return None
        site = parse_site(page.text(), token)
        created = commits = None
        if site.repo:
            created, commits = self._repo(site.repo) or (None, None)
        return WebFacts(site=site, repo_created_at=created, repo_commits=commits)

    # -- GitHub
    def _gh_budget(self, n: int) -> bool:
        with self._lock:
            now = self.clock()
            if now < self._gh_paused_until:
                return False
            self._gh_calls = [t for t in self._gh_calls if now - t < 3600]
            if len(self._gh_calls) + n > self.gh_per_hour:
                return False
            self._gh_calls += [now] * n
            return True

    def _gh(self, path: str) -> safehttp.Page | None:
        try:
            page = self.fetch(f"https://api.github.com{path}", max_bytes=200_000,
                              accept="application/vnd.github+json",
                              headers={"X-GitHub-Api-Version": "2022-11-28"})
        except safehttp.Blocked:
            return None
        if page is not None and page.status in (403, 429):
            reset = _num(page.headers.get("x-ratelimit-reset"))
            wait = min(3600.0, max(60.0, (reset - self.wall()) if reset else 3600.0))
            with self._lock:
                self._gh_paused_until = self.clock() + wait
            log.info("thesis: GitHub rate limit, pausing repo checks for %.0f s", wait)
            return None
        return page

    def _repo(self, slug: str) -> tuple[float | None, int | None] | None:
        """(created_at, commits on the default branch) of github.com/<slug>, cached."""
        key = slug.lower()
        with self._lock:
            hit = self._repos.get(key)
            if hit and self.clock() - hit[0] < self.cache_s:
                return hit[1]
        if not self._gh_budget(2):
            return None
        page = self._gh(f"/repos/{slug}")
        if page is None:
            return None
        res: tuple[float | None, int | None] | None = None
        if page.status == 200:
            try:
                meta = json.loads(page.text())
            except ValueError:
                meta = {}
            created = _iso(meta.get("created_at")) if isinstance(meta, dict) else None
            commits = None
            cp = self._gh(f"/repos/{slug}/commits?per_page=1")
            if cp is not None and cp.status == 200:
                m = re.search(r"[?&]page=(\d+)>;\s*rel=\"last\"", cp.headers.get("link", ""))
                if m:
                    commits = int(m.group(1))
                else:
                    try:
                        commits = len(json.loads(cp.text()))
                    except ValueError:
                        commits = None
            elif cp is not None and cp.status == 409:     # empty repository
                commits = 0
            res = (created, commits)
        with self._lock:
            self._repos[key] = (self.clock(), res)
            if len(self._repos) > 2000:
                self._repos.clear()
        return res


def site_url(card: dict | None, info: TokenInfo | None) -> str | None:
    """The token's own https website from its Montra metadata, else Agora's link."""
    for u in (((card or {}).get("metadata") or {}).get("website"),
              info.website_url if info else None):
        if isinstance(u, str) and u.strip().lower().startswith("https://"):
            return u.strip()
    return None


# --- the builder ------------------------------------------------------------------------------
@dataclass(frozen=True)
class _Shown:
    at: float                   # when the full block was last rendered
    row_id: Any                 # for that alert (a retry of it renders the full block again)
    bears: frozenset[str]       # warnings shown in full during this window


class ThesisBuilder:
    """Facts for one token from every source in the module docstring, within budget_s, and
    the lines for one alert (full or compact). Called from the notifier's thread only."""

    BULL, BEAR = 3, 3

    def __init__(self, store: Any, market: Any, rpc: Any, *,
                 tracked: Callable[[], Iterable[str]], muted: Iterable[str] = (),
                 repeat_s: float = 21600.0, budget_s: float = 2.5,
                 web: WebChecker | None = None, web_wait_s: float = 1.5,
                 db_cache_s: float = 120.0, chain_cache_s: float = 600.0,
                 cooldown_s: float = 60.0, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time, serial: Any = None):
        self.store, self.market, self.rpc = store, market, rpc
        self.serial = serial                # serial.SerialTracer: reads only, traces elsewhere
        self.tracked, self.muted = tracked, frozenset(a.lower() for a in muted)
        self.repeat_s, self.budget_s = repeat_s, budget_s
        self.web, self.web_wait_s = web, web_wait_s
        self.db_cache_s, self.chain_cache_s, self.cooldown_s = db_cache_s, chain_cache_s, cooldown_s
        self.clock, self.wall = clock, wall
        self._shown: dict[str, _Shown] = {}
        self._db: dict[str, tuple[float, tuple[list[dict], dict | None]]] = {}
        self._chain: dict[str, tuple[float, dict | None]] = {}
        self._db_down = self._rpc_down = float("-inf")

    # -- public
    def block(self, row_id: Any, payload: dict, info: TokenInfo | None) -> list[str]:
        """The lines for this alert: the full block or the one-line form (see _full)."""
        return self.block_forms(row_id, payload, info)[0]

    def block_forms(self, row_id: Any, payload: dict, info: TokenInfo | None
                    ) -> tuple[list[str], list[str]]:
        """(the lines for this alert, the one-line form for a card with no room left)."""
        token = str(payload.get("token") or "").lower()
        if not _ADDR.match(token):
            return [], []
        f = self.facts(token, info)
        bull, bear = compose(f)
        bull, bear = bull[:self.BULL], bear[:self.BEAR]
        short = render(f.pitch, bull, bear, compact=True)
        full = self._full(token, row_id, {x.key for x in bear})
        return (render(f.pitch, bull, bear, compact=False) if full else short), short

    def facts(self, token: str, info: TokenInfo | None) -> Facts:
        deadline = self.clock() + self.budget_s
        rate = _safe(lambda: self.market.hype_usd())
        f = Facts(token=token, now=self.wall(), hype_usd=rate)
        if info is not None:
            f.mcap_hype, f.vol24_hype, f.holders = info.mcap_hype, info.vol_24h_hype, info.holders
            f.launched_at = float(info.created_at) if info.created_at else None
        card = self._card(token, info)
        if card:
            apply_card(f, card)
        self._from_db(f, token, card, info)
        if self.serial is not None and (card is not None or (info and is_montra(info))):
            f.serial = _safe(lambda: self.serial.text(token))
        if card and self.clock() < deadline:
            self._from_chain(f, token, card, deadline)
        if self.web is not None:
            url = site_url(card, info)
            w = self.web.get(token, url, self.web_wait_s) if url else None
            if w is not None:
                self._apply_web(f, w)
        return f

    # -- steps
    def _card(self, token: str, info: TokenInfo | None) -> dict | None:
        montra = getattr(self.market, "montra", None)
        if montra is None or (info is not None and not is_montra(info)):
            return None
        card = _safe(lambda: montra.card(token))
        return card if isinstance(card, dict) else None

    def _from_db(self, f: Facts, token: str, card: dict | None, info: TokenInfo | None) -> None:
        now = self.clock()
        hit = self._db.get(token)
        if hit and now - hit[0] < self.db_cache_s:
            rows, path = hit[1]
        else:
            if now < self._db_down:
                return
            hype_quoted = card_quote(card, info) in HYPE_QUOTES
            try:
                rows = self.store.thesis_wallet_flows(token)
                path = self.store.thesis_price_path(
                    token, 50_000 / f.hype_usd if f.hype_usd else None) if hype_quoted else None
            except Exception:  # noqa: BLE001 - the alert goes out without these lines
                log.warning("thesis: database facts for %s failed", token, exc_info=True)
                self._db_down = now + self.cooldown_s
                return
            self._db[token] = (now, (rows, path))
            if len(self._db) > 1000:
                self._db.clear()
        tracked = {a.lower() for a in (_safe(self.tracked) or ())}
        if tracked:     # empty before the first refresh: then nothing can be said
            keep = [r for r in rows if r["wallet"] in tracked and r["wallet"] not in self.muted]
            buyers = [r for r in keep if r["ever"]]
            f.traders = len(buyers)
            f.holding = sum(1 for r in buyers if r["holds"])
            f.net_24h = sum(r["bought"] - r["sold"] for r in keep) / WEI
            f.buyers_24h = sum(1 for r in keep if r["recent"])
        if path:
            f.peak_hype = path["peak_hype"]
            rate = path.get("rate") or f.hype_usd
            f.peak_usd = f.peak_hype * rate if rate else None
            f.first_50k_at = path.get("first_at")

    def _from_chain(self, f: Facts, token: str, card: dict, deadline: float) -> None:
        now = self.clock()
        hit = self._chain.get(token)
        if hit and now - hit[0] < self.chain_cache_s:
            res = hit[1]
        else:
            if now < self._rpc_down:
                return
            try:
                res = launch_bundle(self.rpc, token, card, deadline, self.clock)
            except Exception as e:  # noqa: BLE001 - optional facts
                log.info("thesis: launch facts for %s unavailable: %s", token, type(e).__name__)
                self._rpc_down = now + self.cooldown_s
                return
            if res is None or res.get("complete"):     # balances skipped: ask again next time
                self._chain[token] = (now, res)
                if len(self._chain) > 1000:
                    self._chain.clear()
        if not res:
            return
        for k in ("bundle_pct", "others_n", "others_pct", "others_held_pct",
                  "others_held_exact", "creator_pct"):
            if k in res:
                setattr(f, k, res[k])

    @staticmethod
    def _apply_web(f: Facts, w: WebFacts) -> None:
        if w.site is not None:
            f.site_lists_ca, f.site_ca_soon, f.repo = w.site.lists_ca, w.site.ca_soon, w.site.repo
            if w.site.description and len(w.site.description) >= 25:
                f.pitch = w.site.description      # the site's own summary beats the card's
        f.repo_created_at, f.repo_commits = w.repo_created_at, w.repo_commits

    def _full(self, token: str, row_id: Any, bears: set[str]) -> bool:
        """Full block: first alert of the token in repeat_s, a retry of that alert, or a
        warning not shown in full yet in this window. Otherwise the one-line form."""
        now = self.clock()
        st = self._shown.get(token)
        if st is not None and row_id is not None and st.row_id == row_id:
            return True
        live = st is not None and now - st.at < self.repeat_s
        if live and st is not None and bears <= st.bears:
            return False
        seen = st.bears if live and st is not None else frozenset()
        self._shown[token] = _Shown(now, row_id, frozenset(bears) | seen)
        if len(self._shown) > 4000:
            for k in sorted(self._shown, key=lambda k: self._shown[k].at)[:2000]:
                del self._shown[k]
        return True


def _safe(fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except Exception:  # noqa: BLE001 - optional inputs
        log.debug("thesis input failed", exc_info=True)
        return None
