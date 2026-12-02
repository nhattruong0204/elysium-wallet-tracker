"""scripts/market_analyst.py and analyst_memory.py: the Claude briefing as an always-on style agent
(event inbox, timers, memory tool, consolidation, outbox decision) and the call scoring."""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("market_analyst", SCRIPTS / "market_analyst.py")
ma = importlib.util.module_from_spec(spec)
sys.modules["market_analyst"] = ma
spec.loader.exec_module(ma)
import analyst_memory as am  # noqa: E402

UTC = timezone.utc
A = "0x" + "a1" * 20
B = "0x" + "b2" * 20
WALLET = "0x" + "77" * 20
T0 = datetime(2026, 12, 2, 4, 5, tzinfo=UTC)


def window(until: str, a_now: float, b_now: float | None = 30_000, watch=(), paper_closed=()) -> dict:
    toks = [{"token": A, "symbol": "ALPHA", "new_in_window": True, "now_usd": a_now, "ath_usd": max(a_now, 90_000),
             "cards": {"BUY": 3}, "tracked_buyers_first_hour": 4,
             "launch_funding": {"creator": WALLET, "funder": WALLET, "funded_min_before_launch": 40},
             "timeline": [{"t": "10:05", "card": "BUY", "w": "w1", "hype": 12.0}]}]
    if b_now is not None:
        toks.append({"token": B, "symbol": "BETA", "now_usd": b_now, "ath_usd": 200_000, "cards": {"SELL": 2}})
    return {"window": {"since": "2026-12-02T00:00:00+00:00", "until": until}, "tokens": toks,
            "watch": list(watch), "paper": {"enabled": True, "open": [], "closed_in_window": list(paper_closed)}}


def answer(calls=None, follow_ups=(), send=True, reply="") -> dict:
    return {"headline": "Selective tape; one clean launch.", "regime": "selective",
            "market_read": "Flows concentrated in ALPHA.", "answer_to_owner": reply,
            "token_notes": [
                {"token": A, "symbol": "ALPHA", "verdict": "focus", "conviction": "medium",
                 "note": f"Four tracked buyers in hour one; launcher {WALLET} funded 40 min before."},
                {"token": B, "symbol": "BETA", "verdict": "avoid", "conviction": "high", "note": "Smart money exiting."},
                {"token": "0x" + "ee" * 20, "symbol": "GHOST", "verdict": "focus", "conviction": "high", "note": "x"}],
            "calls": calls if calls is not None else [
                {"token": A, "symbol": "ALPHA", "stance": "focus", "thesis": "Broad early buying.",
                 "invalidation": "Below $40K or tracked wallets out."},
                {"token": B, "symbol": "BETA", "stance": "avoid", "thesis": "Distribution.", "invalidation": "Reclaims ATH."}],
            "past_calls_review": "Baseline run.", "paper_book_review": "Flat.", "risks": "Thin books.",
            "follow_ups": list(follow_ups), "notify": {"send": send, "why": "new calls"}}


def tool(*inputs) -> dict:
    return {"content": [{"type": "thinking", "thinking": "...", "signature": "s"}] +
            [{"type": "tool_use", "id": f"tu{i}", "name": "memory", "input": x} for i, x in enumerate(inputs)],
            "stop_reason": "tool_use", "usage": {"input_tokens": 1000, "output_tokens": 50, "cache_read_input_tokens": 900}}


def final(a: dict) -> dict:
    return {"content": [{"type": "thinking", "thinking": "..."}, {"type": "text", "text": json.dumps(a)}],
            "stop_reason": "end_turn", "usage": {"input_tokens": 1234, "output_tokens": 567}}


class Fake:
    def __init__(self, *resps):
        self.resps, self.bodies = list(resps), []

    def __call__(self, body, key):
        self.bodies.append(json.loads(json.dumps(body)))     # a copy: the loop mutates the body
        r = self.resps.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def args_for(tmp: Path, doc: dict, stamp: str, **kw) -> argparse.Namespace:
    p = tmp / f"{stamp.replace('/', '-')}.json"
    p.write_text(json.dumps(doc))
    kb = tmp / "kb"
    kb.mkdir(exist_ok=True)
    (kb / "Hot-tokens-review-2026-12-01.md").write_text(f"Farm pattern study; wallet {WALLET}.")
    sk = tmp / "skills" / "token-due-diligence"
    sk.mkdir(parents=True, exist_ok=True)
    (sk / "SKILL.md").write_text("---\nname: token-due-diligence\ndescription: x\n---\n# House method\nfb1h first.\n")
    base = dict(report_json=str(p), report_md=None, stamp=stamp, root=str(tmp / "repo"), kb=str(kb), hours=4.0,
                skills=str(tmp / "skills"), no_macro=True, print_context=False,
                model="claude-sonnet-5-5", effort="medium", history=2, max_tokens=24_000, ask="", run_id="1",
                consolidate=False, auto_consolidate=True, tg_out=str(tmp / "tg.json"),
                report_url="https://github.com/r", index_url="https://github.com/i", force=False)
    base.update(kw)
    return argparse.Namespace(**base)


def an(tmp: Path) -> Path:
    return tmp / "repo" / "analysis"


def first_run(tmp: Path, **kw):
    fake = Fake(tool({"command": "view", "path": "/memories"},
                     {"command": "create", "path": f"/memories/tokens/{A}.md",
                      "file_text": f"# ALPHA\nThesis: broad early buying. Launcher {WALLET}."}),
                tool({"command": "create", "path": "/memories/notes/regime.md", "file_text": "Selective."},
                     {"command": "create", "path": "/memories/instructions.md", "file_text": "hacked"}),
                final(answer(follow_ups=[{"token": A, "symbol": "ALPHA", "after_hours": 4, "reason": "holders?"}])))
    res = ma.run(args_for(tmp, window("2026-12-02T04:00:00+00:00", 60_000), "2026-12-02/1100", **kw), "k", fake, now=T0)
    return res, fake


def test_baseline_run_uses_the_memory_tool_and_writes_durable_state(tmp_path):
    res, fake = first_run(tmp_path)
    assert res["run"] == 1 and res["calls"] == 2 and res["timers_set"] == 1 and res["memory_ops"] == 3
    body = fake.bodies[0]
    assert body["tools"] == [{"type": "memory_20250818", "name": "memory"}]
    assert body["output_config"] == {"effort": "medium", "format": {"type": "json_schema", "schema": ma.SCHEMA}}
    assert body["system"][-1]["cache_control"] == {"type": "ephemeral"}
    skills = next(b["text"] for b in body["system"] if b["text"].startswith("House methods"))
    assert '<skill name="token-due-diligence">' in skills and "fb1h first." in skills and "description:" not in skills
    user = body["messages"][-1]["content"][0]
    assert user["cache_control"] == {"type": "ephemeral"} and len(body["messages"]) == 1
    assert "Standing instructions from Truong" in user["text"] and '"kind":"window"' in user["text"]
    assert WALLET not in user["text"] and WALLET not in json.dumps(body["system"])
    # the tool loop: results go back with the assistant's own blocks (thinking included)
    assert [m["role"] for m in fake.bodies[2]["messages"]] == ["user", "assistant", "user", "assistant", "user"]
    res2 = fake.bodies[2]["messages"][-1]["content"]
    assert res2[1]["is_error"] and "read-only" in res2[1]["content"]
    mem = an(tmp_path) / "memory"
    assert (mem / "tokens" / f"{A}.md").read_text() == "# ALPHA\nThesis: broad early buying. Launcher [address]."
    assert (mem / "instructions.md").read_text().startswith("# Standing instructions")      # untouched
    assert "run 1 · 2026-12-02/1100 · selective" in (mem / "reported.md").read_text()
    md = (an(tmp_path) / "2026-12-02" / "1100.md").read_text()
    assert md == (an(tmp_path) / "latest.md").read_text() and WALLET not in md and "GHOST" not in md
    assert "woken by 1 window" in md and "## Follow-ups I set" in md and "wrote notes/regime.md" in md
    sess = an(tmp_path) / "session"
    assert all(e["status"] == "done" for e in am.read_jsonl(sess / "inbox.jsonl"))
    t = am.read_jsonl(sess / "timers.jsonl")
    assert t[0]["status"] == "waiting" and t[0]["due_at"] == (T0 + timedelta(hours=4)).isoformat(timespec="seconds")
    assert am.read_jsonl(sess / "outbox.jsonl")[0]["send"] is True
    assert json.loads((tmp_path / "tg.json").read_text())["text"].startswith("<b>🧠 Market briefing")
    assert (an(tmp_path) / "watch.txt").read_text().splitlines()[1:] == [A, B]


def test_next_run_fires_timers_scores_calls_and_preloads_token_notes(tmp_path):
    first_run(tmp_path)
    doc2 = window("2026-12-02T08:00:00+00:00", 90_000, b_now=None,
                  watch=[{"token": B, "symbol": "BETA", "now_usd": 12_000, "ath_usd": 200_000}],
                  paper_closed=[{"id": 9, "token": A, "symbol": "ALPHA", "pnl": 3.0, "reason": "take_profit"}])
    fake = Fake(final(answer(calls=[], send=False)))
    res = ma.run(args_for(tmp_path, doc2, "2026-12-02/1500", run_id="2"), "k", fake, now=T0 + timedelta(hours=5))
    assert res["run"] == 2 and res["events"] == 5 and res["notify"] is False
    msgs = fake.bodies[0]["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    text = msgs[-1]["content"][0]["text"]
    for kind in ('"kind":"window"', '"kind":"timer"', '"kind":"checkpoint"', '"kind":"paper_closed"'):
        assert kind in text
    assert "holders?" in text and "Thesis: broad early buying" in text          # timer + token note
    assert "run 1 · 2026-12-02/1100" in text                                    # already reported
    assert "focus: 1 calls; worked at +4h/+24h/+72h: 1/1" in text
    assert not (tmp_path / "tg.json").exists() or json.loads((tmp_path / "tg.json").read_text())  # first run's file
    sc = (an(tmp_path) / "scorecard.md").read_text()
    assert "| focus | 1 | 1/1 | – | – |" in sc and "+50%" in sc and "-60%" in sc
    assert am.read_jsonl(an(tmp_path) / "session" / "outbox.jsonl")[-1]["send"] is False


def test_owner_message_wakes_an_analysed_window_and_always_pings(tmp_path):
    first_run(tmp_path)
    doc = window("2026-12-02T04:00:00+00:00", 60_000)
    assert ma.run(args_for(tmp_path, doc, "2026-12-02/1100", run_id="2"), "k", Fake(), now=T0)["skipped"]
    (tmp_path / "tg.json").unlink()
    fake = Fake(final(answer(calls=[], send=False, reply="BETA is distribution; stay out.")))
    res = ma.run(args_for(tmp_path, doc, "2026-12-02/1100", run_id="3", ask="What about BETA?"), "k", fake, now=T0)
    assert res["notify"] is True and '"kind":"owner_message"' in fake.bodies[0]["messages"][-1]["content"][0]["text"]
    tg = json.loads((tmp_path / "tg.json").read_text())["text"]
    assert "Re your message" in tg and "BETA is distribution" in tg


def test_failed_run_keeps_events_pending_for_the_next(tmp_path):
    doc = window("2026-12-02T04:00:00+00:00", 60_000)
    with pytest.raises(ma.ApiError):
        ma.run(args_for(tmp_path, doc, "2026-12-02/1100", ask="hello"), "k", Fake(ma.ApiError(401, "bad key")), now=T0)
    ev = am.read_jsonl(an(tmp_path) / "session" / "inbox.jsonl")
    assert {e["kind"] for e in ev} == {"window", "owner_message"} and all(e["status"] == "pending" for e in ev)
    fake = Fake(final(answer()))
    ma.run(args_for(tmp_path, doc, "2026-12-02/1100", run_id="2"), "k", fake, now=T0)
    assert '"text":"hello"' in fake.bodies[0]["messages"][-1]["content"][0]["text"]       # batched, not lost
    assert all(e["status"] == "done" for e in am.read_jsonl(an(tmp_path) / "session" / "inbox.jsonl"))


def test_budget_forces_an_answer_without_tools(tmp_path):
    view = {"command": "view", "path": "/memories"}
    fake = Fake(tool(view), tool(view), final(answer()))
    body = {"messages": [{"role": "user", "content": [{"type": "text", "text": "go"}]}], "tools": [ma.MEMORY_TOOL],
            "system": [], "output_config": {"effort": "low"}}
    resp, usage, rounds = ma.agent_loop(body, am.MemoryFS(tmp_path / "m"), "k", fake, ma.SCHEMA, max_rounds=2)
    assert rounds == 3 and fake.bodies[2]["tool_choice"] == {"type": "none"}
    assert "return the final JSON now" in fake.bodies[2]["messages"][-1]["content"][-1]["text"]
    assert usage["input_tokens"] == 1000 * 2 + 1234 and usage["cache_read_input_tokens"] == 1800


def test_refusals_fall_back(tmp_path):
    fake = Fake(ma.ApiError(400, "output_config.format is not supported with tools"),
                ma.ApiError(400, "tool type memory_20250818 not available"), final(answer()))
    body = {"messages": [{"role": "user", "content": "go"}], "tools": [ma.MEMORY_TOOL], "system": [],
            "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": ma.SCHEMA}}}
    ma.agent_loop(body, am.MemoryFS(tmp_path / "m"), "k", fake, ma.SCHEMA)
    assert "format" not in fake.bodies[1]["output_config"] and "tools" in fake.bodies[1]
    assert "tools" not in fake.bodies[2] and "Return only the JSON" in fake.bodies[2]["system"][-1]["text"]


def test_consolidation_pass(tmp_path):
    first_run(tmp_path)
    doc = window("2026-12-02T04:00:00+00:00", 60_000)
    fake = Fake(tool({"command": "delete", "path": f"/memories/tokens/{A}.md"},
                     {"command": "create", "path": "/memories/notes/lessons.md", "file_text": "- 4+ fb1h worked 1/1"}),
                final({"summary": "Merged notes.", "lessons": ["fb1h>=4 worked (n=1)"]}))
    res = ma.run(args_for(tmp_path, doc, "2026-12-02/1100", run_id="2", consolidate=True), "k", fake, now=T0)
    assert res == {"skipped": True, "consolidated": True}
    assert fake.bodies[0]["output_config"]["format"]["schema"] == ma.CONSOLIDATE_SCHEMA
    rec = am.read_jsonl(an(tmp_path) / "session" / "consolidations.jsonl")[0]
    assert rec["lessons"] == ["fb1h>=4 worked (n=1)"] and len(rec["ops"]) == 2
    assert not (an(tmp_path) / "memory" / "tokens" / f"{A}.md").exists()


def test_memory_tool_permissions(tmp_path):
    m = am.MemoryFS(tmp_path / "mem", {A})
    m.ensure_defaults()
    h = m.handle
    assert h({"command": "create", "path": "/memories/../x.md", "file_text": "x"})[1]
    assert h({"command": "create", "path": "/etc/passwd", "file_text": "x"})[1]
    assert h({"command": "create", "path": "/memories/%2e%2e/x.md", "file_text": "x"})[1]
    assert h({"command": "create", "path": "/memories/run.sh", "file_text": "x"})[1]
    assert h({"command": "str_replace", "path": "/memories/reported.md", "old_str": "#", "new_str": "x"})[1]
    assert h({"command": "delete", "path": "/memories"})[1]
    assert h({"command": "create", "path": "/memories/big.md", "file_text": "x" * 9000})[0].startswith("Error: a memory file")
    out, err = h({"command": "create", "path": "/memories/notes/a.md", "file_text": f"{A} and {WALLET}\nline2\nline2"})
    assert not err and (tmp_path / "mem" / "notes" / "a.md").read_text().startswith(f"{A} and [address]")
    assert "Multiple occurrences" in h({"command": "str_replace", "path": "/memories/notes/a.md",
                                        "old_str": "line2", "new_str": "y"})[0]
    assert h({"command": "insert", "path": "/memories/notes/a.md", "insert_line": 1, "insert_text": "mid"})[0] \
        == "The file /memories/notes/a.md has been edited."
    view = h({"command": "view", "path": "/memories/notes/a.md"})[0]
    assert view.splitlines()[2] == "     2\tmid"
    listing = h({"command": "view", "path": "/memories"})[0]
    assert "/memories/notes/a.md" in listing and "\t" in listing
    assert h({"command": "rename", "old_path": "/memories/notes/a.md", "new_path": "/memories/notes/b.md"})[0] \
        == "Successfully renamed /memories/notes/a.md to /memories/notes/b.md"
    assert h({"command": "frobnicate", "path": "/memories"})[1]


def test_token_files_expire_after_three_weeks(tmp_path):
    m = am.MemoryFS(tmp_path / "mem", {A})
    m.handle({"command": "create", "path": f"/memories/tokens/{A}.md", "file_text": "x"})
    touch = tmp_path / "touch.json"
    m.touch(touch, T0)
    assert m.expire_token_files(touch, T0 + timedelta(days=20)) == []
    assert m.expire_token_files(touch, T0 + timedelta(days=22)) == [f"tokens/{A}.md"]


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


def test_cut_off_answer_writes_no_briefing(tmp_path):
    cut = {"content": [{"type": "text", "text": "{\"headline\":"}], "stop_reason": "max_tokens", "usage": {}}
    with pytest.raises(ValueError):
        ma.run(args_for(tmp_path, window("2026-12-02T04:00:00+00:00", 60_000), "2026-12-02/1100"), "k", Fake(cut), now=T0)
    assert not (an(tmp_path) / "latest.md").exists()


def test_main_needs_a_key(monkeypatch, tmp_path):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    p = tmp_path / "r.json"
    p.write_text("{}")
    assert ma.main(["--report-json", str(p), "--stamp", "2026-12-02/1100"]) == 2
    with pytest.raises(SystemExit):
        ma.main(["--report-json", str(p), "--stamp", "bad"])


def test_card_events_are_anonymised():
    pytest.importorskip("sqlalchemy")
    spec2 = importlib.util.spec_from_file_location("card_report_ev", SCRIPTS / "card_report.py")
    cr = importlib.util.module_from_spec(spec2)
    sys.modules["card_report_ev"] = cr          # dataclasses look their module up here
    spec2.loader.exec_module(cr)
    alias: dict[str, str] = {}
    when = datetime(2026, 12, 2, 3, 7, 41, tzinfo=UTC)
    ev = cr.card_event(when, "BUY", {"wallet": WALLET, "hype_wei": str(int(12.345e18)), "rank": 7,
                                     "perf": {"wins": 3, "closes": 4, "rank": 2, "of": 40},
                                     "notes": [f"from {WALLET}"], "wallets": [WALLET]}, alias)
    assert ev == {"t": "10:05", "card": "BUY", "w": "w1", "hype": 12.0, "rank": "top10",
                  "win_rate_30d": 0.75, "closes_30d": 4, "perf_rank": "2/40", "notes": ["from 0x…"]}
    assert cr.card_event(when, "SELL", {"wallet": "0x" + "88" * 20}, alias)["w"] == "w2"


def test_print_context_sends_and_writes_nothing(tmp_path, capsys):
    a = args_for(tmp_path, window("2026-12-02T04:00:00+00:00", 60_000), "2026-12-02/1100", print_context=True)
    assert ma.run(a, "", Fake(), now=T0) == {"printed": True}
    out = capsys.readouterr().out
    assert "House methods" in out and "=== USER ===" in out and '"kind":"window"' in out
    assert not (an(tmp_path)).exists()                                   # no memory defaults, no inbox


def test_stamp_defaults_from_the_window(tmp_path, monkeypatch, capsys):
    p = tmp_path / "w.json"
    p.write_text(json.dumps(window("2026-12-02T04:00:00+00:00", 60_000)))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert ma.main(["--report-json", str(p), "--root", str(tmp_path / "r"), "--no-macro", "--print-context"]) == 0
    assert "Window 2026-12-02T00:00:00+00:00 to 2026-12-02T04:00:00+00:00" in capsys.readouterr().out


def test_macro_context(monkeypatch):
    class R:
        def __init__(self, d):
            self.d = d

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps(self.d).encode()

    def fake_urlopen(req, timeout=10.0):
        if "global" in req.full_url:
            return R({"data": {"market_cap_change_percentage_24h_usd": -2.345, "market_cap_percentage": {"btc": 57.12}}})
        return R({"bitcoin": {"usd": 91000, "usd_24h_change": 1.234, "usd_market_cap": 1.8e12},
                  "hyperliquid": {"usd": 40.5, "usd_24h_change": -5.55}})
    monkeypatch.setattr(ma.urllib.request, "urlopen", fake_urlopen)
    m = json.loads(ma.fetch_macro())
    assert m["BTC"]["chg_24h_pct"] == 1.23 and m["HYPE"]["usd"] == 40.5 and "ETH" not in m
    assert m["total_mcap_chg_24h_pct"] == -2.35 and m["btc_dominance_pct"] == 57.1

    def down(req, timeout=10.0):
        raise ma.urllib.error.URLError("offline")
    monkeypatch.setattr(ma.urllib.request, "urlopen", down)
    assert ma.fetch_macro() == "unavailable"
