---
description: Make observational memory the main memory system (turns off Claude's built-in auto memory). Args - check | local (default) | shared | user | undo [scope], plus optional no-autocompact
argument-hint: "[check|local|shared|user|undo [scope]] [no-autocompact]"
allowed-tools: Bash(python3:*)
---

!`python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/setup.py" $ARGUMENTS`

Show the output above to the user as-is, in a code block. If it says a restart is needed, remind them
in one line. Do not edit any settings files yourself.
