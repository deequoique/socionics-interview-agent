<!-- TRELLIS:START -->
# Trellis Instructions

These instructions are for AI assistants working in this project.

This project is managed by Trellis. The working knowledge you need lives under `.trellis/`:

- `.trellis/workflow.md` — development phases, when to create tasks, skill routing
- `.trellis/spec/` — package- and layer-scoped coding guidelines (read before writing code in a given layer)
- `.trellis/workspace/` — per-developer journals and session traces
- `.trellis/tasks/` — active and archived tasks (PRDs, research, jsonl context)

If a Trellis command is available on your platform (e.g. `/trellis:finish-work`, `/trellis:continue`), prefer it over manual steps. Not every platform exposes every command.

If you're using Codex or another agent-capable tool, additional project-scoped helpers may live in:
- `.agents/skills/` — reusable Trellis skills
- `.codex/agents/` — optional custom subagents

Managed by Trellis. Edits outside this block are preserved; edits inside may be overwritten by a future `trellis update`.

<!-- TRELLIS:END -->

## Project Coding Standards

### Modularity and Structure

- Design code around clear responsibilities and stable module boundaries.
- Keep business logic, I/O, configuration, presentation, and test helpers
  separated when they have different reasons to change.
- Prefer small, cohesive modules and functions. Do not create long source
  files when the logic can be split without making the design harder to
  understand.
- A long file is acceptable only when the logic is genuinely difficult to
  decouple or splitting it would make the module boundaries less clear. In
  that case, keep related code ordered and document the reason briefly.
- Before adding new code, search for existing utilities, contracts, and
  patterns. Reuse or extend them instead of duplicating behavior.
- Keep dependencies flowing in one direction where practical; avoid circular
  imports and modules that reach across unrelated layers.

### Readability and Comments

- Prefer explicit names, straightforward control flow, and locally obvious
  behavior over clever or overly compressed code.
- Keep files and directories organized consistently with the existing project
  structure. Put code near the layer and domain that own it.
- Add comments for non-obvious decisions, invariants, external constraints,
  compatibility workarounds, and complex algorithms.
- Do not add comments that merely restate the code. Keep comments concise and
  update them when the implementation changes.

### Change Quality

- Keep changes focused; avoid unrelated refactors and metadata churn.
- Validate module boundaries, error paths, and edge cases when changing shared
  code or cross-layer contracts.
- Add or update focused tests for behavior that is introduced, changed, or
  likely to regress.
