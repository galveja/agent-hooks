"""Run one hook, written once in Claude Code's format, from any supported agent.

    python -m agent_hooks.bridge <agent> <hook-id> [--critical] [--registry PATH]

Claude Code calls hooks directly. Codex, Gemini CLI and Antigravity call this bridge,
which:

1. reads what the agent sends on stdin and translates it to the canonical format
   (Claude Code's event names, tool names and JSON);
2. runs the hook's command (from the registry) with that input;
3. translates the hook's answer back to what the agent expects.

If the hook cannot run, or fails, it applies the hook's ``on_failure`` policy:
``block`` (a security hook is never skipped silently) or ``continue``.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from .registry import default_registry, load_hook, resolve

AGENTS = ("claude", "codex", "gemini", "antigravity")

# Gemini CLI -> canonical names (https://geminicli.com/docs/hooks/reference/)
GEMINI_EVENTS = {
    "BeforeTool": "PreToolUse",
    "AfterTool": "PostToolUse",
    "BeforeAgent": "UserPromptSubmit",
    "AfterAgent": "Stop",
    "SessionStart": "SessionStart",
    "SessionEnd": "SessionEnd",
    "PreCompress": "PreCompact",
    "Notification": "Notification",
}
GEMINI_TOOLS = {
    "run_shell_command": "Bash",
    "write_file": "Write",
    "replace": "Edit",
    "read_file": "Read",
    "read_many_files": "Read",
    "glob": "Glob",
    "grep_search": "Grep",
    "search_file_content": "Grep",
    "list_directory": "LS",
    "web_fetch": "WebFetch",
    "google_web_search": "WebSearch",
}

# Antigravity -> canonical names (https://antigravity.google/docs/hooks)
ANTIGRAVITY_TOOLS = {
    "run_command": "Bash",
    "read_file": "Read",
    "write_file": "Write",
    "edit_file": "Edit",
    "search_web": "WebSearch",
}
# Antigravity argument names -> Claude Code argument names
ANTIGRAVITY_ARGS = {"CommandLine": "command", "Path": "file_path", "Content": "content",
                    "Target": "old_string", "Replacement": "new_string"}

PATCH_PATH = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", re.M)


def log_run(registry: Path, agent, hook_id, event, tool, result):
    """One line per run in runs.log, next to the registry. It proves that each agent
    really calls the hooks. It never stores tool input or output."""
    try:
        with open(registry.parent / "runs.log", "a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}\t{agent}\t{hook_id}"
                    f"\t{event}\t{tool}\t{result}\n")
    except OSError:
        pass


def to_canonical(agent: str, data: dict) -> dict:
    """Translate the agent's input to Claude Code's format."""
    e = dict(data)
    e["agent"] = agent
    if agent == "codex":
        # Codex already uses Claude's format, except apply_patch, which carries the whole
        # patch in tool_input.command. The touched paths are added so path rules work.
        if e.get("tool_name") == "apply_patch":
            ti = dict(e.get("tool_input") or {})
            paths = PATCH_PATH.findall(ti.get("command", ""))
            if paths:
                ti.setdefault("file_path", paths[0].strip())
                ti["file_paths"] = [p.strip() for p in paths]
            e["tool_input"] = ti
            e["original_tool_name"] = "apply_patch"
            e["tool_name"] = "Edit"
    elif agent == "antigravity":
        call = e.get("toolCall") or {}
        args = dict(call.get("args") or {})
        for theirs, ours in ANTIGRAVITY_ARGS.items():
            if theirs in args:
                args.setdefault(ours, args[theirs])
        e.update({"hook_event_name": e.get("hookEventName", ""),
                  "session_id": e.get("conversationId", ""),
                  "original_tool_name": call.get("name", ""),
                  "tool_name": ANTIGRAVITY_TOOLS.get(call.get("name", ""), call.get("name", "")),
                  "tool_input": args})
    elif agent == "gemini":
        ev = e.get("hook_event_name", "")
        e["original_hook_event_name"] = ev
        e["hook_event_name"] = GEMINI_EVENTS.get(ev, ev)
        if "tool_name" in e:
            name = e["tool_name"]
            e["original_tool_name"] = name
            m = re.match(r"^mcp_(.+?)_(.+)$", name)
            e["tool_name"] = GEMINI_TOOLS.get(name) or (
                f"mcp__{m.group(1)}__{m.group(2)}" if m else name)
    return e


def deny(agent: str, event: str, reason: str) -> dict:
    if agent in ("gemini", "antigravity"):
        return {"decision": "deny", "reason": reason}
    if event == "PreToolUse":
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                       "permissionDecision": "deny",
                                       "permissionDecisionReason": reason}}
    return {"decision": "block", "reason": reason}


def to_agent(agent: str, event: str, out: dict) -> dict:
    """Translate the canonical answer (Claude Code JSON) to the agent's format."""
    hso = out.get("hookSpecificOutput") or {}
    decision = hso.get("permissionDecision")
    reason = hso.get("permissionDecisionReason") or out.get("reason") or ""
    if agent == "antigravity":
        # Antigravity has "ask"; "decision" is mandatory in PreToolUse.
        if decision in ("deny", "ask") or out.get("decision") in ("block", "deny"):
            return {"decision": "ask" if decision == "ask" else "deny", "reason": reason}
        r = {"decision": "allow"}
        if "updatedInput" in hso:
            back = {v: k for k, v in ANTIGRAVITY_ARGS.items()}
            r["overwrite"] = {back.get(k, k): v for k, v in hso["updatedInput"].items()}
        return r
    # "ask" does not exist in Codex or Gemini (Codex ignores it and lets the tool run).
    # The safe translation is a denial that says a human has to confirm.
    if decision == "ask":
        return deny(agent, event, "Needs the user's confirmation (the hook asked 'ask'). " + reason)
    if agent in ("codex", "claude"):
        return out  # same format as Claude Code
    # gemini
    r = {k: out[k] for k in ("systemMessage", "continue", "stopReason", "suppressOutput")
         if k in out}
    if decision == "deny" or out.get("decision") in ("block", "deny"):
        r["decision"] = "deny"
        r["reason"] = reason
    elif decision == "allow":
        r["decision"] = "allow"
    extra = {}
    if "additionalContext" in hso:
        extra["additionalContext"] = hso["additionalContext"]
    if "updatedInput" in hso:
        extra["tool_input"] = hso["updatedInput"]
    if extra:
        r["hookSpecificOutput"] = extra
    return r


def _emit(obj):
    sys.stdout.buffer.write(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def run(agent: str, hook_id: str, registry: Path) -> int:
    raw = sys.stdin.buffer.read().decode("utf-8", "replace")
    data = json.loads(raw) if raw.strip() else {}
    hook = load_hook(registry, hook_id)
    canon = to_canonical(agent, data)
    event = canon.get("hook_event_name", hook["event"])
    tool = canon.get("tool_name", "")
    summary = "no objection"

    def failed(reason):
        nonlocal summary
        summary = "FAILED: " + reason[:120]
        if hook.get("on_failure") == "block":
            _emit(deny(agent, event, f"Hook '{hook_id}' unavailable, blocking to be safe: {reason}"))
        else:
            sys.stderr.write(f"hook '{hook_id}': {reason}\n")
        return 0

    try:
        try:
            r = subprocess.run([resolve(a, registry) for a in hook["command"]],
                               input=json.dumps(canon).encode("utf-8"),
                               capture_output=True, timeout=hook.get("timeout", 60),
                               env={**os.environ, "AGENT_HOOK": agent})
        except Exception as ex:  # missing executable, timeout…
            return failed(repr(ex))

        text = r.stdout.decode("utf-8", "replace").strip()
        summary = f"exit {r.returncode}"
        if r.returncode == 2 and agent == "antigravity":
            # Antigravity does not document exit code 2: turn it into an explicit denial.
            _emit(deny(agent, event, r.stderr.decode("utf-8", "replace").strip()))
            return 0
        if r.returncode == 2:  # Claude, Codex and Gemini understand exit code 2
            sys.stderr.buffer.write(r.stderr)
            return 2
        if r.returncode != 0:
            return failed(f"exited with code {r.returncode}: "
                          f"{r.stderr.decode('utf-8', 'replace').strip()[:300]}")
        if not text:
            if agent == "antigravity" and event == "PreToolUse":
                _emit({"decision": "allow"})  # no objection; its normal policy applies
            return 0
        try:
            out = json.loads(text)
        except json.JSONDecodeError:
            # Plain text: extra context (SessionStart, UserPromptSubmit).
            if agent == "gemini":
                text = json.dumps({"hookSpecificOutput": {"additionalContext": text}})
            sys.stdout.buffer.write(text.encode("utf-8"))
            return 0
        final = to_agent(agent, event, out)
        summary = (final.get("decision") or (final.get("hookSpecificOutput") or {})
                   .get("permissionDecision") or "context")
        _emit(final)
        return 0
    finally:
        log_run(registry, agent, hook_id, event, tool, summary)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    critical = "--critical" in argv
    if critical:
        argv.remove("--critical")
    registry = default_registry()
    if "--registry" in argv:
        i = argv.index("--registry")
        registry = Path(argv[i + 1])
        del argv[i:i + 2]
    agent = argv[0] if argv else "codex"
    try:
        if len(argv) != 2 or agent not in AGENTS:
            raise ValueError("usage: bridge <claude|codex|gemini|antigravity> <hook-id>")
        return run(agent, argv[1], registry)
    except Exception as ex:
        # The bridge itself broke (bad registry, unreadable JSON…). When in doubt, a
        # tool does not run unwatched. sync adds --critical to hooks whose on_failure
        # is "block", so blocking works even when the registry cannot be read.
        sys.stderr.write(f"agent-hooks bridge: {ex!r}\n")
        if critical:
            _emit(deny(agent, "PreToolUse", f"Hook bridge broken: {ex!r}"))
        return 0


if __name__ == "__main__":
    sys.exit(main())
