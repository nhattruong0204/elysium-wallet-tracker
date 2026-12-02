"""scripts/market_analyst.py: the Claude briefing, its session memory and the call scoring."""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "market_analyst.py"
spec = importlib.util.spec_from_file_location("market_analyst", SCRIPT)
ma = importlib.util.module_from_spec(spec)
sys.modules["market_analyst"] = ma
spec.loader.exec_module(ma)

A = "0x" + "a1" * 20
B = "0x" + "b2" * 20
WALLET = "0x" + "77" * 20


def window(until: str, a_now: float, b_now: float | None = 30_000, watch=()) -> dict:
    toks = [{"token": A, "symbol": "ALPHA", "new_in_window": True, "now_usd": a_now, "ath_usd": max(a_now, 90_000),
             "cards": {"BUY": 3}, "tracked_buyers_first_hour": 4,
             "launch_funding": {"creator": WALLET, "funder": WALLET, "funded_min_before_launch": 40},
             "timeline": [{"t": "10:05", "card": "BUY", "w": "w1", "hype": 12.0}]}]
    if b_now is not None:
        toks.append({"token": B, "symbol": "BETA", "now_usd": b_now, "ath_usd": 200_000, "cards": {"SELL": 2}})
    return {"window": {"since": "2026-12-02T00:00:00+00:00", "until": until}, "tokens": toks,
            "watch": list(watch), "paper": {"enabled": True, "open": []}}


def answer(calls=None, memory="- ALPHA: 4 first-hour buyers, healthy fee setup.") -> dict:
    return {"headline": "Selective tape; one clean launch.", "regime": "selective",
            "market_read": "Flows concentrated in ALPHA.",
            "token_notes": [
                {"token": A, "symbol": "ALPHA", "verdict": "focus", "conviction": "medium",
                 "note": f"Four tracked buyers in hour one; launcher {WALLET} funded 40 min before."},
                {"token": B.upper().replace("0X", "0x"), "symbol": "BETA", "verdict": "avoid",
                 "conviction": "high", "note": "Smart money exiting."},
                {"token": "0x" + "ee" * 20, "symbol": "GHOST", "verdict": "focus", "conviction": "high", "note": "x"}],
            "calls": calls if calls is not None else [
                {"token": A, "symbol": "ALPHA", "stance": "focus", "thesis": "Broad early buying.",
                 "invalidation": "Below $40K or tracked wallets out."},
                {"token": B, "symbol": "BETA", "stance": "avoid", "thesis": "Distribution.", "invalidation": "Reclaims ATH."}],
            "past_calls_review": "Baseline run.", "paper_book_review": "Flat.", "risks": "Thin books.",
            "next_run_watch": "ALPHA holders.", "memory": memory}


class Fake:
    def __init__(self, *answers):
        self.answers, self.bodies = list(answers), []

    def __call__(self, body, key):
        self.bodies.append(json.loads(json.dumps(body)))     # a copy: the caller mutates on retry
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return {"content": [{"type": "thinking", "thinking": "..."}, {"type": "text", "text": json.dumps(a)}],
                "stop_reason": "end_turn", "usage": {"input_tokens": 1234, "output_tokens": 567}}


def args_for(tmp: Path, doc: dict, stamp: str, **kw) -> argparse.Namespace:
    p = tmp / f"{stamp.replace('/', '-')}.json"
    p.write_text(json.dumps(doc))
    kb = tmp / "kb"
    kb.mkdir(exist_ok=True)
    (kb / "Hot-tokens-review-2026-12-01.md").write_text(f"Farm pattern study; wallet {WALLET}.")
    base = dict(report_json=str(p), report_md=None, stamp=stamp, root=str(tmp / "repo"), kb=str(kb), hours=4.0,
                model="claude-sonnet-5-5", effort="medium", history=6, max_tokens=24_000,
                tg_out=str(tmp / "tg.json"), report_url="https://github.com/r", index_url="https://github.com/i",
                force=False)
    base.update(kw)
    return argparse.Namespace(**base)


def test_first_run_is_the_baseline_and_writes_the_session(tmp_path):
    fake = Fake(answer())
    res = ma.run(args_for(tmp_path, window("2026-12-02T04:00:00+00:00", 60_000), "2026-12-02/1100"), "k", fake)
    assert res == {"skipped": False, "run": 1, "calls": 2, "notes": 2}
    body = fake.bodies[0]
    assert body["model"] == "claude-sonnet-5-5" and body["output_config"]["effort"] == "medium"
    assert body["output_config"]["format"]["type"] == "json_schema" and len(body["messages"]) == 1
    user = body["messages"][0]["content"]
    assert "(empty: first session)" in user and "No calls yet" in user
    assert WALLET not in user and WALLET not in json.dumps(body["system"])     # no wallet in the prompt
    an = tmp_path / "repo" / "analysis"
    md = (an / "2026-12-02" / "1100.md").read_text()
    assert md.startswith("# Market briefing · 02 Dec 2026 07:00–11:00 (UTC+7)") and md == (an / "latest.md").read_text()
    assert "<!-- analysis-window 2026-12-02/1100 -->" in md and "GHOST" not in md
    assert WALLET not in md and "[address]" in md                             # redacted from the answer
    assert "| 🟢 focus | [ALPHA](https://montramarkets.xyz/token/" in md
    assert (an / "session" / "memory.md").read_text().startswith("- ALPHA")
    calls = [json.loads(x) for x in (an / "session" / "calls.jsonl").read_text().splitlines()]
    assert [(c["symbol"], c["stance"], c["mc_ref_usd"]) for c in calls] == [("ALPHA", "focus", 60_000), ("BETA", "avoid", 30_000)]
    assert (an / "watch.txt").read_text().splitlines()[1:] == [A, B]
    tg = json.loads((tmp_path / "tg.json").read_text())
    assert "Market briefing" in tg["text"] and tg["reply_markup"]["inline_keyboard"][0][0]["url"] == "https://github.com/r"


def test_next_run_replays_the_session_and_scores_the_calls(tmp_path):
    ma.run(args_for(tmp_path, window("2026-12-02T04:00:00+00:00", 60_000), "2026-12-02/1100"), "k", Fake(answer()))
    # 4 h later ALPHA trades at $90K (+50%), BETA only on the watch list at $12K (-60%)
    doc2 = window("2026-12-02T08:00:00+00:00", 90_000, b_now=None,
                  watch=[{"token": B, "symbol": "BETA", "now_usd": 12_000, "ath_usd": 200_000}])
    fake = Fake(answer(calls=[], memory="- ALPHA worked: +50% at +4 h."))
    res = ma.run(args_for(tmp_path, doc2, "2026-12-02/1500"), "k", fake)
    assert res["run"] == 2
    msgs = fake.bodies[0]["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert "ALPHA" in msgs[0]["content"] and json.loads(msgs[1]["content"])["headline"].startswith("Selective")
    assert "4 first-hour buyers" in msgs[2]["content"]                         # memory carried over
    assert "focus: 1 calls; worked at +4h/+24h/+72h: 1/1" in msgs[2]["content"]
    assert "avoid: 1 calls; worked at +4h/+24h/+72h: 1/1" in msgs[2]["content"]
    sc = (tmp_path / "repo" / "analysis" / "scorecard.md").read_text()
    assert "| focus | 1 | 1/1 | – | – |" in sc and "+50%" in sc and "-60%" in sc
    assert (tmp_path / "repo" / "analysis" / "session" / "memory.md").read_text().startswith("- ALPHA worked")


def test_same_window_is_not_analysed_twice_unless_forced(tmp_path):
    doc = window("2026-12-02T04:00:00+00:00", 60_000)
    ma.run(args_for(tmp_path, doc, "2026-12-02/1100"), "k", Fake(answer()))
    assert ma.run(args_for(tmp_path, doc, "2026-12-02/1100"), "k", Fake()) == {"skipped": True}
    assert ma.run(args_for(tmp_path, doc, "2026-12-02/1100", force=True), "k", Fake(answer()))["run"] == 2


def test_structured_output_refusal_falls_back_to_plain_json(tmp_path):
    fake = Fake(ma.ApiError(400, "output_config.format: unsupported"), answer())
    ma.run(args_for(tmp_path, window("2026-12-02T04:00:00+00:00", 60_000), "2026-12-02/1100"), "k", fake)
    assert "format" in fake.bodies[0]["output_config"] and "format" not in fake.bodies[1]["output_config"]


def test_cut_off_answer_is_rejected(tmp_path):
    def cut(body, key):
        return {"content": [{"type": "text", "text": "{\"headline\":"}], "stop_reason": "max_tokens", "usage": {}}
    with pytest.raises(ValueError):
        ma.run(args_for(tmp_path, window("2026-12-02T04:00:00+00:00", 60_000), "2026-12-02/1100"), "k", cut)
    assert not (tmp_path / "repo" / "analysis" / "latest.md").exists()


def test_retries_on_overload_then_succeeds(monkeypatch):
    calls = []

    def post(body, key, timeout=600.0):
        calls.append(1)
        if len(calls) < 3:
            e = ma.ApiError(529, "overloaded")
            e.retry_after = "1"
            raise e
        return {"ok": True}
    monkeypatch.setattr(ma, "post", post)
    slept = []
    assert ma.call_claude({}, "k", sleep=slept.append) == {"ok": True} and slept == [1.0, 1.0]
    monkeypatch.setattr(ma, "post", lambda b, k, timeout=600.0: (_ for _ in ()).throw(ma.ApiError(401, "bad key")))
    with pytest.raises(ma.ApiError):
        ma.call_claude({}, "k", sleep=slept.append)


def test_checkpoints_and_close_after_72h():
    calls = [{"token": A, "stance": "focus", "window_until": "2026-12-01T00:00:00+00:00", "mc_ref_usd": 100_000,
              "ath_ref_usd": 120_000, "status": "open"}]
    ma.score_calls(calls, window("2026-12-02T00:00:00+00:00", 50_000))       # +24 h
    c = calls[0]
    assert set(c["checks"]) == {"h4", "h24"} and c["last_ret"] == -0.5 and c["status"] == "open"
    ma.score_calls(calls, window("2026-12-04T00:00:00+00:00", 4_000))        # +72 h
    assert c["checks"]["h72"]["ret"] == -0.96 and c["dead"] and c["status"] == "closed"
    ma.score_calls(calls, window("2026-12-05T00:00:00+00:00", 999_000))      # closed: untouched
    assert c["last_usd"] == 4_000


def test_main_needs_a_key(monkeypatch, tmp_path):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    p = tmp_path / "r.json"
    p.write_text("{}")
    assert ma.main(["--report-json", str(p), "--stamp", "2026-12-02/1100"]) == 2
    with pytest.raises(SystemExit):
        ma.main(["--report-json", str(p), "--stamp", "bad"])


def test_card_events_are_anonymised():
    pytest.importorskip("sqlalchemy")
    spec2 = importlib.util.spec_from_file_location("card_report_ev", SCRIPT.parent / "card_report.py")
    cr = importlib.util.module_from_spec(spec2)
    sys.modules["card_report_ev"] = cr          # dataclasses look their module up here
    spec2.loader.exec_module(cr)
    alias: dict[str, str] = {}
    when = datetime(2026, 12, 2, 3, 7, 41, tzinfo=timezone.utc)
    ev = cr.card_event(when, "BUY", {"wallet": WALLET, "hype_wei": str(int(12.345e18)), "rank": 7,
                                     "perf": {"wins": 3, "closes": 4, "rank": 2, "of": 40},
                                     "notes": [f"from {WALLET}"], "wallets": [WALLET]}, alias)
    assert ev == {"t": "10:05", "card": "BUY", "w": "w1", "hype": 12.0, "rank": "top10",
                  "win_rate_30d": 0.75, "closes_30d": 4, "perf_rank": "2/40", "notes": ["from 0x…"]}
    assert cr.card_event(when, "SELL", {"wallet": "0x" + "88" * 20}, alias)["w"] == "w2"
