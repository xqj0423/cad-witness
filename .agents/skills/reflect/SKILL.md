---
name: reflect
description: >-
  Review the session and persist durable project learnings to brain/.
  Use at wrap-up, after a mistake or human correction, or when the user
  says "reflect" or "remember this". Project-local skill for CAD Witness.
---

# Reflect

Decide what from this session a future session must not have to
relearn, and store only that. Most sessions produce nothing worth
keeping; saying so is a valid outcome.

## Process

1. Read `brain/index.md` and any notes the session touched, so new
   learnings merge into existing notes instead of duplicating them.
2. Scan the session for: mistakes and human corrections, decisions and
   their rationale, codebase gotchas, tool or platform quirks, and
   repeated manual steps. Skip anything trivial, one-off, or already
   captured.
3. Route each surviving learning:
   - **Structural first.** If a test, lint rule, schema check, or CI
     gate can enforce it, propose or add that instead of a note.
   - **Brain note.** Codebase knowledge and gotchas go to `brain/`,
     one topic per file, under ~50 lines, bullets over prose. Update
     `brain/index.md` when files are added or removed.
   - **Principles, goals, AGENTS.md, skills.** Never edit these
     directly from reflection. Present the proposed change and wait
     for explicit human approval.
   - **Backlog.** Follow-up work is reported to the human, not filed
     or started silently.
4. Deleting or rewriting an existing note also needs human approval;
   propose it with the reason.

## Guardrails

- `brain/` is committed and public. No secrets, credentials, personal
  data, local machine paths, or content from the nonpublic scoring
  artifacts excluded by `.gitignore`. Do not read those artifacts to
  write a note.
- Record evidence, not impressions: what was measured, what failed,
  what fixed it, with dates for time-sensitive facts.
- Work alone by default. Do not spawn subagents to reflect.
- Reflection never commits, pushes, or publishes. It leaves file
  changes in the working tree for the human to review.

## Summary

Report briefly:

- Brain: notes created or updated, one line each (or "nothing kept").
- Structural: tests/rules added or proposed.
- Needs approval: principle/goal/skill changes proposed, not applied.
- Backlog: follow-ups for the human to decide on.
