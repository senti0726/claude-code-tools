---
name: handoff
description: Write a handoff file so a fresh session can continue this work. Use when the user says "handoff", "write a handoff", "wrap up for the next session", when context passes ~150k tokens, or before switching to unrelated work.
argument-hint: "What the next session will focus on (optional)"
---

Write a handoff that lets a **fresh session with no memory of this one** pick
up the work. The next session reads this file first, so it must stand alone.

## Where

- Inside a project (a git repo, or a `docs/<area>` folder in one):
  `<project>/handoff/HANDOFF-YYYY-MM-DD-<slug>.md`. Create `handoff/` if it
  doesn't exist. If the project has `handoff/README.md`, follow its format.
- Otherwise: `~/handoffs/handoff-YYYY-MM-DD-<slug>.md`.

Never `/tmp`: the user may resume days later, after a reboot.

## What goes in it

Keep it under ~80 lines. Point to files instead of copying them: SPEC,
PROGRESS, TASKS, DECISIONS, commits and diffs are referenced by path or hash,
never restated.

```markdown
# Handoff — <topic> (YYYY-MM-DD)
ttl: 5m

## Goal
One or two sentences: what "done" looks like.

## State
What is finished and verified (and how it was verified). What is half-done,
with the exact file/branch/commit.

## Next step
The single next action, concrete enough to start on immediately.

## Dead ends
What was tried and ruled out, and why. Prevents the next session repeating it.

## Read first
Paths, in order. Include the project's CLAUDE.md/AGENTS.md reading list.

## Owner questions
Anything waiting on the user (taste, credentials, a decision). Empty is fine.

## Suggested skills
Skills the next session should load.
```

The `ttl:` line (within the first 10 lines) sets the successor's prompt-cache
lifetime; `cl relay` passes it on. Write `ttl: 1h` when the next session will
sit idle more than 5 minutes at least twice with nothing to check on (waiting
for the user, a render it can't poll), otherwise `ttl: 5m`. Why: a 5m
lapse rewrites the whole context; the 1h premium is cheaper than two lapses.

If the user passed an argument, tailor the doc to that focus and leave out
what is irrelevant to it.

## Then

1. Record any decision made in this session where the project keeps them
   (a DECISIONS.md, an ADR folder) first, so the handoff can point at it.
2. No secrets, tokens or passwords in the file.
3. Commit the handoff if it lives in a repo, then start the successor from
   the folder it should work in:
   - `cl relay <path>`: opens the next session on it now, named
     `<this name>-02`, without stealing focus. Don't ask first.
   - `cl relay --blocked "<what you need from the user>" <path>` when the
     **next step** can't start without them (a taste call, a physical test, a
     credential). It starts nothing and sends a notification. Owner
     questions that don't block the next step aren't a reason to block.
4. Report `cl relay`'s result line. Exit 2 means it held back (blocked, the
   5-hour or weekly usage at its `cl relay set` knob, or a stall: no project commit
   since the previous relay, so commit the session's results before relaying):
   give the user the paste-ready prompt it printed. Exit 3 means the pane opened but no prompt
   was seen: say so and name the pane.
