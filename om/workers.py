"""Observer, reflector and dropper. Each is one structured-output call through the Claude Agent SDK."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone

from .config import INNER_ENV, data_dir, log
from .prompts import load_prompt
from .store import Store, est_tokens
from .transcript import read_entries, serialize

# ---------------------------------------------------------------------------------------------
# Model call
# ---------------------------------------------------------------------------------------------


async def _ask_async(model: str, system: str, prompt: str, schema: dict, max_turns: int) -> dict | None:
    from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query

    cwd = data_dir() / "worker-cwd"
    cwd.mkdir(exist_ok=True)
    stderr: list[str] = []
    opts = ClaudeAgentOptions(
        system_prompt=system,
        model=model,
        cwd=str(cwd),
        setting_sources=[],                 # no user settings → no plugins → no hook recursion
        max_turns=max_turns,
        output_format={"type": "json_schema", "schema": schema},
        env={INNER_ENV: "1"},
        cli_path=os.environ.get("CLAUDE_CODE_EXECPATH") or None,
        extra_args={"tools": "", "strict-mcp-config": None, "no-session-persistence": None},
        stderr=stderr.append,
    )

    async def once():
        yield {"type": "user", "message": {"role": "user", "content": prompt}}

    result = None
    async for msg in query(prompt=once(), options=opts):
        if isinstance(msg, ResultMessage):
            result = msg.structured_output
            if result is None:
                log(f"worker: no structured output (subtype={getattr(msg, 'subtype', None)})")
    if result is None and stderr:
        log("worker stderr: " + " | ".join(stderr[-5:]))
    return result


def ask(model: str, system: str, prompt: str, schema: dict, max_turns: int, timeout: int = 300) -> dict | None:
    try:
        return asyncio.run(asyncio.wait_for(_ask_async(model, system, prompt, schema, max_turns), timeout))
    except Exception as e:  # noqa: BLE001 - a failed pass is retried on a later turn
        log(f"worker: model call failed: {type(e).__name__}: {e}")
        return None


# ---------------------------------------------------------------------------------------------
# Shared prompt pieces
# ---------------------------------------------------------------------------------------------


def _memory_context(store: Store, thread: str, max_tokens: int) -> str:
    """Bounded prior memory (reflections + newest observations) so workers don't duplicate."""
    lines, used = [], 0
    for r in store.reflections(thread):
        line = f"[{r['id']}] (reflection) {r['content']}"
        used += est_tokens(line)
        lines.append(line)
    obs_lines = []
    for o in reversed(store.observations(thread)):
        line = f"[{o['id']}] {o['ts'][:16]} [{o['relevance']}] {o['content']}"
        if used + est_tokens(line) > max_tokens:
            break
        used += est_tokens(line)
        obs_lines.append(line)
    return "\n".join(lines + list(reversed(obs_lines))) or "(empty)"


RELEVANCE = ["low", "medium", "high", "critical"]


def _prompt(s: dict, stage: str) -> tuple[str, str]:
    """(model, system prompt) for a stage. Model: `<stage>Model` > `model` > frontmatter `model:` > haiku."""
    p = load_prompt(stage, s.get("_root"))
    return s.get(f"{stage}Model") or s.get("model") or p.get("model") or "haiku", p["body"]

# ---------------------------------------------------------------------------------------------
# Observer
# ---------------------------------------------------------------------------------------------


OBSERVER_SCHEMA = {
    "type": "object",
    "properties": {
        "observations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "content": {"type": "string"},
                    "relevance": {"type": "string", "enum": RELEVANCE},
                    "source_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["content", "relevance", "source_ids"],
            },
        }
    },
    "required": ["observations"],
}


def unobserved_tokens(store: Store, session_id: str, transcript: str) -> int:
    row = store.session(session_id)
    entries, _ = read_entries(transcript, row["observed_offset"] if row else 0)
    return sum(est_tokens(e.text) for e in entries)


def observe(store: Store, s: dict, thread: str, session_id: str, transcript: str, max_chunks: int | None,
            force: bool = False) -> int:
    """Observe unobserved transcript entries in chunks. Returns number of chunks processed."""
    done = 0
    while max_chunks is None or done < max_chunks:
        row = store.session(session_id)
        start = row["observed_offset"] if row else 0
        entries, end_pos = read_entries(transcript, start)
        total = sum(est_tokens(e.text) for e in entries)
        if not entries:
            if end_pos != start:
                store.set_observed(session_id, end_pos)
            break
        if total < s["observeAfterTokens"] and not force:
            break
        # Take a chunk, oldest first.
        chunk, used = [], 0
        for e in entries:
            t = est_tokens(e.text)
            if chunk and used + t > s["observerChunkMaxTokens"]:
                break
            if t > s["observerChunkMaxTokens"]:
                keep = s["observerChunkMaxTokens"] * 2
                e.text = f"{e.text[:keep]}\n…[entry truncated]…\n{e.text[-keep:]}"
                t = est_tokens(e.text)
            chunk.append(e)
            used += t
        chunk_end = chunk[-1].end if len(chunk) < len(entries) else end_pos

        text, labels = serialize(chunk)
        prompt = (f"PRIOR MEMORY:\n{_memory_context(store, thread, s['workerMemoryMaxTokens'])}\n\n"
                  f"TRANSCRIPT SLICE:\n{text}")
        out = ask(*_prompt(s, "observer"), prompt, OBSERVER_SCHEMA, s["agentMaxTurns"])
        if out is None:
            break  # leave the watermark; retry on a later turn
        ts_by_label = {f"e{n}": e.timestamp for n, e in enumerate(chunk, 1)}
        accepted = []
        for o in out.get("observations", []):
            src = [l for l in o.get("source_ids", []) if l in labels]
            if not src or not o.get("content", "").strip():
                continue
            ts = max(ts_by_label[l] for l in src) or datetime.now(timezone.utc).isoformat()
            accepted.append({
                "content": o["content"].strip(),
                "relevance": o.get("relevance") if o.get("relevance") in RELEVANCE else "medium",
                "sources": [{"s": session_id, "u": labels[l]} for l in src],
                "ts": ts,
            })
        if accepted:
            store.add_observations(thread, accepted)
        store.set_observed(session_id, chunk_end)
        store.add_raw_since_reflect(thread, used)
        log(f"observer: {len(chunk)} entries (~{used} tok) → {len(accepted)} observations")
        done += 1
    return done


# ---------------------------------------------------------------------------------------------
# Reflector
# ---------------------------------------------------------------------------------------------


REFLECTOR_SCHEMA = {
    "type": "object",
    "properties": {
        "reflections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "content": {"type": "string"},
                    "supporting_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["content", "supporting_ids"],
            },
        }
    },
    "required": ["reflections"],
}


def _cov_label(n: int) -> str:
    return "none" if n == 0 else ("partial" if n == 1 else "strong")


def reflect(store: Store, s: dict, thread: str) -> int:
    obs = store.observations(thread)
    if not obs:
        store.add_raw_since_reflect(thread, 0, reset=True)
        return 0
    cov = store.coverage(thread)
    refl = store.reflections(thread)
    prompt = ("EXISTING REFLECTIONS:\n" + ("\n".join(f"[{r['id']}] {r['content']}" for r in refl) or "(none)")
              + "\n\nACTIVE OBSERVATIONS (coverage = how strongly existing reflections cover it):\n"
              + "\n".join(f"[{o['id']}] {o['ts'][:16]} [{o['relevance']}] (coverage: {_cov_label(cov.get(o['id'], 0))}) "
                          f"{o['content']}" for o in obs))
    out = ask(*_prompt(s, "reflector"), prompt, REFLECTOR_SCHEMA, s["agentMaxTurns"])
    if out is None:
        return 0
    valid = {o["id"] for o in obs}
    new = []
    for r in out.get("reflections", []):
        sup = [i for i in r.get("supporting_ids", []) if i in valid]
        if sup and r.get("content", "").strip():
            new.append({"content": r["content"].strip(), "supporting": sup})
    if new:
        store.add_reflections(thread, new)
    store.add_raw_since_reflect(thread, 0, reset=True)
    log(f"reflector: {len(new)} reflections")
    return len(new)


# ---------------------------------------------------------------------------------------------
# Dropper
# ---------------------------------------------------------------------------------------------


DROPPER_SCHEMA = {
    "type": "object",
    "properties": {
        "drop_observation_ids": {"type": "array", "items": {"type": "string"}},
        "archive_reflection_ids": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["drop_observation_ids", "archive_reflection_ids"],
}


def _max_removals(rows, target: int) -> int:
    total = sum(r["tokens"] for r in rows)
    if not rows or total <= target:
        return 0
    avg = total / len(rows)
    return min(len(rows), max(1, round((total - target) / avg)))


def pools_over(store: Store, s: dict, thread: str) -> bool:
    return (sum(o["tokens"] for o in store.observations(thread)) > s["observationsPoolMaxTokens"]
            or sum(r["tokens"] for r in store.reflections(thread)) > s["reflectionsPoolMaxTokens"])


def drop(store: Store, s: dict, thread: str) -> None:
    obs, refl = store.observations(thread), store.reflections(thread)
    obs_over = sum(o["tokens"] for o in obs) > s["observationsPoolMaxTokens"]
    refl_over = sum(r["tokens"] for r in refl) > s["reflectionsPoolMaxTokens"]
    max_obs = _max_removals(obs, s["observationsPoolTargetTokens"]) if obs_over else 0
    max_refl = _max_removals(refl, s["reflectionsPoolTargetTokens"]) if refl_over else 0
    if not max_obs and not max_refl:
        return
    cov = store.coverage(thread)
    recent = obs[-12:]
    prompt = (
        f"BOUNDS: drop at most {max_obs} observations; archive at most {max_refl} reflections.\n\n"
        "RECENT WORK (newest observations, signal of what the agent is doing now):\n"
        + "\n".join(f"- {o['content']}" for o in recent)
        + "\n\nREFLECTIONS:\n" + ("\n".join(f"[{r['id']}] {r['content']}" for r in refl) or "(none)")
        + "\n\nOBSERVATIONS:\n"
        + "\n".join(f"[{o['id']}] {o['ts'][:16]} [{o['relevance']}] (coverage: {_cov_label(cov.get(o['id'], 0))}) "
                    f"{o['content']}" for o in obs))
    out = ask(*_prompt(s, "dropper"), prompt, DROPPER_SCHEMA, s["agentMaxTurns"])
    if out is None:
        return
    obs_ids = list(dict.fromkeys(i for i in out.get("drop_observation_ids", []) if i in {o["id"] for o in obs}))
    refl_ids = list(dict.fromkeys(i for i in out.get("archive_reflection_ids", []) if i in {r["id"] for r in refl}))
    n_obs = store.drop_observations(thread, obs_ids[:max_obs])
    n_refl = store.archive_reflections(thread, refl_ids[:max_refl])
    log(f"dropper: dropped {n_obs} observations, archived {n_refl} reflections")


# ---------------------------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------------------------


def run(store: Store, s: dict, thread: str, session_id: str, transcript: str, *, max_chunks: int | None = None,
        force_observe: bool = False, observe_only: bool = False) -> None:
    observed = observe(store, s, thread, session_id, transcript, max_chunks, force=force_observe)
    if observe_only:
        return
    # Observer has priority: reflect/drop only once the observer is caught up.
    if unobserved_tokens(store, session_id, transcript) >= s["observeAfterTokens"]:
        return
    reflected = 0
    if store.raw_since_reflect(thread) >= s["reflectAfterTokens"]:
        reflected = reflect(store, s, thread)
    if (reflected or observed) and pools_over(store, s, thread):
        drop(store, s, thread)
