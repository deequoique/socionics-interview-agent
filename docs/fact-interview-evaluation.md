# Fact-Interview Evaluation

`interview_evaluation.py` is a network-free evaluator for completed
fact-gated interview records. It reports three independent dimensions and
does not invoke `facts.py`, `inference.py`, a provider, or the interview
runtime.

## Running It

Evaluate a JSON document:

```bash
python3 scripts/evaluate_fact_interview.py \
  --input path/to/fact-interview-evaluation.json \
  --output /tmp/fact-interview-evaluation.result.json
```

Use the small built-in smoke fixture when no model or private interview data
is available:

```bash
python3 scripts/evaluate_fact_interview.py \
  --fixture synthetic \
  --output /tmp/fact-interview-synthetic.result.json
```

The command prints the report as JSON and writes the same report to the output
path. If `--output` is omitted, a temporary JSON path is created. Writes use
an fsync-plus-`os.replace` staging pattern. The fixture is intentionally small
and is not a 24-question confirmation dataset.

Conversation runtime regressions are separate from this record evaluator:

```bash
python3 -m unittest tests.test_conversation_first_interview tests.test_conversation_provider tests.test_mixed_interview tests.test_interview_review_regressions
```

The first suite checks deterministic state transitions; the second injects
structured semantic-provider outputs, including failures and bilingual intents.
Neither measures live model accuracy or naturalness. The built-in evaluation
fixture is static evaluator contract coverage, not a generated interview run.
Mixed-turn tests check separate source spans, atomic replies, and bounded
contextual follow-ups. Review regressions cover malformed partial metadata,
legacy incomplete queues, correction JSON errors, suspended candidates, and
fresh-target correction rollback. Final-review regressions recursively remove
required keys/add unknown keys in provider payloads, and reject provider-authored
fact questions with unsupported price/return premises. Fact-eliciting wording is
now constrained by the application, with only whole user-source quote selection
delegated to the provider. Real-provider quality is still unverified;
do not substitute fixture pass rates for independent naturalness evaluation.

## Input Contract

The root value is either an object with a `records` list or a list of records.
Each record has a required `case_id` and may contain these sections:

```json
{
  "schema_version": "fact-interview-evaluation.v1",
  "source": "local-evaluation-export",
  "synthetic": false,
  "claims": {
    "real_model_fact_accuracy": "not_measured"
  },
  "records": [
    {
      "case_id": "case-1",
      "agent_input": {
        "conversation_id": "conversation-1",
        "turns": [{"turn_id": "turn-1", "text": "..."}]
      },
      "available_source_turn_ids": ["turn-1"],
      "gold_facts": [],
      "predicted_facts": [],
      "inference": {},
      "expression": {}
    }
  ]
}
```

`gold_facts` is evaluator-only. It must be a sibling of `agent_input`, never a
field inside it. `agent_visible_projection(record)` returns a deep copy of
only `agent_input` and rejects evaluator-only keys. A caller that runs a
system under test must pass that projection to the system before joining its
output with `gold_facts`.

Fact entries use a stable `fact_id`, a `fields` object, and optional
`source_turn_ids` and `verification_status`:

```json
{
  "fact_id": "fact-1",
  "fields": {
    "situation": "A deadline moved.",
    "actual_action": "I renegotiated scope.",
    "decision_factors": ["feasibility"],
    "outcome": "The project shipped later."
  },
  "source_turn_ids": ["turn-1"],
  "verification_status": "user_confirmed"
}
```

The evaluator accepts the same four fact fields as the first comparison
surface: `situation`, `actual_action`, `decision_factors`, and `outcome`.
Missing or `null` field values are not eligible fields. Strings are trimmed;
`decision_factors` are compared as ordered lists of trimmed strings. Other
wrong data types fail closed with `EvaluationInputError`.

## Fact Accuracy

Fact accuracy uses one comparison unit for each
`(case_id, fact_id, field)` tuple. Fact IDs pair gold and predicted facts;
there is no fuzzy semantic matching. The report retains numerator and
denominator for every rate:

```text
precision = matched predicted fields / predicted fields
recall    = matched gold fields / gold fields
```

Zero denominators produce `rate: null`, never a fabricated zero or one.

The report also includes:

- `false_confirmations`: predicted fields that did not exactly match gold;
- `omissions`: gold fields without an exact predicted match;
- `missing_facts`: gold fact IDs absent from the prediction;
- `extra_predicted_facts`: predicted fact IDs absent from gold;
- `source_citation_validity`: valid predicted source-turn references divided
  by all cited references. It is unavailable when a record does not provide a
  source inventory;
- `unconfirmed_facts_in_inference`: occurrences of fact IDs used by inference
  whose prediction is not explicitly `user_confirmed` or `user_corrected`,
  divided by all inference fact references.

The source metric checks citation legality against
`available_source_turn_ids` (or the documented aliases), not against the
gold fact label. This keeps provenance and fact content as separate checks.

## Inference Stability

Each inference record should provide:

```json
{
  "confirmed_fact_versions": {"fact-1": 1},
  "rules": {"version": "rules.v1", "digest": "sha-or-stable-digest"},
  "ranking": ["EII", "LII", "IEE"],
  "variant": {"expression": "gentle", "emotion": "calm"}
}
```

Stability groups are keyed by:

```text
(case_id, sorted confirmed_fact_versions, rules version + rules digest)
```

The evaluator compares full ranking tuples pairwise only when the two records
have different expression/emotion variants. Different confirmed facts or
different rules identities are not stability comparisons. Singleton groups,
same-variant pairs, missing identity, and missing rankings are reported as
ineligible rather than counted as stable.

Fact corrections are a separate audit. A correction supplies `fact_id`,
`from_revision`, `to_revision`, and before/after snapshots. The after snapshot
must point to the old snapshot with `recomputed_from_snapshot_id` for the
recomputation check. The evaluator separately compares:

- recomputation after correction;
- whether the old revision was replaced by the new revision;
- whether `evidence_snapshot_version` changed;
- whether the ranking changed;
- whether an explicit `expected_change` marker was met.

Allowed expectation markers are `ranking_change`, `ranking_unchanged`, and
`evidence_refresh_only`. An unchanged ranking without an explicit marker is
not counted as correct. `ranking_unchanged` can be valid when the corrected
fact is re-used at the new revision and the evidence snapshot is refreshed;
the expected-change result is still separate from the recomputation and
version checks.

## Expression Naturalness and Contracts

Naturalness is deliberately not inferred from unit-test or contract pass
rates. A rating is eligible only when it has a numeric score on the declared
scale and one of these sources:

- `rater_type: "human"` plus a non-empty `source` or `rater_id`;
- `rater_type: "independent_judge"` plus a non-empty source and
  `independence_declared: true`.

Without eligible ratings the nested naturalness result is:

```json
{
  "status": "unavailable",
  "score": null,
  "eligible_count": 0
}
```

The expression result separately reports objective contracts, one record per
eligible assertion:

- `intent_preserved` can be an explicit boolean or a comparison of expected
  and observed intent IDs;
- `personality_labels_disabled` can be an explicit boolean, an empty
  `personality_labels` list, or the inverse of
  `contains_personality_labels`;
- `pressure_reduced` can be an explicit boolean or is derived only from
  numeric `pressure_after < pressure_before`.

Each contract has its own numerator, denominator, rate, and eligible count.
Missing contract evidence produces a null rate.

## Provenance and Claims

The report always identifies `dataset_kind`, `synthetic`, record count, and
that labels were isolated from agent input. Synthetic output is for fixture
and evaluator-contract correctness only. By default the report says:

```text
real_model_fact_accuracy: not_measured
full_24q_confirmation_data: not_claimed
```

Those fields prevent a synthetic smoke result, a passing evaluator test, or a
partial record set from being presented as real-model accuracy or full
questionnaire evidence. A non-synthetic claim can be marked as measured only
by an input producer that explicitly declares
`claims.real_model_fact_accuracy: "measured"`; the evaluator still reports
only the records supplied to it.
