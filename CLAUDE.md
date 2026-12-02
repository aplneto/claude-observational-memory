# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

A Claude Code plugin (no build step, no package) that implements observational memory, a port of
[pi-observational-memory](https://github.com/elpapi42/pi-observational-memory) with two deliberate
differences: the dropper **archives** reflections to a long-term, project-wide store instead of
dropping them, and recall happens only when the main agent delegates to the `recaller` subagent.
Nothing is injected per prompt. README.md is for humans; keep it short and put technical detail here.

## Commands

There is no test suite. Verify changes by lint plus the manual end-to-end runs below.

```sh
uvx ruff check --select F,E9 --line-length 120 .        # lint (the only automated check)

# Run Claude with the plugin against a scratch project and a throwaway data dir.
# Always set OM_DATA_DIR in tests so ~/.claude/observational-memory is untouched.
export OM_DATA_DIR=/tmp/om-test-data
mkdir -p /tmp/om-e2e && cd /tmp/om-e2e && git init -q
echo '{"observeAfterTokens":200,"reflectAfterTokens":400}' > $OM_DATA_DIR/config.json   # low thresholds
claude -p --plugin-dir /path/to/repo --model haiku "..." < /dev/null
claude -p --plugin-dir /path/to/repo --model haiku --resume <session-id> "..." < /dev/null
claude -p --plugin-dir /path/to/repo "/observational-memory:status" < /dev/null
tail $OM_DATA_DIR/om.log $OM_DATA_DIR/worker.log

# MCP tools in -p mode need: --allowedTools "mcp__plugin_observational-memory_om__search_memory,..." --
# (put `--` before the prompt, or --allowedTools swallows it)
```

To exercise a single worker stage without a conversation, write a PEP 723 script (dependency
`claude-agent-sdk`) that inserts the repo root into `sys.path`, opens `om.store.Store(root)` and calls
`om.workers.reflect(store, settings, thread)` / `drop(...)` / `observe(...)`, then run it with
`uv run --script`.

Interactive-only paths can't be tested with `-p`: `/clear` (SessionStart source `clear`) and
`PreCompact`.

## Architecture

Execution contexts. Each has different dependency and lifetime rules:

| Process | Entry | Started by | Deps | Lifetime |
|---|---|---|---|---|
| Hook | `scripts/hook.py <Event>` | `hooks/hooks.json` | **stdlib only** (runs every turn, must be fast) | one event |
| Worker | `scripts/worker.py` | hook, detached (`spawn_worker`) or blocking (`run_worker_sync`) | `claude-agent-sdk` via PEP 723 / `uv run --script` | one pipeline pass |
| MCP server | `scripts/mcp_server.py` | `.mcp.json` | **stdlib only** (hand-rolled JSON-RPC over stdio) | whole Claude session |
| Slash commands | `scripts/cli.py`, `scripts/setup.py` | `commands/*.md` via `` !`python3 -I ...` `` | stdlib only | one call |

`om/workers.py` must keep the SDK import inside `_ask_async`, because `hook.py` and `cli.py` import
`unobserved_tokens` from it.

**Event flow** (`scripts/hook.py`):
- `Stop` spawns a background worker only if something is due (unobserved tokens ≥ `observeAfterTokens`
  or `raw_since_reflect` ≥ `reflectAfterTokens`). It also emits a `systemMessage` the first time the
  context crosses each `warnAtRatios` level (the "run /clear" nudge; hooks cannot run `/clear`).
- `PreCompact` runs a blocking catch-up (observe-only, at most `compactionCatchUpMaxChunks` chunks), then
  prints instructions that steer the native summary to be short. Hooks can't replace the summary.
- `SessionStart` renders memory into `additionalContext`. On source `clear` it first runs a blocking
  catch-up on the *previous* session's transcript.
- `SessionEnd` spawns a `final` worker (forced observe of the tail), except on reason `clear`, where
  SessionStart handles it.

**Pipeline** (`om/workers.run`): observe while due → if the observer is caught up, reflect when due →
drop when a pool is over max. The worker takes a per-thread `flock`: background workers skip if it's
held; catch-up waits for it.

**Memory threads** (`om/binding.py`, `om/store.py`): `/clear` creates a new session id within the same
Claude process, so a thread is keyed by the Claude PID. Hooks get `$CLAUDE_PID`. `binding.write`
records `procs/<pid>.json` (root, thread, session) in the per-machine data dir. Readers (MCP server,
commands) find their thread by walking up parent processes to the nearest PID with a binding
(`_bound_ancestor`). Don't trust `$CLAUDE_PID` there: they can inherit a stale one when Claude Code is
started from inside another Claude Code. `--resume`/`--continue` re-joins via the `sessions` table.

**Storage** (`om/store.py`): one SQLite DB per project (git root, else cwd), with FTS5 tables
`obs_fts` / `refl_fts` maintained by hand on insert.
- Observations: `active` | `dropped` (a tombstone, still searchable), scoped to a thread.
- Reflections: `active` (thread-scoped) | `archived` (long-term, searchable from every thread in the
  project). `restore_reflections` moves an archived one into the caller's thread.
- Transcript watermark: `sessions.observed_offset` is a **byte offset**. Only complete lines are
  consumed.
- Observation `sources` are `{s: session_id, u: transcript uuid}`. `recall` reads the transcript path
  from `sessions`.
- `memoryStore`: `project` (default) puts the DB at `<root>/.claude/observational-memory/om.db` and
  writes a `.gitignore` there. `shared` uses `<data_dir>/projects/<slug>/`. `config.project_dir`
  migrates an old shared DB into the project once (sqlite backup API), then renames the old dir
  `.migrated-<ts>`.
- Per-machine data dir: `~/.claude/observational-memory` (`OM_DATA_DIR` overrides). It holds procs,
  logs, `worker-cwd`, settings backups, and the global config and prompts.

**Worker model calls** (`om/workers.ask`): one structured-output `query()` per stage, run with
`setting_sources=[]` (so no plugins or hooks load), `--tools ""`, `--strict-mcp-config`,
`--no-session-persistence`, `cwd=<data_dir>/worker-cwd`, `cli_path=$CLAUDE_CODE_EXECPATH`, and
`OM_INNER=1`. Every entry point exits early when `OM_INNER` is set (the recursion guard). A failed call
returns `None` and leaves watermarks unchanged, so the next turn retries.

**Prompts vs schemas**: system prompts are `prompts/{observer,reflector,dropper}.md` (frontmatter
`model:`). `om/prompts.load_prompt` checks `<root>/.claude/observational-memory/prompts/`, then
`<data_dir>/prompts/`, then the plugin's `prompts/`; the first match replaces the whole file. JSON
schemas and id validation stay in `om/workers.py`. Model precedence: `<stage>Model` > `model` >
frontmatter > `haiku`. The observer sees short labels (`e1`, `e2`…) that map back to transcript uuids.
Reflector and dropper see 12-hex ids. The code discards any id the model returns that wasn't in its
input.

**Recaller**: `agents/recaller.md` is a native plugin subagent (haiku) restricted to the three MCP
tools. Plugin MCP tool names are `mcp__plugin_observational-memory_om__<tool>`. Renaming the plugin
or the server key in `.mcp.json` breaks the agent's `tools:` list.

## Constraints that drive the design

- **Hook `additionalContext` is cut off at ~10,000 chars** (measured: 9,749 passes, 10,139 becomes a
  file pointer plus a 2 KB preview). `renderMaxChars` defaults to 9,500, and the pool defaults are
  sized to fit. Keep `om/render.py` output under that limit.
- Plugins can't set Claude Code settings. `scripts/setup.py` writes `autoMemoryEnabled` /
  `autoCompactEnabled` into local/shared/user settings, backs up to `<data_dir>/settings-backups/`, and
  warns about higher-precedence overrides. `check` must stay read-only.
- Transcript JSONL: observable entries are `type` user/assistant with `isSidechain` and `isMeta`
  false. Context size comes from the last main-thread assistant `message.usage` (input + cache read +
  cache creation + output).
- The MCP server is long-lived. After changing `om/` or `scripts/mcp_server.py`, running sessions keep
  the old code until restarted. Hooks and workers pick up changes immediately.
- Token counts are estimates: `len(text) // 4`.
