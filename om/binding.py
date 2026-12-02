"""Which memory thread does the current Claude Code process belong to?

/clear gives the conversation a new session id but keeps the same Claude process, so memory
threads are tied to the Claude PID (hooks get it as $CLAUDE_PID). MCP servers and slash
command shells find it by walking up their parent processes.
"""
from __future__ import annotations

import json
import os
import subprocess
import time

from .config import data_dir


def _procs_dir():
    d = data_dir() / "procs"
    d.mkdir(exist_ok=True)
    return d


def _parent(pid: int) -> tuple[int, str] | None:
    try:
        with open(f"/proc/{pid}/stat") as f:
            stat = f.read()
        comm = stat[stat.index("(") + 1:stat.rindex(")")]
        ppid = int(stat[stat.rindex(")") + 2:].split()[1])
        return ppid, comm
    except (OSError, ValueError):
        pass
    try:  # macOS / BSD
        out = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True,
                             timeout=3).stdout.strip()
        ppid, comm = out.split(None, 1)
        return int(ppid), os.path.basename(comm)
    except Exception:
        return None


def claude_pid() -> int | None:
    """The Claude Code PID for hooks: Claude sets $CLAUDE_PID in every hook's environment."""
    env = os.environ.get("CLAUDE_PID")
    if env and env.isdigit():
        return int(env)
    return _bound_ancestor()


def _bound_ancestor() -> int | None:
    """Nearest ancestor process with a binding. MCP servers and command shells use this: they may
    inherit a stale $CLAUDE_PID (e.g. when Claude Code is started from inside another Claude Code)."""
    pid = os.getppid()
    for _ in range(12):
        if pid <= 1:
            return None
        if (_procs_dir() / f"{pid}.json").exists():
            return pid
        p = _parent(pid)
        if not p:
            return None
        pid = p[0]
    return None


def write(pid: int, root: str, thread_id: str, session_id: str) -> None:
    (_procs_dir() / f"{pid}.json").write_text(json.dumps(
        {"root": root, "thread": thread_id, "session": session_id, "updated": time.time()}))


def read(pid: int | None = None) -> dict | None:
    pid = pid or _bound_ancestor()
    if not pid:
        return None
    try:
        return json.loads((_procs_dir() / f"{pid}.json").read_text())
    except (OSError, ValueError):
        return None
