"""Reading Claude Code transcript JSONL files."""
from __future__ import annotations

import json
from dataclasses import dataclass


@dataclass
class Entry:
    end: int           # byte offset just after this entry's line (the watermark once observed)
    uuid: str
    role: str          # user | assistant
    timestamp: str
    text: str          # serialized for the observer


TOOL_RESULT_MAX = 1500
TOOL_INPUT_MAX = 600


def _clip(s: str, n: int) -> str:
    if len(s) <= n:
        return s
    half = n // 2
    return f"{s[:half]}\n…[{len(s) - n} chars elided]…\n{s[-half:]}"


def _block_text(b) -> str:
    if isinstance(b, str):
        return b
    t = b.get("type")
    if t == "text":
        return b.get("text", "")
    if t == "tool_use":
        return f"[tool_use {b.get('name')}] " + _clip(json.dumps(b.get("input"), ensure_ascii=False), TOOL_INPUT_MAX)
    if t == "tool_result":
        c = b.get("content")
        if isinstance(c, list):
            c = "\n".join(_block_text(x) for x in c)
        flag = " error" if b.get("is_error") else ""
        return f"[tool_result{flag}] " + _clip(str(c or ""), TOOL_RESULT_MAX)
    if t == "image":
        return "[image]"
    return ""  # thinking, redacted_thinking, etc. are not observed


def read_entries(path: str, start: int = 0) -> tuple[list[Entry], int]:
    """Observable entries from byte offset `start`, and the new watermark (complete lines only)."""
    entries: list[Entry] = []
    pos = start
    try:
        f = open(path, "rb")
    except OSError:
        return [], start
    with f:
        f.seek(start)
        for raw in f:
            if not raw.endswith(b"\n"):
                break  # partially written line; pick it up next time
            pos += len(raw)
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if d.get("type") not in ("user", "assistant") or d.get("isSidechain") or d.get("isMeta"):
                continue
            msg = d.get("message") or {}
            content = msg.get("content")
            if isinstance(content, list):
                text = "\n".join(filter(None, (_block_text(b) for b in content)))
            else:
                text = str(content or "")
            text = text.strip()
            if not text:
                continue
            entries.append(Entry(pos, d.get("uuid", ""), msg.get("role") or d["type"], d.get("timestamp", ""), text))
    return entries, pos


def context_tokens(path: str) -> int:
    """Context size as reported by the API on the latest main-thread assistant message."""
    last = 0
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 4_000_000))
            if f.tell():
                f.readline()  # skip the partial first line
            for raw in f:
                raw = raw.decode("utf-8", "replace")
                if '"usage"' not in raw:
                    continue
                try:
                    d = json.loads(raw)
                except ValueError:
                    continue
                if d.get("type") != "assistant" or d.get("isSidechain"):
                    continue
                u = (d.get("message") or {}).get("usage") or {}
                n = (u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0)
                     + u.get("cache_creation_input_tokens", 0) + u.get("output_tokens", 0))
                if n:
                    last = n
    except OSError:
        pass
    return last


def entries_by_uuid(path: str, uuids: set[str]) -> list[dict]:
    out = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for raw in f:
                if not any(u in raw for u in uuids):
                    continue
                try:
                    d = json.loads(raw)
                except ValueError:
                    continue
                if d.get("uuid") in uuids:
                    msg = d.get("message") or {}
                    c = msg.get("content")
                    text = "\n".join(_block_text(b) for b in c) if isinstance(c, list) else str(c or "")
                    out.append({"uuid": d["uuid"], "role": msg.get("role"), "timestamp": d.get("timestamp"),
                                "text": text})
    except OSError:
        pass
    return out


def serialize(entries: list[Entry]) -> tuple[str, dict[str, str]]:
    """Render entries with short labels (e1, e2 …); returns text and label → uuid map."""
    labels: dict[str, str] = {}
    parts = []
    for n, e in enumerate(entries, 1):
        lab = f"e{n}"
        labels[lab] = e.uuid
        parts.append(f"<entry id=\"{lab}\" role=\"{e.role}\" time=\"{e.timestamp[:16]}\">\n{e.text}\n</entry>")
    return "\n".join(parts), labels
