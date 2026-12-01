# Design: dynamic few-shot for intent routing

## Data

`data/fewshot/route_examples.v1.jsonl` (110 lines) and `data/fewshot/route_eval.v1.jsonl` (88 lines) share one record shape:

```json
{"id": "ex.correction.03", "kind": "correction",
 "user_text": "不对，其实是我同事先提的方案",
 "context": {"recent_facts": [{"index": 1, "situation": "...", "actual_action": "...", "decision_factors": ["..."], "outcome": "..."}],
             "in_final_review": false, "requested_field": null, "has_presented_target": false},
 "route": {"kind": "correction", "new_event": false, "correction_field": "actual_action",
           "correction_value": "我同事先提的方案", "factual_text": null, "conversation_text": null, "target_index": 1}}
```

- `route` always carries all 7 schema keys.
- A loader validates every record:
  - `ConversationRoute(**route)` and `route.validate_spans(user_text)` must pass;
  - `target_index` must be ≤ `len(context.recent_facts)`.
- Eval IDs use the prefix `ev.`. Examples and eval must be disjoint by ID and by exact `user_text` (a test checks this).
- All text is synthetic. The design emphasises the confusable boundaries:
  - correction / denial / clarification;
  - mixed / event_contribution;
  - assent during final review vs. ordinary conversation;
  - support vs. conversation;
  - finish vs. topic_change.

## Selection: `socionics_agent/interview/route_examples.py`

- `RouteExampleBank.load(path=DEFAULT)` is cached per path and validates the bank.
- `bank.select(user_text, k=FEWSHOT_K)`:
  - Similarity is Jaccard over the tokens of `user_text`: CJK character bigrams plus lowercase ASCII words.
  - At most 3 examples per kind (`MAX_PER_KIND`), so near-duplicates of one kind do not crowd out the contrasting kinds.
  - Ties are broken by `id`. The selection is deterministic.
- `FEWSHOT_K = 6` and `MAX_PER_KIND = 3` are commented module constants. There is no env variable.
- `to_request_examples(selected)` returns `[{"id", "user_text", "context", "route"}]`.

## Router changes (`interview/conversation_provider.py`)

- `ProviderConversationPolicy.__init__(client, *, model, examples=_DEFAULT_BANK)`. The default loads the shipped bank, and `examples=None` means zero-shot. The constructor call in `orchestrator.py:319-322` is unchanged, so production gets few-shot.
- `_call(...)` gains an optional `examples` argument. When it is given, the request gets `"examples": [...]`.
- When examples are present, `route` appends one fixed sentence to the instruction:

  > The examples are labelled references for similar messages with their own context; follow their labelling conventions, but never copy their text into spans or facts.

  With `examples=None`, the request and the instruction are byte-identical to today, so the evaluation's zero-shot arm is the current product.
- After each `route` call, the policy sets `last_example_ids: tuple[str, ...]`, which is empty for zero-shot.

## Trace

- After a successful route, `natural_flow.handle_user_input` reads `coordinator.conversation_policy.last_example_ids` (via `getattr`, default `()`). If the coordinator has an `on_route_examples` callback, it calls it with the IDs.
- The pattern is the same as `on_plan` / `record_plan`:
  - `TurnTrace.record_route_examples(ids)`, reset in `activate()`;
  - `_build_snapshot` emits `internals["route_examples"] = [ids]`;
  - wiring in `web/run_registry.py`;
  - `appendRouteExamplesBlock` in `thinking.js` plus a `strings.js` label.
- `observe("routing", f"fewshot:{len(ids)}")` covers timings and CLI diagnostics.
- **Coordination with T2** (`11-27-input-guardrails`): both tasks add a callback through the same files (`natural_flow.py`, `trace.py`, `run_registry.py`, `thinking.js`, `strings.js`). Implement them one after the other, and follow whichever callback style lands first.

## Evaluation: `scripts/evaluate_route_fewshot.py`

- It builds two `ProviderConversationPolicy` instances on the same client, one with `examples=None` and one with the default bank, and runs `.route(user_text, state)` for every eval case.
- `state` is a minimal duck-typed stub built from the case `context`. It provides `turns=()`, `progress`, `conversation_context`, `confirmed_facts` (so that `recent_active_facts` works) and `status`, following `tests/test_reasoning_effort_config._FakeState`.
- Scoring:
  - kind accuracy, overall and per kind;
  - exact-route accuracy: kind plus spans, `correction_field`/`value` and `target_index`, compared with the expected route after the post-validation the router applies;
  - a confusion matrix;
  - mean latency;
  - a count of invalid outputs, which are scored as wrong and recorded by error type.
- Options: `--fake` runs offline with a scripted client for tests. `--limit N` and `--out DIR` default to `docs/results/`.
- Outputs: `route-fewshot.v1.json` and `route-fewshot.v1.md`. They hold aggregates plus misclassified case IDs only, never case text.
- Live runs need the owner's approval. **Known blocker**: on aispot the route instruction is rejected by the relay's content filter (`11-27-ca6123-course-adaptation/prd.md`). The live evaluation needs a relay that accepts it.

## Testing

- `tests/test_route_examples.py`:
  - the bank and the eval set load and validate;
  - they are disjoint;
  - selection is deterministic and respects the per-kind cap;
  - an empty-token query still returns k examples, by ID order.
- `tests/test_conversation_provider.py` (extended):
  - a few-shot request contains exactly k examples and the extra instruction sentence;
  - `examples=None` reproduces today's request exactly;
  - `last_example_ids` is set.
- A trace test: `internals["route_examples"]` holds the IDs.
- An evaluation-script test with `--fake` produces both outputs and contains no case text.
