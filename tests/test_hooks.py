"""The hooks: ctx-guard, cache-gate, statusline, checks."""
import json
import unittest

from helpers import ToolTest, answer, prompt, refusal


class CtxGuard(ToolTest):
    def notice(self, *entries, sid="s1", **env):
        path = self.transcript(*entries, sid=sid)
        r = self.cl("ctx-guard", stdin={"session_id": sid, "transcript_path": str(path)}, **env)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"] if r.stdout else ""

    def test_silent_below_the_limit(self):
        self.assertEqual(self.notice(answer(tokens=149_000)), "")

    def test_one_notice_per_stage(self):
        self.assertIn("~160k", self.notice(answer(tokens=160_000)))
        self.assertEqual(self.notice(answer(tokens=170_000)), "")
        self.assertIn("second notice", self.notice(answer(tokens=210_000)))
        self.assertEqual(self.notice(answer(tokens=220_000)), "")

    def test_first_notice_past_the_hard_limit_is_not_called_the_second(self):
        text = self.notice(answer(tokens=210_000))
        self.assertIn("/handoff", text)
        self.assertNotIn("second notice", text)

    def test_skips_zero_usage_and_subagent_entries(self):
        zero = {"type": "assistant", "isVirtual": True, "message": {"usage": {"input_tokens": 0}}}
        side = answer(tokens=5_000, isSidechain=True)
        self.assertIn("~160k", self.notice(answer(tokens=160_000), zero, side))

    def test_finds_a_usage_block_far_from_the_end(self):
        filler = {"type": "user", "message": {"content": "x" * 3_000_000}}
        self.assertIn("~160k", self.notice(answer(tokens=160_000), filler))

    def test_silent_inside_a_subagent_and_on_bad_input(self):
        path = self.transcript(answer(tokens=300_000))
        for stdin in ({"session_id": "s1", "transcript_path": str(path), "agent_id": "a"},
                      {"session_id": "s1", "transcript_path": "/nonexistent"}, "not json"):
            r = self.cl("ctx-guard", stdin=stdin)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_an_unreadable_limit_falls_back_to_the_default(self):
        self.assertIn("~160k", self.notice(answer(tokens=160_000), CL_CTX_LIMIT="150k"))


class CacheGate(ToolTest):
    def gate(self, *entries, source="system"):
        path = self.transcript(*entries)
        return self.cl("cache-gate", stdin={"source": source, "session_id": "s1",
                                            "transcript_path": str(path)})

    def test_blocks_a_cold_automatic_continue(self):
        r = self.gate(prompt(7300), answer(7200), refusal(7000))
        self.assertEqual(r.returncode, 2)
        self.assertIn("went cold", r.stderr)
        log = self.home / ".local/state/claude-code-tools/log"
        self.assertIn("gate blocked auto-continue s1", log.read_text())

    def test_lets_a_warm_one_through(self):
        self.assertEqual(self.gate(prompt(700), answer(600), refusal(300)).returncode, 0)

    def test_uses_the_ttl_the_session_really_writes_at(self):
        self.assertEqual(self.gate(prompt(700), answer(600, ttl="5m"), refusal(300)).returncode, 2)

    def test_never_blocks_a_typed_prompt(self):
        r = self.gate(prompt(7300), answer(7200), refusal(7000), source="user")
        self.assertEqual(r.returncode, 0)

    def test_only_acts_after_a_limit(self):
        self.assertEqual(self.gate(prompt(7300), answer(7200)).returncode, 0)


class Statusline(ToolTest):
    def reading(self):
        return json.loads((self.home / ".local/state/claude-code-tools/usage/s1.json").read_text())

    def record(self, **limits):
        r = self.cl("statusline", stdin={"session_id": "s1", "rate_limits": limits})
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_records_both_windows(self):
        self.record(five_hour={"used_percentage": 42, "resets_at": 5},
                    seven_day={"used_percentage": 7, "resets_at": 6})
        got = self.reading()
        self.assertEqual((got["five_hour"], got["seven_day"]), ([42, 5], [7, 6]))

    def test_an_unchanged_reading_keeps_its_time(self):
        self.record(five_hour={"used_percentage": 42, "resets_at": 5})
        first = self.reading()
        self.record(five_hour={"used_percentage": 42, "resets_at": 5})
        self.assertEqual(self.reading(), first)


class Checks(ToolTest):
    CHECK = "#!/bin/sh\necho checked\ngrep -q good f\n"

    def project(self, git=True):
        root = self.home / "proj"
        self.script(root / "check.sh", self.CHECK)
        self.write(root / "f", "good")
        if git:
            self.git(root, "init", "-q")
            self.git(root, "add", "-A")
            self.git(root, "commit", "-qm", "one")
        return root

    def stop(self, root, **hook):
        return self.cl("checks", "stop", stdin={"cwd": str(root), **hook})

    def test_a_failing_check_is_shown_to_claude(self):
        root = self.project()
        self.write(root / "f", "bad")
        r = self.stop(root)
        self.assertEqual(r.returncode, 2)
        self.assertIn("checked", r.stderr)

    def test_asks_only_once_per_turn(self):
        root = self.project()
        self.write(root / "f", "bad")
        self.assertEqual(self.stop(root, stop_hook_active=True).returncode, 0)

    def test_an_unchanged_tree_is_not_checked_again(self):
        root = self.project()
        self.script(root / "check.sh", "#!/bin/sh\necho x >> ../runs\n")
        self.stop(root)
        self.stop(root)
        self.assertEqual((self.home / "runs").read_text(), "x\n")

    def test_a_commit_made_during_the_turn_is_checked(self):
        root = self.project()
        self.assertEqual(self.stop(root).returncode, 0)
        self.write(root / "f", "bad")
        self.git(root, "commit", "-qam", "two")
        self.assertEqual(self.stop(root).returncode, 2)

    def test_an_edit_inside_an_untracked_file_is_checked(self):
        root = self.project()
        self.git(root, "rm", "-q", "--cached", "f")
        self.git(root, "commit", "-qm", "two")
        self.assertEqual(self.stop(root).returncode, 0)
        self.write(root / "f", "bad!")
        self.assertEqual(self.stop(root).returncode, 2)

    def test_outside_git_it_always_runs(self):
        root = self.project(git=False)
        self.assertEqual(self.stop(root).returncode, 0)
        self.write(root / "f", "bad")
        self.assertEqual(self.stop(root).returncode, 2)

    def test_a_script_without_a_shebang_is_explained(self):
        root = self.project()
        self.script(root / "check.sh", "exit 0\n")
        r = self.stop(root)
        self.assertEqual(r.returncode, 2)
        self.assertIn("#!", r.stderr)

    def test_output_that_is_not_utf8(self):
        root = self.project()
        self.script(root / "check.sh", "#!/bin/sh\nprintf '\\377'\nexit 1\n")
        self.assertEqual(self.stop(root).returncode, 2)

    def test_start_hands_over_init_output(self):
        self.script(self.home / "proj/init.sh", "#!/bin/sh\nseq 50\n")
        (self.home / "proj/sub").mkdir()
        r = self.cl("checks", "start", stdin={"cwd": str(self.home / "proj/sub")})
        self.assertIn("init.sh exit 0]\n1\n", r.stdout)
        self.assertIn("(10 more lines)", r.stdout)

    def test_a_script_in_home_belongs_only_to_home(self):
        self.script(self.home / "init.sh", "#!/bin/sh\n")
        (self.home / "proj").mkdir()
        self.assertNotIn("init.sh\n", self.cl("checks", "status", self.home / "proj").stdout)
        self.assertIn("init.sh\n", self.cl("checks", "status", self.home).stdout)


if __name__ == "__main__":
    unittest.main()
