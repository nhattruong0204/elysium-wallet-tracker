"""scripts/market_metrics.py (VPS collector) and scripts/render_dashboard.py (static ECharts page)."""
from __future__ import annotations

import importlib.util
import json
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
WIKI = Path(__file__).resolve().parents[1] / "docs" / "wiki" / "Product-evidence-tiers.md"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


mm = _load("market_metrics")
rd = _load("render_dashboard")

UTC = timezone.utc
NOW = datetime(2026, 12, 7, 6, 30, tzinfo=UTC)
HYPE = 62.5
OLD, YOUNG, SMALL, ELEOS, SPAM = ("0x" + c * 40 for c in "abcde")
WALLET = "0x" + "77" * 20


@dataclass
class Tok:
    address: str
    symbol: str
    mcap_hype: float
    launchpad: str = "montra"
    name: str = ""
    vol_24h_hype: float = 1_000.0
    vol_7d_hype: float = 9_000.0
    change_24h: float | None = -0.1
    change_7d: float | None = 0.5
    holders: int | None = 1_500
    trades_24h: int | None = 400
    created_at: float | None = None


def tokens() -> list[Tok]:
    day = 86400
    return [
        Tok(OLD, "OLD", 20_000, name="Old <script>x</script>", created_at=time.time() - 30 * day),
        Tok(YOUNG, "NEW", 8_000, created_at=time.time() - 2 * day, change_7d=120.0),
        Tok(SMALL, "SMOL", 400, created_at=time.time() - 30 * day),
        Tok(ELEOS, "FLOOR", 30, launchpad="eleos", vol_24h_hype=0, trades_24h=0, created_at=time.time() - 3 * day),
        Tok(SPAM, "SPAM", 3_000, holders=48_000, vol_7d_hype=100, created_at=time.time() - 9 * day),
    ]


class FakeMarket:
    def __init__(self, toks=None, fail=False):
        self.toks, self.fail = toks if toks is not None else tokens(), fail

    def hype_usd(self):
        return HYPE

    def top_tokens(self, n, *, window="24h", sort="volume"):
        if self.fail:
            raise RuntimeError("agora down")
        return self.toks, {"totals": {"volume24h": 1000.0, "tokens": 5,
                                      "padVolume24h": {"montra": 700.0, "eleos": 0.0, "ascend": 300.0}}}


def fake_q(sql: str, **p):
    s = " ".join(sql.split())
    d = lambda iso: date.fromisoformat(iso)  # noqa: E731
    if "FROM hype_usd_rates" in s:
        return [(datetime(2026, 11, 30, h, tzinfo=UTC), 60.0 + h) for h in (0, 1)] + [(NOW, 66.0)]
    if "FROM trades WHERE block_time" in s:
        return [(d("2026-12-01"), 10, 20, 500.0, 900.0, 7, 4), (d("2026-12-06"), 3, 4, 100.0, 300.0, 2, 2)]
    if "FROM token_profiles WHERE launched_at" in s and "GROUP BY 1,2" in s:
        return [(d("2026-12-02"), "montra", 50), (d("2026-12-02"), "eleos", 400)]
    if "FROM notification_outbox WHERE status='sent' AND sent_at >=" in s:
        return [(d("2026-12-02"), "trade", 30, 9), (d("2026-12-02"), "paper", 2, 1)]
    if "WITH l AS" in s:
        return [(500, 450, 400, 40, 10, 30, 120)]
    if "bool_or(source='montra')" in s:
        return [("montra",)]
    if "FROM token_market_snapshots WHERE token=:a AND source=:src" in s:
        first = 10_000.0 if p["a"] == OLD else 2_000.0
        return [(d("2026-12-01"), first, first * 1.5, first * 0.9, first), (d("2026-12-07"), first * 2, first * 2.5, first, first * 2)]
    if "FROM trades WHERE token=:a" in s:
        return [(3, 1, 40.0, 10.0)]
    if "FROM wallet_positions" in s:
        return [(2,)]
    if "payload->>'token'=:a" in s:
        return [(5,)]
    raise AssertionError(f"unexpected query: {s[:80]}")


def collect(**kw):
    return mm.collect(None, kw.pop("mk", FakeMarket()), kw.pop("q", fake_q), days=7, top=30, now=NOW, **kw)


# --- collector -------------------------------------------------------------------------------

def test_collect_ranks_cleans_and_scores():
    doc = collect()
    syms = [r["symbol"] for r in doc["top"]]
    assert syms == ["OLD", "NEW", "SMOL"]                       # by market cap, distorted marks left out
    assert {e["symbol"] for e in doc["excluded"]} == {"SPAM"}   # FLOOR is under the $50K listing floor
    old, new = doc["top"][0], doc["top"][1]
    assert old["ch7_basis"] == "snapshots" and old["ch7"] == pytest.approx(100.0)   # $1.25M vs first $625K
    assert new["young"] and new["ch7_basis"] == "since launch" and new["ch7"] == 12000.0
    assert old["tracked"] == {"buyers": 3, "sellers": 1, "net_hype": 30, "holding": 2, "cards": 5}
    assert doc["gainers"] == [OLD] and doc["losers"] == [OLD]   # established and >= $50K only
    assert doc["new"] == [YOUNG]
    assert doc["hype"]["change_pct"] == pytest.approx(10.0)
    assert doc["chain"]["volume24h_by_launchpad"] == [{"launchpad": "montra", "usd": 43750},
                                                      {"launchpad": "ascend", "usd": 18750}]
    assert doc["survival"]["now_gt_100k"] == 10 and doc["notes"] == []


def test_days_are_zero_filled_and_ordered():
    doc = collect()
    days = [r["d"] for r in doc["tracked_daily"]]
    assert days[0] == "2026-11-30" and days[-1] == "2026-12-07" and len(days) == 8
    by_day = {r["d"]: r for r in doc["tracked_daily"]}
    assert by_day["2026-12-03"]["buy_hype"] == 0 and by_day["2026-12-01"]["sell_hype"] == 900
    assert {r["d"]: r["trade"] for r in doc["cards_daily"]}["2026-12-02"] == 30


def test_a_failed_section_becomes_a_note_not_a_crash():
    def q(sql, **p):
        if "WITH l AS" in sql:
            raise TimeoutError("statement timeout")
        return fake_q(sql, **p)
    doc = collect(q=q)
    assert doc["survival"] == {} and doc["notes"] == ["survival unavailable (TimeoutError)"]
    doc = collect(mk=FakeMarket(fail=True))
    assert doc["top"] == [] and "universe unavailable (RuntimeError)" in doc["notes"]


def test_public_output_never_carries_a_wallet_address():
    with pytest.raises(ValueError, match="refusing to print 1 address"):
        mm.assert_public_safe({"top": [{"address": OLD}], "x": WALLET}, {OLD})
    mm.assert_public_safe({"top": [{"address": OLD.upper().replace("0X", "0x")}]}, {OLD})
    toks = tokens()
    toks[0].name = f"send to {WALLET}"                            # hostile API text is shortened
    doc = collect(mk=FakeMarket(toks))
    assert WALLET not in json.dumps(doc) and doc["top"][0]["name"].startswith("send to 0x7777…")


@pytest.mark.parametrize("row,why", [
    ({"launchpad": "eleos", "mcap": 1882, "vol24": 0, "trades24": 0}, "Eleos"),
    ({"launchpad": "montra", "mcap": 90_000, "vol24": 0, "trades24": 0}, "no trades"),
    ({"launchpad": "montra", "mcap": 136_000, "vol24": 18_000, "vol7": 6_800, "holders": 48_708, "trades24": 5000}, "holder count"),
    ({"launchpad": "montra", "mcap": 133_000, "vol24": 23_844, "vol7": 90_000, "holders": 1050, "trades24": 5000}, "bot trades"),
    ({"launchpad": "eleos", "mcap": 207_901, "vol24": 122_036, "vol7": 122_036, "trades24": 748}, None),
])
def test_exclusion_rules(row, why):
    got = mm.exclusion(row)
    assert (got is None) if why is None else (why in got)


def test_pct_and_day_range_edges():
    assert mm.pct(150, 100) == 50.0 and mm.pct(1, 0) is None and mm.pct(None, 5) is None
    assert mm.day_range(date(2026, 12, 6), date(2026, 12, 7)) == ["2026-12-06", "2026-12-07"]


# --- renderer --------------------------------------------------------------------------------

def test_tier_table_parses_the_wiki_page():
    tiers = rd.parse_tiers(WIKI.read_text(encoding="utf-8"))
    assert tiers["0x063f7cc5339f92a5fd7baf3d22233044fda1f327"].tier == "A"
    assert tiers["0x5ebd8efb0ff0387702365ec0baccda20621f54eb"].tier == "B"
    assert all(t.tier in "ABC" and t.checked for t in tiers.values()) and len(tiers) >= 20
    bad = "| X | 0x" + "1" * 40 + " | Z | ? | 2026-12-07 |\n| Y | not-an-address | A | ? | - |"
    assert rd.parse_tiers(bad) == {}


def test_render_escapes_api_text_and_embeds_safe_json(tmp_path):
    doc = collect()
    doc["top"][0]["symbol"] = "</script><img src=x onerror=alert(1)>"
    page = rd.render(doc, {OLD: rd.Tier("OLD", "A", "works <b>", "2026-12-07")}, echarts_src="echarts.min.js")
    assert "<img src=x" not in page and "&lt;img src=x" in page
    assert "Old &lt;script&gt;" in page and "works &lt;b&gt;" in page
    data = page.split('<script id="data" type="application/json">', 1)[1].split("</script>", 1)[0]
    assert "<" not in data and json.loads(data)["days"][-1].endswith("*")
    for panel in ("c-hype", "c-padvol", "c-flow", "c-wallets", "c-launches", "c-cards", "c-survival", "c-movers"):
        assert f'id="{panel}"' in page
    assert "A · live" in page and "unrated" in page and "†" in page


def test_formatting_helpers():
    assert rd.usd(17_923_126) == "$17.9M" and rd.usd(474_259) == "$474K" and rd.usd(None) == "–"
    assert rd.signed_pct(25215.2) == "253×" and rd.signed_pct(-46.1) == "−46.1%" and rd.signed_pct(0) == "0.0%"
    assert "polyline" in rd.sparkline([1, 3, 2]) and "–" in rd.sparkline([1])


def test_kpis_use_full_days_only():
    tiles = dict((a, (b, c)) for a, b, c in rd.kpis(collect()))
    assert tiles["Tracked sold ÷ bought"][0] == "2.0×"          # (900+300) / (500+100); today (still running) is left out
    assert tiles["Launches now > $100K"][0] == "2.2%"           # 10 of 450 observed


def test_cli_writes_page_and_summary(tmp_path):
    m = tmp_path / "metrics.json"
    m.write_text(json.dumps(collect()))
    out, summ = tmp_path / "site" / "index.html", tmp_path / "summary.md"
    rc = rd.main(["--metrics", str(m), "--tiers", str(WIKI), "--out", str(out), "--echarts", "echarts-5.6.0.min.js",
                  "--summary-md", str(summ), "--page-url", "https://example.github.io/x/dashboard/",
                  "--link", "Recap=https://github.com/o/r", "--link", "bad=javascript:alert(1)"])
    assert rc == 0 and 'src="echarts-5.6.0.min.js"' in out.read_text()
    assert "javascript:" not in out.read_text()
    assert "[Open the dashboard](https://example.github.io/x/dashboard/)" in summ.read_text()
    m.write_text(json.dumps({"schema": 99}))
    assert rd.main(["--metrics", str(m), "--out", str(out)]) == 2


def test_queries_go_through_the_real_query_helper():
    """Every bind name the collector uses must survive make_query (a bind called `sql` or `s`
    once collided with the helper's own argument and failed every query on the VPS)."""
    class Conn:
        def execute(self, stmt, params):
            rows = fake_q(stmt, **params)
            return type("R", (), {"all": lambda self: rows})()
    doc = mm.collect(None, FakeMarket(), mm.make_query(Conn(), lambda sql: sql), days=7, top=30, now=NOW)
    assert doc["notes"] == [] and doc["top"][0]["tracked"]["cards"] == 5
