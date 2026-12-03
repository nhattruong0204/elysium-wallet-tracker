"""Durable state of the AI market analyst: memory files, event inbox, timers, outbox log.

The pattern follows Anthropic's "Building always-on agents" (event inbox, timers, memory,
permissions, outbox), scaled to a workflow that runs when the owner starts it. Everything is
plain files on the `reports` branch, so git is the durable store and the history:

    analysis/memory/                  the analyst's memory, exposed to Claude as /memories
        instructions.md               the owner's standing instructions (read-only for Claude)
        reported.md                   what was already reported, newest first (written by code)
        index.md                      Claude's index of its notes, loaded every run
        notes/*.md                    topic notes (regime, launchers, narratives, lessons ...)
        tokens/<address>.md           one thesis/progress file per token worth following
    analysis/session/
        inbox.jsonl                   events: window, owner message, timer, checkpoint, paper
        timers.jsonl                  follow-ups Claude set for itself
        outbox.jsonl                  every run's delivery decision (sent or kept quiet, and why)
        touch.json                    last write per memory file (expiry)

Standard library only.
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

UTC = timezone.utc
ROOT = "/memories"
HEX40 = re.compile(r"0x[0-9a-fA-F]{40}")
READ_ONLY = ("instructions.md", "reported.md")
MAX_FILE_CHARS = 8_000
MAX_TOTAL_CHARS = 250_000
MAX_VIEW_CHARS = 16_000
TOKEN_FILE_TTL_DAYS = 21
MAX_TIMERS = 12

DEFAULT_INSTRUCTIONS = """# Standing instructions from Truong (edit me on GitHub; Claude reads this every run)

- Be my trading partner, not a salesman: direct, skeptical, specific. Numbers over adjectives.
- Paper only. Never suggest trading real money, signing, connecting a wallet or sharing keys.
- I care most about: which new launches are worth my attention, which coins are farms or dying,
  and whether tracked smart money is entering or leaving.
- Farm pattern, bundles, serial launchers, copycat tickers, one-wallet pumps: call them out.
- Keep the briefing skimmable. Ping me on Telegram only when something actionable changed.
"""


# ------------------------------------------------------------------ jsonl helpers
def read_jsonl(p: Path) -> list[dict]:
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            v = json.loads(line)
            if isinstance(v, dict):
                out.append(v)
        except ValueError:
            continue
    return out


def write_jsonl(p: Path, rows: list[dict]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(r, separators=(",", ":"), ensure_ascii=False, default=str) + "\n"
                         for r in rows), encoding="utf-8")


def parse_iso(s: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(s) if s else None
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ memory (the memory tool)
class MemoryError_(Exception):
    """A tool-level error returned to Claude as is_error."""


def _human(n: int) -> str:
    return f"{n / 1024:.1f}K" if n >= 1024 else f"{n}B"


class MemoryFS:
    """Server side of the Messages API memory tool (memory_20250818), confined to one directory.

    Permissions: paths must stay under /memories (no traversal, no encoded paths), only .md and
    .txt files, the owner's instructions and the code-written report log are read-only, files and
    the whole store are size-capped, and any 0x address that is not a known token is replaced by
    [address] before it is written (the branch is public)."""

    def __init__(self, base: Path, allowed_addrs: set[str] | None = None):
        self.base = base
        self.base_r = base.resolve()            # created on first write (a dry run writes nothing)
        self.allowed = {a.lower() for a in (allowed_addrs or set())}
        self.changed: set[str] = set()
        self.ops: list[str] = []

    # -- paths
    def _rel(self, path: Any) -> str:
        if not isinstance(path, str) or not (path == ROOT or path.startswith(ROOT + "/")):
            raise MemoryError_(f"Error: paths must start with {ROOT}")
        if ".." in path or "\\" in path or "%" in path or "\x00" in path:
            raise MemoryError_(f"Error: invalid path {path}")
        rel = path[len(ROOT):].strip("/")
        p = (self.base / rel).resolve()
        if p != self.base_r and self.base_r not in p.parents:
            raise MemoryError_(f"Error: invalid path {path}")
        return rel

    def _file(self, path: Any, must_exist: bool = True) -> tuple[str, Path]:
        rel = self._rel(path)
        p = self.base / rel
        if must_exist and not p.is_file():
            raise MemoryError_(f"Error: The path {path} does not exist. Please provide a valid path.")
        return rel, p

    def _writable(self, rel: str, path: str) -> None:
        if not rel:
            raise MemoryError_("Error: cannot modify the /memories root")
        if rel in READ_ONLY:
            raise MemoryError_(f"Error: {path} is read-only (written by the owner or by code)")
        if not rel.endswith((".md", ".txt")):
            raise MemoryError_("Error: only .md and .txt files are allowed")

    def _clean(self, text: str) -> str:
        return HEX40.sub(lambda m: m.group(0) if m.group(0).lower() in self.allowed else "[address]", text)

    def _check_size(self, p: Path, new_text: str) -> None:
        if len(new_text) > MAX_FILE_CHARS:
            raise MemoryError_(f"Error: a memory file may hold at most {MAX_FILE_CHARS} characters "
                               f"({len(new_text)} given). Condense it or split it.")
        others = sum(f.stat().st_size for f in self.base.rglob("*") if f.is_file() and f != p) \
            if self.base.exists() else 0
        if others + len(new_text) > MAX_TOTAL_CHARS:
            raise MemoryError_("Error: memory is full. Delete or condense stale notes first.")

    def _write(self, rel: str, p: Path, text: str) -> None:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        self.changed.add(rel)

    # -- dispatcher
    def handle(self, inp: dict) -> tuple[str, bool]:
        cmd = (inp or {}).get("command")
        try:
            fn = getattr(self, f"cmd_{cmd}", None) if isinstance(cmd, str) else None
            if fn is None:
                raise MemoryError_(f"Error: unknown command {cmd!r}")
            out = fn(inp)
            self.ops.append(f"{cmd} {inp.get('path') or inp.get('old_path')}")
            return out, False
        except MemoryError_ as e:
            return str(e), True
        except (OSError, ValueError, TypeError) as e:
            return f"Error: {type(e).__name__}", True

    def cmd_view(self, inp: dict) -> str:
        path = inp.get("path")
        rel = self._rel(path)
        p = self.base / rel
        if p.is_dir():
            lines = [f"Here're the files and directories up to 2 levels deep in {path}, "
                     "excluding hidden items and node_modules:"]
            total = sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
            lines.append(f"{_human(total)}\t{path}")
            for f in sorted(p.rglob("*")):
                r = f.relative_to(p)
                if len(r.parts) > 2 or any(x.startswith(".") or x == "node_modules" for x in r.parts):
                    continue
                size = f.stat().st_size if f.is_file() else sum(g.stat().st_size for g in f.rglob("*") if g.is_file())
                lines.append(f"{_human(size)}\t{path.rstrip('/')}/{r.as_posix()}")
            return "\n".join(lines)
        if not p.is_file():
            raise MemoryError_(f"The path {path} does not exist. Please provide a valid path.")
        text = p.read_text(encoding="utf-8")
        rows = text.split("\n")
        start, end = 1, len(rows)
        vr = inp.get("view_range")
        if isinstance(vr, list) and len(vr) == 2:
            start = max(1, int(vr[0]))
            end = len(rows) if int(vr[1]) == -1 else min(len(rows), int(vr[1]))
        body = "\n".join(f"{i:>6}\t{rows[i - 1]}" for i in range(start, end + 1))
        if len(body) > MAX_VIEW_CHARS:
            body = body[:MAX_VIEW_CHARS] + "\n… (truncated: use view_range)"
        return f"Here's the content of {path} with line numbers:\n{body}"

    def cmd_create(self, inp: dict) -> str:
        path = inp.get("path")
        rel, p = self._file(path, must_exist=False)
        self._writable(rel, path)
        text = self._clean(str(inp.get("file_text") or ""))
        self._check_size(p, text)
        self._write(rel, p, text)
        return f"File created successfully at: {path}"

    def cmd_str_replace(self, inp: dict) -> str:
        path = inp.get("path")
        rel, p = self._file(path)
        self._writable(rel, path)
        old, new = str(inp.get("old_str") or ""), self._clean(str(inp.get("new_str") or ""))
        text = p.read_text(encoding="utf-8")
        n = text.count(old) if old else 0
        if n == 0:
            raise MemoryError_(f"No replacement was performed, old_str `{old}` did not appear verbatim in {path}.")
        if n > 1:
            lines = [str(i + 1) for i, ln in enumerate(text.split("\n")) if old.split("\n")[0] in ln]
            raise MemoryError_(f"No replacement was performed. Multiple occurrences of old_str `{old}` in lines: "
                               f"{', '.join(lines)}. Please ensure it is unique")
        out = text.replace(old, new, 1)
        self._check_size(p, out)
        self._write(rel, p, out)
        return "The memory file has been edited."

    def cmd_insert(self, inp: dict) -> str:
        path = inp.get("path")
        rel, p = self._file(path)
        self._writable(rel, path)
        rows = p.read_text(encoding="utf-8").split("\n")
        try:
            at = int(inp.get("insert_line"))
        except (TypeError, ValueError):
            at = -1
        if not 0 <= at <= len(rows):
            raise MemoryError_(f"Error: Invalid `insert_line` parameter: {inp.get('insert_line')}. "
                               f"It should be within the range of lines of the file: [0, {len(rows)}]")
        rows[at:at] = self._clean(str(inp.get("insert_text") or "")).split("\n")
        out = "\n".join(rows)
        self._check_size(p, out)
        self._write(rel, p, out)
        return f"The file {path} has been edited."

    def cmd_delete(self, inp: dict) -> str:
        path = inp.get("path")
        rel = self._rel(path)
        if not rel:
            raise MemoryError_("Error: cannot delete the /memories root")
        if rel in READ_ONLY:
            raise MemoryError_(f"Error: {path} is read-only")
        p = self.base / rel
        if not p.exists():
            raise MemoryError_(f"Error: The path {path} does not exist")
        shutil.rmtree(p) if p.is_dir() else p.unlink()
        self.changed.add(rel)
        return f"Successfully deleted {path}"

    def cmd_rename(self, inp: dict) -> str:
        old, new = inp.get("old_path"), inp.get("new_path")
        ro, rn = self._rel(old), self._rel(new)
        if not ro or ro in READ_ONLY:
            raise MemoryError_(f"Error: cannot rename {old}")
        if (self.base / ro).is_file():
            self._writable(rn, new)
        if rn in READ_ONLY or not rn:
            raise MemoryError_(f"Error: cannot rename to {new}")
        po, pn = self.base / ro, self.base / rn
        if not po.exists():
            raise MemoryError_(f"Error: The path {old} does not exist")
        if pn.exists():
            raise MemoryError_(f"Error: The destination {new} already exists")
        pn.parent.mkdir(parents=True, exist_ok=True)
        po.rename(pn)
        self.changed.update({ro, rn})
        return f"Successfully renamed {old} to {new}"

    # -- code-side helpers
    def read(self, rel: str) -> str:
        p = self.base / rel
        return p.read_text(encoding="utf-8") if p.is_file() else ""

    def ensure_defaults(self) -> None:
        self.base.mkdir(parents=True, exist_ok=True)
        if not (self.base / "instructions.md").exists():
            (self.base / "instructions.md").write_text(DEFAULT_INSTRUCTIONS, encoding="utf-8")
        if not (self.base / "index.md").exists():
            (self.base / "index.md").write_text(
                "# Memory index\n\n(empty: first session. Keep one line per note file: path, what it holds.)\n",
                encoding="utf-8")

    def token_notes(self, tokens: list[str], max_files: int = 30, max_chars: int = 40_000) -> str:
        """Deterministic retrieval: the notes of the tokens in play this run."""
        parts, size = [], 0
        for t in dict.fromkeys(x.lower() for x in tokens):
            text = self.read(f"tokens/{t}.md")
            if not text:
                continue
            if len(parts) >= max_files or size + len(text) > max_chars:
                break
            parts.append(f"<note path=\"{ROOT}/tokens/{t}.md\">\n{text.strip()}\n</note>")
            size += len(text)
        return "\n".join(parts)

    def touch(self, touch_file: Path, now: datetime) -> None:
        data = json.loads(touch_file.read_text()) if touch_file.exists() else {}
        for rel in self.changed:
            if (self.base / rel).exists():
                data[rel] = now.isoformat(timespec="seconds")
            else:
                data.pop(rel, None)
        touch_file.parent.mkdir(parents=True, exist_ok=True)
        touch_file.write_text(json.dumps(data, indent=0, sort_keys=True), encoding="utf-8")

    def expire_token_files(self, touch_file: Path, now: datetime) -> list[str]:
        """Token files nobody wrote to for TOKEN_FILE_TTL_DAYS are dropped (lessons belong in notes/)."""
        data = json.loads(touch_file.read_text()) if touch_file.exists() else {}
        gone = []
        for rel, at in list(data.items()):
            t = parse_iso(at)
            if rel.startswith("tokens/") and t and now - t > timedelta(days=TOKEN_FILE_TTL_DAYS):
                (self.base / rel).unlink(missing_ok=True)
                data.pop(rel)
                gone.append(rel)
        if gone:
            touch_file.write_text(json.dumps(data, indent=0, sort_keys=True), encoding="utf-8")
        return gone


# ------------------------------------------------------------------ event inbox
class Inbox:
    """Durable, deduplicated events. A run takes every pending event (batched into one run) and
    marks them done only after it succeeded, so a failed run leaves them for the next one."""

    def __init__(self, path: Path):
        self.path = path
        self.events = read_jsonl(path)

    def push(self, kind: str, eid: str, data: dict, at: datetime) -> bool:
        if any(e.get("id") == eid for e in self.events):
            return False
        self.events.append({"id": eid, "kind": kind, "at": at.isoformat(timespec="seconds"),
                            "status": "pending", "data": data})
        return True

    def pending(self) -> list[dict]:
        return [e for e in self.events if e.get("status") == "pending"]

    def mark_done(self, ids: list[str], run_no: int) -> None:
        for e in self.events:
            if e.get("id") in ids:
                e["status"], e["run"] = "done", run_no

    def save(self, keep_done: int = 400) -> None:
        pend = [e for e in self.events if e.get("status") == "pending"]
        done = [e for e in self.events if e.get("status") != "pending"][-keep_done:]
        write_jsonl(self.path, done + pend)


# ------------------------------------------------------------------ timers
class Timers:
    """Follow-ups Claude sets for itself ("re-check ALPHA in 12 h"). There is no clock process:
    every run acts as the scheduler, moving due timers into the inbox."""

    def __init__(self, path: Path):
        self.path = path
        self.rows = read_jsonl(path)

    def active(self) -> list[dict]:
        return [t for t in self.rows if t.get("status") == "waiting"]

    def fire_due(self, now: datetime, inbox: Inbox) -> int:
        n = 0
        for t in self.active():
            due = parse_iso(t.get("due_at"))
            if due and due <= now:
                t["status"], t["fired_at"] = "fired", now.isoformat(timespec="seconds")
                inbox.push("timer", f"timer:{t['id']}", {k: t.get(k) for k in ("token", "symbol", "reason", "set_run",
                                                                                "due_at")}, now)
                n += 1
        return n

    def add(self, items: list[dict], now: datetime, run_no: int, known_tokens: set[str]) -> int:
        n = 0
        for i, it in enumerate(items):
            if len(self.active()) >= MAX_TIMERS:
                break
            try:
                hours = max(1.0, min(168.0, float(it.get("after_hours"))))
            except (TypeError, ValueError):
                continue
            tok = str(it.get("token") or "").lower() or None
            if tok and tok not in known_tokens:
                tok = None
            self.rows.append({"id": f"r{run_no}-{i}", "status": "waiting", "set_run": run_no,
                              "due_at": (now + timedelta(hours=hours)).isoformat(timespec="seconds"),
                              "token": tok, "symbol": str(it.get("symbol") or "")[:24],
                              "reason": HEX40.sub("[address]", str(it.get("reason") or ""))[:300]})
            n += 1
        return n

    def tokens(self) -> list[str]:
        return [t["token"] for t in self.active() if t.get("token")]

    def save(self, keep: int = 300) -> None:
        act = self.active()
        old = [t for t in self.rows if t.get("status") != "waiting"][-keep:]
        write_jsonl(self.path, old + act)


# ------------------------------------------------------------------ outbox log and report log
def log_outbox(path: Path, run_no: int, stamp: str, send: bool, why: str, now: datetime) -> None:
    rows = read_jsonl(path)
    rows.append({"run": run_no, "stamp": stamp, "send": send, "why": why[:300],
                 "at": now.isoformat(timespec="seconds")})
    write_jsonl(path, rows[-500:])


def update_reported(mem: MemoryFS, entry: str, keep: int = 30) -> None:
    """reported.md: what the owner has already been told, newest first (code-written)."""
    head = "# Already reported (newest first; written by code, read-only for Claude)\n\n"
    old = [ln for ln in mem.read("reported.md").splitlines() if ln.startswith("- ")]
    (mem.base / "reported.md").write_text(head + "\n".join([f"- {entry}"] + old[:keep - 1]) + "\n", encoding="utf-8")
