# Implementation Plan

- [x] Add session serialization helpers with atomic writes and validation.
- [x] Add `interactive` parser options for question bank, session path, respondent id, resume, and JSON output.
- [x] Implement prompt loop with pause/quit/back handling and safe error messages.
- [x] Reuse `ToolLoop`, `LiveAnswerSource`, single-turn policy, and OpenAI/fake tool adapters for one-answer/one-analysis execution.
- [x] Add unit tests for completion, pause/resume, malformed input, and JSON/text stream separation.
- [x] Run the full test suite and CLI smoke commands.
- [x] Stream safe OpenAI Responses lifecycle progress and surface provider failure codes/latency in the CLI.
- [x] Rehydrate the current answer on resume after a provider failure without resetting the workflow ledger.
- [x] Gate multiline drafts behind a standalone `:submit`, with `:clear`, pause, and quit commands.
- [x] Save pre-answer rollback points and implement `:back` using a fresh live source/loop.
- [x] Add regressions for buffered multiline input, draft clearing, unsubmitted pause, and previous-answer editing.
- [x] Remove model-authored score/direction fields from the single-turn tool schema and derive both in runtime scoring rules.
- [x] Bump the single-turn protocol/policy identity and test positive, negative, and forbidden model-authored scoring paths.
- [x] Forward Responses argument deltas to the CLI and render redacted structured decisions incrementally.
- [x] Remove model candidate updates from the single-turn schema, auto-apply observations by scope, and raise the repair budget to four retries.
