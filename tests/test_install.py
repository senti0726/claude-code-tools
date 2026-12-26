"""install.sh, always into a throwaway $HOME."""
import json
import os
import unittest

from helpers import REPO, ToolTest

EVENTS = ("PostToolUse", "UserPromptSubmit", "SessionStart", "Stop")


class Install(ToolTest):
    def install(self, *args, **env):
        return self.run_cmd(REPO / "install.sh", *args, **env)

    def settings(self):
        return json.loads((self.claude / "settings.json").read_text())

    def test_fresh_home(self):
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("cl relay", self.run_cmd(self.home / ".local/bin/cl").stdout)
        self.assertTrue((self.claude / "skills/handoff/SKILL.md").is_file())
        got = self.settings()
        self.assertEqual(sorted(got["hooks"]), sorted(EVENTS))
        self.assertTrue(got["statusLine"]["command"].endswith("cl statusline"))

    def test_every_registered_command_runs(self):
        self.install()
        got = self.settings()
        commands = [h["command"] for e in EVENTS for g in got["hooks"][e] for h in g["hooks"]]
        for command in [*commands, got["statusLine"]["command"]]:
            r = self.run_cmd("sh", "-c", command, stdin="{}")
            self.assertEqual((r.returncode, r.stderr), (0, ""), command)

    def test_merges_and_is_safe_to_repeat(self):
        before = {"model": "x", "statusLine": {"type": "command", "command": "mine"},
                  "hooks": {"Stop": [{"matcher": "", "hooks": [{"type": "command", "command": "a"}]}]}}
        self.write(self.claude / "settings.json", json.dumps(before))
        self.install()
        once = self.settings()
        self.install()
        self.assertEqual(self.settings(), once)
        self.assertEqual((once["model"], once["statusLine"]), ("x", before["statusLine"]))
        self.assertEqual(len(once["hooks"]["Stop"]), 2)
        backup = json.loads((self.claude / "settings.json.bak").read_text())
        self.assertEqual(backup, before)

    def test_a_symlinked_settings_file_stays_a_symlink(self):
        real = self.write(self.home / "dotfiles/settings.json", "{}")
        self.claude.mkdir()
        (self.claude / "settings.json").symlink_to(real)
        self.install()
        self.assertTrue((self.claude / "settings.json").is_symlink())
        self.assertIn("ctx-guard", real.read_text())

    def test_somebody_elses_cl_is_not_replaced(self):
        mine = self.write(self.home / ".local/bin/cl", "mine")
        r = self.install()
        self.assertEqual(r.returncode, 1)
        self.assertIn("not ours", r.stderr)
        self.assertEqual(mine.read_text(), "mine")
        self.assertFalse((self.claude / "settings.json").exists())

    def test_somebody_elses_handoff_skill_is_not_replaced(self):
        other = self.home / "other"
        other.mkdir()
        (self.claude / "skills").mkdir(parents=True)
        (self.claude / "skills/handoff").symlink_to(other)
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(os.readlink(self.claude / "skills/handoff"), str(other))

    def test_no_hooks_and_unknown_options(self):
        self.assertEqual(self.install("--help").returncode, 0)
        self.assertEqual(self.install("--nohooks").returncode, 2)
        self.assertFalse((self.home / ".local/bin/cl").exists())
        self.assertEqual(self.install("--no-hooks").returncode, 0)
        self.assertTrue((self.home / ".local/bin/cl").exists())
        self.assertFalse((self.claude / "settings.json").exists())

    def test_settings_that_are_not_json_are_left_alone(self):
        path = self.write(self.claude / "settings.json", "{")
        r = self.install()
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(path.read_text(), "{")

    def test_claude_config_dir(self):
        alt = self.home / "alt"
        self.install(CLAUDE_CONFIG_DIR=str(alt))
        self.assertIn("ctx-guard", (alt / "settings.json").read_text())
        self.assertFalse(self.claude.exists())


if __name__ == "__main__":
    unittest.main()
