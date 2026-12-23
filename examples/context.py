"""Example SessionStart hook: print a text file as extra context.

Claude Code and Codex turn plain-text output into context for the model; the bridge
wraps it for Gemini CLI. Use it to re-inject rules after the context is compacted.

    python context.py <file>
"""
import sys

sys.stdin.read()  # the hook's input is not needed
with open(sys.argv[1], encoding="utf-8") as f:
    sys.stdout.buffer.write(f.read().encode("utf-8"))
