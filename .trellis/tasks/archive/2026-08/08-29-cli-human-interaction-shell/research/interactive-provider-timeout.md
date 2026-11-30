# Interactive provider timeout diagnosis

## Observed failure

The interactive checkpoint `run_c301141765567c255527` reached `q14`, committed the live answer, and entered `pending_decision`. The first analysis request waited about 120 seconds and failed with `provider_request_error`; the immediate retry also failed. The runtime then used the generic `data_error` stop reason, which made a provider timeout look like respondent-data corruption.

## Decision

- Keep the checkpoint ledger monotonic and report the provider failure code and latency at the CLI boundary.
- On process restart, ask the respondent to re-enter only the current answer so `LiveAnswerSource` can restore answer visibility; do not create another answer transaction.
- Use the Responses API SSE contract with `stream=True`. Render lifecycle and function-call generation activity, but not argument deltas or private reasoning text.
- Interactive CLI explicitly defaults to `low` reasoning effort instead of inheriting the repository `.env` value (`max` during the incident).
- Keep each turn decision compact and show rejected tool name, validation code, and remaining repair count immediately in the CLI.

## Repair-loop diagnosis

After provider recovery, the q14 analysis made three `submit_turn_decision` calls. They took roughly 145, 79, and 88 seconds and were all rejected with `conflicting_evidence_use`; the model had reused one observation as both support and counterevidence for the same candidate. The third rejection exhausted the policy's repair budget. This was a validation-repair loop, not repeated next-question selection.

A later repair exposed `duplicate_scoring_answer` even though the durable score history and candidate scores were empty. The scoring validator had incorrectly rejected multiple distinct observations from the same answer inside one atomic candidate update. The apply path already deduplicated answer IDs and produced one score application. The validator now permits that atomic case while the existing consumed-answer check continues to reject scoring the same candidate/answer pair in a later call.

The following repair window failed three times on `invalid_source_span`. The model used ellipses to abbreviate several verbatim fragments, or omitted a quote for a non-ambiguous observation. The executor now accepts an abbreviated quote only when every ellipsis-separated segment occurs exactly and in order, then persists the true contiguous source span. It still rejects paraphrases or any missing segment.

## Official source

- OpenAI, “Streaming API responses”: https://developers.openai.com/api/docs/guides/streaming-responses
