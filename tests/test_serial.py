"""Serial launchers (serial.py): the funding trace, the cluster counts in service_state, the
warning line on the 🧠 block and on the paper book's BUY card (warning only, never a skip)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from conftest import CHAIN
from test_paperbook import TOK as PTOK
from test_paperbook import detail, kinds, make, payload

from agora_tracker import schema as t
from agora_tracker import serial
from agora_tracker.serial import SerialTracer, funding_of
from agora_tracker.thesis import Facts, compose

FUNDER = "0x" + "0a" * 20
BRIDGE = "0x" + "be" * 20


def a(i: int) -> str:
    return "0x" + f"{i:040x}"


class Chain:
    """Archive reads for a few wallets: `first[w]` is the block where w is funded, `launch[w]`
    the block of its first own transaction, `via[w]` the funding tx sender (None: internal)."""

    def __init__(self, head=200_000):
        self.head, self.first, self.launch, self.via, self.amount = head, {}, {}, {}, {}
        self.code, self.nonce_now, self.calls = {}, {}, 0

    def add(self, w, funded, launched, via=FUNDER, amount=17.84):
        self.first[w], self.launch[w], self.via[w], self.amount[w] = funded, launched, via, amount

    def call(self, m, p):
        self.calls += 1
        if m == "eth_blockNumber":
            return hex(self.head)
        if m in ("eth_getBalance", "eth_getTransactionCount"):
            w, b = p[0], p[1]
            b = self.head if b == "latest" else int(b, 16)
            if m == "eth_getTransactionCount" and p[1] == "latest" and w in self.nonce_now:
                return hex(self.nonce_now[w])
            if w not in self.first:
                return "0x0"
            if m == "eth_getBalance":
                return hex(10**18) if b >= self.first[w] else "0x0"
            return hex(1) if b >= self.launch[w] else "0x0"
        if m == "eth_getBlockByNumber":
            b = int(p[0], 16)
            txs = [{"from": self.via[w], "to": w, "value": hex(int(self.amount[w] * 1e18))}
                   for w in self.first if self.first[w] == b and self.via[w]]
            return {"number": p[0], "timestamp": hex(1_796_000_000 + b), "transactions": txs}
        if m == "eth_getCode":
            return self.code.get(p[0], "0x")
        raise AssertionError(m)


def test_funding_is_found_in_a_few_dozen_reads():
    ch = Chain()
    w = a(1)
    ch.add(w, funded=150_000, launched=150_020)
    r = funding_of(ch, w, 150_030, ch.head)
    assert r == {"kind": "transfer", "funder": FUNDER, "amount": 17.84, "block": 150_000,
                 "funded_at": 1_796_000_000 + 150_000}
    assert ch.calls < 45
    ch.add(a(2), funded=90_000, launched=150_000, via=None)
    assert funding_of(ch, a(2), 150_010, ch.head)["kind"] == "internal"
    assert funding_of(ch, a(3), 150_010, ch.head) == {"kind": "unused"}
    ch.add(a(4), funded=1, launched=1)
    assert funding_of(ch, a(4), 150_010, ch.head) == {"kind": "genesis"}


def card(creator, launched_at, block):
    return {"creator": creator, "launchBlock": block, "launchedAt": int(launched_at * 1000)}


def test_a_farm_is_counted_by_its_funder_and_bridges_never_cluster(store):
    ch = Chain()
    cards = {}
    t0 = datetime(2026, 11, 26, 12, tzinfo=timezone.utc).timestamp()
    for i in range(5):                                  # five fresh creators, one funder
        c = a(100 + i)
        ch.add(c, funded=100_000 + i * 1000, launched=100_010 + i * 1000)
        cards[a(i)] = card(c, t0 + i * 3600, 100_010 + i * 1000)
    for i in range(5, 9):                               # four creators paid by a bridge
        c = a(100 + i)
        ch.add(c, funded=100_000 + i * 1000, launched=100_010 + i * 1000, via=BRIDGE)
        cards[a(i)] = card(c, t0 + i * 3600, 100_010 + i * 1000)
    ch.code[BRIDGE] = "0x6080"
    st = SerialTracer(store, cards.get, ch, call_pause_s=0, hype_usd=lambda: 60.0)
    for tok in cards:
        st.trace(tok)
    st.trace(a(99))                                     # no card: recorded as failed
    assert store.launch_funding(a(99))["kind"] == "failed"
    with store.tx() as c:                               # three of the farm's tokens have snapshots
        c.execute(sa.insert(t.token_market_snapshots), [
            {"chain_id": CHAIN, "token": a(i), "captured_at": datetime.now(timezone.utc)
             - timedelta(minutes=5), "source": "agora", "mcap_hype": m}
            for i, m in ((0, 40.0), (1, 45.0), (2, 9000.0))])
    i = st.info(a(3))
    assert (i["funder"], i["n"], i["dead"], i["known"]) == (FUNDER, 5, 2, 3)
    assert serial.line(i) == ("Serial launcher: creator funded by 0x0a0a…0a0a, which funded 5 "
                              "launches since Nov 26 (2 of 3 now under $5K)")
    assert st.info(a(6)) is None                         # bridge-funded: no cluster
    assert store.launch_funding(a(6))["service"] is True
    assert st.info(a(99)) is None and a(99) in st._wanted  # failed: asked again


def test_one_creator_relaunching_counts_too(store):
    ch = Chain()
    c = a(200)
    ch.add(c, funded=50_000, launched=50_010, via=None)
    cards = {a(300 + i): card(c, 1_796_000_000 + i, 50_010 + i) for i in range(3)}
    st = SerialTracer(store, cards.get, ch, call_pause_s=0)
    for tok in cards:
        st.trace(tok)
    i = st.info(a(300))
    assert i["by_creator"] and i["n"] == 3
    assert serial.line(i).startswith("Serial launcher: this creator made 3 launches")


def test_untraced_launches_newest_first_and_wanted_tokens_go_first(store):
    now = datetime.now(timezone.utc)
    with store.tx() as c:
        c.execute(sa.insert(t.token_profiles), [
            {"chain_id": CHAIN, "address": a(400 + i), "symbol": f"T{i}", "launchpad": lp,
             "launched_at": now - timedelta(days=d)}
            for i, (lp, d) in enumerate((("montra", 1), ("montra", 2), ("elyspump", 1),
                                         ("montra", 30)))])
    since = (now - timedelta(days=14)).timestamp()
    assert store.untraced_montra_launches(since, 10) == [a(400), a(401)]
    store.put_launch_funding(a(400), {"token": a(400), "kind": "failed"})
    assert store.untraced_montra_launches(since, 10) == [a(401)]
    st = SerialTracer(store, lambda tok: None, Chain(), backfill_days=14)
    st.want(a(999))
    assert st._next() == a(999) and st._next() == a(401)


def test_the_warning_tops_the_thesis_block():
    f = Facts(PTOK, 1_796_000_000.0, serial="Serial launcher: creator funded by 0x0af5…cd69, "
              "which funded 26 launches since Nov 26", others_held_pct=20.0, others_n=4)
    _, bear = compose(f)
    assert [x.key for x in bear] == ["serial_launcher", "bundle_held"]


def test_the_paper_book_keeps_the_trade_and_shows_the_warning():
    book, store, montra, clock = make()
    book.serial_note = lambda tok: "Serial launcher: creator funded by 0x0af5…cd69, which " \
                                   "funded 26 launches since Nov 26"
    montra.d[PTOK] = detail(price=0.000105)
    book.handle(payload())
    assert PTOK in book.book["open"] and kinds(store)[-1] == "open"   # not skipped
    assert "⚠️ Serial launcher: creator funded by 0x0af5…cd69" in store.cards[-1][1]
    assert book.book["open"][PTOK]["warning"].startswith("Serial launcher")


def test_a_failing_lookup_never_blocks_the_book():
    book, store, montra, clock = make()

    def boom(tok):
        raise RuntimeError("db down")
    book.serial_note = boom
    montra.d[PTOK] = detail(price=0.000105)
    book.handle(payload())
    assert PTOK in book.book["open"] and "warning" not in book.book["open"][PTOK]


class Flaky(Chain):
    """Every third call fails, like a rate-limited public endpoint."""

    def call(self, m, p):
        self.calls += 1
        if self.calls % 3 == 0:
            raise RuntimeError("429")
        self.calls -= 1
        out = super().call(m, p)
        return out


def test_transient_rpc_errors_are_retried_inside_a_trace(store):
    ch = Flaky()
    ch.add(a(500), funded=120_000, launched=120_010)
    cards = {a(501): card(a(500), 1_796_000_000, 120_010)}
    waits: list[float] = []
    st = SerialTracer(store, cards.get, ch, call_pause_s=0, sleep=waits.append)
    rec = st.trace(a(501))
    assert rec["kind"] == "transfer" and rec["funder"] == FUNDER and waits


def test_failed_traces_are_retried_later_and_given_up_after_max_attempts(store):
    now = datetime.now(timezone.utc)
    with store.tx() as c:
        c.execute(sa.insert(t.token_profiles), [
            {"chain_id": CHAIN, "address": a(600), "symbol": "F", "launchpad": "montra",
             "launched_at": now - timedelta(days=1)}])

    class Down:
        def call(self, m, p):
            raise RuntimeError("down")
    cards = {a(600): card(a(601), 1_796_000_000, 1000)}
    clock = [now.timestamp()]
    st = SerialTracer(store, cards.get, Down(), call_pause_s=0, sleep=lambda s: None,
                      wall=lambda: clock[0], retry_after_s=1800, max_attempts=2)
    assert st._next() == a(600)
    assert st.trace(a(600))["kind"] == "failed"
    assert st._next() is None                          # not before the retry window
    with store.tx() as c:                              # the row was written half an hour ago
        c.execute(sa.text("UPDATE service_state SET updated_at = now() - interval '31 minutes'"))
    clock[0] += 1860
    assert st._next() == a(600)
    assert st.trace(a(600))["attempts"] == 2
    with store.tx() as c:
        c.execute(sa.text("UPDATE service_state SET updated_at = now() - interval '31 minutes'"))
    assert st._next() is None                          # max attempts reached
    no_card = SerialTracer(store, {}.get, Down(), call_pause_s=0, sleep=lambda s: None)
    no_card.trace(a(600))
    assert store.launch_funding(a(600))["why"] == "no Montra card"


def test_only_endpoints_that_serve_old_state_are_used():
    class One:
        def __init__(self, urls):
            self.u = urls[0]

        def call(self, m, p):
            if m == "eth_blockNumber":
                return hex(14_000_000)
            if "pruned" in self.u and int(p[1], 16) > 2_000_000:   # early state kept only
                raise RuntimeError("missing trie node")
            if "down" in self.u:
                raise RuntimeError("HTTP 502")
            return "0x0"
    assert serial.archive_urls(["https://archive", "https://pruned", "https://down"], One) == [
        "https://archive"]
    assert serial.archive_urls(["https://pruned"], One) == []
    assert serial.archive_blocks(14_000_000) == [1_000_000, 7_000_000, 14_000_000 - 673_920]


def test_the_tracer_waits_when_no_endpoint_has_old_state(store):
    import threading
    picks = []
    stop = threading.Event()

    def pick():
        picks.append(1)
        stop.set()          # end the loop after the first check
        return None
    st = SerialTracer(store, {}.get, Chain(), archive=pick)
    st.want(a(700))
    st.run(stop)
    assert picks == [1] and a(700) in st._wanted     # nothing traced without archive state
