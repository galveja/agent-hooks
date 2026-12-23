"""The registry: one JSON file that lists every hook and which agents use it.

Placeholders in a hook's ``command``:

- ``{python}``  the Python that runs agent-hooks;
- ``{root}``    the folder that holds the registry file;
- ``{package}`` the folder of this package (for the bundled examples).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
EVENTS = {"PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop", "SessionStart",
          "SessionEnd", "PreCompact", "Notification"}
FAILURE_POLICIES = {"block", "continue"}


def default_registry() -> Path:
    env = os.environ.get("AGENT_HOOKS_REGISTRY")
    return Path(env) if env else Path.home() / ".agent-hooks" / "hooks.json"


def resolve(arg: str, registry: Path) -> str:
    return (arg.replace("{python}", sys.executable)
               .replace("{root}", str(registry.resolve().parent).replace("\\", "/"))
               .replace("{package}", str(PACKAGE).replace("\\", "/")))


def load(registry: Path) -> list[dict]:
    with open(registry, encoding="utf-8-sig") as f:
        hooks = json.load(f)["hooks"]
    validate(hooks)
    return hooks


def load_hook(registry: Path, hook_id: str) -> dict:
    for h in load(registry):
        if h["id"] == hook_id:
            return h
    raise KeyError(f"hook '{hook_id}' is not in {registry}")


def validate(hooks: list[dict]) -> None:
    ids = [h.get("id") for h in hooks]
    if len(ids) != len(set(ids)):
        raise ValueError("registry: repeated hook ids")
    for h in hooks:
        for key in ("id", "event", "command", "agents"):
            if key not in h:
                raise ValueError(f"registry: hook '{h.get('id')}' has no '{key}'")
        if h["event"] not in EVENTS:
            raise ValueError(f"registry: '{h['id']}' uses unknown event {h['event']}")
        if h.get("on_failure", "continue") not in FAILURE_POLICIES:
            raise ValueError(f"registry: '{h['id']}' on_failure must be block or continue")
        if not isinstance(h["command"], list) or not h["command"]:
            raise ValueError(f"registry: '{h['id']}' command must be a non-empty list")
