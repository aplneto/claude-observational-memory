"""Settings, paths and project identification. Stdlib only (hooks must start fast)."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

DEFAULTS: dict = {
    # Worker model (any value `claude --model` accepts). Precedence per stage:
    # `<stage>Model` > `model` > the prompt file's frontmatter `model:` > "haiku".
    "model": None,
    "observerModel": None,
    "reflectorModel": None,
    "dropperModel": None,
    # Thresholds, in estimated tokens (chars / 4), mirroring pi-observational-memory.
    "observeAfterTokens": 10000,
    "reflectAfterTokens": 20000,
    "observerChunkMaxTokens": 40000,
    # Pools are small because SessionStart context is capped at ~10,000 characters
    # (larger output is replaced by a file pointer + 2KB preview).
    "observationsPoolMaxTokens": 1400,
    "observationsPoolTargetTokens": 900,
    "reflectionsPoolMaxTokens": 1000,
    "reflectionsPoolTargetTokens": 600,
    "renderMaxChars": 9500,
    # Context-pressure warnings from the Stop hook ("option 1": user runs /clear).
    "contextWindow": 200000,
    "warnAtRatios": [0.75, 0.85, 0.92],
    # PreCompact synchronously observes at most this many chunks before compaction.
    "compactionCatchUpMaxChunks": 2,
    "workerMemoryMaxTokens": 6000,
    "agentMaxTurns": 4,
    "passive": False,
    "debugLog": False,
}

INNER_ENV = "OM_INNER"  # set on worker-spawned Claude processes to stop hook recursion


def data_dir() -> Path:
    d = Path(os.environ.get("OM_DATA_DIR") or Path.home() / ".claude" / "observational-memory")
    d.mkdir(parents=True, exist_ok=True)
    return d


def project_root(cwd: str | None) -> str:
    cwd = cwd or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    try:
        out = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=5)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except Exception:
        pass
    return os.path.abspath(cwd)


def project_dir(root: str) -> Path:
    slug = root.strip("/").replace("/", "-") or "root"
    d = data_dir() / "projects" / slug
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_settings(root: str | None = None) -> dict:
    s = dict(DEFAULTS)
    files = [data_dir() / "config.json"]
    if root:
        files.append(Path(root) / ".claude" / "observational-memory.json")
    for f in files:
        try:
            user = json.loads(f.read_text())
        except Exception:
            continue
        for k, v in user.items():
            if k in DEFAULTS and (DEFAULTS[k] is None or v is None or isinstance(v, type(DEFAULTS[k]))):
                s[k] = v
    env = os.environ.get("OM_PASSIVE")
    if env is not None:
        s["passive"] = env.strip().lower() in ("1", "true", "yes", "on")
    s["_root"] = root
    return s


def log(msg: str) -> None:
    try:
        with open(data_dir() / "om.log", "a") as f:
            import time
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{os.getpid()}] {msg}\n")
    except Exception:
        pass
