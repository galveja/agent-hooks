"""sync, against a fake home folder: it must never touch hooks it does not own."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from agent_hooks.sync import sync

ROOT = Path(__file__).resolve().parents[1]
FOREIGN = {"type": "command", "command": "node my-own-hook.js"}


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "home"
        reg = self.tmp / "reg"
        shutil.copytree(ROOT / "examples", reg)
        self.registry = reg / "hooks.json"
        (self.home / ".claude").mkdir(parents=True)
        (self.home / ".codex").mkdir()
        (self.home / ".claude" / "settings.json").write_text(json.dumps(
            {"model": "x", "hooks": {"PreToolUse": [{"matcher": "", "hooks": [FOREIGN]}]}}))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def read(self, *parts):
        return json.loads((self.home.joinpath(*parts)).read_text(encoding="utf-8"))

    def run_sync(self, **kw):
        lines = []
        changed = sync(self.registry, self.home, out=lines.append, **kw)
        return changed, lines

    def test_claude_gets_direct_commands_and_keeps_foreign_hooks(self):
        self.run_sync()
        cfg = self.read(".claude", "settings.json")
        self.assertEqual(cfg["model"], "x")
        pre = cfg["hooks"]["PreToolUse"]
        self.assertIn("protect_secrets.py", pre[0]["hooks"][0]["command"])  # ours first
        self.assertNotIn("agent_hooks.bridge", pre[0]["hooks"][0]["command"])
        self.assertEqual(pre[1]["hooks"][0], FOREIGN)
        self.assertEqual(cfg["hooks"]["SessionStart"][0]["matcher"], "compact")

    def test_codex_goes_through_bridge_with_critical_flag(self):
        self.run_sync()
        pre = self.read(".codex", "hooks.json")["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn("agent_hooks.bridge codex protect-secrets", pre)
        self.assertTrue(pre.endswith("--critical"))

    def test_second_run_changes_nothing(self):
        self.run_sync()
        changed, lines = self.run_sync()
        self.assertEqual(changed, {})
        self.assertIn("claude: up to date", lines)

    def test_backup_of_the_original_file(self):
        before = (self.home / ".claude" / "settings.json").read_bytes()
        self.run_sync()
        self.assertEqual((self.home / ".claude" / "settings.json.before-agent-hooks").read_bytes(), before)

    def test_check_writes_nothing(self):
        before = (self.home / ".claude" / "settings.json").read_bytes()
        changed, _ = self.run_sync(check=True)
        self.assertIn("claude", changed)
        self.assertEqual((self.home / ".claude" / "settings.json").read_bytes(), before)

    def test_gemini_only_when_its_settings_exist(self):
        (self.home / ".gemini" / "config").mkdir(parents=True)  # Antigravity creates ~/.gemini
        _, lines = self.run_sync()
        self.assertTrue(any(l.startswith("gemini: not installed") for l in lines))
        ag = self.read(".gemini", "config", "hooks.json")
        self.assertEqual(list(ag), ["agent-hooks-protect-secrets"])  # SessionStart+matcher skipped

        (self.home / ".gemini" / "settings.json").write_text("{}")
        self.run_sync()
        gem = self.read(".gemini", "settings.json")["hooks"]
        self.assertIn("BeforeTool", gem)
        self.assertEqual(gem["BeforeTool"][0]["hooks"][0]["timeout"], 10000)  # milliseconds

    def test_removed_hook_disappears(self):
        self.run_sync()
        reg = json.loads(self.registry.read_text(encoding="utf-8"))
        reg["hooks"] = [h for h in reg["hooks"] if h["id"] != "protect-secrets"]
        self.registry.write_text(json.dumps(reg), encoding="utf-8")
        self.run_sync()
        pre = self.read(".claude", "settings.json")["hooks"]["PreToolUse"]
        self.assertEqual(pre, [{"matcher": "", "hooks": [FOREIGN]}])


if __name__ == "__main__":
    unittest.main()
