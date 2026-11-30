# Design: 24Q theory metadata registry

## Boundary

`core_24q.v1.json` remains the frozen question bank. The registry is a versioned sidecar and must not change question text, question order, checkpoint identity, candidate scoring, convergence, or stop conditions.

The registry describes what a question makes observable and what it does not justify. It is not a type lookup table and contains no candidate scope, effects, scores, dimensions, or type labels.

## Registry contract

Top-level fields:

- `registry_id`, `version`, `status`, `purpose`
- `question_bank_version` and `question_bank_sha256`
- `parameter_definitions`: EX / NR / ST / TM with the confirmed strict interpretation
- `questions`: exactly one entry for each q01–q24

Each question entry contains:

- `question_id`
- `primary_elements`: topic-level information domain only
- `element_content`: what the question naturally discusses
- `explicit_demands`: parameters directly requested by wording; may be empty
- `natural_observation_opportunities`: element-internal material that may appear without proving a dimension
- `not_explicitly_demanded`: parameters whose absence is uninterpretable, not negative evidence
- `confounds`: common reasons an answer can be overread
- `observation_note`: short human-readable handling rule

The registry deliberately distinguishes `explicit_demands` from `natural_observation_opportunities`. Element-internal space, time, relationship, change, structure, or standards content must not be promoted to dimensional evidence.

## Versioning

The registry version is independent of the frozen question-bank version. The initial registry is `core_24q.theory-metadata.v1` for `core_24q.v1`. A registry change requires a new registry version and a digest update in any future runtime consumer; it does not silently reinterpret old checkpoints.

## Runtime use (shadow mode)

The current consumer is the opt-in `record_information_observations` shadow
tool. It exposes the current question's metadata, validates answer-grounded
element/parameter observations, and writes an independent ledger. It may return
an `observation_gap` and a routing-only next-question suggestion. It must never
write registry fields into a type-evidence transaction. A gap means “current
material cannot support the next structural check”, not “the respondent lacks a
parameter”.
