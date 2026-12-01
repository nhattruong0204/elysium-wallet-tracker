"""Reply threads: later cards about a token reply to its first detail card (notify.py)."""
from __future__ import annotations

import json

import pytest

from agora_tracker.config import TelegramConfig, load_config
from agora_tracker.notify import Notifier, opens_thread

A = "0x" + "a1" * 20
B = "0x" + "b2" * 20


class Resp:
    def __init__(self, mid: int, status: int = 200, text: str = ""):
        self.status_code, self.text, self._mid = status, text, mid

    def json(self):
        return {"ok": True, "result": {"message_id": self._mid}}

    def raise_for_status(self):
        pass


@pytest.fixture
def tg(store):
    sent: list[dict] = []
    ids = iter(range(100, 10_000))

    def post(url, json, timeout):
        sent.append(json)
        return Resp(next(ids))

    def make(**kw):
        n = Notifier(store, TelegramConfig(bot_token="1:x", chat_id="-42", min_interval_s=0, **kw))
        n.session.post = post
        return n
    return make, sent


def buy(tok=A, key=None):
    return {"type": "trade", "kind": "BUY", "token": tok, "symbol": "T", "is_new": True}


def sell(tok=A):
    return {"type": "trade", "kind": "SELL", "token": tok, "symbol": "T"}


def reply_of(msg: dict) -> int | None:
    return (msg.get("reply_parameters") or {}).get("message_id")


def test_later_cards_reply_to_the_first_detail_card(store, tg):
    make, sent = tg
    n = make()
    store.enqueue_now("1", "buy A", payload=buy())                       # anchor -> message 100
    store.enqueue_now("2", "sell A", payload=sell())
    store.enqueue_now("3", "cluster A", payload={"type": "cluster", "token": A, "symbol": "T"})
    store.enqueue_now("4", "paper A", payload={"type": "paper", "kind": "open", "token": A})
    store.enqueue_now("5", "buy B", payload=buy(B))                      # B's own anchor -> 104
    store.enqueue_now("6", "sell B", payload=sell(B))
    store.enqueue_now("7", "plain text, no token")
    assert n.drain() == 7
    assert [reply_of(m) for m in sent] == [None, 100, 100, 100, None, 104, None]
    assert sent[1]["reply_parameters"]["allow_sending_without_reply"] is True
    store.enqueue_now("8", "buy A again", payload=buy())                 # a new drain, same thread
    assert n.drain() == 1 and reply_of(sent[-1]) == 100


def test_a_sell_before_any_detail_card_does_not_anchor(store, tg):
    make, sent = tg
    n = make()
    store.enqueue_now("1", "sell A", payload=sell())                     # bought before the feature
    store.enqueue_now("2", "buy A", payload=buy())                       # first detail card -> 101
    store.enqueue_now("3", "sell A", payload=sell())
    assert n.drain() == 3
    assert [reply_of(m) for m in sent] == [None, None, 101]


def test_threads_survive_a_restart_and_expire(store, tg):
    make, sent = tg
    make().drain()
    store.enqueue_now("1", "buy A", payload=buy())
    assert make().drain() == 1                                           # anchor 100
    store.enqueue_now("2", "sell A", payload=sell())
    assert make().drain() == 1 and reply_of(sent[-1]) == 100             # new process, same thread
    with store.tx() as c:
        c.exec_driver_sql("UPDATE service_state SET updated_at = now() - interval '8 days' "
                          "WHERE key LIKE 'tganchor:%%'")
    store.enqueue_now("3", "sell A", payload=sell())
    store.enqueue_now("4", "buy A", payload=buy())                       # opens a new thread
    store.enqueue_now("5", "sell A", payload=sell())
    n = make()
    assert n.drain() == 3
    assert [reply_of(m) for m in sent[-3:]] == [None, None, 103]
    with store.tx() as c:
        keys = [r[0] for r in c.exec_driver_sql(
            "SELECT key FROM service_state WHERE key LIKE 'tganchor:%%'")]
        val = c.exec_driver_sql("SELECT value FROM service_state WHERE key = %s",
                                (keys[0],)).scalar()
    assert keys == [f"tganchor:-42:{A}"] and val["message_id"] == 103


def test_expired_anchors_are_pruned(store, tg):
    make, _ = tg
    store.enqueue_now("1", "buy A", payload=buy())
    make().drain()
    with store.tx() as c:
        c.exec_driver_sql("UPDATE service_state SET updated_at = now() - interval '8 days' "
                          "WHERE key LIKE 'tganchor:%%'")
    assert store.prune_alert_anchors(7 * 86400) == 1


def test_threading_off_and_dry_run_never_reply(store, tg):
    make, sent = tg
    n = make(reply_thread_days=0)
    store.enqueue_now("1", "buy A", payload=buy())
    store.enqueue_now("2", "sell A", payload=sell())
    assert n.drain() == 2 and [reply_of(m) for m in sent] == [None, None]
    dry = Notifier(store, TelegramConfig(), dry_run=True)
    store.enqueue_now("3", "sell A", payload=sell())
    assert dry.drain() == 1


def test_a_broken_lookup_never_holds_a_card_back(store, tg, monkeypatch):
    make, sent = tg
    n = make()
    store.enqueue_now("1", "buy A", payload=buy())
    n.drain()

    def boom(*a, **k):
        raise RuntimeError("db hiccup")
    monkeypatch.setattr(store, "alert_anchor", boom)
    store.enqueue_now("2", "sell A", payload=sell())
    assert n.drain() == 1 and reply_of(sent[-1]) is None
    assert store.outbox_counts() == {"sent": 2}


def test_plain_text_fallback_keeps_the_reply(store):
    sent = []
    resps = iter([Resp(100), Resp(0, 400, "Bad Request: can't parse entities"), Resp(101)])
    n = Notifier(store, TelegramConfig(bot_token="1:x", chat_id="-42", min_interval_s=0))
    n.session.post = lambda url, json, timeout: (sent.append(json), next(resps))[1]
    store.enqueue_now("1", "buy A", payload=buy())
    store.enqueue_now("2", "<b>broken", payload=sell())
    assert n.drain() == 2
    assert reply_of(sent[1]) == 100 and reply_of(sent[2]) == 100 and "parse_mode" not in sent[2]


def test_which_cards_open_a_thread_and_config():
    assert opens_thread(buy()) and opens_thread({"type": "cluster", "token": A})
    assert opens_thread({"type": "launch", "kind": "pool", "token": A})
    assert not opens_thread(sell()) and not opens_thread({"type": "paper", "kind": "open", "token": A})
    assert not opens_thread({"type": "launch", "kind": "new_launchpad"}) and not opens_thread(None)
    assert TelegramConfig().reply_thread_days == 7.0


def test_config_reads_reply_thread_days(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text(json.dumps({"chain": {"rpc_urls": ["https://rpc.example"]},
                             "telegram": {"reply_thread_days": 3}}))
    assert load_config(str(p)).telegram.reply_thread_days == 3.0
