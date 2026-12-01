"""scripts/card_report.py: the 4-hourly card recap (tokens, first card, market caps, holders)."""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import sqlalchemy as sa
from conftest import CHAIN

from agora_tracker import schema as t

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "card_report.py"
spec = importlib.util.spec_from_file_location("card_report", SCRIPT)
cr = importlib.util.module_from_spec(spec)
sys.modules["card_report"] = cr
spec.loader.exec_module(cr)

UTC = timezone.utc
UNTIL = datetime(2026, 12, 1, 8, tzinfo=UTC)
SINCE = UNTIL - timedelta(hours=4)
A = "0x" + "a1" * 20        # Montra token launched inside the window
B = "0x" + "b2" * 20        # older token, only a cluster card in the window
C = "0x" + "c3" * 20        # cards only outside the window or suppressed
W1, W2, W3 = ("0x" + f"{i:02x}" * 20 for i in (0x11, 0x22, 0x33))
E18 = 10**18


def card(store, key, when, payload, status="sent", err=None):
    with store.tx() as c:
        c.execute(sa.insert(t.notification_outbox), [dict(
            dedup_key=key, text="card", payload=payload, status=status, last_error=err,
            created_at=when, sent_at=when if status == "sent" else None)])


def seed(store):
    with store.tx() as c:
        c.execute(sa.insert(t.hype_usd_rates), [
            dict(observed_at=UNTIL - timedelta(days=2), hype_usd=50.0, source="test"),
            dict(observed_at=UNTIL - timedelta(hours=1), hype_usd=60.0, source="test")])
        c.execute(sa.insert(t.token_profiles), [
            dict(chain_id=CHAIN, address=A, symbol="ALPHA", launchpad="montra",
                 launched_at=UNTIL - timedelta(hours=3)),
            dict(chain_id=CHAIN, address=B, symbol="BETA", launchpad="ascend",
                 launched_at=UNTIL - timedelta(days=5))])
        snaps = []
        # A: 1,000 HYPE at the card, peaks 5,000 / 4,000 / 3,000, now 2,000 (price 1e-6 HYPE)
        for i, m in enumerate((1000, 5000, 4000, 3000, 2000)):
            snaps.append(dict(chain_id=CHAIN, token=A, source="agora", mcap_hype=m, price_hype=m / 1e9,
                              captured_at=UNTIL - timedelta(minutes=170 - 40 * i)))
        # B: only an old snapshot (stale "now"), 3 days ago at 800 HYPE
        snaps.append(dict(chain_id=CHAIN, token=B, source="agora", mcap_hype=800, price_hype=8e-7,
                          captured_at=UNTIL - timedelta(days=3)))
        c.execute(sa.insert(t.token_market_snapshots), snaps)
        c.execute(sa.insert(t.wallet_positions), [
            dict(chain_id=CHAIN, wallet=W1, token=A, qty=5 * E18, cost_wei=E18, basis="known"),
            dict(chain_id=CHAIN, wallet=W2, token=A, qty=0, cost_wei=0, basis="known"),
            dict(chain_id=CHAIN, wallet=W3, token=A, qty=E18, cost_wei=E18, basis="known")])   # untracked
        txs = [dict(chain_id=CHAIN, tx_hash="0x" + f"{i:064x}", block_number=100 + i) for i in range(3)]
        c.execute(sa.insert(t.transactions), txs)
        c.execute(sa.insert(t.trades), [
            dict(chain_id=CHAIN, tx_hash=txs[i]["tx_hash"], wallet=w, token=A, kind="BUY",
                 confidence="high", hype_method="exact", qty=E18, block_number=100 + i)
            for i, w in enumerate((W1, W2, W3))])
    # A: BUY at 1,000,000 tokens for 1 HYPE -> 1e-6 HYPE each; supply ratio 1e9 -> 1,000 HYPE
    buy = {"type": "trade", "kind": "BUY", "token": A, "symbol": "ALPHA", "decimals": 18,
           "qty": str(10**6 * E18), "hype_wei": str(E18), "wallet": W1}
    card(store, "a1", UNTIL - timedelta(minutes=170), buy)
    card(store, "a2", UNTIL - timedelta(minutes=100), {**buy, "kind": "BUY", "wallet": W2})
    card(store, "a3", UNTIL - timedelta(minutes=30), {**buy, "kind": "SELL", "wallet": W2})
    card(store, "b1", UNTIL - timedelta(minutes=60), {"type": "cluster", "token": B, "symbol": "BETA"})
    card(store, "c1", UNTIL - timedelta(hours=5), {**buy, "token": C})                    # before
    card(store, "c2", UNTIL + timedelta(minutes=1), {**buy, "token": C})                  # after
    card(store, "c3", UNTIL - timedelta(hours=1), {**buy, "token": C}, err="suppressed: muted")
    card(store, "c4", UNTIL - timedelta(hours=1), {**buy, "token": C}, status="dead")


def test_collect_and_render(store):
    seed(store)
    with store.engine.connect() as c:
        rows = {r.token: r for r in cr.collect(c, CHAIN, SINCE, UNTIL, {W1, W2})}
    assert set(rows) == {A, B}
    a, b = rows[A], rows[B]
    assert (a.symbol, a.first_label, dict(a.cards)) == ("ALPHA", "BUY", {"BUY": 2, "SELL": 1})
    assert round(a.mc_card_usd) == 50_000            # 1,000 HYPE at the rate of 2 days ago
    assert round(a.ath_usd) == 3000 * 50             # best level held 3 snapshots, rate then
    assert round(a.now_usd) == 2000 * 60
    assert (a.holding, a.bought) == (1, 2)           # W3 holds but is not tracked
    assert b.first_label == "CLUSTER" and b.mc_card_usd is None and b.now_age_s > 86400
    md = cr.render(list(rows.values()), SINCE, UNTIL)
    assert md.startswith("# Card recap · 01 Dec 2026 11:00–15:00 (UTC+7)")
    assert "**2 tokens** got **4 cards**: 2 BUY, 1 SELL, 1 other. 1 of the tokens launched" in md
    assert "First card in last 4 hours" in md
    line_a = next(x for x in md.splitlines() if "ALPHA" in x)
    assert line_a.startswith(f"| [ALPHA](https://montramarkets.xyz/token/{A}) `0xa1a1…a1a1` | 3 h · new | 12:10 BUY |")
    assert "| $50.0K | $150K | $120K | 1 of 2 | 2 / 1 |" in line_a
    line_b = next(x for x in md.splitlines() if "BETA" in x)
    assert "BETA `0xb2b2…b2b2` | 5 d | 14:00 CLUSTER | – |" in line_b
    assert "(72 h old)" in line_b and line_b.endswith("| 0 | 0 / 0 (+1) |")
    assert md.index("ALPHA") < md.index("BETA")       # sorted by market cap now


def test_empty_window_and_helpers():
    assert "No card was sent in this window.\n<!-- window-end 2026-12-01/1500 -->" in cr.render([], SINCE, UNTIL)
    now = datetime(2026, 12, 1, 9, 7, 30, tzinfo=UTC)
    assert cr.window_end("boundary", now) == datetime(2026, 12, 1, 8, tzinfo=UTC)
    assert cr.window_end("now", now) == now
    assert cr.window_end("2026-12-01T04:00:00Z", now) == datetime(2026, 12, 1, 4, tzinfo=UTC)
    assert cr.card_label({"type": "cluster", "strong": True}) == "STRONG CLUSTER"
    assert cr.card_label({"type": "paper", "kind": "open"}) == "PAPER OPEN"
    assert cr.fill_price_hype({"qty": "0", "hype_wei": "1"}) is None
    assert cr.usd(1_234_567) == "$1.2M" and cr.usd(456_000) == "$456K" and cr.usd(None) == "–"
    assert json.dumps(cr.cards_cell(cr.Counter({"BUY": 3}))) == '"3 / 0"'


def test_window_marker_and_midnight_header():
    md = cr.render([], datetime(2026, 11, 30, 16, tzinfo=UTC), datetime(2026, 11, 30, 20, tzinfo=UTC))
    assert md.startswith("# Card recap · 30 Nov 2026 23:00–01 Dec 03:00 (UTC+7)")
    assert md.endswith("<!-- window-end 2026-12-01/0300 -->\n")


def test_montra_snapshots_win_over_agora_units(store):
    """Agora's snapshots of a MONTRA-quoted pool are in MONTRA units: ignored once Montra's exist."""
    seed(store)
    with store.tx() as c:
        c.execute(sa.insert(t.token_market_snapshots), [
            dict(chain_id=CHAIN, token=A, source="montra", mcap_hype=m, price_hype=m / 1e9,
                 captured_at=UNTIL - timedelta(minutes=165 - 40 * i)) for i, m in enumerate((900, 1100, 1000, 950))])
    with store.engine.connect() as c:
        a = next(r for r in cr.collect(c, CHAIN, SINCE, UNTIL, {W1, W2}) if r.token == A)
    assert round(a.now_usd) == 950 * 60 and round(a.ath_usd) == 950 * 60   # held level, never below now


def test_analyst_sidecar(store):
    """extras/paper_state/to_json: the JSON the 4-hourly analyst reads after the markdown."""
    from types import SimpleNamespace
    seed(store)
    creator = "0x" + "cc" * 20
    funder = hex(int(creator, 16) + cr.ALIAS)
    with store.tx() as c:
        c.execute(sa.insert(t.service_state), [
            dict(key="launchfund:" + A, value={"token": A, "kind": "transfer", "funder": funder,
                                               "creator": creator, "funded_at": 1000, "launched_at": 1600}),
            dict(key="paper:life-1", value={"v": json.dumps({
                "bankroll": 100, "cash": 80, "stats": {"trades": 1, "wins": 1, "losses": 0},
                "open": {A: {"id": 2, "token": A, "symbol": "ALPHA", "opened_at": (UNTIL - timedelta(hours=1)).timestamp(),
                             "entry_px": 1.0, "cost": 10, "leader": W1}},
                "closed": [{"id": 1, "token": B, "closed_at": (UNTIL - timedelta(hours=2)).timestamp(), "pnl": 3.0,
                            "leader": W2, "reason": "take_profit"},
                           {"id": 0, "token": B, "closed_at": (SINCE - timedelta(hours=2)).timestamp(), "pnl": -1.0}]})})])
    cfg = SimpleNamespace(paper=SimpleNamespace(book="life-1", enabled=True))
    with store.engine.connect() as c:
        rows = cr.collect(c, CHAIN, SINCE, UNTIL, {W1, W2})
        ext = cr.extras(c, CHAIN, SINCE, UNTIL, {W1, W2}, rows)
        paper = cr.paper_state(c, cfg, SINCE, UNTIL)
    lf = ext[A]["launch_funding"]
    assert lf["self_bridged"] is True and lf["funder_launches"] == 0 and lf["funded_min_before_launch"] == 10
    assert paper["opened_in_window"] == 1 and [x["id"] for x in paper["closed_in_window"]] == [1]
    assert "leader" not in paper["open"][0] and "leader" not in paper["closed_in_window"][0]
    assert W1 not in json.dumps(paper) and W2 not in json.dumps(paper)
    doc = json.loads(cr.to_json(rows, SINCE, UNTIL, ext, {A: {"fee_pct": 2.0}}, paper))
    a = next(x for x in doc["tokens"] if x["token"] == A)
    assert a["new_in_window"] and a["cards"] == {"BUY": 2, "SELL": 1} and a["montra"] == {"fee_pct": 2.0}
    assert a["drawdown_from_ath"] == round(1 - 120_000 / 150_000, 3) and a["tracked_ever"] == 2
    assert doc["window"]["until"] == "2026-12-01T08:00:00+00:00" and doc["tokens"][0]["token"] == A


def test_watch_tokens_reach_the_json_only(store):
    """--watch: the analyst's open picks are priced in the JSON even without cards, never in the table."""
    seed(store)
    with store.engine.connect() as c:
        rows = cr.collect(c, CHAIN, SINCE, UNTIL, {W1, W2}, watch=(A, C))
    by = {r.token: r for r in rows}
    assert set(by) == {A, B, C} and not by[C].cards and by[A].cards   # A has cards: stays a card row
    md = cr.render(rows, SINCE, UNTIL)
    assert "**2 tokens** got **4 cards**" in md and C[:8] not in md
    doc = json.loads(cr.to_json(rows, SINCE, UNTIL, {}, {}, None))
    assert [x["token"] for x in doc["watch"]] == [C] and C not in {x["token"] for x in doc["tokens"]}
    w = doc["watch"][0]
    assert w["cards"] == {} and w["first_card"]["at"] is None


def test_watch_argument_is_validated(monkeypatch):
    import pytest
    monkeypatch.setattr(sys, "argv", ["card_report.py", "--watch", "0x12;drop"])
    with pytest.raises(SystemExit):
        cr.main()
