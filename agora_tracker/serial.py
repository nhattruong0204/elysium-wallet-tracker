"""Serial launchers: who paid for a Montra token's creator wallet, and how many other launches
that same wallet paid for.

Owner request 2026-11-30, after a teammate tied 21 tokens to one dev. Our own trace found 26
of 28 launches (LQDS, PCOMP, ORAC, TOKOS, PEG, ASYNC, ... EL-3) made from a fresh creator
wallet that 0x0af5…cd69 had funded minutes earlier, mostly with exactly 17.840 HYPE
(docs/wiki/Serial-launcher-0x0af5-2026-11-30.md). The farm rotates creator wallets, so the
creator address says nothing; the wallet that funded it does.

How a creator is traced (`funding_of`), all read-only RPC on archive state:
  1. The card gives the creator and the launch block; the creator has been used by then.
  2. Walk back from the launch block in growing steps (64, 256, 1024 … blocks) until the
     creator had neither balance nor nonce, then bisect to the first block where it had one:
     about 20-30 calls for a wallet funded minutes before its launch.
  3. The plain HYPE transfer to the creator in that block names the funder. A funder that is
     a contract or a busy service (nonce above `service_nonce`) is recorded but never
     clusters, so a bridge or exchange cannot make everyone a "serial launcher".
Records live in service_state as `launchfund:<token>` (no schema change). The tracer runs on
its own thread: tokens an alert or the paper book asks about first, then new Montra launches,
then a backfill of the last `backfill_days`, one token every `pause_s`.

What it reports is a fact about money flow, not intent: one wallet paid for N launches. The
alert line and the paper card say exactly that, with the wallet, and how many of those
launches now trade under $5K where our snapshots know.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger(__name__)

DEAD_USD = 5_000.0


def _int(x: Any) -> int:
    return int(str(x), 16) if isinstance(x, str) and x.startswith("0x") else int(x or 0)


def funding_of(rpc: Any, addr: str, launch_block: int | None, head: int,
               pause: Callable[[], None] = lambda: None) -> dict:
    """{kind, funder, amount, block, funded_at} for `addr`'s first funding.

    kind: transfer (a plain HYPE transfer names the funder), internal (paid by a contract
    call: no funder), genesis (used from block 1), unused (never used)."""
    addr = addr.lower()

    def used(b: int) -> bool:
        pause()
        if _int(rpc.call("eth_getTransactionCount", [addr, hex(b)])) > 0:
            return True
        return _int(rpc.call("eth_getBalance", [addr, hex(b)])) > 0

    hi = min(head, launch_block) if launch_block else head
    if not used(hi):
        if hi == head or not used(head):
            return {"kind": "unused"}
        hi = head
    lo, step = None, 64
    while lo is None:
        probe = max(1, hi - step)
        if not used(probe):
            lo = probe
        elif probe == 1:
            return {"kind": "genesis"}
        else:
            hi, step = probe, step * 4
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if used(mid):
            hi = mid
        else:
            lo = mid
    blk = rpc.call("eth_getBlockByNumber", [hex(hi), True]) or {}
    ts = _int(blk.get("timestamp") or 0) or None
    for tx in blk.get("transactions") or []:
        if str(tx.get("to") or "").lower() == addr and _int(tx.get("value")) > 0:
            return {"kind": "transfer", "funder": str(tx.get("from") or "").lower(),
                    "amount": _int(tx.get("value")) / 1e18, "block": hi, "funded_at": ts}
    return {"kind": "internal", "block": hi, "funded_at": ts}


ARCHIVE_PROBE_ADDR = "0x0af518dad4da0339aad6870419b0d1126d16cd69"   # any address: state, not value


BLOCKS_PER_DAY = int(7.8 * 86400)


def archive_blocks(head: int) -> list[int]:
    """Old blocks an endpoint must serve: early chain, mid-history and a day ago. Agora's
    endpoint answers at block 1,000,000 but not at 9,000,000 (2026-12-01), so a single early
    probe let a pruned node through and every trace failed again."""
    return sorted({1_000_000, max(1, head // 2), max(1, head - BLOCKS_PER_DAY)})


def archive_urls(urls: list[str], client: Callable[[list[str]], Any],
                 blocks: list[int] | None = None) -> list[str]:
    """The endpoints that answer a balance read at every one of `blocks` (default: probed
    from the current head). On 2026-11-30 only Kinetiq's did: Agora's prunes old state
    ("missing trie node"), ElysPump 502s, Kleos is gone."""
    ok = []
    for u in urls:
        try:
            one = client([u])
            for b in blocks or archive_blocks(int(str(one.call("eth_blockNumber", [])), 16)):
                one.call("eth_getBalance", [ARCHIVE_PROBE_ADDR, hex(b)])
            ok.append(u)
        except Exception as e:  # noqa: BLE001 - not an archive endpoint (or down right now)
            log.info("serial: %s cannot serve old state (%s)", u, type(e).__name__)
    return ok


class _Patient:
    """The tracer's RPC: each call retried with growing waits. A trace is ~30 calls in a row
    on public endpoints that rate-limit and rotate; one transient error must not fail it
    (on 2026-11-30 the first backfill hour lost 525 of ~650 traces that way)."""

    def __init__(self, rpc: Any, waits: tuple[float, ...], sleep: Callable[[float], None]):
        self.rpc, self.waits, self.sleep = rpc, waits, sleep

    def call(self, method: str, params: list) -> Any:
        for wait in self.waits:
            try:
                return self.rpc.call(method, params)
            except Exception:  # noqa: BLE001 - retried below, raised after the last wait
                self.sleep(wait)
        return self.rpc.call(method, params)


class SerialTracer:
    """Background tracer plus the lookups alerts and the paper book use. Lookups only read
    the database; tracing happens on `run`'s thread."""

    def __init__(self, store: Any, card: Callable[[str], dict | None], rpc: Any, *,
                 min_launches: int = 3, backfill_days: float = 14.0, pause_s: float = 3.0,
                 call_pause_s: float = 0.05, service_nonce: int = 5000, cache_s: float = 120.0,
                 hype_usd: Callable[[], float | None] = lambda: None,
                 clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 retry_waits: tuple[float, ...] = (1.0, 3.0, 9.0), max_attempts: int = 5,
                 retry_after_s: float = 1800.0, sleep: Callable[[float], None] = time.sleep,
                 archive: Callable[[], Any] | None = None):
        self.store, self.card = store, card
        self.rpc = _Patient(rpc, retry_waits, sleep)
        # archive(): re-picks the endpoints that serve old state and swaps them into `rpc`;
        # returns None when none can. Without it `rpc` is used as given (tests).
        self.archive = archive
        self.max_attempts, self.retry_after_s = max_attempts, retry_after_s
        self.min_launches, self.backfill_days = min_launches, backfill_days
        self.pause_s, self.call_pause_s, self.service_nonce = pause_s, call_pause_s, service_nonce
        self.cache_s, self.hype_usd, self.clock, self.wall = cache_s, hype_usd, clock, wall
        self._wanted: OrderedDict[str, None] = OrderedDict()
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, dict | None]] = {}

    # --- lookups (any thread) -----------------------------------------------------------
    def want(self, token: str) -> None:
        with self._lock:
            self._wanted[token.lower()] = None
            while len(self._wanted) > 500:
                self._wanted.popitem(last=False)

    def info(self, token: str) -> dict | None:
        """{funder, n, since, dead, known, by_creator} when this token's launch belongs to a
        cluster of >= min_launches, else None. Asks for a trace when the token has none."""
        token = token.lower()
        now = self.clock()
        hit = self._cache.get(token)
        if hit and now - hit[0] < self.cache_s:
            return hit[1]
        rec = self.store.launch_funding(token)
        res = None
        if rec is None or rec.get("kind") == "failed":
            self.want(token)
        else:
            key, by_creator = None, False
            if rec.get("kind") == "transfer" and not rec.get("service"):
                key = rec.get("funder")
            st = self.store.launch_cluster(funder=key, creator=rec.get("creator"),
                                           hype_usd=self.hype_usd(), dead_usd=DEAD_USD)
            n_f, n_c = st["by_funder"]["n"], st["by_creator"]["n"]
            if n_c > n_f:
                by_creator, use = True, st["by_creator"]
            else:
                use = st["by_funder"]
            if use["n"] >= self.min_launches:
                res = {"funder": rec.get("creator") if by_creator else key, "n": use["n"],
                       "since": use["since"], "dead": use["dead"], "known": use["known"],
                       "by_creator": by_creator}
        self._cache[token] = (now, res)
        if len(self._cache) > 2000:
            self._cache.clear()
        return res

    def text(self, token: str) -> str | None:
        """The warning line, or None."""
        i = self.info(token)
        return None if i is None else line(i)

    # --- tracing (own thread) -----------------------------------------------------------
    def _pause(self) -> None:
        if self.call_pause_s:
            time.sleep(self.call_pause_s)

    def trace(self, token: str) -> dict:
        token = token.lower()
        card = self.card(token)
        prev = self.store.launch_funding(token) or {}
        rec: dict[str, Any] = {"token": token, "traced_at": self.wall(),
                               "attempts": int(prev.get("attempts") or 0) + 1}
        if not isinstance(card, dict) or not card.get("creator"):
            rec["kind"] = "failed"
            rec["why"] = "no Montra card"
            self.store.put_launch_funding(token, rec)
            return rec
        creator = str(card["creator"]).lower()
        launched = card.get("launchedAt")
        rec.update(creator=creator, launch_block=card.get("launchBlock"),
                   launched_at=(float(launched) / 1000 if launched and float(launched) > 1e11
                                else float(launched) if launched else None))
        try:
            head = _int(self.rpc.call("eth_blockNumber", []))
            lb = card.get("launchBlock")
            rec.update(funding_of(self.rpc, creator, int(lb) if lb else None, head, self._pause))
            if rec.get("kind") == "transfer":
                f = rec["funder"]
                code = self.rpc.call("eth_getCode", [f, "latest"])
                nonce = _int(self.rpc.call("eth_getTransactionCount", [f, "latest"]))
                if (isinstance(code, str) and len(code) > 2) or nonce > self.service_nonce:
                    rec["service"] = True        # a contract or busy service: never clusters
        except Exception as e:  # noqa: BLE001 - recorded, retried when asked again
            rec["kind"], rec["why"] = "failed", type(e).__name__
        self.store.put_launch_funding(token, rec)
        return rec

    def _next(self) -> str | None:
        with self._lock:
            if self._wanted:
                return self._wanted.popitem(last=False)[0]
        todo = self.store.untraced_montra_launches(
            self.wall() - self.backfill_days * 86400, 1,
            retry_before=self.wall() - self.retry_after_s, max_attempts=self.max_attempts)
        return todo[0] if todo else None

    def run(self, stop: threading.Event) -> None:
        log.info("serial launcher tracer started (backfill %g days)", self.backfill_days)
        next_check = 0.0
        while not stop.is_set():
            if self.archive is not None and self.clock() >= next_check:
                urls = self.archive()       # (re)pick archive endpoints every hour
                next_check = self.clock() + 3600
                if urls is None:
                    stop.wait(300)          # none can serve old state now: try again later
                    next_check = 0.0
                    continue
            token = None
            try:
                token = self._next()
                if token:
                    rec = self.trace(token)
                    self._cache.pop(token, None)
                    log.debug("serial: %s %s", token, rec.get("kind"))
            except Exception:  # noqa: BLE001 - the tracer must not die
                log.warning("serial tracer step failed (%s)", token, exc_info=True)
            stop.wait(self.pause_s if token else max(self.pause_s, 30.0))


def _short(a: str) -> str:
    return f"{a[:6]}…{a[-4:]}" if a and len(a) > 12 else str(a)


def line(i: dict) -> str:
    since = datetime.fromtimestamp(i["since"], timezone.utc) if i.get("since") else None
    when = f" since {since:%b} {since.day}" if since else ""
    dead = (f" ({i['dead']} of {i['known']} now under $5K)"
            if i.get("known") and i["known"] * 2 >= i["n"] else "")
    if i.get("by_creator"):
        return f"Serial launcher: this creator made {i['n']} launches{when}{dead}"
    return (f"Serial launcher: creator funded by {_short(i['funder'])}, which funded "
            f"{i['n']} launches{when}{dead}")
