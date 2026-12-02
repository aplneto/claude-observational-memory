"""Hook entry point: `hook.py <EventName>` with the hook JSON on stdin. Stdlib only, must stay fast."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT))

from om import binding  # noqa: E402
from om.config import INNER_ENV, data_dir, load_settings, log, project_root  # noqa: E402
from om.render import render  # noqa: E402
from om.store import Store  # noqa: E402
from om.transcript import context_tokens  # noqa: E402
from om.workers import unobserved_tokens  # noqa: E402  (no SDK import at module level)

WORKER = PLUGIN_ROOT / "scripts" / "worker.py"

PRECOMPACT_INSTRUCTIONS = """\
The observational-memory plugin keeps this conversation's long-term memory and re-injects it right after
compaction. Keep this summary SHORT: state the task currently in progress, the exact next step, and any
details from the last few exchanges that are needed to continue (file paths being edited, the error
being debugged, uncommitted decisions). Do not restate earlier history, goals or decisions; the
memory block covers those."""


def worker_cmd(*args: str) -> list[str]:
    uv = shutil.which("uv")
    if uv:
        return [uv, "run", "--quiet", "--script", str(WORKER), *args]
    return [sys.executable, "-I", str(WORKER), *args]


def spawn_worker(*args: str) -> None:
    log_f = open(data_dir() / "worker.log", "a")
    subprocess.Popen(worker_cmd(*args), stdin=subprocess.DEVNULL, stdout=log_f, stderr=log_f,
                     start_new_session=True, env=os.environ.copy())


def run_worker_sync(*args: str, timeout: int) -> None:
    try:
        with open(data_dir() / "worker.log", "a") as log_f:
            subprocess.run(worker_cmd(*args), stdin=subprocess.DEVNULL, stdout=log_f, stderr=log_f,
                           timeout=timeout, env=os.environ.copy())
    except subprocess.TimeoutExpired:
        log("sync worker timed out")


def resolve_thread(store: Store, root: str, event: str, source: str, session_id: str,
                   transcript: str | None, pid: int | None) -> tuple[str, dict | None]:
    """Find (or start) this conversation's memory thread. Returns (thread_id, previous pid binding)."""
    prev = binding.read(pid) if pid else None
    row = store.session(session_id)
    if row:
        thread = row["thread_id"]
    elif prev and prev.get("root") == root and (event != "SessionStart" or source in ("clear", "compact")):
        thread = prev["thread"]  # /clear (new session id, same Claude process), or plugin enabled mid-session
    else:
        thread = store.new_thread()
    store.bind_session(session_id, thread, transcript)
    if pid:
        binding.write(pid, root, thread, session_id)
    return thread, prev


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj))


def main() -> int:
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    if os.environ.get(INNER_ENV):
        return 0
    try:
        inp = json.load(sys.stdin)
    except ValueError:
        inp = {}
    session_id = inp.get("session_id")
    if not session_id:
        return 0
    transcript = inp.get("transcript_path")
    root = project_root(inp.get("cwd"))
    s = load_settings(root)
    store = Store(root)
    pid = binding.claude_pid()
    thread, prev = resolve_thread(store, root, event, inp.get("source", ""), session_id, transcript, pid)
    base = ["--root", root, "--thread", thread]

    if event == "SessionStart":
        source = inp.get("source", "")
        # After /clear, flush what the previous session left unobserved before rendering.
        if (source == "clear" and prev and prev.get("thread") == thread and prev.get("session") != session_id
                and not s["passive"]):
            old = store.session(prev["session"])
            if old and old["transcript_path"]:
                run_worker_sync(*base, "--session", prev["session"], "--transcript", old["transcript_path"],
                                "--mode", "catchup", "--chunks", str(s["compactionCatchUpMaxChunks"]),
                                timeout=280)
        text = render(store, thread, s["renderMaxChars"])
        if text:
            emit({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}})
        return 0

    if not transcript or s["passive"] and event != "Stop":
        return 0

    if event == "PreCompact":
        run_worker_sync(*base, "--session", session_id, "--transcript", transcript, "--mode", "catchup",
                        "--chunks", str(s["compactionCatchUpMaxChunks"]), timeout=560)
        sys.stdout.write(PRECOMPACT_INSTRUCTIONS)
        return 0

    if event == "SessionEnd":
        if inp.get("reason") != "clear":  # the next SessionStart(clear) does the catch-up
            spawn_worker(*base, "--session", session_id, "--transcript", transcript, "--mode", "final")
        return 0

    if event == "Stop":
        if not s["passive"] and (unobserved_tokens(store, session_id, transcript) >= s["observeAfterTokens"]
                                 or store.raw_since_reflect(thread) >= s["reflectAfterTokens"]):
            spawn_worker(*base, "--session", session_id, "--transcript", transcript, "--mode", "background")
        # Context-pressure nudge ("option 1": the user runs /clear; memory carries over).
        ratio = context_tokens(transcript) / max(1, s["contextWindow"])
        row = store.session(session_id)
        warned = row["warned_ratio"] if row else 0
        crossed = [r for r in s["warnAtRatios"] if ratio >= r]
        if not crossed:
            if warned:
                store.set_warned(session_id, 0)
        elif max(crossed) > warned:
            store.set_warned(session_id, max(crossed))
            emit({"systemMessage": f"Context is at {ratio:.0%}. Observational memory is up to date in the "
                                   f"background; run /clear when convenient and it will carry over."})
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001 - a memory hook must never break the session
        log(f"hook error: {type(e).__name__}: {e}")
        sys.exit(0)
