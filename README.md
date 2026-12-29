# claude-code-tools

Small tools for running long [Claude Code](https://claude.com/claude-code) work without babysitting it: hand a session over to a fresh one before its context gets expensive, start the successor by itself, and don't burn a usage window on a cold cache.

**How it was made:** the code in this repo was written with Claude Code, directed and debugged by me.

Python 3 standard library and bash only; `cl relay` needs tmux.

## The tools

| Command | What it does | Wired as |
|---|---|---|
| `cl ctx-guard` | After each tool call, reads the session's context size from its transcript. At 150k tokens (and once more at 200k) it tells Claude to finish its step and run `/handoff`. Every call re-sends the whole context, so a session at 350k costs ~8× one at 43k per call. | `PostToolUse` hook |
| `/handoff` skill | Writes a stand-alone handoff file (goal, state, next step, dead ends, a `ttl:` line) and ends by running `cl relay`. | skill |
| `cl relay HANDOFF.md` | Opens the next session on that file in a new tmux window, named `<name>-02`, `-03`, …, without taking focus. Holds back (and notifies) when the next step needs you (`--blocked "why"`), when usage is near a limit, when the relay count is used up, or when the chain stalled (no new commit in the project since the last relay, handoff files not counted). | run by `/handoff` |
| `cl relay set …` | Knobs: `count none|N|night|unlimited`, `5h PCT`, `week PCT`. Stored in `~/.config/cl/relay.json`. | command |
| `cl statusline` | Records the account's real 5-hour and weekly usage % from Claude Code's statusline JSON (`rate_limits`). Draws nothing. `cl relay` reads it. | `statusLine` |
| `cl cache-gate` | With `autoContinueAtUsageLimit` on, a session stopped by a limit carries on by itself after the reset. If its prompt cache went cold meanwhile, that first request re-writes the whole conversation at full price. The gate blocks only that automatic continue, only when cold; anything you type goes through. | `UserPromptSubmit` hook |
| `cl ttl` | Lists every running session with its cache TTL; `cl ttl 5m|1h|auto [DIR]` switches a folder's TTL through `.claude/settings.local.json`, which running sessions pick up on their next turn. | command |
| `cl checks` | Opt-in per project: an executable `init.sh` in the project root runs at session start (its output becomes context), a `check.sh` runs when Claude ends a turn on a changed git tree, and if it fails Claude sees the output and is sent back to fix it (once per turn, so it can't loop). | `SessionStart` + `Stop` hooks |

## Install

```bash
git clone https://github.com/senti0726/claude-code-tools ~/src/claude-code-tools && ~/src/claude-code-tools/install.sh
```

`install.sh` links `~/.local/bin/cl` and `~/.claude/skills/handoff` to the checkout and merges the hooks and the statusLine into `~/.claude/settings.json` (the previous version is kept as `settings.json.bak`; an existing statusLine is never replaced). It stops if you already have another `cl` in `~/.local/bin`, and leaves a `handoff` skill of your own alone. Re-running it is safe. `./install.sh --no-hooks` installs only the command and the skill. If you use `CLAUDE_CONFIG_DIR`, the installer and the tools follow it.

To uninstall, delete the two links and the entries containing `/cl ` from `~/.claude/settings.json`.

## Tests

```bash
python3 -m unittest discover -s tests
```

No packages needed. Every test runs the real commands in a throwaway `$HOME` with a stub tmux; Claude itself is never started.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `CL_CTX_LIMIT` / `CL_CTX_HARD` | 150000 / 200000 | ctx-guard's two notices |
| `CL_RELAY_TARGET` | current tmux session | where `cl relay` opens the new window |
| `CL_RELAY_JOIN` | (none) | a pane to join the successor into instead of its own window |
| `CL_RELAY_NOTIFY` | `notify-send` | command run with a title and a reason when a relay holds back; empty = none |
| `CL_RELAY_MORNING` | 08:00 | where `count night` ends |
| `CL_RELAY_CONF` | `~/.config/cl/relay.json` | the knobs file |
| `CL_RELAY_OFF` | unset | `1` makes `cl relay` refuse (for sessions that hand over some other way) |
| `CL_RELAY_DRY` | unset | `1` prints the launch instead of running it |
| `CL_STATE_DIR` | `~/.local/state/claude-code-tools` | usage readings and cache-gate's log |

## How "warm" is worked out

The transcript has no request-sent time, so the last request is taken as the timestamp of the user entry (a prompt or a tool result) just before the last assistant entry with a usage block, and the TTL is read from that usage block (`ephemeral_1h_input_tokens` vs `ephemeral_5m_input_tokens`). Sidechain (subagent) requests and requests refused by a limit don't count. Details in `lib/claude_cache.py`.

## Limits

Tested on Linux with Claude Code 2.1.x. The transcript and statusline fields these tools read are not a public API and may change between Claude Code releases. `cl cache-gate` is tested on made-up transcripts only; I have not seen it act on a real limit reset.

## License

MIT
