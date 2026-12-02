# /// script
# requires-python = ">=3.10"
# dependencies = ["claude-agent-sdk>=0.1.0"]
# ///
"""Runs the observer → reflector → dropper pipeline for one thread. Started by hooks.

Modes:
  background  observe while due, then reflect/drop if due. Skips if another worker holds the thread.
  final       like background, but also observes a tail smaller than the threshold (session ended).
  catchup     observe-only, forced, at most --chunks chunks; waits for the thread lock (PreCompact, /clear).
"""
from __future__ import annotations

import argparse
import fcntl
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from om import workers  # noqa: E402
from om.config import INNER_ENV, load_settings, log, project_dir  # noqa: E402
from om.store import Store  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--thread", required=True)
    ap.add_argument("--session", required=True)
    ap.add_argument("--transcript", required=True)
    ap.add_argument("--mode", choices=["background", "final", "catchup"], default="background")
    ap.add_argument("--chunks", type=int, default=2)
    a = ap.parse_args()
    os.environ[INNER_ENV] = "1"

    lock_path = project_dir(a.root) / f"{a.thread}.lock"
    lock = open(lock_path, "w")
    if a.mode == "catchup":
        deadline = time.time() + 240
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time() > deadline:
                    log("catchup: lock wait timed out")
                    return 0
                time.sleep(0.5)
    else:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0  # another worker is on it; the next Stop will re-check

    s = load_settings(a.root)
    store = Store(a.root)
    try:
        if a.mode == "catchup":
            workers.run(store, s, a.thread, a.session, a.transcript, max_chunks=a.chunks, force_observe=True,
                        observe_only=True)
        else:
            workers.run(store, s, a.thread, a.session, a.transcript, force_observe=(a.mode == "final"))
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        log(f"worker error: {type(e).__name__}: {e}")
        sys.exit(0)
