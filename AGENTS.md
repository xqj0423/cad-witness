# CAD Witness — agent notes

## Project memory (`brain/`)

- Before starting work, read `brain/index.md` and open only the notes
  relevant to the task. Do not load the whole vault by default.
- `brain/` is committed, public project memory: one topic per file,
  short notes, index updated whenever a note is added or removed.
- Public-safe only. Never write secrets, credentials, personal data,
  local machine paths, or anything from the nonpublic scoring artifacts
  that `.gitignore` excludes. Do not traverse or stage those artifacts.
- At wrap-up, or after a mistake or a human correction, use the
  `reflect` skill (`.agents/skills/reflect/`) to decide what is worth
  remembering. Ordinary brain notes may be written directly; changes to
  principles, goals, this file, or any skill need explicit human
  approval first — propose the change instead of applying it.
- Prefer encoding a lesson structurally (test, lint rule, schema check)
  over writing a note about it. A note is for what code cannot enforce.

## Standing rules

- Claims are bounded by measured evidence. A `PASS` covers only the
  specified local geometry checks and tolerances — never overall design
  correctness, strength, manufacturability, or GD&T compliance.
- Unsupported input gets an explicit refusal, never a guessed verdict.
- Push, PR, merge, tag, GitHub Release, PyPI publish, and Marketplace
  changes need explicit human approval in the current task. Prepare
  everything and present the evidence; stop before the external step.
- Use the smallest model and fewest subagents that can do the task
  reliably. No agent swarms for routine work.
