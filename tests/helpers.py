"""Shared set-up: every test gets a throwaway $HOME and runs the real `cl`.

Nothing here touches your own ~/.claude or tmux. `tmux` and `notify-send` are
stubs that write their arguments to a log; Claude itself is never started.
"""
import json
import os
import pathlib
import subprocess
import tempfile
import time
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent

STUB = """#!/bin/sh
echo "$(basename "$0") $*" >> "$HOME/stub.log"
[ "$1" = new-window ] && echo %9
exit 0
"""


class ToolTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = pathlib.Path(os.path.realpath(tmp.name))
        self.claude = self.home / ".claude"
        stubs = self.home / "stubs"
        for name in ("tmux", "notify-send"):
            self.script(stubs / name, STUB)
        # Built from nothing, so no setting of the caller's leaks in.
        self.env = {"HOME": str(self.home), "PATH": f"{stubs}:{os.environ['PATH']}",
                    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}

    # ------------------------------------------------------------- running
    def run_cmd(self, *cmd, stdin="", cwd=None, **env):
        if not isinstance(stdin, str):
            stdin = json.dumps(stdin)
        return subprocess.run([str(c) for c in cmd], input=stdin, text=True,
                              capture_output=True, timeout=30,
                              cwd=cwd or self.home, env={**self.env, **env})

    def cl(self, *args, **kw):
        return self.run_cmd(REPO / "bin" / "cl", *args, **kw)

    def git(self, folder, *args):
        r = self.run_cmd("git", "-c", "user.name=t", "-c", "user.email=t@example.com",
                         "-c", "init.defaultBranch=main", *args, cwd=folder)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    # ------------------------------------------------------------- fixtures
    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def script(self, path, text):
        self.write(path, text).chmod(0o755)
        return path

    def stub_log(self):
        log = self.home / "stub.log"
        return log.read_text() if log.exists() else ""

    def transcript(self, *entries, sid="s1"):
        return self.write(self.claude / "projects" / "-x" / f"{sid}.jsonl",
                          "".join(json.dumps(e, separators=(",", ":")) + "\n" for e in entries))


def stamp(age_s):
    """A transcript timestamp age_s seconds ago."""
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - age_s))


def prompt(age_s=0, text="hi"):
    return {"type": "user", "timestamp": stamp(age_s), "message": {"content": text}}


def answer(age_s=0, tokens=1000, ttl="1h", **extra):
    """An assistant entry whose request sent `tokens` of context."""
    return {"type": "assistant", "timestamp": stamp(age_s), "message": {"usage": {
        "input_tokens": 10, "cache_read_input_tokens": tokens - 30,
        "cache_creation_input_tokens": 20,
        "cache_creation": {f"ephemeral_{ttl}_input_tokens": 20}}}, **extra}


def refusal(age_s=0):
    """What Claude Code writes when a usage limit refuses the request."""
    return {"type": "assistant", "timestamp": stamp(age_s), "isApiErrorMessage": True,
            "error": "rate_limit", "message": {"usage": {"input_tokens": 0}}}
