"""Write the registry's hooks into each installed agent's configuration.

    python -m agent_hooks.sync            # apply
    python -m agent_hooks.sync --check    # only show what would change
    python -m agent_hooks.sync --registry PATH --home PATH

- Claude Code: ~/.claude/settings.json. Calls the hook directly (native format).
- Codex: ~/.codex/hooks.json. Goes through the bridge.
- Gemini CLI: ~/.gemini/settings.json, only if that file exists. Goes through the bridge.
- Antigravity: ~/.gemini/config/hooks.json. Goes through the bridge.

It only touches the entries it manages (those that call agent-hooks or contain one of a
hook's "replaces" strings). Every other hook stays as it is. Before the first change to a
file it keeps a copy: <file>.before-agent-hooks.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from .registry import default_registry, load, resolve

GEMINI_EVENTS = {"PreToolUse": "BeforeTool", "PostToolUse": "AfterTool",
                 "UserPromptSubmit": "BeforeAgent", "Stop": "AfterAgent",
                 "SessionStart": "SessionStart", "SessionEnd": "SessionEnd",
                 "PreCompact": "PreCompress", "Notification": "Notification"}
GEMINI_TOOLS = {"Bash": "run_shell_command", "Write": "write_file",
                "Edit": "replace", "Read": "read_file|read_many_files",
                "Glob": "glob", "Grep": "grep_search", "LS": "list_directory",
                "WebFetch": "web_fetch", "WebSearch": "google_web_search"}
ANTIGRAVITY_TOOLS = {"Bash": "run_command", "Read": "read_file",
                     "Write": "write_file", "Edit": "edit_file", "WebSearch": "search_web"}
ANTIGRAVITY_EVENTS = {"PreToolUse", "PostToolUse", "SessionStart", "Stop"}
GEMINI_SESSION_SOURCES = {"startup", "resume", "clear", ""}
MARKER = "agent_hooks"


def quote(arg: str) -> str:
    return f'"{arg}"' if (" " in arg or not arg) else arg


def direct_command(h: dict, registry: Path) -> str:
    args = [resolve(a, registry) for a in h["command"]]
    args = [os.path.normpath(a) if ("/" in a or "\\" in a) else a for a in args]
    return " ".join(quote(a) for a in args)


def bridge_command(agent: str, h: dict, registry: Path) -> str:
    args = [sys.executable, "-m", "agent_hooks.bridge", agent, h["id"],
            "--registry", str(registry.resolve())]
    if h.get("on_failure") == "block":
        args.append("--critical")
    return " ".join(quote(a) for a in args)


def managed(cmd: str, hooks: list[dict], registry: Path) -> bool:
    c = cmd.lower().replace("\\", "/")
    if MARKER in c or str(registry.resolve().parent).lower().replace("\\", "/") in c:
        return True
    return any(s.lower() in c for h in hooks for s in h.get("replaces", []))


def remove_managed(config: dict, hooks: list[dict], registry: Path) -> int:
    removed = 0
    for event, groups in list(config.get("hooks", {}).items()):
        kept = []
        for g in groups:
            before = len(g.get("hooks", []))
            g["hooks"] = [x for x in g.get("hooks", [])
                          if not managed(x.get("command", ""), hooks, registry)]
            removed += before - len(g["hooks"])
            if g["hooks"]:
                kept.append(g)
        if kept:
            config["hooks"][event] = kept
        else:
            del config["hooks"][event]
    return removed


def gemini_matcher(m: str) -> str:
    if m in ("", "*"):
        return m
    return "|".join(GEMINI_TOOLS.get(t, t) for t in m.split("|"))


def sync_antigravity(config: dict, hooks: list[dict], registry: Path, warnings: list) -> None:
    """Antigravity: {hook-name: {Event: [groups]}} in ~/.gemini/config/hooks.json."""
    for name in [n for n, v in config.items()
                 if isinstance(v, dict) and any(
                     managed(x.get("command", ""), hooks, registry)
                     for groups in v.values() if isinstance(groups, list)
                     for g in groups for x in g.get("hooks", [g]))]:
        del config[name]
    for h in hooks:
        if "antigravity" not in h["agents"]:
            continue
        ev, m = h["event"], h.get("matcher", "")
        if ev not in ANTIGRAVITY_EVENTS or (ev == "SessionStart" and m):
            warnings.append(f"antigravity: '{h['id']}' uses {ev} '{m}', which Antigravity lacks")
            continue
        handler = {"type": "command", "command": bridge_command("antigravity", h, registry)}
        if h.get("timeout"):
            handler["timeout"] = h["timeout"]  # seconds
        group = {"hooks": [handler]}
        if ev in ("PreToolUse", "PostToolUse"):
            group["matcher"] = ("" if m in ("", "*") else
                                "|".join(ANTIGRAVITY_TOOLS.get(x, x) for x in m.split("|")))
        config[f"agent-hooks-{h['id']}"] = {ev: [group]}


def generate(agent: str, config: dict, hooks: list[dict], registry: Path, warnings: list) -> None:
    for h in reversed(hooks):  # reversed + insert(0) keeps the registry's order
        if agent not in h["agents"]:
            continue
        ev, m = h["event"], h.get("matcher", "")
        if agent == "claude":
            handler = {"type": "command", "command": direct_command(h, registry)}
            if h.get("timeout"):
                handler["timeout"] = h["timeout"]
        elif agent == "codex":
            handler = {"type": "command", "command": bridge_command("codex", h, registry)}
            if h.get("timeout"):
                handler["timeout"] = h["timeout"]
        else:  # gemini
            if ev == "SessionStart" and m not in GEMINI_SESSION_SOURCES:
                warnings.append(f"gemini: '{h['id']}' uses SessionStart '{m}', which Gemini lacks")
                continue
            ev = GEMINI_EVENTS[ev]
            m = gemini_matcher(m) if ev in ("BeforeTool", "AfterTool") else m
            handler = {"name": h["id"], "type": "command",
                       "command": bridge_command("gemini", h, registry)}
            if h.get("timeout"):
                handler["timeout"] = h["timeout"] * 1000  # Gemini uses milliseconds
        group = {"hooks": [handler]}
        if m:
            group["matcher"] = m
        # In front: shared hooks (security) run first.
        config.setdefault("hooks", {}).setdefault(ev, []).insert(0, group)


def write(path: Path, data: dict) -> None:
    backup = path.with_name(path.name + ".before-agent-hooks")
    if path.exists() and not backup.exists():
        backup.write_bytes(path.read_bytes())
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    json.loads(tmp.read_text(encoding="utf-8"))  # validated before it replaces the original
    os.replace(tmp, path)


def targets(home: Path):
    return [("claude", home / ".claude" / "settings.json"),
            ("codex", home / ".codex" / "hooks.json"),
            ("gemini", home / ".gemini" / "settings.json"),
            ("antigravity", home / ".gemini" / "config" / "hooks.json")]


def sync(registry: Path, home: Path, check: bool = False, out=print) -> dict:
    hooks = load(registry)
    for h in hooks:
        for a in h["command"]:
            p = resolve(a, registry)
            if any(t in a for t in ("{root}", "{package}", "{python}")) and not Path(p).exists():
                raise SystemExit(f"registry: '{h['id']}' points to something missing: {p}")
    changed = {}
    for agent, path in targets(home):
        # ~/.gemini is also created by Antigravity, which does not use settings.json:
        # Gemini CLI counts as installed only if its settings.json already exists.
        installed = path.exists() if agent == "gemini" else path.parent.exists()
        if not installed:
            out(f"{agent}: not installed ({path} missing), skipped")
            continue
        config = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
        original = json.dumps(config, sort_keys=True)
        warnings: list[str] = []
        if agent == "antigravity":
            removed = 0
            sync_antigravity(config, hooks, registry, warnings)
        else:
            removed = remove_managed(config, hooks, registry)
            generate(agent, config, hooks, registry, warnings)
        for w in warnings:
            out("  warning: " + w)
        if json.dumps(config, sort_keys=True) == original:
            out(f"{agent}: up to date")
            continue
        changed[agent] = config
        if check:
            out(f"{agent}: would change {path} (removes {removed} managed entries)")
        else:
            write(path, config)
            out(f"{agent}: updated {path}")
            if agent == "codex":
                out("  Codex: review and trust the new hooks in Settings > Hooks (or /hooks).")
            if agent == "gemini":
                out("  Gemini: review the new hooks with /hooks panel.")
    return changed


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    registry, home = default_registry(), Path.home()
    if "--registry" in argv:
        registry = Path(argv[argv.index("--registry") + 1])
    if "--home" in argv:
        home = Path(argv[argv.index("--home") + 1])
    sync(registry, home, check="--check" in argv)
    return 0


if __name__ == "__main__":
    sys.exit(main())
