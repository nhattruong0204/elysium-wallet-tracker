"""🧠 Alert thesis (agora_tracker/thesis.py, safehttp.py): the rules on both sides, rendering
and escaping, repeats, the launch-bundle read, the site and GitHub checks, the SSRF guard,
the database helpers and where the block sits on a card."""

from __future__ import annotations

import json
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from conftest import CHAIN
from test_cards import L, parse, payload

from agora_tracker import cards, safehttp, thesis
from agora_tracker import schema as t
from agora_tracker.classify import TradeEvent
from agora_tracker.config import load_config
from agora_tracker.market import TokenInfo
from agora_tracker.thesis import Facts, ThesisBuilder, WebChecker, compose

TOK = "0x" + "ab" * 20
CREATOR = "0x" + "c1" * 20
B1, B2, ROUTER = "0x" + "b1" * 20, "0x" + "b2" * 20, "0x" + "e0" * 20
W = ["0x" + f"{i:02x}" * 20 for i in range(1, 8)]
NOW = 1_796_000_000.0
DAY = 86400
E18 = 10 ** 18
SUPPLY = 10 ** 27
INFO = TokenInfo(address=TOK, symbol="M10", launchpad="montra", mcap_hype=3240.0,
                 vol_24h_hype=3700.0, holders=600, quote="HYPE")


def keys(lines: list[thesis.Line]) -> list[str]:
    return [x.key for x in lines]


# --- rules --------------------------------------------------------------------------------
def test_an_m10_like_token_gets_a_short_case_with_its_fee_flagged():
    f = Facts(TOK, NOW, launched_at=NOW - 1.6 * DAY, fee_pct=5, fee_to="wallet", holders=610,
              traders=3, holding=1, others_n=0, bundle_pct=3.5, creator_pct=0.0,
              first_50k_at=NOW - 1.6 * DAY + 9 * 60, peak_hype=3300, peak_usd=220_000,
              mcap_hype=3240, hype_usd=66, vol24_hype=3700, outside_lps=24)
    bull, bear = compose(f)
    assert [x.text for x in bull] == ["No bundle in the launch transaction",
                                      "Reached $50K within 9 min of launch",
                                      "1 of 3 tracked wallets that bought still holds",
                                      "24 outside LP positions"]
    assert [x.text for x in bear] == ["5% fee on every trade"]


def test_the_launch_bundle_cuts_both_ways():
    held = Facts(TOK, NOW, others_n=4, others_pct=25.0, others_held_pct=24.0,
                 others_held_exact=True, creator_pct=1.3)
    sold = Facts(TOK, NOW, others_n=27, others_pct=50.0, others_held_pct=0.0,
                 others_held_exact=True, creator_pct=5.05)
    unread = Facts(TOK, NOW, others_n=60, others_pct=50.0, others_held_pct=0.2,
                   others_held_exact=False)
    assert [x.text for x in compose(held)[1]] == ["Launch bundle still holds 24% (4 wallets)"]
    bull, bear = compose(sold)
    assert [x.text for x in bull] == ["Launch bundle wallets (50% in 27) now hold <1%"]
    assert [x.text for x in bear] == ["The creator holds 5.1%"]     # 5.05 rounds up
    assert compose(unread) == ([], [])      # some balances unread: no "<1%" claim


def test_tracked_wallets_count_on_both_sides():
    bull, _ = compose(Facts(TOK, NOW, traders=11, holding=6, net_24h=93.2, buyers_24h=4))
    assert [x.text for x in bull] == ["6 of 11 tracked wallets that bought still hold",
                                      "Tracked wallets net bought 93.2 HYPE in 24 h"]
    bull, bear = compose(Facts(TOK, NOW, traders=5, holding=0, net_24h=-43.6, buyers_24h=1))
    assert bull == [] and keys(bear) == ["tracked_exit", "tracked_outflow"]
    # one wallet's buy is not a crowd
    assert keys(compose(Facts(TOK, NOW, traders=1, holding=1, net_24h=50,
                              buyers_24h=1))[0]) == ["tracked_hold"]


def test_site_and_repo_rules():
    launch = NOW - DAY
    bull, bear = compose(Facts(TOK, NOW, launched_at=launch, site_lists_ca=True,
                               site_ca_soon=True, repo="o/r",
                               repo_created_at=launch - 20 * DAY, repo_commits=45))
    assert keys(bull) == ["site_ca", "repo_old"] and bear == []   # listing the CA beats stale text
    assert bull[1].text.startswith("Code on GitHub since ") and bull[1].text.endswith("(45 commits)")
    bull, bear = compose(Facts(TOK, NOW, launched_at=launch, site_lists_ca=False,
                               site_ca_soon=True, repo="o/r", repo_created_at=launch + 5400))
    assert bull == [] and [x.text for x in bear] == [
        "Project site still says “CA soon”: verify the contract",
        "GitHub repo created 1.5 h after the launch"]
    # a repo made just before the token with one commit says nothing either way
    assert compose(Facts(TOK, NOW, launched_at=launch, repo="o/r",
                         repo_created_at=launch - 7200, repo_commits=1)) == ([], [])


def test_market_path_rules():
    # ISLE-like: 63% off a $144K peak on 12x churn
    bull, bear = compose(Facts(TOK, NOW, launched_at=NOW - 0.9 * DAY, mcap_hype=815,
                               peak_hype=2190, peak_usd=144_000, vol24_hype=9840, hype_usd=66,
                               fee_pct=2))
    assert bull == [] and [x.text for x in bear] == [
        "24 h volume is 12× market cap: heavy churn", "63% below its $144K peak"]
    # Pantheon-like: 18 days old, near its peak
    bull, _ = compose(Facts(TOK, NOW, launched_at=NOW - 18 * DAY, mcap_hype=5400,
                            peak_hype=7500, peak_usd=494_000, holders=1892))
    assert [x.text for x in bull] == ["1,892 holders",
                                      "18 days old and within 28% of its $494K peak"]
    # a first-day token: fast, but no record yet; churn is not judged before 12 h
    bull, bear = compose(Facts(TOK, NOW, launched_at=NOW - 1800, first_50k_at=NOW - 1080,
                               mcap_hype=500, vol24_hype=5000, hype_usd=66))
    assert keys(bull) == ["fast_start"]
    assert [x.text for x in bear] == ["Launched 30 min ago: no track record"]


def test_montra_card_facts_and_rules():
    f = Facts(TOK, NOW)
    thesis.apply_card(f, {
        "pool": {"totalFeePips": 10000, "earlyBuyFeeStartPips": 990000, "earlyBuyFeeWindow": 60},
        "recipientKind": "holders", "holders": 1043, "graduation": {"stage": "graduating"},
        "supply": str(SUPPLY), "stats": {"burnedTokens": "23449123883882225704240748"},
        "liquidity": {"outsidePositions": 25}, "launchedAt": int((NOW - 5 * 3600) * 1000),
        "description": "Created on https://rapidlaunch.io"})
    assert (f.fee_pct, f.fee_to, f.early_fee_pct, f.early_window_s, f.holders, f.graduated,
            round(f.burned_pct, 2), f.outside_lps) == (1, "holders", 99, 60, 1043, False, 2.34, 25)
    assert f.launched_at == NOW - 5 * 3600 and f.pitch is None     # filler is not a pitch
    bull, bear = compose(f)
    assert keys(bull) == ["holders", "low_fee", "fees_to_holders", "anti_snipe", "outside_lp",
                          "burned"]
    assert bear == []      # not graduated, but only five hours old


def test_pitch_is_one_clean_line():
    assert thesis.clean_pitch("Created on https://rapidlaunch.io") is None
    assert thesis.clean_pitch("Troy") is None and thesis.clean_pitch(None) is None
    assert thesis.clean_pitch("Hold   the launchpad.\nFees buy coins‮ every 30 min "
                              "https://x.example/z ") == "Hold the launchpad. Fees buy coins every 30 min"
    long = thesis.clean_pitch("word " * 60)
    assert long is not None and long.endswith("…") and len(long) <= 161


def test_render_escapes_everything_and_keeps_tags_balanced():
    bull = [thesis.Line("a", 1, "6 of 11 <b>tracked</b> & more")]
    bear = [thesis.Line("b", 1, "5% fee")]
    lines = thesis.render('<script>alert(1)</script> "x"', bull, bear, compact=False)
    text = "\n".join(lines)
    parse(text)
    assert "<script>" not in text and "&lt;script&gt;" in text
    # one quote block, like the trader banner, so it can be spotted and copied as a piece
    assert lines[0] == "<blockquote>🧠 <b>Thesis</b> · <i>checked facts, not advice</i>"
    assert lines[2].startswith("✅ ") and lines[3] == "⚠️ 5% fee</blockquote>"
    assert text.count("<blockquote>") == 1 and text.endswith("</blockquote>")
    assert thesis.render(None, bull, bear, compact=True) == [
        "<blockquote>🧠 ✅ 6 of 11 &lt;b&gt;tracked&lt;/b&gt; &amp; more · ⚠️ 5% fee</blockquote>"]
    assert thesis.render(None, [], [], compact=False) == []
    assert thesis.render(None, [], [], compact=True) == []


# --- the launch transaction -----------------------------------------------------------------
class FakeRpc:
    def __init__(self, receipt: dict, balances: dict[str, int]):
        self.receipt, self.balances, self.calls = receipt, balances, []

    def call(self, method, params):
        self.calls.append(method)
        assert method == "eth_getTransactionReceipt"
        return self.receipt

    def batch(self, calls):
        self.calls.append("batch")
        out = []
        for _, (q, _block) in calls:
            v = self.balances.get("0x" + q["data"][-40:])
            out.append(RuntimeError("item failed") if v is None else hex(v))
        return out


def tlog(frm: str, to: str, v: int, token: str = TOK) -> dict:
    return {"address": token, "data": hex(v), "topics": [
        thesis.TOPIC_TRANSFER, "0x" + frm[2:].rjust(64, "0"), "0x" + to[2:].rjust(64, "0")]}


CARD = {"supply": str(SUPPLY), "launchTx": "0x" + "11" * 32, "creator": CREATOR}


def test_launch_bundle_follows_the_buy_through_a_router():
    pct = SUPPLY // 100
    receipt = {"logs": [
        tlog("0x" + "00" * 20, thesis.POOL_MANAGER, SUPPLY),          # the mint: not a buy
        tlog(thesis.POOL_MANAGER, CREATOR, 2 * pct),                    # the dev buy
        tlog(thesis.POOL_MANAGER, ROUTER, 10 * pct),                    # a router's buy ...
        tlog(ROUTER, B1, 6 * pct), tlog(ROUTER, B2, 4 * pct),           # ... passed on
        tlog(thesis.POOL_MANAGER, B1, pct, token="0x" + "99" * 20)]}    # another token
    r = thesis.launch_bundle(FakeRpc(receipt, {B1: 0, B2: 3 * pct, CREATOR: 2 * pct}), TOK,
                             CARD, deadline=float("inf"))
    assert (r["others_n"], round(r["others_pct"]), round(r["bundle_pct"])) == (2, 10, 12)
    assert round(r["others_held_pct"]) == 3 and r["others_held_exact"] and r["complete"]
    assert round(r["creator_pct"]) == 2
    # one balance unreadable: the share is a floor, never exact, and not cached
    r = thesis.launch_bundle(FakeRpc(receipt, {B2: 3 * pct, CREATOR: 2 * pct}), TOK, CARD,
                             deadline=float("inf"))
    assert round(r["others_held_pct"]) == 3 and not r["others_held_exact"] and not r["complete"]
    # out of time: the receipt only
    rpc = FakeRpc(receipt, {})
    r = thesis.launch_bundle(rpc, TOK, CARD, deadline=float("-inf"))
    assert "others_held_pct" not in r and not r["complete"]
    assert rpc.calls == ["eth_getTransactionReceipt"]
    assert thesis.launch_bundle(rpc, TOK, {"supply": "0"}, deadline=float("inf")) is None


# --- the project's site -------------------------------------------------------------------
def test_parse_site_reads_what_the_page_says():
    html = (f'<html><head><title>Troy</title><meta property="og:description" content="Uniswap '
            'v4 hooks that pay the pool. Hermes is live &amp; pays LPs."><script>const s = '
            '"CA: soon";</script></head><body><p>Contract: <span>'
            f'{TOK.upper().replace("0X", "0x")}</span></p>'
            '<a href="https://github.com/sponsors/someone">sponsor</a>'
            '<a href="https://github.com/troy-protocol/troy-protocol.git">code</a></body></html>')
    s = thesis.parse_site(html, TOK)
    assert s.description == "Uniswap v4 hooks that pay the pool. Hermes is live & pays LPs."
    assert s.lists_ca and not s.ca_soon and s.repo == "troy-protocol/troy-protocol"
    s = thesis.parse_site("<p>$YTR is launching. CA: <b>soon</b></p>", TOK)
    assert s.ca_soon and not s.lists_ca and s.repo is None and s.description is None
    assert not thesis.parse_site("<p>Our contract soon to be audited</p>", TOK).ca_soon
    assert thesis.parse_site("<p unclosed <<>>", TOK) == thesis.SiteFacts()


# --- the SSRF guard -----------------------------------------------------------------------
def resolver(table: dict[str, list[str]]):
    def resolve(host, port, type=0):
        if host not in table:
            raise socket.gaierror("no such host")
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "",
                 (ip, port)) for ip in table[host]]
    return resolve


def test_only_plain_https_urls_are_fetched():
    for bad in ("http://example.com/", "https://example.com:8443/", "https://u:p@example.com/",
                "ftp://example.com/", "https:///no-host", "javascript:alert(1)",
                "https://example.com:99999/"):
        with pytest.raises(safehttp.Blocked):
            safehttp.check_url(bad)
    assert safehttp.check_url("https://Example.com:443/a?b=1#frag") == ("example.com", "/a?b=1")
    assert safehttp.check_url("https://bücher.example") == ("xn--bcher-kva.example", "/")


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.1.2.3", "172.18.0.5", "192.168.1.1",
                                "169.254.169.254", "100.64.0.1", "0.0.0.0", "::1", "fe80::1",
                                "fd00::1", "::ffff:10.0.0.1", "224.0.0.1", "not-an-ip"])
def test_private_and_special_addresses_are_refused(ip):
    with pytest.raises(safehttp.Blocked):
        safehttp.public_address("h.example", resolver({"h.example": [ip]}))


def test_ipv4_mapped_addresses_are_judged_by_their_ipv4():
    assert safehttp.is_public("::ffff:93.184.216.34") and not safehttp.is_public("::ffff:10.0.0.1")


def test_one_private_record_refuses_the_host_and_ipv4_goes_first():
    with pytest.raises(safehttp.Blocked):
        safehttp.public_address("h.example", resolver({"h.example": ["93.184.216.34", "10.0.0.1"]}))
    assert safehttp.public_address("h.example", resolver({"h.example": [
        "2606:2800:220:1:248:1893:25c8:1946", "93.184.216.34"]})) == "93.184.216.34"
    with pytest.raises(safehttp.Blocked):
        safehttp.public_address("nx.example", resolver({}))


class Resp:
    def __init__(self, status: int, headers: dict | None = None, body: bytes = b""):
        self.status, self._h, self._body = status, headers or {}, body

    def getheader(self, k, default=None):
        return self._h.get(k.lower(), default)

    def getheaders(self):
        return list(self._h.items())

    def read1(self, n):
        chunk, self._body = self._body[:min(n, 7)], self._body[min(n, 7):]
        return chunk


class Conn:
    def __init__(self, resp):
        self.resp, self.requests = resp, []

    def request(self, method, path, body=None, headers=None):
        self.requests.append((method, path, headers))

    def getresponse(self):
        if isinstance(self.resp, Exception):
            raise self.resp
        return self.resp

    def close(self):
        pass


def test_every_redirect_is_checked_again_and_bodies_are_capped():
    seen: list[tuple[str, str]] = []
    script = {"a.example": Resp(302, {"location": "https://b.example/next"}),
              "b.example": Resp(200, {"content-type": "text/html"}, b"x" * 100)}

    def opener(host, ip, timeout, ctx):
        seen.append((host, ip))
        return Conn(script[host])
    res = resolver({"a.example": ["93.184.216.34"], "b.example": ["151.101.1.69"],
                    "meta.example": ["169.254.169.254"]})
    page = safehttp.safe_get("https://a.example/", resolver=res, opener=opener, max_bytes=50)
    assert seen == [("a.example", "93.184.216.34"), ("b.example", "151.101.1.69")]
    assert (page.url, page.status, page.body, page.truncated) == (
        "https://b.example/next", 200, b"x" * 50, True)
    script["a.example"] = Resp(302, {"location": "https://meta.example/latest/meta-data"})
    with pytest.raises(safehttp.Blocked):
        safehttp.safe_get("https://a.example/", resolver=res, opener=opener)
    script["a.example"] = Resp(301, {"location": "http://b.example/"})
    with pytest.raises(safehttp.Blocked):
        safehttp.safe_get("https://a.example/", resolver=res, opener=opener)


def test_reading_stops_at_the_deadline_and_network_errors_return_none():
    tick = [0.0]

    def clock():
        tick[0] += 1.0
        return tick[0]
    res = resolver({"a.example": ["93.184.216.34"]})
    resp = Resp(200, {"content-type": "text/html"}, b"y" * 1000)
    page = safehttp.safe_get("https://a.example/", resolver=res, opener=lambda *a: Conn(resp),
                             clock=clock, deadline_s=5, max_bytes=10 ** 6)
    assert page.truncated and 0 < len(page.body) < 1000
    assert safehttp.safe_get("https://a.example/", resolver=res,
                             opener=lambda *a: Conn(ConnectionResetError())) is None


# --- site and GitHub checks ---------------------------------------------------------------
def page(url, status=200, body="", ctype="text/html; charset=utf-8", headers=None):
    return safehttp.Page(url, status, ctype, body.encode(), headers or {})


def test_web_checker_reads_the_site_and_its_repo_once():
    calls: list[str] = []
    last = ('<https://api.github.com/repositories/1/commits?per_page=1&page=2>; rel="next", '
            '<https://api.github.com/repositories/1/commits?per_page=1&page=57>; rel="last"')

    def fetch(url, **kw):
        calls.append(url)
        if url == "https://site.example/":
            return page(url, body='<meta name="description" content="Depth-priced credit on '
                                  'Elysium, borrow against any token."><a href="https://github.'
                                  f'com/acme/lend">code</a> {TOK}')
        if url == "https://api.github.com/repos/acme/lend":
            return page(url, ctype="application/json", body='{"created_at": "2026-11-01T00:00:00Z"}')
        if url == "https://api.github.com/repos/acme/lend/commits?per_page=1":
            return page(url, ctype="application/json", body="[{}]", headers={"link": last})
        raise AssertionError(url)
    w = WebChecker(fetch=fetch)
    try:
        r = w.get(TOK, "https://site.example/", wait_s=5)
        assert r is not None and r.site is not None
        assert r.site.lists_ca and r.site.repo == "acme/lend" and r.repo_commits == 57
        assert r.repo_created_at == datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp()
        assert w.get(TOK, "https://site.example/") is r and len(calls) == 3      # cached
    finally:
        w.close()


def test_github_limits_are_respected():
    now = [1000.0]

    def fetch(url, **kw):
        return page(url, 403, ctype="application/json",
                    headers={"x-ratelimit-reset": str(time.time() + 600)})
    w = WebChecker(fetch=fetch, clock=lambda: now[0], gh_per_hour=4)
    try:
        assert w._repo("acme/x") is None
        assert w._gh_paused_until == pytest.approx(1600, abs=5)
        assert not w._gh_budget(2)                     # paused until GitHub's reset
        now[0] += 700
        assert w._gh_budget(2) and not w._gh_budget(2)  # 2 used before the pause + 2 = the cap
        now[0] += 3600
        assert w._gh_budget(2)                          # the hour rolled over
    finally:
        w.close()


def test_a_burst_of_new_tokens_never_queues_unbounded_checks_and_refused_sites_are_skipped():
    gate = threading.Event()

    def slow(url, **kw):
        gate.wait(5)
        return None
    w = WebChecker(fetch=slow, max_pending=2, workers=1)
    try:
        toks = ["0x" + f"{i:040x}" for i in range(4)]
        assert [w.get(x, "https://s.example/", 0) for x in toks] == [None] * 4
        assert len(w._jobs) == 2
    finally:
        gate.set()
        w.close()

    def refused(url, **kw):
        raise safehttp.Blocked("the host resolves to a non-public address")
    w = WebChecker(fetch=refused)
    try:
        assert w.get(TOK, "https://intranet.example/", wait_s=5) is None
    finally:
        w.close()


# --- the builder --------------------------------------------------------------------------
class FakeStore:
    def __init__(self, rows=(), path=None, fail=False):
        self.rows, self.path, self.fail, self.calls = list(rows), path, fail, 0

    def thesis_wallet_flows(self, token):
        self.calls += 1
        if self.fail:
            raise RuntimeError("database down")
        return self.rows

    def thesis_price_path(self, token, threshold):
        return self.path


class FakeMarket:
    def __init__(self, card=None):
        self.montra = SimpleNamespace(card=lambda a: card)

    def hype_usd(self):
        return 66.0


def row(w, ever=True, recent=False, bought=0.0, sold=0.0, holds=True) -> dict:
    return {"wallet": w, "ever": ever, "recent": recent, "bought": int(bought * E18),
            "sold": int(sold * E18), "holds": holds}


def builder(store, card=None, rpc=None, tracked=None, muted=(), **kw):
    now = [100.0]
    b = ThesisBuilder(store, FakeMarket(card), rpc or FakeRpc({"logs": []}, {}),
                      tracked=lambda: set(W if tracked is None else tracked), muted=muted,
                      clock=lambda: now[0], wall=lambda: NOW, **kw)
    return b, now


def test_muted_and_untracked_wallets_do_not_count():
    rows = [row(W[0], recent=True, bought=60), row(W[1], recent=True, bought=40),
            row(W[2], holds=False, sold=5),
            row(W[3], recent=True, bought=500),                  # a muted flipper
            row("0x" + "77" * 20, recent=True, bought=900)]       # blocked: no longer tracked
    b, _ = builder(FakeStore(rows), muted=[W[3]], tracked=W[:4])
    f = b.facts(TOK, INFO)
    assert (f.traders, f.holding, f.buyers_24h, f.net_24h) == (3, 2, 2, 95.0)


def test_full_block_once_then_one_line_and_again_on_a_new_warning():
    store = FakeStore([row(W[i]) for i in range(4)])
    card = {"pool": {"totalFeePips": 50000}, "holders": 1200, "quote": {"symbol": "HYPE"}}
    b, now = builder(store, card=card, repeat_s=3600)
    p = {"type": "trade", "kind": "BUY", "token": TOK}
    first = b.block(1, p, INFO)
    assert first[0] == "<blockquote>🧠 <b>Thesis</b> · <i>checked facts, not advice</i>"
    assert "✅ 4 of 4 tracked wallets that bought still hold" in first
    assert "⚠️ 5% fee on every trade</blockquote>" in first
    assert b.block(2, p, INFO) == ["<blockquote>🧠 ✅ 4 of 4 tracked wallets that bought still "
                                   "hold · ⚠️ 5% fee on every trade</blockquote>"]
    assert b.block_forms(1, p, INFO) == (first, b.block(2, p, INFO))
    assert b.block(1, p, INFO) == first        # a retry of the first alert: in full again
    now[0] += 200                              # past the database cache
    store.rows = [row(W[i], holds=False, sold=5) for i in range(4)]
    third = b.block(3, p, INFO)
    assert third[0].startswith("<blockquote>🧠 <b>Thesis</b>")      # a new warning: in full
    assert any("⚠️ All 4 tracked wallets that bought have sold" in x for x in third)
    assert len(b.block(4, p, INFO)) == 1
    now[0] += 3600
    assert b.block(5, p, INFO)[0].startswith("<blockquote>🧠 <b>Thesis</b>")


def test_a_failing_source_costs_only_its_own_lines_and_is_not_hammered():
    class DownRpc:
        calls = 0

        def call(self, *a):
            DownRpc.calls += 1
            raise ConnectionError("node down")

        def batch(self, *a):
            raise AssertionError("no balances without a receipt")
    store = FakeStore(fail=True)
    card = {"pool": {"totalFeePips": 10000}, **CARD}
    b, _ = builder(store, card=card, rpc=DownRpc())
    lines = b.block(1, {"type": "cluster", "token": TOK}, INFO)
    assert any(x.startswith("✅ Low 1% fee") for x in lines)
    b.block(2, {"type": "cluster", "token": TOK}, INFO)
    assert store.calls == 1 and DownRpc.calls == 1      # both cooled down


def test_a_partial_balance_read_is_asked_again_and_a_complete_one_is_cached():
    pct = SUPPLY // 100
    receipt = {"logs": [tlog(thesis.POOL_MANAGER, B1, 6 * pct)]}
    rpc = FakeRpc(receipt, {})                       # every balance item fails
    b, now = builder(FakeStore(), card=dict(CARD), rpc=rpc)
    b.facts(TOK, INFO)
    b.facts(TOK, INFO)
    assert rpc.calls.count("eth_getTransactionReceipt") == 2
    rpc.balances = {B1: 0, CREATOR: 0}
    assert b.facts(TOK, INFO).others_held_exact
    b.facts(TOK, INFO)
    assert rpc.calls.count("eth_getTransactionReceipt") == 3       # cached from here on


def test_non_montra_tokens_skip_the_card_and_bad_tokens_get_nothing():
    asked: list[str] = []
    market = FakeMarket()
    market.montra = SimpleNamespace(card=lambda a: asked.append(a))
    b = ThesisBuilder(FakeStore(), market, None, tracked=lambda: set())
    assert b.block(1, {"token": TOK}, TokenInfo(address=TOK, launchpad="elyspump")) == []
    assert asked == []
    assert b.block(1, {"token": "not-an-address"}, None) == []


def test_the_sites_own_words_and_facts_reach_the_block():
    def fetch(url, **kw):
        return page(url, body='<meta name="description" content="Ranked trading duels on real '
                              f'Hyperliquid prices, settled on Elysium."><p>CA: {TOK}</p>')
    w = WebChecker(fetch=fetch)
    try:
        card = {"metadata": {"website": "https://klash.example/"},
                "description": "The token of a trading game"}
        b, _ = builder(FakeStore(), card=card, web=w, web_wait_s=5)
        lines = b.block(1, {"type": "trade", "kind": "BUY", "token": TOK}, INFO)
        assert lines[1] == ("📣 <i>“Ranked trading duels on real Hyperliquid prices, settled on "
                            "Elysium.”</i>")
        assert any("✅ Project site lists this contract" in x for x in lines)
    finally:
        w.close()


# --- database helpers ---------------------------------------------------------------------
def test_store_reads_wallet_flows_and_a_robust_peak(store):
    now = datetime.now(timezone.utc).replace(microsecond=0)

    def ts(**kw) -> int:
        return int((now - timedelta(**kw)).timestamp())
    legs = [("0x01", W[0], "BUY", 2.0, ts(days=3)), ("0x02", W[0], "BUY", 1.5, ts(hours=2)),
            ("0x03", W[1], "BUY", 4.0, ts(hours=5)), ("0x04", W[1], "SELL", 6.0, ts(hours=1)),
            ("0x05", W[2], "SELL", 1.0, ts(hours=3)),            # bought before tracking
            ("0x06", W[3], "TRANSFER_IN", None, ts(hours=1))]    # not a trade
    with store.tx() as c:
        for i, (tx, w, kind, h, at) in enumerate(legs):
            store.insert_trade(c, TradeEvent(
                kind, tx.ljust(66, "0"), 1000 + i, w, TOK, 100 * E18,
                int(Decimal(str(h)) * E18) if h else None, confidence="high",
                hype_method="balance_diff"), at)
        c.execute(sa.insert(t.wallet_positions), [
            {"chain_id": CHAIN, "wallet": W[0], "token": TOK, "qty": 5 * E18, "cost_wei": E18,
             "basis": "known"},
            {"chain_id": CHAIN, "wallet": W[1], "token": TOK, "qty": 0, "cost_wei": 0,
             "basis": "known"}])
        c.execute(sa.insert(t.hype_usd_rates), [
            {"observed_at": now - timedelta(days=10), "hype_usd": Decimal("50"), "source": "t"},
            {"observed_at": now - timedelta(hours=6), "hype_usd": Decimal("60"), "source": "t"}])
        snaps = [(48, 100.0), (47, 900.0), (46, 5000.0), (45, 2000.0), (44, 1900.0), (2, 1500.0)]
        c.execute(sa.insert(t.token_market_snapshots), [
            {"chain_id": CHAIN, "token": TOK, "captured_at": now - timedelta(hours=h),
             "source": "agora", "mcap_hype": m} for h, m in snaps])
    flows = {r["wallet"]: r for r in store.thesis_wallet_flows(TOK)}
    assert set(flows) == {W[0], W[1], W[2]}
    assert flows[W[0]] == {"wallet": W[0], "ever": True, "recent": True,
                           "bought": int(1.5 * E18), "sold": 0, "holds": True}
    assert (flows[W[1]]["holds"], flows[W[1]]["bought"], flows[W[1]]["sold"]) == (
        False, 4 * E18, 6 * E18)
    assert not flows[W[2]]["ever"] and not flows[W[2]]["recent"]
    p = store.thesis_price_path(TOK, threshold_hype=950.0)
    assert p is not None
    assert (p["peak_hype"], p["rate"]) == (1900.0, 50.0)      # the 5000 print is not the peak
    assert p["first_at"] == pytest.approx((now - timedelta(hours=46)).timestamp())
    assert store.thesis_price_path("0x" + "cd" * 20) is None


# --- cards, the tracker and config --------------------------------------------------------
def test_the_block_sits_above_the_links_and_only_on_buy_side_cards():
    lines = ["🧠 <b>Thesis</b> · <i>checked facts, not advice</i>", "✅ Low 1% fee"]
    text, _ = cards.render(payload(v=2, notes=[]), L, None, 66.0, thesis=lines)
    parse(text)
    body = text.split("\n")
    i = body.index(lines[0])
    assert body[i - 1] == "" and body[i + 1] == "✅ Low 1% fee" and body[i + 2] == ""
    assert text.index("🧠") < text.index(f"<code>{payload()['token']}</code>")   # above the links
    for p in (payload(), {"type": "cluster"}, {"type": "launch", "kind": "pool"}):
        assert cards.wants_thesis(p)
    for p in (payload(kind="SELL"), payload(kind="TRANSFER_OUT"), {"type": "burst"},
              {"type": "paper", "text": "x"}, {"type": "launch", "kind": "new_launchpad"}, None):
        assert not cards.wants_thesis(p)


def test_render_alert_never_lets_the_thesis_break_a_card():
    from agora_tracker.__main__ import Tracker
    tr = Tracker.__new__(Tracker)
    tr.cfg = SimpleNamespace(trading=SimpleNamespace(paper_enabled=False),
                             alerts=SimpleNamespace(token_image=False),
                             chain=SimpleNamespace(chain_id=CHAIN))
    tr.dd, tr.links = None, L
    tr.market = SimpleNamespace(token=lambda _: None, hype_usd=lambda: 66.0)
    row_ = {"id": 1, "payload": payload(v=2, notes=[]), "text": "fallback"}

    def forms(full, short):
        return SimpleNamespace(block_forms=lambda rid, p, info: (full, short))
    tr.thesis = forms(["🧠 " + "x" * 5000], ["🧠 ✅ short form"])
    text = tr.render_alert(row_)[0]
    assert "🧠 ✅ short form" in text and "x" * 100 not in text   # no room: the one-line form
    tr.thesis = forms(["🧠 " + "x" * 5000], ["🧠 " + "y" * 5000])
    text = tr.render_alert(row_)[0]
    assert "🧠" not in text and len(text) < cards.MAX_TEXT       # still no room: without it
    tr.thesis = forms(["🧠 <b>Thesis</b>"], ["🧠 ✅ short form"])
    assert "🧠 <b>Thesis</b>" in tr.render_alert(row_)[0]

    def boom(*a):
        raise RuntimeError("thesis bug")
    tr.thesis = SimpleNamespace(block_forms=boom)
    assert "🧠" not in tr.render_alert(row_)[0]                 # a failure costs the block only
    sell = {"id": 2, "payload": payload(kind="SELL", v=2, notes=[]), "text": "fallback"}
    assert "🧠" not in tr.render_alert(sell)[0]                 # never asked for a sell


def test_thesis_switches_from_the_environment(tmp_path, monkeypatch):
    p = tmp_path / "c.yaml"
    p.write_text(json.dumps({"chain": {"rpc_urls": ["http://x"]}}))
    c = load_config(str(p))
    assert (c.alerts.thesis, c.alerts.thesis_web, c.alerts.thesis_repeat_s) == (True, True, 21600)
    monkeypatch.setenv("ALERTS_THESIS_WEB", "off")
    assert load_config(str(p)).alerts.thesis_web is False
    monkeypatch.setenv("ALERTS_THESIS", "0")
    assert load_config(str(p)).alerts.thesis is False
