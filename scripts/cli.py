"""`cli.py status|view|view-full` for the plugin's slash commands."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from om import binding  # noqa: E402
from om.config import load_settings  # noqa: E402
from om.render import render  # noqa: E402
from om.store import Store  # noqa: E402


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    b = binding.read()
    if not b:
        print("No observational-memory thread is bound to this Claude Code process yet.")
        return 0
    root, thread = b["root"], b["thread"]
    s = load_settings(root)
    store = Store(root)
    obs, dropped = store.observations(thread), store.observations(thread, "dropped")
    refl = store.reflections(thread)
    if cmd == "status":
        sess = store.session(b["session"])
        print(f"project:      {root}\nthread:       {thread}\nsession:      {b['session']}")
        print(f"store:        {store.path}  (memoryStore={s['memoryStore']})")
        print(f"observations: {len(obs)} active (~{sum(o['tokens'] for o in obs)} tok / max "
              f"{s['observationsPoolMaxTokens']}), {len(dropped)} dropped")
        print(f"reflections:  {len(refl)} active (~{sum(r['tokens'] for r in refl)} tok / max "
              f"{s['reflectionsPoolMaxTokens']}), {store.archived_count()} archived in long-term (project)")
        print(f"raw tokens since last reflection: {store.raw_since_reflect(thread)} / {s['reflectAfterTokens']}")
        if sess:
            from om.workers import unobserved_tokens
            print(f"unobserved tokens this session:   {unobserved_tokens(store, b['session'], sess['transcript_path'])}"
                  f" / {s['observeAfterTokens']}")
        from om.prompts import load_prompt
        for stage in ("observer", "reflector", "dropper"):
            pr = load_prompt(stage, root)
            model = s.get(f"{stage}Model") or s.get("model") or pr.get("model") or "haiku"
            print(f"{stage + ':':<13} model={model}  prompt={pr['path']}")
        print(f"passive: {s['passive']}")
    elif cmd == "view":
        print(render(store, thread, s["renderMaxChars"]) or "(memory is empty)")
    elif cmd == "view-full":
        print("## Reflections (active)")
        for r in refl:
            print(f"[{r['id']}] {r['content']}")
        print("\n## Observations (active)")
        for o in obs:
            print(f"[{o['id']}] {o['ts'][:16]} [{o['relevance']}] {o['content']}")
        print("\n## Observations (dropped)")
        for o in dropped:
            print(f"[{o['id']}] {o['ts'][:16]} [{o['relevance']}] {o['content']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
