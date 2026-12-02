# observational-memory (Claude Code plugin)

Observational memory for Claude Code, modelled on
[pi-observational-memory](https://github.com/elpapi42/pi-observational-memory), with one addition:
reflections the dropper evicts are **archived to a long-term project store** instead of being lost,
and a **recaller** subagent brings them back when Claude decides it needs them.

## How it works

| Agent | When | What |
|---|---|---|
| Observer | `Stop` hook, in the background, once ≥ `observeAfterTokens` of transcript is unobserved | Transcript slice → short, timestamped observations with relevance and source entry ids |
| Reflector | Same worker, once ≥ `reflectAfterTokens` of raw transcript has been observed since the last reflection, and only when the observer is caught up | Observations → durable reflections citing supporting observation ids |
| Dropper | Same worker, when an active pool is over its max | **Drops** observations (tombstoned, still searchable); **archives** reflections not relevant to the current work into long-term memory |
| Recaller | Only when Claude delegates to it (`observational-memory:recaller`) | Searches memory, expands ids, answers with citations, restores archived reflections that matter to the current work |

Memory reaches the context only through `SessionStart`: after `/clear`, after compaction, and on
`--resume`, the hook adds a deterministic render (`## Reflections`, `## Observations`, ids,
timestamps, relevance). Nothing is injected on each prompt.

- **Threads.** A memory thread is tied to the Claude Code process, so it **survives `/clear`** (which
  creates a new session id). A new `claude` start begins a new thread; `--resume` re-joins the thread
  of the resumed session. Archived reflections are shared by every thread in the project.
- **Before `/clear`/compaction.** `SessionStart(clear)` and `PreCompact` synchronously observe up to
  `compactionCatchUpMaxChunks` chunks of the unobserved tail, so recent work is in memory first.
  `PreCompact` also tells the native summarizer to keep its summary short, because the memory block is
  added right after it.
- **Context pressure.** The `Stop` hook reads real token usage from the transcript and shows a
  message as the context crosses each of `warnAtRatios`, suggesting `/clear`.

### Limits

- Claude Code truncates hook output added to context at **~10,000 characters**: anything longer
  is replaced by a file pointer and a 2 KB preview. The render is therefore capped at
  `renderMaxChars` (9,500), and the default pools are small. Whatever doesn't fit stays
  reachable through the recaller.
- Hooks can't replace the native compaction summary or run `/clear`. You run `/clear`; native
  compaction remains as a safety net.
- Memory isn't branch-aware: rewinding the conversation doesn't rewind memory.

## Requirements

- Linux or macOS, Python ≥ 3.10.
- [`uv`](https://docs.astral.sh/uv/) on `PATH`. The worker is a PEP 723 script and `uv` installs
  `claude-agent-sdk` on first run. Without `uv`, `claude-agent-sdk` must be importable by `python3`.
- The worker reuses your Claude Code login; no API key is needed.

## Install / try

```sh
claude --plugin-dir /path/to/claude-observational-memory
```

Recommended user settings (`~/.claude/settings.json`), which a plugin cannot set itself:

```json
{ "autoMemoryEnabled": false }
```

Leave auto-compaction on as a safety net. To turn it off entirely, also set
`"autoCompactEnabled": false` (or `DISABLE_AUTO_COMPACT=1`).

## Commands

- `/observational-memory:status` shows pool sizes, thresholds and the unobserved backlog.
- `/observational-memory:view` shows the block that will be injected after `/clear` or compaction.
- `/observational-memory:view-full` shows every active and dropped record in this thread.

## Configuration

Write `~/.claude/observational-memory/config.json` (global), or
`<project>/.claude/observational-memory.json` (project; this wins). Defaults are in `om/config.py`:

| Key | Default | |
|---|---|---|
| `model` | unset | Worker model for all stages; `observerModel` / `reflectorModel` / `dropperModel` override per stage. When unset, the prompt file's `model:` is used (shipped: `haiku`) |
| `observeAfterTokens` | 10000 | Unobserved transcript tokens before the observer runs |
| `reflectAfterTokens` | 20000 | Observed raw tokens since last reflection before the reflector runs |
| `observerChunkMaxTokens` | 40000 | Max transcript per observer call |
| `observationsPoolMaxTokens` / `…TargetTokens` | 1400 / 900 | Active observation pool; dropper trims max → target |
| `reflectionsPoolMaxTokens` / `…TargetTokens` | 1000 / 600 | Active reflection pool; dropper archives max → target |
| `renderMaxChars` | 9500 | Size of the injected memory block |
| `contextWindow` | 200000 | Used for context-pressure warnings (set 1000000 for 1M-context models) |
| `warnAtRatios` | `[0.75, 0.85, 0.92]` | When to suggest `/clear` |
| `compactionCatchUpMaxChunks` | 2 | Synchronous observer chunks before `/clear`/compaction |
| `workerMemoryMaxTokens` | 6000 | Prior memory shown to the observer |
| `passive` | false | Stop all background work (`OM_PASSIVE=1` overrides) |

Token counts are estimates (characters / 4).

### Worker prompts

The observer, reflector and dropper system prompts are markdown files with frontmatter in `prompts/`,
like the recaller in `agents/`:

```markdown
---
name: observer
description: Distills a transcript slice into short, factual, timestamped observations.
model: haiku
---

You are the OBSERVER in an observational-memory system ...
```

To customize one without editing the plugin, copy it to either location below. The first match wins
and replaces the whole file:

1. `<project>/.claude/observational-memory/prompts/<stage>.md` (project)
2. `~/.claude/observational-memory/prompts/<stage>.md` (user)
3. `<plugin>/prompts/<stage>.md` (shipped default)

`/observational-memory:status` shows which file and model each stage uses. The JSON output schemas
stay in `om/workers.py`, because the code validates against them. A prompt can change *what* the
worker selects, but not the shape of its answer.

## Layout

```
.claude-plugin/plugin.json   manifest
hooks/hooks.json             SessionStart, Stop, PreCompact, SessionEnd → scripts/hook.py
.mcp.json                    stdlib MCP server: search_memory, recall, restore_reflections
agents/recaller.md           recaller subagent (haiku, memory tools only)
prompts/                     observer / reflector / dropper system prompts (frontmatter: model)
commands/                    status / view / view-full
scripts/hook.py              hook entry (stdlib only, fast)
scripts/worker.py            observer → reflector → dropper (uv script, claude-agent-sdk)
scripts/mcp_server.py        MCP server
om/                          store (SQLite + FTS5), transcript parsing, rendering, workers, binding
```

Data lives in `~/.claude/observational-memory/` (`OM_DATA_DIR` overrides): one SQLite DB per project
under `projects/`, process→thread bindings under `procs/`, logs in `om.log` and `worker.log`.

Worker model calls run with no tools, no MCP servers, no settings (so no plugins or hooks), no session
persistence, and `OM_INNER=1` as a recursion guard.
