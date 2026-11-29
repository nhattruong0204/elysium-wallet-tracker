"""Telegram-only mute by launchpad (alerts.telegram_mute_launchpads), used for Eleos.

Every Telegram alert about a token of a muted launchpad is closed unsent ("suppressed: ..."),
as with the per-token mute. Unknown launchpads and failed lookups still send: missing market
data never holds an alert back. Paper book cards are never muted."""

from __future__ import annotations

import json

import pytest
import sqlalchemy as sa
import yaml
from test_cards import FakeResp

from agora_tracker.config import TelegramConfig, load_config
from agora_tracker.notify import Notifier

ELEOS_TOK = "0x" + "e1" * 20
MONTRA_TOK = "0x" + "a2" * 20
NEW_TOK = "0x" + "b3" * 20          # Agora has no launchpad for it yet
BROKEN_TOK = "0x" + "c4" * 20       # the lookup raises
PADS = {ELEOS_TOK: "Eleos", MONTRA_TOK: "montra", NEW_TOK: None}


def lookup(tok: str) -> str | None:
    if tok == BROKEN_TOK:
        raise RuntimeError("agora down")
    return PADS.get(tok)


def queue(store, key, token=None, kind="trade"):
    payload = {"type": kind, "token": token} if token else ({"type": kind} if kind else None)
    store.enqueue_now(key, f"text {key}", payload=payload)


def notifier(store, sent, pads=("eleos",)):
    n = Notifier(store, TelegramConfig(bot_token="1:x", chat_id="1", min_interval_s=0),
                 suppress_launchpads=pads, launchpad_of=lookup)
    n.session.post = lambda url, json, timeout: (sent.append(json["text"]), FakeResp(200))[1]
    return n


def rows(store):
    with store.tx() as c:
        return {r["dedup_key"]: dict(r) for r in c.execute(sa.text(
            "SELECT dedup_key, status, last_error FROM notification_outbox")).mappings()}


def test_eleos_alerts_are_closed_unsent_and_everything_else_goes_out(store):
    queue(store, "ev:eleos-buy", ELEOS_TOK)
    queue(store, "signal:eleos-cluster", ELEOS_TOK, kind="cluster")
    queue(store, "burst:eleos", ELEOS_TOK, kind="burst")
    queue(store, "ev:montra", MONTRA_TOK)
    queue(store, "ev:new", NEW_TOK)
    queue(store, "ev:broken", BROKEN_TOK)
    queue(store, "lb:RANK:x:1", kind=None)                 # no payload, no token
    sent: list[str] = []
    assert notifier(store, sent).drain() == 4
    assert sorted(sent) == ["text ev:broken", "text ev:montra", "text ev:new", "text lb:RANK:x:1"]
    r = rows(store)
    for k in ("ev:eleos-buy", "signal:eleos-cluster", "burst:eleos"):
        assert r[k]["status"] == "dead"
        assert r[k]["last_error"] == ("suppressed: eleos token, not sent "
                                      "(alerts.telegram_mute_launchpads)")
    counts = store.outbox_counts()
    assert counts["suppressed"] == 3 and counts["sent"] == 4   # not counted as failures


def test_paper_book_cards_are_never_muted(store):
    store.enqueue_now("paper:life-1:9:open", "paper card",
                      payload={"type": "paper", "token": ELEOS_TOK, "text": "paper card"})
    sent: list[str] = []
    assert notifier(store, sent).drain() == 1 and sent == ["paper card"]


@pytest.mark.parametrize("pads", [(), ("volta",)])
def test_without_the_launchpad_in_the_mute_nothing_changes(store, pads):
    queue(store, "ev:eleos-buy", ELEOS_TOK)
    sent: list[str] = []
    assert notifier(store, sent, pads=pads).drain() == 1 and sent == ["text ev:eleos-buy"]


def test_config_merges_the_environment_case_insensitively(tmp_path, monkeypatch):
    p = tmp_path / "c.yaml"
    p.write_text(json.dumps({"chain": {"rpc_urls": ["http://x"]},
                             "alerts": {"telegram_mute_launchpads": ["Volta"]}}))
    monkeypatch.setenv("ALERTS_TELEGRAM_MUTE_LAUNCHPADS", " Eleos, eleos ,")
    assert load_config(str(p)).alerts.telegram_mute_launchpads == ["eleos", "volta"]
    monkeypatch.delenv("ALERTS_TELEGRAM_MUTE_LAUNCHPADS")
    assert load_config(str(p)).alerts.telegram_mute_launchpads == ["volta"]


def test_store_reads_the_collected_launchpad(store):
    with store.tx() as c:
        c.execute(sa.text("INSERT INTO token_profiles (chain_id, address, symbol, launchpad) "
                          "VALUES (:c, :a, 'E', 'Eleos')"), {"c": store.chain_id, "a": ELEOS_TOK})
    assert store.token_launchpad(ELEOS_TOK) == "eleos"
    assert store.token_launchpad(ELEOS_TOK.upper().replace("0X", "0x")) == "eleos"
    assert store.token_launchpad(MONTRA_TOK) is None


def test_production_mutes_eleos_and_the_32_flippers_on_all_three_services():
    env = {s: yaml.safe_load(open("docker-compose.yml"))["services"][s]["environment"]
           for s in ("tracker", "web", "consensus-alerts")}
    assert env["tracker"]["ALERTS_TELEGRAM_MUTE_LAUNCHPADS"] == "eleos"
    muted = [str(e["TRACKING_MUTED_WALLETS"]).split() for e in env.values()]
    assert muted[0] == muted[1] == muted[2] and len(muted[0]) == len(set(muted[0])) == 32
    assert all(len(w) == 42 and w == w.lower() and w.startswith("0x") for w in muted[0])
    blocked = set(str(env["tracker"]["TRACKING_BLOCKED_WALLETS"]).split())
    assert not blocked & set(muted[0])                 # blocked wins; no address in both
    assert "0x95fa70efcb193961d3c0a7e6889616643a0c5576" in muted[0]   # Agora #1, 875 launches
