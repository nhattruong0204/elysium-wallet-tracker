"""Drains the alert outbox to Telegram (or stdout when no bot is configured)."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Iterable

import requests

from .config import TelegramConfig
from .db import Store

log = logging.getLogger(__name__)


class Notifier:
    SUPPRESSED = "suppressed: not sent (alerts.telegram_mute_tokens)"
    SUPPRESSED_PAD = "suppressed: {pad} token, not sent (alerts.telegram_mute_launchpads)"

    def __init__(self, store: Store, cfg: TelegramConfig, dry_run: bool = False,
                 renderer: Callable[[dict], tuple] | None = None,
                 suppress_tokens: Iterable[str] = (),
                 suppress_launchpads: Iterable[str] = (),
                 launchpad_of: Callable[[str], str | None] | None = None):
        self.store, self.cfg = store, cfg
        self.renderer = renderer
        # alerts about these tokens (payload["token"], exact address) are never sent, including
        # ones queued before the mute was configured (closed as 'dead' with SUPPRESSED)
        self.suppress = frozenset(x.lower() for x in suppress_tokens)
        # alerts about tokens of these launchpads are never sent either; `launchpad_of` answers
        # per token (None = unknown: the alert goes out, as with any missing market data)
        self.suppress_pads = frozenset(x.strip().lower() for x in suppress_launchpads)
        self.launchpad_of = launchpad_of
        self.enabled = bool(cfg.bot_token and cfg.chat_id) and not dry_run
        self.session = requests.Session()
        self._last = 0.0
        self._blocked_until = 0.0
        if not self.enabled:
            log.info("Telegram not configured (or --dry-run): alerts print to stdout")

    def _muted_pad(self, row: dict, tok: str) -> str | None:
        """The muted launchpad of this alert's token, or None (not muted, no token, a paper
        book card, or the launchpad is unknown or its lookup failed)."""
        if not (self.suppress_pads and self.launchpad_of and tok):
            return None
        if (row.get("payload") or {}).get("type") == "paper":
            return None
        try:
            pad = (self.launchpad_of(tok) or "").strip().lower()
        except Exception:  # noqa: BLE001 - an unknown launchpad never holds an alert back
            log.warning("launchpad lookup for %s failed; sending", tok, exc_info=True)
            return None
        return pad if pad in self.suppress_pads else None

    def _render(self, row: dict) -> tuple[str, dict | None, str | None]:
        """Final text, inline keyboard and optional image URL shown above the card. A
        rendering failure falls back to the stored text: an alert is never held back
        because market data or rendering broke."""
        if self.renderer is None or not row.get("payload"):
            return row["text"], None, None
        try:
            out = self.renderer(row)
        except Exception:  # noqa: BLE001 - delivery must not depend on enrichment
            log.exception("rendering alert %s failed; sending stored text", row.get("id"))
            return row["text"], None, None
        return (out[0], out[1], out[2] if len(out) > 2 else None)

    def _send(self, text: str, markup: dict | None = None,
              preview: str | None = None) -> tuple[bool, str, bool]:
        """Returns (ok, error, permanent)."""
        if not self.enabled:
            buttons = ""
            if markup:
                buttons = "\n" + "  ".join(f"[{b['text']}]" for row in markup["inline_keyboard"]
                                            for b in row)
            print("-" * 60 + "\n" + re.sub(r"<[^>]+>", "", text) + buttons, flush=True)
            return True, "", False
        wait = self.cfg.min_interval_s - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        url = f"https://api.telegram.org/bot{self.cfg.bot_token}/sendMessage"
        try:
            # No link previews, except the token picture when the card provides one.
            lp = ({"url": preview, "prefer_large_media": True, "show_above_text": True}
                  if preview else {"is_disabled": True})
            body: dict = {"chat_id": self.cfg.chat_id, "text": text[:4000], "parse_mode": "HTML",
                          "link_preview_options": lp}
            if markup:
                body["reply_markup"] = markup
            r = self.session.post(url, json=body, timeout=self.cfg.timeout_s)
            self._last = time.monotonic()
            if r.status_code == 429:
                try:
                    retry = int(r.json().get("parameters", {}).get("retry_after", 5))
                except ValueError:
                    retry = 5
                self._blocked_until = time.monotonic() + retry
                return False, f"429 retry_after={retry}", False
            if r.status_code == 400 and "parse" in r.text.lower():
                # Bad HTML: resend as plain text instead of retrying forever.
                r = self.session.post(url, json={"chat_id": self.cfg.chat_id,
                                                 "text": re.sub(r"<[^>]+>", "", text)[:4000]},
                                      timeout=self.cfg.timeout_s)
            if r.status_code == 400:
                return False, f"400 {r.text[:200]}", True   # message itself is invalid
            r.raise_for_status()
            return True, "", False
        except requests.RequestException as e:
            # Never log the exception text verbatim: it contains the URL with the bot token.
            err = type(e).__name__
            if isinstance(e, requests.HTTPError) and e.response is not None:
                err = f"HTTP {e.response.status_code}"
            return False, err, False

    def drain(self, max_items: int = 20) -> int:
        """Send due alerts oldest first. Each alert is claimed with FOR UPDATE SKIP LOCKED
        inside its own transaction, so concurrent notifiers never send the same row.

        Delivery is at-least-once: Telegram has no transaction shared with PostgreSQL. If
        Telegram accepts a message but the response is lost (timeout) or the process dies
        before COMMIT, the alert is sent again later. Duplicates are therefore possible
        but rare; losses are not. Every attempt is recorded in notification_deliveries.
        On a transient failure the alert backs off and the drain stops (Telegram is
        probably down or limiting); a permanent failure dead-letters only that alert."""
        if time.monotonic() < self._blocked_until:
            return 0
        if self.suppress:
            n = self.store.suppress_pending_alerts(self.suppress, self.SUPPRESSED)
            if n:
                log.info("closed %d queued alert(s) for Telegram-muted tokens without sending", n)
        sent = 0
        for _ in range(max_items):
            with self.store.tx() as c:
                row = self.store.claim_due_alert(c)
                if row is None:
                    break
                tok = str((row.get("payload") or {}).get("token") or "").lower()
                if tok and tok in self.suppress:      # queued after the bulk pass above
                    self.store.mark_suppressed(c, row["id"], self.SUPPRESSED)
                    continue
                pad = self._muted_pad(row, tok)
                if pad:
                    self.store.mark_suppressed(c, row["id"], self.SUPPRESSED_PAD.format(pad=pad))
                    continue
                text, markup, preview = self._render(row)
                ok, err, permanent = self._send(text, markup, preview)
                if ok:
                    self.store.mark_sent(c, row["id"])
                    sent += 1
                    continue
                status = self.store.mark_failed(c, row["id"], row["attempts"], err,
                                                self.cfg.max_attempts, permanent)
            log.warning("alert %s not delivered (%s) -> %s", row["id"], err, status)
            if not permanent:
                break
        return sent
