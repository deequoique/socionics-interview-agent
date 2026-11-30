# Element-evidence ledger and deferred type judgement (parent)

## Goal

Replace "the theory provider re-ranks 16 types after every accepted event" with an evidence pipeline:
each accepted event yields element-level observations (element, attitude, dimension marker, evidence span);
a deterministic sufficiency gate decides when a type judgement is worth running; the judge runs off the
turn path and may return "undecided between X and Y"; close candidates are separated with probe questions
drawn from a unified bank (24Q + Augusta SCS + contrast probes), paraphrased by the expression layer.

User value: fewer wasted provider calls, faster turns, conclusions that are auditable at the element level,
and honest uncertainty instead of a forced top-1.

## Background and evidence

- Research: `research/element-evidence-typing/repo-inventory.md` (what exists, with anchors),
  `external-methods.md` (dimensionality/attitude markers, confusable relations, CAT/MSPRT stopping, LLM
  interview patterns, latency), `proposal-draft.md` (three-stage shape),
  `discriminator-bank-format.md` (bank format and preparation pipeline).
- Key repository facts: no code computes types from elements; type→function mapping is `not_frozen`
  (`data/rules/model-a-structure.v0.1.json:16-19`); legacy `InformationObservation`
  (`socionics_agent/schemas.py:463-557`) already has element + parameter + evidence span but is keyed to
  question ids and unused by the interview path; inference runs synchronously on every fact change
  (`socionics_agent/interview/orchestrator.py`, `needs_inference`); the engine digest cache is defeated by a
  fresh `InferenceEngine()` per call; `coverage`/`stability`/`stop_conditions` are provider-supplied and
  unconsumed.
- Source banks named by the owner: `data/question-banks/core_24q.v1.json` (+ theory metadata sidecar,
  Chinese, 24 element probes with EX/NR/ST/TM demands) and the Augusta Project SCS questionnaire
  (https://augustaproject.wordpress.com/questionnaire/): 40 open-ended English questions, 8 sections × 5,
  one section per element, SSS-derived, no licence stated.
- Depends on task `09-19-natural-interview-flow` (paused, uncommitted working tree): expression layer
  (`ExpressionIntent`/`compose`), present-and-continue acceptance, finish/final review. This tree builds on
  that working tree; commit ordering is decided at the parent's integration step.

## Decisions taken (owner, 2026-09-19)

- D1 Freeze the standard 16 Model A function stacks as a runtime dependency (`model-a-structure` v0.2).
- D2 Sufficiency: deterministic coverage gate first; Bayesian tempered posterior deferred to a later task.
- D3 `undecided_between` is a legitimate final outcome.
- D4 Probe bank keyed by element and position/attitude contrast, not by type pair; 24Q and Augusta items
  join the same bank as element probes.
- D5 The judge runs off the turn path; a one-turn lag between acceptance and judgement is accepted.
- D6 Structure: this parent plus five child tasks (below).

## Task map

| Child | Deliverable | Depends on |
|---|---|---|
| `09-19-model-a-registry-v2` | frozen 16 stacks registry + loader | – |
| `09-19-element-observation-ledger` | extraction returns element observations; ledger keyed by `confirmation_id`; aggregation; coverage gate | registry-v2 (for strong/weak lookup) |
| `09-19-probe-bank` | unified probe bank format, 24Q + Augusta ingestion, contrast probes, loader, coverage report | – |
| `09-19-deferred-judge-planner` | judge contract v2, background execution, convergence rule, probe planner, undecided outcome, final report | registry-v2, ledger, probe-bank |
| `09-19-typing-evaluation` | element-level and convergence metrics, scripted harness | judge-planner |

Recommended order: registry-v2 → ledger ∥ probe-bank → judge-planner → evaluation.

## Cross-child requirements

- X1 The `EventFact` ledger and its acceptance rules are unchanged; element observations live in a separate
  ledger and never alter fact content, acceptance, or withdrawal. Withdrawing or superseding a fact
  withdraws its observations.
- X2 No user-visible text ever contains type codes, element names, or function names; probes are
  paraphrased by the existing `compose` path and validated by `validate_expression`.
- X3 Every judge claim cites observation ids (and through them `confirmation_id`s); a judgement with no
  citations is rejected and treated as a failed inference (silent to the user, as today).
- X4 A typical event turn makes no theory call: route + extract(+observations) + compose only. The judge
  is invoked only when the gate opens or a contrast probe was answered, and never blocks the reply.
- X5 Legacy paths (24Q tool loop, `interactive`, `graph-interactive`) keep reading `model-a-structure.v0.1`
  and are untouched.

## Cross-child acceptance criteria

- [ ] PA1 Scripted run (deterministic fixtures) with 6 events: no judge call before the gate opens; the gate
      opens at the first turn satisfying all clauses; exactly one judge call per gate opening / probe answer.
- [ ] PA2 Live run (openai adapter): p50 event-turn latency without a judge call is within 1.2× of the
      current route+extract+compose baseline measured in the same session; no `[状态]` lines.
- [ ] PA3 Final report for a run with insufficient evidence says `undecided_between` (or "insufficient")
      and lists which element contrasts are still uncovered; no top-1 is forced.
- [ ] PA4 All existing suites plus the new child suites pass; `python3 -m compileall -q socionics_agent` passes.
- [ ] PA5 Integration review confirms X1–X5 with file:line evidence.

## Out of scope

- Bayesian posterior / confusion-model calibration (later task, needs ledger data).
- Signs (+/-) of functions; Reinin dichotomy scoring.
- Changing the legacy 24Q runtime.
- Translating the Augusta bank beyond what the probe-bank child specifies.
