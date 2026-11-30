# Design: Bayesian shadow posterior

## 1. Model

Types T ∈ 16. For observation e = (element, attitude, dimension_marker, source_kind, confidence):
- position p = `model_a.position_of(T, element)`; block(p) ∈ {ego (1,2), super_ego (3,4), super_id (5,6),
  id (7,8)}; level(p) ∈ {4D (1,8), 3D (2,7), 2D (3,6), 1D (4,5)} from `position_dimensions`.
- likelihood L(e|T) = P(attitude | block(p)) × P(dimension_marker | level(p)), each from a Dirichlet-mean
  row of `bayes-confusion.v0.1.json`; `unclear` / `unknown` outcomes carry near-flat rows so uninformative
  observations barely move the posterior.
- weight w(e) = tau × (reflective_weight if source_kind == reflective_probe else 1) × clamp(confidence, 0.3, 1).
- log posterior(T) = log π(T) + Σ w(e) log L(e|T) + Σ substitution_weight × log H(hint|T) where
  H(hint|T) = `hint_given_block[block(position_of(T, hint.element))]` (row favouring super_ego/super_id).
- Normalise; entropy in bits; margin = p1 − p2; per-observation log-likelihood vector kept for auditing
  (rounded, no text).

Theory prior rows (pseudo-counts, documented in the JSON `rationale` fields):
| block | acted_with | sought_from_others | avoided | silent_competent | unclear |
|---|---|---|---|---|---|
| ego | 12 | 2 | 1 | 3 | 4 |
| super_ego | 3 | 3 | 8 | 2 | 4 |
| super_id | 2 | 10 | 3 | 1 | 4 |
| id | 5 | 1 | 2 | 9 | 4 |

| level | precedent_only | cites_norms | situational_adaptation | temporal_framing | unknown |
|---|---|---|---|---|---|
| 1D | 8 | 2 | 1 | 1 | 6 |
| 2D | 3 | 8 | 2 | 1 | 6 |
| 3D | 2 | 3 | 8 | 3 | 6 |
| 4D | 1 | 2 | 4 | 8 | 6 |

## 2. Modules
- `socionics_agent/interview/bayes.py`: `ConfusionModel.load(path)`, `posterior(...)`, `Posterior`
  dataclass (`to_dict`, rounding), `BayesParams`. Pure; imports `model_a`, `theory_vocab` only.
- `socionics_agent/interview/observations.py`: `SubstitutionHint` dataclass; state field
  `substitution_hints`; detection in the coordinator where "probe answered" is evaluated: a probe for X marked
  answered-by-event or timed out (next accepted event arrives) with no observation on X → hint.
- `models.py`: `shadow_posterior`, `shadow_posterior_history` (≤20), `substitution_hints`, `reference_type`
  (validated ∈ 16 or None); checkpoint round-trip; safe dict additions.
- `orchestrator.py`: `_recompute_shadow(state)` called at the end of `_drain_observation_runner` (and on
  hint recording) inside the same transaction; `set_reference_type`; calibration export on `completed`
  (`data/calibration/`, `.gitignore` entry).
- `natural_flow.py`: `:label <TYPE>` command (owner tool; reply is a neutral acknowledgement without the code).
- `cli.py`: `--reference-type`, `--reveal-type` prints judge and shadow side by side.
- `convergence.build_final_report`: `shadow_posterior`, `judge_vs_shadow`.
- `scripts/bayes_calibrate.py`: aggregates calibration files → observed counts per row given `reference_type`
  → proposed Dirichlet posterior rows; prints JSON, never writes the frozen file.
- `interview_evaluation.py` + harness: shadow metrics.

## 3. Shadow guarantee
`sufficiency.gate`, `convergence.decide/select_probe`, `_plan_and_render` do not import `bayes` (test asserts
import graph); AC2 checks planner outputs are byte-identical with `shadow_enabled=False`.



## 5. Compatibility / rollback
All state fields additive with defaults; old checkpoints load. Shadow layer can be disabled by
`SOCIONICS_SHADOW_POSTERIOR=0` (skips recompute; fields stay empty). Rollback = revert commit; calibration
files are local data.
