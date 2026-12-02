"""`setup.py [check|local|shared|user|undo] [scope] [no-autocompact]` for /observational-memory:setup.

Makes observational memory the main memory system by turning off Claude Code's built-in auto memory
(`autoMemoryEnabled: false`), and optionally auto-compaction (`autoCompactEnabled: false`).

Scopes (Claude Code settings precedence, highest first: local > shared > user):
  local   <project>/.claude/settings.local.json   (default: just you, this project)
  shared  <project>/.claude/settings.json         (everyone who uses this project's .claude/)
  user    ~/.claude/settings.json                 (all projects)
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from om.config import data_dir, in_project_dir, load_settings, project_root, shared_project_dir  # noqa: E402

KEYS = ("autoMemoryEnabled", "autoCompactEnabled")


def scope_files(root: str) -> dict[str, Path]:
    return {
        "local": Path(root) / ".claude" / "settings.local.json",
        "shared": Path(root) / ".claude" / "settings.json",
        "user": Path.home() / ".claude" / "settings.json",
    }


def read_json(p: Path) -> dict | None:
    if not p.exists():
        return {}
    try:
        d = json.loads(p.read_text() or "{}")
        return d if isinstance(d, dict) else None
    except ValueError:
        return None


def write_json(p: Path, d: dict) -> str:
    p.parent.mkdir(parents=True, exist_ok=True)
    backup = ""
    if p.exists():
        bdir = data_dir() / "settings-backups"
        bdir.mkdir(exist_ok=True)
        slug = str(p.resolve()).strip("/").replace("/", "-")
        backup = str(bdir / f"{slug}.{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(p, backup)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(d, indent=2) + "\n")
    os.replace(tmp, p)
    return backup


def effective(files: dict[str, Path], key: str) -> tuple[object, str]:
    for scope in ("local", "shared", "user"):
        d = read_json(files[scope]) or {}
        if key in d:
            return d[key], scope
    return True, "default"


def check(root: str, files: dict[str, Path]) -> None:
    print(f"project: {root}\n")
    for scope, p in files.items():
        d = read_json(p)
        if d is None:
            state = "INVALID JSON"
        else:
            state = ", ".join(f"{k}={json.dumps(d[k])}" for k in KEYS if k in d) or "(not set)"
        print(f"  {scope:<7} {p}\n          {state}")
    print()
    am, am_src = effective(files, "autoMemoryEnabled")
    ac, ac_src = effective(files, "autoCompactEnabled")
    env_am = os.environ.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY")
    if env_am == "1":
        am, am_src = False, "env CLAUDE_CODE_DISABLE_AUTO_MEMORY=1"
    elif env_am == "0":
        am, am_src = True, "env CLAUDE_CODE_DISABLE_AUTO_MEMORY=0"
    if os.environ.get("DISABLE_AUTO_COMPACT") == "1" or os.environ.get("DISABLE_COMPACT") == "1":
        ac, ac_src = False, "env"
    print(f"  built-in auto memory: {'ON' if am else 'off'}  ({am_src})")
    print(f"  auto-compaction:      {'ON' if ac else 'off'}  ({ac_src})")
    print("  (managed/enterprise settings, if any, override all of the above)")
    print(f"\n  worker runner: {'uv ' + shutil.which('uv') if shutil.which('uv') else 'uv NOT FOUND (install uv, or claude-agent-sdk for python3)'}")
    mode = load_settings(root)["memoryStore"]
    store_dir = shared_project_dir(root) if mode == "shared" else in_project_dir(root)
    print(f"  memory store:  {store_dir / 'om.db'}  (memoryStore={mode})")
    if am:
        print("\nObservational memory is not yet the only memory system here. Run "
              "/observational-memory:setup (or `setup user` for all projects).")


def apply(root: str, files: dict[str, Path], scope: str, no_autocompact: bool) -> None:
    p = files[scope]
    d = read_json(p)
    if d is None:
        print(f"Not changed: {p} is not valid JSON. Fix it first.")
        return
    changes = {"autoMemoryEnabled": False}
    if no_autocompact:
        changes["autoCompactEnabled"] = False
    if all(d.get(k) == v for k, v in changes.items()):
        print(f"Already set in {p}: " + ", ".join(f"{k}=false" for k in changes))
    else:
        d.update(changes)
        backup = write_json(p, d)
        print(f"Wrote {p}: " + ", ".join(f"{k}=false" for k in changes))
        if backup:
            print(f"Backup:  {backup}")
    # A higher-precedence scope could still turn it back on.
    order = ["local", "shared", "user"]
    for higher in order[:order.index(scope)]:
        hd = read_json(files[higher]) or {}
        for k in changes:
            if hd.get(k) is True:
                print(f"WARNING: {files[higher]} sets {k}=true, which overrides this. Remove it or run setup {higher}.")
    print("\nRestart Claude Code for this to take effect (use `claude --continue` or `--resume` to keep this "
          "conversation's observational memory). Existing MEMORY.md files and CLAUDE.md are not touched.")


def undo(files: dict[str, Path], scope: str) -> None:
    p = files[scope]
    d = read_json(p)
    if not d:
        print(f"Nothing to undo in {p}.")
        return
    removed = [k for k in KEYS if d.get(k) is False]
    if not removed:
        print(f"Nothing to undo in {p}.")
        return
    for k in removed:
        del d[k]
    backup = write_json(p, d)
    print(f"Removed {', '.join(removed)} from {p} (backup: {backup}). Restart Claude Code to apply.")


def main(argv: list[str]) -> int:
    args = [a.lower().strip() for a in argv if a.strip()]
    root = project_root(None)
    files = scope_files(root)
    no_autocompact = "no-autocompact" in args
    args = [a for a in args if a != "no-autocompact"]
    cmd = args[0] if args else "local"
    if cmd == "check":
        check(root, files)
    elif cmd in files:
        apply(root, files, cmd, no_autocompact)
    elif cmd == "undo":
        scope = args[1] if len(args) > 1 else "local"
        if scope not in files:
            print(f"Unknown scope {scope!r}; use local, shared or user.")
            return 0
        undo(files, scope)
    else:
        print("Usage: /observational-memory:setup [check | local | shared | user | undo [scope]] [no-autocompact]")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
