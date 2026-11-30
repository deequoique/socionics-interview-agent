# Dynamic few-shot for intent routing

Child of `11-27-ca6123-course-adaptation`. Owner decisions D3 and D6 apply.

## Goal

Add in-context learning to the intent router (`interview/conversation_provider.py`, `route`). Each turn, the router picks the most similar labelled examples from a synthetic example bank and puts them into its request. A comparison script measures routing accuracy with and without the examples. This covers the course's Learn stage.

## Requirements

- R1 `data/fewshot/route_examples.v1.jsonl`: 10 synthetic examples for each of the 11 route kinds. Each example has `id`, `kind`, `text`, the minimal context the kind depends on (recent facts, whether the run is in final review, a pending draft field) and, where relevant, the expected spans, target index or correction field.
- R2 `data/fewshot/route_eval.v1.jsonl`: 8 cases per kind, in the same format and disjoint from the examples (a test checks this).
- R3 Neither file contains real participant text.
- R4 Selection: rank the examples by character-bigram similarity to the user text and take the top k (k = 6, a code constant), with a deterministic tie-break. The selected examples go into the route request as a clearly labelled examples section. There is no env variable and no on/off switch.
- R5 The selected example IDs are written to the turn trace.
- R6 `scripts/evaluate_route_fewshot.py` builds a zero-shot router and a few-shot router in-process and runs both on the eval set (live, owner approval). It reports overall accuracy, per-kind accuracy, a confusion matrix, mean latency and the number of calls. Aggregates are committed under `docs/results/`.

## Acceptance criteria

- [ ] Unit tests: the selection is deterministic, examples and eval are disjoint, and the request contains exactly k examples.
- [ ] An offline run of the script with a fake router produces the output format.
- [ ] The existing routing tests stay green.

## Out of scope

Few-shot for other stages; learning from a user's own corrections across runs (every run stays a cold start).
