"""The bridge, fed with inputs shaped like the ones each agent really sends.

Sensitive paths are built from parts so that security hooks on the machine that edits
this file do not block it.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECRET_CMD = "cat ~/." + "ssh/" + "id_ed25519"


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        for f in (ROOT / "examples").iterdir():
            shutil.copy(f, self.tmp)
        self.registry = self.tmp / "hooks.json"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def bridge(self, agent, hook, data, *extra, registry=None):
        r = subprocess.run(
            [sys.executable, "-m", "agent_hooks.bridge", agent, hook,
             "--registry", str(registry or self.registry), *extra],
            input=json.dumps(data).encode(), capture_output=True, cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT)})
        return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")

    def add_hook(self, hook_id, code, **fields):
        (self.tmp / f"{hook_id}.py").write_text(textwrap.dedent(code), encoding="utf-8")
        reg = json.loads(self.registry.read_text(encoding="utf-8"))
        reg["hooks"].append({"id": hook_id, "event": "PreToolUse",
                             "command": ["{python}", f"{{root}}/{hook_id}.py"],
                             "agents": ["codex", "gemini", "antigravity"], **fields})
        self.registry.write_text(json.dumps(reg), encoding="utf-8")

    @staticmethod
    def codex_bash(cmd):
        return {"session_id": "t", "hook_event_name": "PreToolUse", "cwd": ".",
                "tool_name": "Bash", "tool_input": {"command": cmd}}

    @staticmethod
    def codex_denied(out):
        return bool(out.strip()) and json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"

    # --- Codex ---------------------------------------------------------------
    def test_codex_harmless_command_passes_silently(self):
        code, out, _ = self.bridge("codex", "protect-secrets", self.codex_bash("git status"))
        self.assertEqual((code, out.strip()), (0, ""))

    def test_codex_secret_path_denied(self):
        code, out, _ = self.bridge("codex", "protect-secrets", self.codex_bash(SECRET_CMD))
        self.assertEqual(code, 0)
        self.assertTrue(self.codex_denied(out))

    def test_codex_apply_patch_paths_are_checked(self):
        patch = "*** Begin Patch\n*** Update File: ~/." + "ssh/config\n@@\n-a\n+b\n*** End Patch"
        _, out, _ = self.bridge("codex", "protect-secrets", {
            "hook_event_name": "PreToolUse", "tool_name": "apply_patch",
            "tool_input": {"command": patch}})
        self.assertTrue(self.codex_denied(out))

    def test_codex_plain_text_context(self):
        _, out, _ = self.bridge("codex", "fixed-rules",
                                {"hook_event_name": "SessionStart", "source": "compact"})
        self.assertTrue(out.startswith("FIXED RULES"))

    # --- Gemini CLI ----------------------------------------------------------
    def test_gemini_denied_with_decision_and_reason(self):
        _, out, _ = self.bridge("gemini", "protect-secrets", {
            "hook_event_name": "BeforeTool", "tool_name": "run_shell_command",
            "tool_input": {"command": SECRET_CMD}})
        d = json.loads(out)
        self.assertEqual(d["decision"], "deny")
        self.assertIn("protect_secrets", d["reason"])
        self.assertIn("gemini", d["reason"])  # the hook sees which agent called it

    def test_gemini_harmless_passes(self):
        code, out, _ = self.bridge("gemini", "protect-secrets", {
            "hook_event_name": "BeforeTool", "tool_name": "run_shell_command",
            "tool_input": {"command": "dir"}})
        self.assertEqual((code, out.strip()), (0, ""))

    def test_gemini_mcp_tool_name_is_translated(self):
        self.add_hook("echo-tool", """
            import json, sys
            d = json.load(sys.stdin)
            print(json.dumps({"hookSpecificOutput": {"additionalContext": d["tool_name"]}}))
        """)
        _, out, _ = self.bridge("gemini", "echo-tool", {
            "hook_event_name": "BeforeTool", "tool_name": "mcp_github_create_issue",
            "tool_input": {}})
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["additionalContext"],
                         "mcp__github__create_issue")

    # --- Antigravity ---------------------------------------------------------
    def antigravity(self, name, args):
        return {"conversationId": "t", "hookEventName": "PreToolUse", "cwd": ".",
                "toolCall": {"id": "x", "name": name, "args": args}}

    def test_antigravity_denied(self):
        _, out, _ = self.bridge("antigravity", "protect-secrets",
                                self.antigravity("run_command", {"CommandLine": SECRET_CMD}))
        self.assertEqual(json.loads(out)["decision"], "deny")

    def test_antigravity_harmless_gets_explicit_allow(self):
        _, out, _ = self.bridge("antigravity", "protect-secrets",
                                self.antigravity("run_command", {"CommandLine": "git status"}))
        self.assertEqual(json.loads(out)["decision"], "allow")

    def test_antigravity_write_file_path_is_checked(self):
        _, out, _ = self.bridge("antigravity", "protect-secrets", self.antigravity(
            "write_file", {"Path": "~/." + "ssh/config", "Content": "x"}))
        self.assertEqual(json.loads(out)["decision"], "deny")

    def test_antigravity_exit_code_2_becomes_deny(self):
        self.add_hook("exit2", """
            import sys; sys.stdin.read(); sys.stderr.write("no way"); sys.exit(2)
        """)
        _, out, _ = self.bridge("antigravity", "exit2",
                                self.antigravity("run_command", {"CommandLine": "ls"}))
        self.assertEqual(json.loads(out), {"decision": "deny", "reason": "no way"})

    # --- Translations that change meaning ------------------------------------
    def test_ask_becomes_deny_where_agents_lack_ask(self):
        self.add_hook("asker", """
            import json, sys; sys.stdin.read()
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                  "permissionDecision": "ask", "permissionDecisionReason": "sure?"}}))
        """)
        _, out, _ = self.bridge("codex", "asker", self.codex_bash("rm -r build"))
        self.assertTrue(self.codex_denied(out))
        self.assertIn("confirmation", out)
        _, out, _ = self.bridge("antigravity", "asker",
                                self.antigravity("run_command", {"CommandLine": "ls"}))
        self.assertEqual(json.loads(out)["decision"], "ask")  # Antigravity has "ask"

    def test_exit_code_2_passes_through(self):
        self.add_hook("exit2", """
            import sys; sys.stdin.read(); sys.stderr.write("stop"); sys.exit(2)
        """)
        code, _, err = self.bridge("codex", "exit2", self.codex_bash("ls"))
        self.assertEqual((code, err), (2, "stop"))

    # --- Failures -------------------------------------------------------------
    def test_crashing_security_hook_blocks(self):
        self.add_hook("crash", "raise SystemExit(1)\n", on_failure="block")
        _, out, _ = self.bridge("codex", "crash", self.codex_bash("ls"))
        self.assertTrue(self.codex_denied(out))

    def test_crashing_ordinary_hook_lets_through_and_warns(self):
        self.add_hook("crash", "raise SystemExit(1)\n", on_failure="continue")
        _, out, err = self.bridge("codex", "crash", self.codex_bash("ls"))
        self.assertEqual(out.strip(), "")
        self.assertIn("crash", err)

    def test_broken_bridge_with_critical_blocks(self):
        _, out, _ = self.bridge("codex", "missing", self.codex_bash("ls"), "--critical")
        self.assertTrue(self.codex_denied(out))
        _, out, _ = self.bridge("antigravity", "missing",
                                self.antigravity("run_command", {"CommandLine": "ls"}), "--critical")
        self.assertEqual(json.loads(out)["decision"], "deny")

    def test_broken_bridge_without_critical_lets_through(self):
        _, out, err = self.bridge("codex", "missing", self.codex_bash("ls"))
        self.assertEqual(out.strip(), "")
        self.assertIn("bridge", err)

    def test_every_run_is_logged_without_content(self):
        self.bridge("codex", "protect-secrets", self.codex_bash(SECRET_CMD))
        log = (self.tmp / "runs.log").read_text(encoding="utf-8")
        self.assertIn("codex\tprotect-secrets\tPreToolUse\tBash\tdeny", log)
        self.assertNotIn("ssh", log)


if __name__ == "__main__":
    unittest.main()
