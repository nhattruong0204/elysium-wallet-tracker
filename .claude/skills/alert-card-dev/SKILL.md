---
name: alert-card-dev
description: Change what the Telegram alert cards show or how they are delivered (buy/sell/cluster cards, the thesis block, serial-launcher warning, reply threads, mutes, Maestro buttons). Use before editing cards.py, notify.py, thesis.py or the engine's payloads.
---

# Alert card development

## Path of an alert

1. `engine.py` builds a payload (`type`: trade / cluster / launch / paper …; `kind`; `token`; `wallet`; `notes`; `perf` …).
2. `db.enqueue_*` writes it to `notification_outbox` (dedup by key).
3. `notify.Notifier.drain` claims rows, renders them with `cards`/`thesis` at send time, and posts to Telegram:
   - mutes are applied here;
   - the reply thread is set here: the first buy/cluster/new-pool card for a token is the anchor, and `service_state` key `tganchor:<chat>:<token>` holds it for 7 days.

## Rules

- Rendering happens at send time from the payload, so payload fields are the contract. Add fields; don't rename them, because old rows still render.
- The thesis shows in full on the first buy card per token within 6 h and as one line after that (`thesis.py`).
- Card HTML must survive Telegram's parser. The notifier falls back to plain text on "can't parse entities", so test both paths.
- Never block a card on an enrichment failure: lookups (thesis, anchors, Montra) fail soft and are logged.
- Read the dated section in `docs/OPERATIONS.md` before you touch a feature, and add one after.

## Ship

1. Tests: `tests/test_cards.py`, `test_reply_threads.py`, `test_telegram_mute.py`, `test_maestro_button.py`, `test_p0_regressions.py`, plus the full suite in CI.
2. PR, then the owner merges and says "deploy". Then `deploy/OPS_REQUEST` gets `action=tracker` on the `ops` branch (restarts the tracker only).
3. Verify with a read-only probe after the deploy: rows in `notification_outbox`, anchors in `service_state`. Never claim the effect without evidence.
