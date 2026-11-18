#!/usr/bin/env bash
# Install claude-code-tools for this user:
#   1. ~/.local/bin/cl -> bin/cl (symlink, so a git pull updates it)
#   2. ~/.claude/skills/handoff -> skills/handoff
#   3. merge the hooks and the statusLine into ~/.claude/settings.json
#      (merged, never replaced: Claude Code rewrites that file itself;
#      a backup goes to settings.json.bak first)
# Re-running is safe: anything already registered is left alone.
#   ./install.sh            everything
#   ./install.sh --no-hooks only the command and the skill
set -euo pipefail

repo=$(cd "$(dirname "$0")" && pwd)
claude_dir=${CLAUDE_CONFIG_DIR:-$HOME/.claude}
settings=$claude_dir/settings.json

mkdir -p "$HOME/.local/bin" "$claude_dir/skills"
ln -sfn "$repo/bin/cl" "$HOME/.local/bin/cl"
echo "==> $HOME/.local/bin/cl -> $repo/bin/cl"
if [[ -e $claude_dir/skills/handoff && ! -L $claude_dir/skills/handoff ]]; then
    echo "==> $claude_dir/skills/handoff exists and is not ours; left alone"
else
    ln -sfn "$repo/skills/handoff" "$claude_dir/skills/handoff"
    echo "==> handoff skill linked"
fi
command -v tmux >/dev/null || echo "==> note: cl relay needs tmux"

[[ ${1:-} == --no-hooks ]] && exit 0

[[ -f $settings ]] || printf '{}\n' > "$settings"
cp -a "$settings" "$settings.bak"
python3 - "$settings" "$HOME/.local/bin/cl" <<'PY'
import json, os, pathlib, sys, tempfile
path, cl = pathlib.Path(sys.argv[1]), sys.argv[2]
s = json.loads(path.read_text() or "{}")
hooks = s.setdefault("hooks", {})
changed = False
for event, word, timeout in (("PostToolUse", "ctx-guard", None),
                             ("UserPromptSubmit", "cache-gate", None),
                             ("SessionStart", "checks start", 40),
                             ("Stop", "checks stop", 100)):
    cmd = f"{cl} {word}"
    groups = hooks.setdefault(event, [])
    if any(h.get("command") == cmd for g in groups for h in g.get("hooks", [])):
        print(f"==> {word}: already registered ({event})")
        continue
    h = {"type": "command", "command": cmd}
    if timeout:
        h["timeout"] = timeout
    groups.append({"matcher": "", "hooks": [h]})
    changed = True
    print(f"==> {word}: registered ({event})")
cmd = f"{cl} statusline"
old = (s.get("statusLine") or {}).get("command")
if old == cmd:
    print("==> statusline: already registered")
elif old:
    print(f"==> statusLine is already {old!r}; not replacing it. Pipe its stdin "
          f"to '{cmd}' as well if you want cl relay's usage holds.")
else:
    s["statusLine"] = {"type": "command", "command": cmd}
    changed = True
    print("==> statusline: registered (statusLine)")
if changed:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".settings-")
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(s, indent=2) + "\n")
    os.replace(tmp, path)
PY
