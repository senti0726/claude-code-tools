"""How warm is each Claude Code session's prompt cache?

Shared by cl statusline, cl relay, a tmux keep-warm pinger (not in this
release) and cl cache-gate (the UserPromptSubmit hook that
stops a cold session auto-continuing after a usage-limit reset).

THE MODEL. Every request to the model reads the whole conversation from the
cache, and a cache hit restarts that entry's timer. So the cache is warm until
<last request> + <TTL>, and the TTL is whatever the requests are writing at:
`ephemeral_1h_input_tokens` vs `ephemeral_5m_input_tokens` in the usage block
of each assistant entry. Claude Code's default is 1 h on a subscription within
its limits, 5 m on an API key (its promptCacheTtl setting docs).

WHEN WAS THE LAST REQUEST. The transcript has no request-sent time, but a
request goes out right after the entry that feeds it - the prompt, or a
tool_result - so the last successful request's time is the timestamp of the
user entry just before the last assistant entry that has a usage block. The
first assistant entry is seconds later (time to first token); using it would
make a long streamed answer look younger than the cache really is.

Not counted: subagent (sidechain) requests, which have caches of their own,
and API errors - a request refused by a usage limit (`"error": "rate_limit"`)
read nothing and refreshed nothing. Nor are code mode's "isVirtual" entries:
one per command a script runs, stamped when it ran, with zero usage.

WHICH SESSION IS IN WHICH PANE. Claude keeps ~/.claude/sessions/<pid>.json
with the session id (it follows /clear and /resume) and, when it runs inside
tmux, `"tmux": "<session>:@<window>.%<pane>"`. Files of dead pids linger, so
the pid is checked.
"""
import glob
import json
import os
import re
import time
from datetime import datetime

HOME = os.path.expanduser("~")
SESSIONS = os.path.join(HOME, ".claude", "sessions")
PROJECTS = os.path.join(HOME, ".claude", "projects")
TAIL = 1 << 20          # bytes read from the end of a transcript...
TAIL_MAX = 1 << 25      # ...doubled up to this while it holds no real request
TTL_DEFAULT = 3600

_cache = {}             # transcript path -> ((mtime, size), state)
_last_good = {}         # sessions/<pid>.json -> its last parseable content


def _ts(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


def transcript_of(session_id):
    hits = glob.glob(os.path.join(PROJECTS, "*", session_id + ".jsonl"))
    return max(hits, key=os.path.getmtime) if hits else None


def read_state(path):
    """{'last': epoch of the last successful request, 'ttl': seconds,
    'limited': True when the newest model entry is a usage-limit refusal,
    'ctx': tokens of context that request sent (input + cache read + cache
    write - what /context calls the window used)}
    or None when the transcript has no successful request yet."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size)
    hit = _cache.get(path)
    if hit and hit[0] == key:
        return hit[1]
    tail = TAIL
    while True:
        state = _state_in_tail(path, st.st_size, tail)
        if state or tail >= st.st_size or tail >= TAIL_MAX:
            break
        tail *= 2
    _cache[path] = (key, state)
    if len(_cache) > 200:
        _cache.pop(next(iter(_cache)))
    return state


def last_usage(path):
    """The usage block of the newest real main-chain answer, or None."""
    size, tail = os.path.getsize(path), TAIL
    while True:
        with open(path, "rb") as f:
            f.seek(max(0, size - tail))
            lines = f.read().splitlines()
        for raw in reversed(lines):
            if b'"usage"' not in raw:
                continue
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if d.get("type") == "assistant" and not d.get("isSidechain") \
                    and not d.get("isVirtual"):
                return (d.get("message") or {}).get("usage")
        if tail >= size or tail >= TAIL_MAX:
            return None
        tail *= 2


def _state_in_tail(path, size, tail):
    with open(path, "rb") as f:
        f.seek(max(0, size - tail))
        lines = f.read().splitlines()
    state = None
    limited = None
    ttl = None
    found = None            # index of the last successful assistant entry
    for i in range(len(lines) - 1, -1, -1):
        raw = lines[i]
        if b'"assistant"' not in raw:
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if d.get("type") != "assistant" or d.get("isSidechain") \
                or d.get("isVirtual"):
            continue
        if d.get("isApiErrorMessage"):
            if limited is None:
                limited = d.get("error") == "rate_limit"
            continue
        if limited is None:
            limited = False
        usage = (d.get("message") or {}).get("usage") or {}
        cc = usage.get("cache_creation") or {}
        if ttl is None:
            if cc.get("ephemeral_1h_input_tokens"):
                ttl = 3600
            elif cc.get("ephemeral_5m_input_tokens"):
                ttl = 300
        if found is None and usage:
            ctx = sum(usage.get(k) or 0 for k in (
                "input_tokens", "cache_read_input_tokens",
                "cache_creation_input_tokens"))
            found = (i, _ts(d.get("timestamp")), ctx)
        if found is not None and ttl is not None:
            break
    if found is not None:
        i, t, ctx = found
        # walk back to the entry that fed that request
        for j in range(i - 1, max(-1, i - 400), -1):
            raw = lines[j]
            if b'"user"' not in raw:
                continue
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if d.get("type") == "user" and not d.get("isSidechain"):
                tj = _ts(d.get("timestamp"))
                if tj is not None and t is not None and 0 <= t - tj < 600:
                    t = tj
                break
        if t is not None:
            state = {"last": t, "ttl": ttl or TTL_DEFAULT,
                     "limited": bool(limited), "ctx": ctx}
    return state


def _alive(pid):
    return os.path.exists(f"/proc/{pid}")


def sessions_by_pane():
    """{'%28': {...the sessions/<pid>.json record...}} for live Claudes."""
    out = {}
    for f in glob.glob(os.path.join(SESSIONS, "*.json")):
        try:
            with open(f) as fh:
                d = json.load(fh)
            _last_good[f] = d
        except (OSError, ValueError):
            # A busy Claude rewrites this file many times a second, and a
            # read can land mid-write: keep the last whole copy rather than
            # dropping the pane (its countdown vanished for a refresh).
            d = _last_good.get(f)
            if d is None:
                continue
        pane = (d.get("tmux") or "").rpartition(".")[2]
        if not pane.startswith("%") or not _alive(d.get("pid", 0)):
            continue
        old = out.get(pane)
        if old is None or d.get("updatedAt", 0) > old.get("updatedAt", 0):
            out[pane] = d
    return out


def pane_states(now=None):
    """{'%28': {'last', 'ttl', 'limited', 'left', 'status', 'session'}};
    `left` = seconds of warm cache remaining (<= 0: cold)."""
    now = now or time.time()
    out = {}
    for pane, d in sessions_by_pane().items():
        path = transcript_of(d.get("sessionId", ""))
        st = read_state(path) if path else None
        if not st:
            continue
        left = st["last"] + st["ttl"] - now
        out[pane] = {**st, "left": left, "status": d.get("status"),
                     "session": d.get("sessionId"), "pid": d.get("pid")}
    return out


def fmt_left(left):
    """Countdown text: '59m' ... '1m', '<1m'; None when cold."""
    if left <= 0:
        return None
    m = int(left // 60)
    return f"{m}m" if m >= 1 else "<1m"


# ------------------------------------------------- what the session last did
# Used by the keep-warm daemon's orchestration: is a pane finished, cut off, or a
# speedrun worker that printed its SPEEDRUN-DONE / SPEEDRUN-BLOCKED line?

INTERRUPTED = "[Request interrupted by user"
WORKER = re.compile(r"Read (\S+/started/\S+\.md) and do it")
MARKER = re.compile(r"^SPEEDRUN-(DONE|BLOCKED)\b")
_conv = {}              # transcript path -> ((mtime, size), conversation)


def _prompt_text(d):
    """A user entry's typed text, or None for tool results / meta entries."""
    if d.get("isMeta") or d.get("isSidechain"):
        return None
    c = (d.get("message") or {}).get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
            return None
        t = [b.get("text", "") for b in c
             if isinstance(b, dict) and b.get("type") == "text"]
        return "\n".join(t) if t else None
    return None


def conversation(path, skip=()):
    """The session's last real turn, ignoring turns whose prompt is in `skip`
    (the keep-warm daemon's keep-warm ping):
    {'worker': <started/*.md path> or None, 'prompt', 'reply' (last text the
     model wrote in that turn), 'interrupted', 'limited', 'marker' ('DONE' /
     'BLOCKED' / None), 'prompt_at' (epoch), 'last_prompt' (newest prompt
     of any kind) } or None."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size, tuple(skip))
    hit = _conv.get(path)
    if hit and hit[0] == key:
        return hit[1]
    worker = None
    with open(path, "rb") as f:
        head = f.read(1 << 16).splitlines()
        f.seek(max(0, st.st_size - TAIL))
        lines = f.read().splitlines()
    for raw in head:
        if b'"user"' not in raw:
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if d.get("type") == "user":
            t = _prompt_text(d)
            if t is not None:
                m = WORKER.search(t)
                worker = m.group(1) if m else None
                break
    # The tail can start mid-turn (a long one's tool output fills it): an
    # implicit turn with an unknown ("") prompt catches its replies.
    turns = [{"prompt": "", "reply": "", "interrupted": False,
              "limited": False, "prompt_at": None}]
    for raw in lines:
        if b'"user"' not in raw and b'"assistant"' not in raw:
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        typ = d.get("type")
        if d.get("isSidechain") or typ not in ("user", "assistant"):
            continue
        if typ == "user":
            # A compaction's summary is written as a user entry after the
            # last real turn; counted as a turn it hid every finished
            # worker's SPEEDRUN marker (2026-10-19: pings compacted them).
            if d.get("isCompactSummary") or d.get("isVisibleInTranscriptOnly"):
                continue
            t = _prompt_text(d)
            if t is None:
                continue
            if t.startswith(INTERRUPTED):
                if turns:
                    turns[-1]["interrupted"] = True
                continue
            turns.append({"prompt": t, "reply": "", "interrupted": False,
                          "limited": False, "prompt_at": _ts(d.get("timestamp"))})
            continue
        cur = turns[-1]
        if d.get("isApiErrorMessage"):
            cur["limited"] = d.get("error") == "rate_limit"
            continue
        cur["limited"] = False
        for b in (d.get("message") or {}).get("content") or []:
            if isinstance(b, dict) and b.get("type") == "text" and b.get("text"):
                cur["reply"] = b["text"]
    out = None
    real = [t for t in turns if t["prompt"].strip() not in skip]
    if real:
        t = real[-1]
        tail = [l.strip() for l in t["reply"].splitlines() if l.strip()]
        m = MARKER.match(tail[-1].strip("`*_ ")) if tail else None
        out = {**t, "worker": worker, "marker": m.group(1) if m else None,
               "last_prompt": turns[-1]["prompt"]}
    else:
        out = {"prompt": None, "reply": "", "interrupted": False,
               "limited": False, "prompt_at": None, "worker": worker,
               "marker": None, "last_prompt": turns[-1]["prompt"]}
    _conv[path] = (key, out)
    if len(_conv) > 200:
        _conv.pop(next(iter(_conv)))
    return out


# Where the usage readings (and the hooks' small logs) live. CL_STATE_DIR moves
# it; point it at an existing keep-warm daemon's folder to share the readings.
STATE_DIR = os.environ.get("CL_STATE_DIR") or os.path.join(
    os.environ.get("XDG_STATE_HOME", os.path.join(HOME, ".local", "state")),
    "claude-code-tools")
USAGE = os.path.join(STATE_DIR, "usage")


def account():
    """The logged-in account's uuid (~/.claude.json oauthAccount), or None.
    ~1 ms: the file is ~130 KB."""
    try:
        with open(os.path.join(HOME, ".claude.json")) as f:
            return (json.load(f).get("oauthAccount") or {}).get("accountUuid")
    except (OSError, ValueError, AttributeError):
        return None


def usage(now=None):
    """The account's 5-hour window as cl statusline last saw it:
    {'pct', 'resets_at', 'seen' (epoch of that reading), 'week_pct',
    'week_resets_at', 'stale', 'week_stale'} or None.

    Only readings tagged with the account logged in NOW count: after a switch
    the other account's numbers are not this one's (tbd-4: "perhaps it's
    tracking my old account"). Untagged files (before 2026-10-23) count only
    when the account can't be read. A window (5-hour or week) whose resets_at
    has passed reads as 0 % with its `stale` flag set - what the number is
    now is unknown until the next response, so displays say "reset" instead
    of showing it as current."""
    now = now or time.time()
    me = account()
    best = None
    for f in glob.glob(os.path.join(USAGE, "*.json")):
        try:
            with open(f) as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        if d.get("account") != me:
            continue
        if d.get("five_hour") and (best is None or d["changed"] > best["changed"]):
            best = d
    if not best:
        return None
    pct, resets = best["five_hour"]
    week, week_resets = (best.get("seven_day") or [None, None])[:2]
    week_stale = bool(week_resets and week_resets <= now)
    if week_stale:
        week = 0
    week_resets = None if week_stale else week_resets
    if resets and resets <= now:
        return {"pct": 0, "resets_at": None, "seen": best["changed"],
                "week_pct": week, "week_resets_at": week_resets,
                "stale": True, "week_stale": week_stale}
    return {"pct": pct, "resets_at": resets, "seen": best["changed"],
            "week_pct": week, "week_resets_at": week_resets,
            "stale": False, "week_stale": week_stale}


def sd_notify(msg="WATCHDOG=1"):
    """Tell systemd we are alive (the daemons' units set WatchdogSec=). A loop
    that stops calling this - frozen, wedged in a call, or waiting on a clock
    that jumped - is killed and restarted by systemd. No-op outside a unit."""
    import socket
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect(addr)
            s.sendall(msg.encode())
    except OSError:
        pass


# ------------------------------------------------- relay knobs (cl relay set)
# The file is rewritten by `cl relay set`; keep it out of a dotfiles symlink farm.

RELAY_CONF = os.environ.get("CL_RELAY_CONF") or os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
    "cl", "relay.json")
RELAY_DEFAULTS = {"count": "unlimited", "pct": 85, "week_pct": 95}
MORNING = os.environ.get("CL_RELAY_MORNING", "08:00")  # where a "night" relay count ends


def relay_settings():
    """The knobs, defaults filled in: count = 'unlimited' / 'none' / 'night'
    / an int (relays per chain); pct / week_pct = the holds; 'until' = epoch
    a 'night' count ends at."""
    s = dict(RELAY_DEFAULTS)
    try:
        with open(RELAY_CONF) as f:
            s.update(json.load(f))
    except (OSError, ValueError):
        pass  # ok: no file (or a broken one) = the defaults
    return s


def save_relay_settings(s):
    os.makedirs(os.path.dirname(RELAY_CONF), exist_ok=True)
    tmp = RELAY_CONF + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f, indent=1)
        f.write("\n")
    os.replace(tmp, RELAY_CONF)


def relay_summary(s=None, now=None):
    """One line: 'relays: unlimited | hold at 5h 85 % / week 95 %'."""
    s = s or relay_settings()
    c = s["count"]
    if c == "night":
        until = s.get("until") or 0
        c = (f"whole night (until {time.strftime('%a %H:%M', time.localtime(until))})"
             if until > (now or time.time()) else "whole night (ended)")
    elif c == "none":
        c = "none (every handoff waits for you)"
    elif isinstance(c, int):
        c = f"{c} per chain"
    return f"relays: {c} | hold at 5h {s['pct']} % / week {s['week_pct']} %"


# ------------------------------------------------- background tasks
# the keep-warm daemon's "warm until the reply finishes": a turn
# can end while a command it moved to the background still runs; Claude is
# woken again by that task's <task-notification>. Such a session is waiting,
# not finished. A Bash result carrying toolUseResult.backgroundTaskId opens a
# task; a task-notification naming its <task-id> closes it.

_TASK_ID = re.compile(rb"<task-id>([^<]+)</task-id>")
_tasks = {}             # transcript path -> [offset read to, open ids]


def open_tasks(path):
    """Ids of background tasks the session started and has not been told
    the end of. Reads the transcript incrementally."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return set()
    off, ids = _tasks.get(path, [0, set()])
    if size < off:                       # rewritten: start over
        off, ids = 0, set()
    with open(path, "rb") as f:
        f.seek(off)
        data = f.read(size - off)
    end = data.rfind(b"\n") + 1        # only whole lines; the rest next time
    for raw in data[:end].splitlines():
        if b"backgroundTaskId" in raw:
            try:
                r = (json.loads(raw).get("toolUseResult") or {})
            except ValueError:
                continue
            if isinstance(r, dict) and r.get("backgroundTaskId"):
                ids.add(r["backgroundTaskId"])
        if b"task-notification" in raw and ids:
            for m in _TASK_ID.finditer(raw.replace(b"\\u003c", b"<").replace(b"\\u003e", b">")):
                ids.discard(m.group(1).decode(errors="replace"))
    _tasks[path] = [off + end, ids]
    return set(ids)
