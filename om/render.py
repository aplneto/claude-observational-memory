"""Deterministic rendering of the active memory (no model call)."""
from __future__ import annotations

from .store import Store

HEADER = (
    "These are condensed memories from earlier in this conversation, kept by the observational-memory "
    "plugin. Treat them as records of the past: the most recent observation reflects the latest state, and "
    "the files on disk are the source of truth for code. If you need something that is not here (an earlier "
    "decision, why something was done, an earlier attempt, or context from past sessions on this project), "
    "delegate to the `recaller` subagent with a specific question."
)


def render(store: Store, thread_id: str, max_chars: int) -> str:
    refl = store.reflections(thread_id)
    obs = store.observations(thread_id)
    archived = store.archived_count()
    if not refl and not obs:
        if archived:
            return (f"The observational-memory plugin holds {archived} long-term memories for this project. "
                    "If you need context from past sessions, delegate to the `recaller` subagent.")
        return ""

    footer = ""
    if archived:
        footer = f"\n\n({archived} more reflections are archived in long-term memory; ask the `recaller`.)"
    budget = max_chars - len(HEADER) - len(footer) - 64

    refl_lines = [f"[{r['id']}] {r['content']}" for r in refl]
    obs_lines = [f"[{o['id']}] {o['ts'][:16].replace('T', ' ')} [{o['relevance']}] {o['content']}" for o in obs]

    # Observations get at least half the budget (newest first); reflections the rest.
    def take(lines, limit, newest_first=True):
        chosen, used = [], 0
        for line in (reversed(lines) if newest_first else lines):
            if used + len(line) + 1 > limit:
                break
            chosen.append(line)
            used += len(line) + 1
        return (list(reversed(chosen)) if newest_first else chosen), used

    obs_take, obs_used = take(obs_lines, max(budget // 2, budget - sum(len(l) + 1 for l in refl_lines)))
    refl_take, _ = take(refl_lines, budget - obs_used)
    omitted = (len(obs_lines) - len(obs_take)) + (len(refl_lines) - len(refl_take))

    parts = [HEADER]
    if refl_take:
        parts.append("## Reflections\n" + "\n".join(refl_take))
    if obs_take:
        parts.append("## Observations\n" + "\n".join(obs_take))
    if omitted:
        parts.append(f"({omitted} older records omitted here; the `recaller` can find them.)")
    return "\n\n".join(parts) + footer
