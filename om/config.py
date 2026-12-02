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
    # Where the memory database lives: "project" = <project>/.claude/observational-memory/,
    # "shared" = ~/.claude/observational-memory/projects/<slug>/ (outside the project tree).
    "memoryStore": "project",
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


def shared_project_dir(root: str) -> Path:
    slug = root.strip("/").replace("/", "-") or "root"
    return data_dir() / "projects" / slug


def in_project_dir(root: str) -> Path:
    return Path(root) / ".claude" / "observational-memory"


PROJECT_GITIGNORE = "# observational-memory: keep the database out of git; prompts/ may be committed\nom.db*\n*.lock\n"


def project_dir(root: str) -> Path:
    """Where this project's memory database lives (setting `memoryStore`).

    project (default): <project>/.claude/observational-memory/  - travels and is deleted with the project
    shared:            ~/.claude/observational-memory/projects/<slug>/  - outside the project tree
    """
    if load_settings(root)["memoryStore"] == "shared":
        d = shared_project_dir(root)
        d.mkdir(parents=True, exist_ok=True)
        return d
    d = in_project_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    gi = d / ".gitignore"
    if not gi.exists():
        gi.write_text(PROJECT_GITIGNORE)
    _migrate_from_shared(root, d)
    return d


def _migrate_from_shared(root: str, dest: Path) -> None:
    """One-time move of a database created under the old shared default into the project."""
    import sqlite3
    import time

    src_dir = shared_project_dir(root)
    src, dst = src_dir / "om.db", dest / "om.db"
    if dst.exists() or not src.exists():
        return
    try:
        tmp = dest / "om.db.migrating"
        with sqlite3.connect(src, timeout=30) as a, sqlite3.connect(tmp) as b:
            a.backup(b)  # consistent snapshot, WAL included
        os.replace(tmp, dst)
        moved = src_dir.with_name(src_dir.name + f".migrated-{time.strftime('%Y%m%d-%H%M%S')}")
        src_dir.rename(moved)
        log(f"migrated memory store {src} -> {dst}; old copy kept at {moved}")
    except Exception as e:  # noqa: BLE001 - fall back to a fresh store rather than break the hook
        log(f"migration from {src} failed: {type(e).__name__}: {e}")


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
    if s["memoryStore"] not in ("project", "shared"):
        s["memoryStore"] = "project"
    s["_root"] = root
    return s


def log(msg: str) -> None:
    try:
        with open(data_dir() / "om.log", "a") as f:
            import time
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{os.getpid()}] {msg}\n")
    except Exception:
        pass
