# observational-memory

A Claude Code plugin that gives Claude a memory of the conversation that survives `/clear` and
compaction. It is modelled on [pi-observational-memory](https://github.com/elpapi42/pi-observational-memory).

While you work, small background agents take notes:

- the **observer** writes short observations about what happened,
- the **reflector** merges them into durable reflections,
- the **dropper** keeps memory small: it drops old observations and archives reflections that
  aren't relevant to the current work into a long-term store for the project.

After `/clear` or compaction, Claude gets the memory back automatically. When it needs something
older, it asks the **recaller**, a subagent that searches the memory, including the long-term archive
from past sessions.

## Requirements

- Linux or macOS with Python 3.10+
- [uv](https://docs.astral.sh/uv/) (installs the Claude Agent SDK for the background agents)
- No API key: the agents use your Claude Code login

## Getting started

```sh
claude --plugin-dir /path/to/claude-observational-memory
```

To use it **instead of** Claude's built-in memory in a project, run this inside Claude Code there,
then restart with `claude --continue`:

```
/observational-memory:setup
```

When the context gets full, Claude Code shows a message. Run `/clear` and the memory carries over.

## Commands

| Command | What it does |
|---|---|
| `/observational-memory:setup` | Turn off Claude's built-in memory for this project. Options: `shared` (team settings), `user` (all projects), `no-autocompact`, `check`, `undo` |
| `/observational-memory:status` | Memory sizes, thresholds, models, where the data is stored |
| `/observational-memory:view` | The memory block Claude gets after `/clear` |
| `/observational-memory:view-full` | Everything in this conversation's memory |

## Where your data goes

Memory is stored **in the project**, in `.claude/observational-memory/om.db`. That folder gets a
`.gitignore` so the database isn't committed, and deleting the project deletes its memory. To store it
outside the project, set `"memoryStore": "shared"` (see below).

## Configuration

Optional. Create `~/.claude/observational-memory/config.json` for all projects, or
`<project>/.claude/observational-memory.json` for one project (this one wins). For example:

```json
{ "model": "sonnet", "contextWindow": 1000000 }
```

| Setting | Default | |
|---|---|---|
| `model` | `haiku` | Model for the background agents (`observerModel`, `reflectorModel`, `dropperModel` set one stage) |
| `memoryStore` | `"project"` | `"shared"` stores memory in `~/.claude/observational-memory/` instead |
| `contextWindow` | `200000` | Your model's context size, used for the "context is full" warnings |
| `observeAfterTokens` | `10000` | How much new conversation triggers the observer |
| `passive` | `false` | Pause note-taking; existing memory is still used (`OM_PASSIVE=1` for one session) |

All settings and their defaults are in [`om/config.py`](om/config.py).

To change how an agent thinks, copy its prompt from [`prompts/`](prompts/) to
`<project>/.claude/observational-memory/prompts/` or `~/.claude/observational-memory/prompts/` and
edit it.

## Good to know

- The memory Claude gets back after `/clear` is limited to about 9,500 characters, because Claude
  Code cuts off longer hook output. Anything beyond that is still reachable through the recaller.
- Each `claude` start begins a new memory thread. `/clear`, `--continue` and `--resume` keep it.
  Archived reflections are shared by all sessions in the project.
- Rewinding a conversation doesn't rewind its memory.
- Logs: `~/.claude/observational-memory/om.log` and `worker.log`.
