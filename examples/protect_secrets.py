"""Example PreToolUse hook: keep agents away from key and credential files.

Written once, in Claude Code's format. Through the bridge it also protects Codex,
Gemini CLI and Antigravity. It denies any tool call whose command or path mentions
one of SENSITIVE; everything else passes with no output.

This is a teaching example, not a security product: a hook is a guardrail, not a
wall. Real protection comes from the operating system (permissions, separate users).
"""
import json
import re
import sys

# Built from parts so that this file does not trip the very guard it defines.
SENSITIVE = [
    r"\." + "ssh" + r"[/\\]",            # SSH keys and config
    r"(^|[/\\\s])\." + "env" + r"\b",    # dotenv files
    r"\." + "aws" + r"[/\\]credentials",
    r"\." + "netrc" + r"\b",
    r"id_(rsa|ed25519|ecdsa)\b",
]
PATTERN = re.compile("|".join(SENSITIVE), re.I)
FIELDS = ("command", "file_path", "path", "pattern", "file_paths")


def main():
    data = json.loads(sys.stdin.read() or "{}")
    tool_input = data.get("tool_input") or {}
    text = " ".join(json.dumps(tool_input.get(k, "")) for k in FIELDS)
    hit = PATTERN.search(text)
    if not hit:
        return  # no output = no objection
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": f"protect_secrets: '{hit.group(0).strip()}' is off limits "
                                    f"for {data.get('agent', 'claude')}.",
    }}))


if __name__ == "__main__":
    main()
