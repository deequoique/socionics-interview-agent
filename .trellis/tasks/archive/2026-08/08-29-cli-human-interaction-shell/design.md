# Technical Design

## Boundary

Add a thin `interactive` subcommand to `socionics_agent.cli`. It owns terminal input/output while `ToolLoop`, `LiveAnswerSource`, single-turn policy, and the selected tool-calling adapter remain authoritative for question selection, execution, scoring, and checkpointing.

## Flow

1. Load the approved or user-supplied question bank and select OpenAI or deterministic fake adapter.
2. Create or resume an `AtomicCheckpointStore` run with the single-turn assessment policy.
3. Let the model select exactly one question, then pause the loop for live input.
4. Accumulate a multiline draft until a standalone `:submit`; ordinary lines never submit. Save the current awaiting-answer checkpoint as a rollback point, submit exactly one answer, resume the model for analysis and next-question selection, and only then display the next question.
5. On completion, render either text or JSON and optionally write a safe result artifact.

At a later question, `:back` restores the most recent awaiting-answer rollback
point. The current post-analysis checkpoint is moved into a local history
record, and a fresh `LiveAnswerSource`/`ToolLoop` resumes from the restored
state so in-memory answer visibility cannot leak across the rollback.

Single-turn decisions use system-owned scoring and candidate updates. The model
does not submit `candidate_changes`. The executor applies each non-ambiguous
observation to every candidate in its `candidate_scope`, routes `supports` and
`contradicts` into the corresponding ledger links, and asks
`EvidenceScoringRules` for the score. Weak/moderate
single-direction evidence yields magnitude 1, strong evidence yields 2, and a
mixed-direction set yields 0. Multiple observations from the same answer use
the maximum strength rather than accumulating. This contract has a new protocol
and policy version; old checkpoints fail identity validation rather than being
migrated silently.

Each answered turn permits four semantic repair retries after the initial
submission.

The OpenAI adapter forwards `response.function_call_arguments.delta` text to
the CLI progress callback. The CLI incrementally tokenizes JSON strings before
printing them, replacing the value of `source_quote` even when its key or value
is split across SSE events. This preview is user-visible model output, not
chain-of-thought; the final parsed tool call still follows the normal strict
validation and transaction path.

Checkpoint files are JSON, written atomically, and contain no model credentials. Interrupted input preserves committed workflow state; a resumed run never asks analyzed question IDs again unless the user explicitly invokes `:back`. Normal progression remains monotonic; local rollback is an explicit replacement of the latest checkpoint and preserves the discarded branch under `history/<run_id>/`.

## Exit Contract

`0` completed, `2` paused or user quit, `3` invalid input/arguments, `4` runtime or persistence failure. JSON mode writes one JSON document to stdout; prompts and diagnostics go to stderr.
