"""Minimal stdio MCP server (stdlib only) exposing the memory store to the recaller.

Tools: search_memory, recall, restore_reflections.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from om import binding  # noqa: E402
from om.config import log, project_root  # noqa: E402
from om.store import Store  # noqa: E402
from om.transcript import entries_by_uuid  # noqa: E402

TOOLS = [
    {
        "name": "search_memory",
        "description": (
            "Full-text search over observational memory: this conversation's observations (active and "
            "dropped) and reflections, plus archived long-term reflections from every past session on this "
            "project. Returns ids you can pass to `recall`. Use several short keyword queries rather than "
            "one long sentence."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Keywords (OR-matched, ranked by BM25)."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
            },
            "required": ["query"],
        },
    },
    {
        "name": "recall",
        "description": (
            "Expand a memory id: an observation returns the original transcript entries it was distilled "
            "from; a reflection returns the observations that support it."),
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string", "description": "12-character hex memory id."}},
            "required": ["id"],
        },
    },
    {
        "name": "restore_reflections",
        "description": (
            "Move archived (long-term) reflections back into this conversation's active memory so they "
            "survive the next /clear or compaction. Use for reflections that matter to the current work."),
        "inputSchema": {
            "type": "object",
            "properties": {"ids": {"type": "array", "items": {"type": "string"}}},
            "required": ["ids"],
        },
    },
]


def _context() -> tuple[Store, str | None]:
    b = binding.read()
    if not b:
        import os
        chain, pid = [], os.getpid()
        for _ in range(8):
            p = binding._parent(pid)
            if not p:
                break
            chain.append(f"{pid}->{p[0]}({p[1]})")
            pid = p[0]
        log(f"mcp: no binding; CLAUDE_PID={os.environ.get('CLAUDE_PID')} chain={' '.join(chain)}")
    root = b["root"] if b else project_root(None)
    return Store(root), (b or {}).get("thread")


def _fmt_item(kind: str, r: dict, thread: str | None) -> str:
    if kind == "observation":
        status = r["status"]
        return f"[{r['id']}] observation ({status}) {r['ts'][:16]} [{r['relevance']}] {r['content']}"
    where = "archived/long-term" if r["status"] == "archived" else (
        "active" if r["thread_id"] == thread else "active in another conversation")
    return f"[{r['id']}] reflection ({where}) {r['content']}"


def search_memory(args: dict) -> str:
    store, thread = _context()
    try:
        hits = store.search(thread, args.get("query", ""), int(args.get("limit") or 10))
        if not hits:
            return "No matches."
        return "\n".join(_fmt_item(h["kind"], h, thread) for h in hits)
    finally:
        store.close()


def recall(args: dict) -> str:
    store, thread = _context()
    try:
        found = store.get(str(args.get("id", "")).strip().lower())
        if not found:
            return "Unknown id."
        kind, row = found
        if kind == "reflection":
            ids = json.loads(row["supporting"] or "[]")
            lines = [_fmt_item("reflection", dict(row), thread), "", "Supporting observations:"]
            for i in ids:
                f = store.get(i)
                lines.append(_fmt_item("observation", dict(f[1]), thread) if f else f"[{i}] (missing)")
            return "\n".join(lines)
        sources = json.loads(row["sources"] or "[]")
        by_session: dict[str, set[str]] = {}
        for src in sources:
            by_session.setdefault(src["s"], set()).add(src["u"])
        lines = [_fmt_item("observation", dict(row), thread), "", "Source transcript entries:"]
        for sid, uuids in by_session.items():
            sess = store.session(sid)
            if not sess or not sess["transcript_path"]:
                lines.append(f"(transcript for session {sid} not found)")
                continue
            entries = entries_by_uuid(sess["transcript_path"], uuids)
            if not entries:
                lines.append(f"(entries no longer present in {sess['transcript_path']})")
            for e in entries:
                text = e["text"] if len(e["text"]) < 6000 else e["text"][:3000] + "\n…\n" + e["text"][-3000:]
                lines.append(f"--- {e['role']} {e['timestamp']} ---\n{text}")
        return "\n".join(lines)
    finally:
        store.close()


def restore_reflections(args: dict) -> str:
    store, thread = _context()
    try:
        if not thread:
            return "No active memory thread for this conversation yet."
        ids = [str(i).strip().lower() for i in args.get("ids", [])]
        done = store.restore_reflections(thread, ids)
        skipped = [i for i in ids if i not in done]
        msg = f"Restored {len(done)} reflection(s) to active memory: {', '.join(done) or '-'}."
        if skipped:
            msg += f" Not archived or unknown: {', '.join(skipped)}."
        return msg
    finally:
        store.close()


HANDLERS = {"search_memory": search_memory, "recall": recall, "restore_reflections": restore_reflections}


def handle(req: dict) -> dict | None:
    method, rid = req.get("method"), req.get("id")
    if rid is None:
        return None  # notification
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": (req.get("params") or {}).get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "observational-memory", "version": "0.1.0"}}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        p = req.get("params") or {}
        fn = HANDLERS.get(p.get("name"))
        if not fn:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "unknown tool"}}
        try:
            text, err = fn(p.get("arguments") or {}), False
        except Exception as e:  # noqa: BLE001
            log(f"mcp {p.get('name')} failed: {type(e).__name__}: {e}")
            text, err = f"Error: {type(e).__name__}: {e}", True
        return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": text}], "isError": err}}
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"method not found: {method}"}}


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        resp = handle(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
