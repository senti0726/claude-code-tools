"""What the cl tools know about Claude Code's own files, in three parts:

- read_state(): how warm is a session's prompt cache? (cl cache-gate)
- usage(): the account's 5-hour and weekly usage, as cl statusline recorded it
- relay_settings(): the `cl relay set` knobs

THE CACHE MODEL. Every request to the model reads the whole conversation from
the cache, and a cache hit restarts that entry's timer. So the cache is warm
until <last request> + <TTL>, and the TTL is whatever the requests are writing
at: `ephemeral_1h_input_tokens` vs `ephemeral_5m_input_tokens` in the usage
block of each assistant entry. Claude Code's default is 1 h on a subscription
within its limits, 5 m on an API key (its promptCacheTtl setting docs).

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
"""
import glob
import json
import os
import time
from datetime import datetime

HOME = os.path.expanduser("~")
CONFIG_DIR = os.environ.get("CLAUDE_CONFIG_DIR")
CLAUDE_DIR = CONFIG_DIR or os.path.join(HOME, ".claude")
SESSIONS = os.path.join(CLAUDE_DIR, "sessions")
PROJECTS = os.path.join(CLAUDE_DIR, "projects")
TAIL = 1 << 20          # bytes read from the end of a transcript...
TAIL_MAX = 1 << 25      # ...doubled up to this while it holds no real request
TTL_DEFAULT = 3600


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
        size = os.path.getsize(path)
    except OSError:
        return None
    tail = TAIL
    while True:
        state = _state_in_tail(path, size, tail)
        if state or tail >= size or tail >= TAIL_MAX:
            return state
        tail *= 2


def _entries_backwards(lines, kind):
    """(index, entry) of the main conversation's `kind` entries, newest first."""
    for i in range(len(lines) - 1, -1, -1):
        if b'"%s"' % kind.encode() not in lines[i]:
            continue                    # cheap: most lines are never parsed
        try:
            d = json.loads(lines[i])
        except ValueError:
            continue                    # the first line, cut off by the seek
        if d.get("type") == kind and not d.get("isSidechain"):
            yield i, d


def _state_in_tail(path, size, tail):
    with open(path, "rb") as f:
        f.seek(max(0, size - tail))
        lines = f.read().splitlines()
    limited = None          # stays None until the newest model entry is seen
    ttl = None              # may come from an older request: not all write cache
    found = None            # (line index, timestamp, context) of the last request
    for i, d in _entries_backwards(lines, "assistant"):
        if d.get("isVirtual"):
            continue
        refused = bool(d.get("isApiErrorMessage"))
        if limited is None:
            limited = refused and d.get("error") == "rate_limit"
        if refused:
            continue
        usage = (d.get("message") or {}).get("usage") or {}
        if ttl is None:
            written = usage.get("cache_creation") or {}
            if written.get("ephemeral_1h_input_tokens"):
                ttl = 3600
            elif written.get("ephemeral_5m_input_tokens"):
                ttl = 300
        if found is None and usage:
            ctx = sum(usage.get(k) or 0 for k in (
                "input_tokens", "cache_read_input_tokens",
                "cache_creation_input_tokens"))
            found = (i, _ts(d.get("timestamp")), ctx)
        if found and ttl:
            break
    if not found or found[1] is None:
        return None
    index, answered, ctx = found
    return {"last": _request_time(lines[max(0, index - 400):index], answered),
            "ttl": ttl or TTL_DEFAULT, "limited": limited, "ctx": ctx}


def _request_time(lines, answered):
    """When the request behind an answer went out: the time of the user entry
    that fed it, unless that is missing or implausibly old (10 min)."""
    for _, d in _entries_backwards(lines, "user"):
        fed = _ts(d.get("timestamp"))
        return fed if fed is not None and 0 <= answered - fed < 600 else answered
    return answered


# ------------------------------------------------- account usage
# Where the readings (and cache-gate's log) live.

STATE_DIR = os.environ.get("CL_STATE_DIR") or os.path.join(
    os.environ.get("XDG_STATE_HOME", os.path.join(HOME, ".local", "state")),
    "claude-code-tools")
USAGE = os.path.join(STATE_DIR, "usage")


def account():
    """The logged-in account's uuid (.claude.json oauthAccount), or None."""
    try:
        with open(os.path.join(CONFIG_DIR or HOME, ".claude.json")) as f:
            return (json.load(f).get("oauthAccount") or {}).get("accountUuid")
    except (OSError, ValueError, AttributeError):
        return None


def usage(now=None):
    """The account's 5-hour window as cl statusline last saw it:
    {'pct', 'resets_at', 'seen' (epoch of that reading), 'week_pct',
    'week_resets_at', 'stale', 'week_stale'} or None.

    Only readings tagged with the account logged in NOW count: after a switch
    the other account's numbers are not this one's. A window (5-hour or week)
    whose resets_at has passed reads as 0 % with its `stale` flag set: what the
    number is now is unknown until the next response."""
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
        # [None, ...] = a reading whose percentage was missing: no use to anyone.
        if (d.get("five_hour") or [None])[0] is None:
            continue
        if best is None or d["changed"] > best["changed"]:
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


# ------------------------------------------------- relay knobs (cl relay set)
# `cl relay set` replaces the file, so a symlink there would not survive.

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
