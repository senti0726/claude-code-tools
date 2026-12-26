#!/usr/bin/env bash
# Install claude-code-tools for this user:
#   1. ~/.local/bin/cl -> bin/cl (symlink, so a git pull updates it)
#   2. ~/.claude/skills/handoff -> skills/handoff
#   3. merge the hooks and the statusLine into ~/.claude/settings.json
#      (merged, never replaced; the old file is kept as settings.json.bak)
# $CLAUDE_CONFIG_DIR is used instead of ~/.claude when it is set.
# Re-running is safe: anything already registered is left alone.
#   ./install.sh            everything
#   ./install.sh --no-hooks only the command and the skill
set -euo pipefail

usage="usage: ./install.sh [--no-hooks]"
case ${1:-} in
    ''|--no-hooks) ;;
    -h|--help) echo "$usage"; exit 0 ;;
    *) echo "$usage" >&2; exit 2 ;;
esac

repo=$(cd "$(dirname "$0")" && pwd -P)
claude_dir=${CLAUDE_CONFIG_DIR:-$HOME/.claude}
cl=$HOME/.local/bin/cl
skill=$claude_dir/skills/handoff

# free_or_ours LINK: nothing is there, or a link into this checkout, or a dead
# link (the checkout has moved).
free_or_ours() {
    [[ ! -e $1 ]] || [[ -L $1 && $(readlink -f "$1") == "$repo"/* ]]
}

if ! free_or_ours "$cl"; then
    echo "$cl exists and is not ours; move it away first. Nothing was changed." >&2
    exit 1
fi
mkdir -p "$HOME/.local/bin" "$claude_dir/skills"
ln -sfn "$repo/bin/cl" "$cl"
echo "==> $cl -> $repo/bin/cl"
if free_or_ours "$skill"; then
    ln -sfn "$repo/skills/handoff" "$skill"
    echo "==> handoff skill linked"
else
    echo "==> $skill exists and is not ours; left alone"
fi
[[ :$PATH: == *:$HOME/.local/bin:* ]] || echo "==> note: add ~/.local/bin to your PATH; the handoff skill runs \"cl\""
command -v tmux >/dev/null || echo "==> note: cl relay needs tmux"

[[ ${1:-} == --no-hooks ]] && exit 0

python3 - "$claude_dir/settings.json" "$cl" <<'PY'
import json, os, pathlib, shlex, shutil, sys, tempfile
path, cl = pathlib.Path(sys.argv[1]), shlex.quote(sys.argv[2])
try:
    s = json.loads((path.read_text() if path.exists() else "") or "{}")
except ValueError as e:
    sys.exit(f"{path} is not valid JSON ({e}); fix it and run this again. It was not changed.")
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
    real = pathlib.Path(os.path.realpath(path))     # a symlink (dotfiles) stays one
    fd, tmp = tempfile.mkstemp(dir=real.parent, prefix=".settings-")
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(s, indent=2) + "\n")
    if real.exists():
        shutil.copy2(real, f"{path}.bak")
        shutil.copymode(real, tmp)
    os.replace(tmp, real)
PY
