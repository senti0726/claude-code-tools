"""The commands: relay, ttl, and the `cl` front door."""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import time
import unittest

from helpers import REPO, ToolTest, answer


class FrontDoor(ToolTest):
    def test_help_and_unknown_words(self):
        self.assertIn("cl relay HANDOFF", self.cl().stdout)
        for word in ("nope", "../install.sh", "claude_cache.py"):
            self.assertEqual(self.cl(word).returncode, 2)


class Relay(ToolTest):
    def setUp(self):
        super().setUp()
        self.handoff = self.write(self.home / "work/handoff/H.md", "# Handoff\nttl: 5m\n")

    def dry(self, *args, **env):
        return self.cl("relay", *(args or [self.handoff]), CL_RELAY_DRY="1", **env)

    def usage(self, five_hour=None, seven_day=None):
        self.write(self.home / ".local/state/claude-code-tools/usage/s.json", json.dumps(
            {"five_hour": five_hour, "seven_day": seven_day, "account": None,
             "changed": time.time()}))

    def assertHeld(self, r, why):
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("NOT started", r.stdout)
        self.assertIn(why, r.stdout)

    # --- what it would launch
    def test_launch_line(self):
        r = self.dry()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("claude --name H-02", r.stdout)
        self.assertIn("CLAUDE_CODE_PROMPT_CACHE_TTL=5m", r.stdout)
        self.assertIn("Read ~/work/handoff/H.md and continue.", r.stdout)

    def test_successor_is_numbered_after_this_session(self):
        for title, successor in (("Big job", "Big job-02"), ("Big job-02", "Big job-03")):
            self.transcript({"type": "ai-title", "aiTitle": "ignored"},
                            {"type": "custom-title", "customTitle": title}, sid="me")
            self.assertIn(successor, self.dry(CLAUDE_CODE_SESSION_ID="me").stdout)

    def test_a_date_in_the_handoff_name_is_not_a_relay_number(self):
        self.cl("relay", "set", "count", "2")
        dated = self.write(self.home / "HANDOFF-2026-12-18.md", "")
        r = self.dry(dated)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("HANDOFF-2026-12-18-02", r.stdout)

    # --- when it holds back
    def test_blocked_notifies_and_starts_nothing(self):
        self.assertHeld(self.cl("relay", "--blocked", "pick a colour", self.handoff),
                        "needs you: pick a colour")
        self.assertIn("notify-send Claude handoff waiting", self.stub_log())
        self.assertNotIn("new-window", self.stub_log())

    def test_usage_holds(self):
        later = time.time() + 3600
        self.usage([85, later], [10, later])
        self.assertHeld(self.dry(), "5-hour usage is 85 %")
        self.usage([10, later], [95, later])
        self.assertHeld(self.dry(), "weekly usage is 95 %")
        self.usage([84, later], [94, later])
        self.assertEqual(self.dry().returncode, 0)

    def test_a_window_that_has_reset_does_not_hold(self):
        self.usage([99, time.time() - 1], [99, time.time() - 1])
        self.assertEqual(self.dry().returncode, 0)

    def test_a_reading_without_a_percentage_is_ignored(self):
        self.cl("statusline", stdin={"session_id": "s", "rate_limits": {
            "five_hour": {"resets_at": time.time() + 3600}}})
        self.assertEqual(self.dry().returncode, 0)
        self.usage([None, time.time() + 3600])
        self.assertEqual(self.dry().returncode, 0)

    def test_count(self):
        self.transcript({"type": "custom-title", "customTitle": "Job-02"}, sid="me")
        for count, held in (("none", True), ("1", True), ("2", False),
                            ("night", False), ("unlimited", False)):
            self.assertEqual(self.cl("relay", "set", "count", count).returncode, 0)
            r = self.dry(CLAUDE_CODE_SESSION_ID="me")
            self.assertEqual(r.returncode, 2 if held else 0, count + r.stdout)

    def test_stalled_chain(self):
        work = self.home / "work"
        self.write(work / "code", "1")
        self.git(work, "init", "-q")
        self.git(work, "add", "code")
        self.git(work, "commit", "-qm", "code")
        head = self.git(work, "rev-parse", "HEAD")
        self.git(work, "add", "-A")
        self.git(work, "commit", "-qm", "only the handoff")
        self.assertHeld(self.dry(CL_RELAY_HEAD=head), "stalled")
        self.write(work / "handoff/tool.py", "1")
        self.git(work, "add", "-A")
        self.git(work, "commit", "-qm", "a helper script beside it")
        self.assertEqual(self.dry(CL_RELAY_HEAD=head).returncode, 0)

    def test_off_switch_and_missing_file(self):
        self.assertEqual(self.dry(CL_RELAY_OFF="1").returncode, 1)
        self.assertEqual(self.dry(self.home / "none.md").returncode, 1)

    def test_without_tmux_it_holds(self):
        bare = self.home / "bare"
        bare.mkdir()
        for tool in ("python3", "env", "bash", "git", "dirname", "readlink"):
            path = next(p for d in os.environ["PATH"].split(":")
                        if os.access(p := os.path.join(d, tool), os.X_OK))
            (bare / tool).symlink_to(path)
        self.assertHeld(self.cl("relay", self.handoff, PATH=str(bare)), "tmux")

    # --- knobs
    def test_set_rejects_nonsense(self):
        for args in (("count", "-1"), ("5h", "0"), ("week", "101"), ("x", "1"), ("count",)):
            self.assertEqual(self.cl("relay", "set", *args).returncode, 1, args)
        self.assertEqual(self.cl("relay", "set").stdout,
                         "relays: unlimited | hold at 5h 85 % / week 95 %\n")

    # --- the real launch, against a stub tmux
    def test_reports_success_once_a_transcript_names_the_handoff(self):
        self.script(self.home / "stubs/tmux", """#!/bin/sh
echo "tmux $*" >> "$HOME/stub.log"
if [ "$1" = new-window ]; then
    mkdir -p "$HOME/.claude/projects/-new"
    echo 'Read ~/work/handoff/H.md and continue.' > "$HOME/.claude/projects/-new/n.jsonl"
    touch -d '+2 seconds' "$HOME/.claude/projects/-new/n.jsonl"
    echo %9
fi
""")
        r = self.cl("relay", self.handoff, CL_RELAY_TARGET="work:")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('started "H-02" in %9', r.stdout)
        self.assertIn("new-window -d -P -F #{pane_id} -t work: ", self.stub_log())

    def test_this_sessions_own_transcript_is_no_proof(self):
        loader = importlib.machinery.SourceFileLoader("relay", str(REPO / "lib/relay"))
        relay = importlib.util.module_from_spec(importlib.util.spec_from_loader("relay", loader))
        loader.exec_module(relay)
        relay.claude_cache.PROJECTS = str(self.claude / "projects")
        mine = self.transcript({"cmd": "cl relay ~/h.md"}, sid="me")
        self.assertFalse(relay.prompt_seen("~/h.md", 0, str(mine)))
        self.transcript({"text": "Read ~/h.md and continue."}, sid="successor")
        self.assertTrue(relay.prompt_seen("~/h.md", 0, str(mine)))


class Ttl(ToolTest):
    def setUp(self):
        super().setUp()
        self.proj = self.home / "proj"
        self.proj.mkdir()

    def session(self):
        """A session record whose pid is alive, with none of our environment."""
        proc = subprocess.Popen(["sleep", "60"], env=self.env)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        self.write(self.claude / "sessions/s1.json", json.dumps(
            {"pid": proc.pid, "sessionId": "s1", "cwd": str(self.proj),
             "name": "Job", "tmux": "0:@1.%5"}))

    def test_set_keeps_other_settings_and_auto_removes_it(self):
        path = self.write(self.proj / ".claude/settings.local.json", '{"a": 1}')
        self.assertEqual(self.cl("ttl", "5m", self.proj).returncode, 0)
        self.assertEqual(json.loads(path.read_text()), {"a": 1, "promptCacheTtl": "5m"})
        self.cl("ttl", "auto", self.proj)
        self.assertEqual(json.loads(path.read_text()), {"a": 1})

    def test_a_pane_names_a_folder(self):
        self.session()
        self.assertIn("1 running here", self.cl("ttl", "1h", "%5").stdout)
        self.assertNotEqual(self.cl("ttl", "1h", "%6").returncode, 0)

    def test_status_shows_setting_and_last_real_ttl(self):
        self.session()
        self.transcript(answer(ttl="5m"))
        self.cl("ttl", "1h", self.proj)
        self.assertRegex(self.cl("ttl").stdout, r"%5  Job .*~/proj .*set 1h .*last turn 5m")

    def test_a_broken_settings_file_is_named_and_left_alone(self):
        self.session()
        path = self.write(self.proj / ".claude/settings.local.json", "{")
        r = self.cl("ttl")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Job", r.stdout)
        self.assertIn(str(path), r.stderr)
        r = self.cl("ttl", "5m", self.proj)
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(path.read_text(), "{")

    def test_a_symlinked_settings_file_stays_a_symlink(self):
        real = self.write(self.home / "dotfiles/settings.json", "{}")
        self.claude.mkdir()
        (self.claude / "settings.json").symlink_to(real)
        self.cl("ttl", "default", "5m")
        self.assertTrue((self.claude / "settings.json").is_symlink())
        self.assertIn("5m", real.read_text())

    def test_follows_claude_config_dir(self):
        self.cl("ttl", "default", "5m", CLAUDE_CONFIG_DIR=str(self.home / "alt"))
        self.assertIn("5m", (self.home / "alt/settings.json").read_text())


if __name__ == "__main__":
    unittest.main()
