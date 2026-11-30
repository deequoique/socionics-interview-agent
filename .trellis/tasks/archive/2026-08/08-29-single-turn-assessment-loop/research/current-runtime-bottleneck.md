# Current Runtime Bottleneck and Target Delta

## Evidence from the authorized IEE development run

The latest real development run failed after 12/24 answers with a provider HTTP 502. Its durable trace recorded:

- 84 tool calls and 88 checkpoints;
- 32 `inspect_state` calls;
- 14 `get_answer_refs` calls;
- 18 `record_observations` calls;
- 10 `ask_questions` calls;
- 6 `revise_candidates` calls;
- 9 rejected calls, including five `batch_too_large`, two invalid source spans and two duplicate-scoring attempts;
- four analyzed batches and no accepted convergence.

The workflow already injected a detailed state summary before every provider request, so repeated `inspect_state` was redundant. Answer/evidence ID dependencies forced the model to call several tools before it could score one answer. The request also replayed accumulating state/tool results while both the OpenAI SDK and ToolLoop had retry behavior.

This evidence supports changing the unit of work rather than only shortening prompts.

## Target delta

For a run with N answered questions, the new protocol targets:

- one initial question-selection model turn;
- one atomic decision model turn per answer;
- at most one finalization model turn;
- one question and one answer per assessment turn;
- zero normal-path inspect/get/list/fine-grained mutation calls;
- no multi-question batch validation failures;
- a bounded state projection instead of complete tool/checkpoint history;
- one explicit retry owner with per-attempt telemetry.

This does not promise lower latency for the model's actual Socionics reasoning. It removes avoidable orchestration latency and makes the remaining time measurable.

