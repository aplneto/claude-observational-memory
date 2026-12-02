"""Load worker prompts from markdown files with frontmatter.

Lookup order for prompts/<stage>.md (first found wins; the whole file is replaced, not merged):
  1. <project>/.claude/observational-memory/prompts/<stage>.md
  2. ~/.claude/observational-memory/prompts/<stage>.md   (or $OM_DATA_DIR/prompts)
  3. <plugin>/prompts/<stage>.md                          (shipped defaults)
"""
from __future__ import annotations

from pathlib import Path

from .config import data_dir

PLUGIN_PROMPTS = Path(__file__).resolve().parent.parent / "prompts"


def parse(text: str) -> dict:
    """Minimal frontmatter parser: `key: value` lines between leading `---` fences."""
    meta: dict = {}
    body = text
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for i, line in enumerate(lines[1:], 1):
            if line.strip() == "---":
                body = "\n".join(lines[i + 1:])
                break
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip().strip('"').strip("'")
    meta["body"] = body.strip()
    return meta


def candidates(stage: str, root: str | None) -> list[Path]:
    paths = []
    if root:
        paths.append(Path(root) / ".claude" / "observational-memory" / "prompts" / f"{stage}.md")
    paths += [data_dir() / "prompts" / f"{stage}.md", PLUGIN_PROMPTS / f"{stage}.md"]
    return paths


def load_prompt(stage: str, root: str | None = None) -> dict:
    for p in candidates(stage, root):
        if p.is_file():
            meta = parse(p.read_text(encoding="utf-8"))
            if meta["body"]:
                meta["path"] = str(p)
                return meta
    raise FileNotFoundError(f"no prompt found for stage {stage!r}")
