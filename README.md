# agent-hooks

**Write a coding-agent hook once. Run it in Claude Code, Codex, Gemini CLI and Antigravity.**

Coding agents can run *hooks*: small programs that see each tool call before it happens and can stop it. All four agents have them, and all four disagree on event names, tool names, argument names, output format, timeouts and failure semantics. A rule like "never read SSH keys" has to be written four times and kept in sync by hand.

`agent-hooks` takes one format, Claude Code's, as canonical. Hooks are written against it once. A small bridge translates in both directions for the other agents, and `sync` writes every agent's configuration from a single registry.

```
                       hooks.json (one registry)
                                 │  agent_hooks.sync
     ┌───────────────────┬───────┴──────────┬─────────────────────┐
     ▼                   ▼                  ▼                     ▼
 Claude Code          Codex            Gemini CLI           Antigravity
 settings.json      hooks.json        settings.json       config/hooks.json
     │                   │                  │                     │
     │ direct            └──────── agent_hooks.bridge ────────────┘
     │                     translate in → run hook → translate out
     ▼                                      ▼
                your hook (Claude Code's JSON in and out)
```

## What the bridge translates

| | Claude Code (canonical) | Codex | Gemini CLI | Antigravity |
|---|---|---|---|---|
| Event | `PreToolUse` | same | `BeforeTool` | `PreToolUse` |
| Shell tool | `Bash` | `Bash` | `run_shell_command` | `run_command` |
| File edit | `Edit` | `apply_patch` (paths parsed out of the patch) | `replace` | `edit_file` |
| Arguments | `command`, `file_path` | same | same | `CommandLine`, `Path` |
| MCP tool | `mcp__server__tool` | same | `mcp_server_tool` | — |
| Deny | `permissionDecision: deny` | same | `decision: deny` | `decision: deny` |
| Ask the user | `permissionDecision: ask` | **no "ask"**: turned into deny + reason | **no "ask"**: deny + reason | `decision: ask` |
| Exit code 2 | blocks | blocks | blocks | undocumented: turned into explicit deny |
| Timeout | seconds | seconds | milliseconds | seconds |

## Design decisions

- **Claude Code's format is canonical.** Codex copies it almost entirely, so most hooks already speak it; translation is only needed at the edges.
- **"Ask" never silently becomes "allow".** Codex ignores `ask` and runs the tool. The bridge turns it into a denial that says a human has to confirm.
- **Security hooks fail closed.** Each hook declares `on_failure: block | continue`. If a `block` hook cannot run (missing interpreter, crash, timeout) the tool call is denied. If the bridge itself breaks, for example because the registry is unreadable, `--critical` still makes it deny: the flag is written into the agent's config, so it works without reading the registry.
- **`sync` only touches its own entries.** It recognises them by marker, keeps every other hook in the file, backs the file up before the first change, validates the JSON before replacing it, and is idempotent. `--check` shows the change without writing.
- **An audit log without content.** Every bridged run appends `time, agent, hook, event, tool, decision` to `runs.log`, enough to prove an agent really calls its hooks. Tool input and output are never stored.
- **Standard library only.** No dependencies, so a hook cannot break because a package moved.

## Quick start

```bash
pip install git+https://github.com/galveja/agent-hooks
mkdir -p ~/.agent-hooks && cp examples/* ~/.agent-hooks/
python -m agent_hooks.sync --check     # see what would change
python -m agent_hooks.sync             # write each installed agent's config
```

The registry lives at `~/.agent-hooks/hooks.json` (or `$AGENT_HOOKS_REGISTRY`):

```json
{
  "id": "protect-secrets",
  "event": "PreToolUse",
  "matcher": "",
  "command": ["{python}", "{root}/protect_secrets.py"],
  "on_failure": "block",
  "agents": ["claude", "codex", "gemini", "antigravity"],
  "timeout": 10
}
```

`{python}` is the interpreter running agent-hooks, `{root}` the registry's folder. The bundled [`protect_secrets.py`](examples/protect_secrets.py) denies tool calls that touch SSH keys, dotenv files or cloud credentials, and it reads which agent called it from the `agent` field the bridge adds.

After syncing, Codex and Gemini CLI ask you to review and trust new hooks (`/hooks`).

## Tests

```bash
python -m unittest discover -s tests -t .
```

25 tests feed the bridge inputs shaped like each agent's, and run `sync` against a fake home folder. They cover denial in every format, `apply_patch` path extraction, MCP name translation, `ask` handling, exit code 2, fail-closed behaviour and preserving foreign hooks.

## Limits

- **A hook is a guardrail, not a wall.** Codex's own documentation says so. Real isolation comes from the operating system: separate users, file permissions, network rules.
- The agents' formats come from their official documentation as of December 2026 ([Codex](https://developers.openai.com/codex/hooks), [Gemini CLI](https://geminicli.com/docs/hooks/reference/), [Antigravity](https://antigravity.google/docs/hooks)). These formats move fast. The tests check translation against those documented shapes, not against live agents.
- Antigravity documents no way to add context at `SessionStart`, so context hooks are skipped there with a warning.
- Chat apps (claude.ai, ChatGPT) have no hooks.

## Origin

I run several coding agents and accounts against the same machine, and I wanted one security policy for all of them instead of four drifting copies. This is the part of that setup that is useful to anyone.

MIT License.
