# Proposal draft: element-evidence ledger → deferred type judgement (for discussion)

Inputs: `repo-inventory.md`, `external-methods.md` (same directory). Status: discussion draft, not a PRD.

## 1. Problem restated

Today the theory provider re-ranks 16 types after every accepted event (`orchestrator.py` `needs_inference`),
synchronously, from raw facts. Element *use* is not position: a trained weak function looks like a strong
one if only frequency is counted (SSS motivation for dimensionality). So a scoring scheme "element seen →
type += 1" is wrong by construction, and per-turn 16-type re-ranking is both slow and unstable.

## 2. Proposed shape (three stages, one ledger)

Stage A — observe (every event, no extra call). Extend fact extraction so that the same provider call also
returns `element_observations[]` for the event, one row per element that is visible:

| field | values | why |
|---|---|---|
| `element` | Ti Te Fi Fe Ni Ne Si Se | which information the person processed |
| `attitude` | `acted_with` / `sought_from_others` / `avoided` / `silent_competent` / `unclear` | separates Ego / Super-Id / Super-Ego / Id blocks (quadra values are read from this) |
| `dimension_marker` | `precedent_only` (1D) / `cites_norms` (2D) / `situational_adaptation` (3D) / `temporal_framing` (4D) / `unknown` | position quality; only when the quality is visible in the text |
| `evidence_span` | verbatim user text | auditability; the legacy `InformationObservation` already has this shape |
| `confidence` | 0–1 | provider self-report, used only for weighting, never as a gate |

Key: `confirmation_id` of the accepted fact; rows are withdrawn/superseded with the fact.

Stage B — aggregate (deterministic, no call). Per element: counts by attitude and by dimension marker,
number of distinct events, list of spans. This "element profile" is the only thing the judge sees besides
the fact summaries. Sufficiency gate (deterministic):
- ≥ N distinct events (start N = 5) across ≥ 3 life domains (work / relationships / health-body / money-things / plans-time; the extractor tags one);
- every element has ≥ 1 observation with a non-`unclear` attitude, OR has been explicitly probed twice;
- for the current top-2 candidates (if any previous judgement), ≥ 1 observation on an element that is strong (pos 1/2/7/8) for one and weak (pos 3/4/5/6) for the other.

Stage C — judge (large model, only when the gate opens or a discriminator answer arrives; off the turn
path). Input: element profile + fact summaries + frozen Model A position table. Output:
`top3` with scores, for each adjacent pair the `distinguishing_element` and `distinguishing_attitude`,
`confidence`, `undecided_between` (nullable). Convergence rule:
- stop when leader identical in the last 2 judgements AND margin(top1, top2) ≥ m AND either no discriminator
  is available for the pair or the last discriminator did not move the margin (PSER analogue);
- hard cap on events → report `undecided_between` honestly;
- type-hopper: leader changed > k times → restart from the single most stable element.

Discriminating questions: no open pairwise bank exists (Talanov: Russian, unlicensed; sociotype: closed).
Key the bank by *contrast*, not by type pair: (element, position-contrast) e.g. `Se: vulnerable(avoid) vs
suggestive(seek)`, `Fe: mobilising(want) vs demonstrative(silent)`. 8 elements × ~4 contrasts ≈ 32 templates
cover all 120 pairs because every confusable relation reduces to 1–2 such contrasts (external §2.1). The
compose layer turns a template into a situated question about a real past event.

## 3. Latency budget

Typical turn: route + extract(+observations) + compose = 3 calls, no theory call. Judge runs in a background
thread when the gate opens; its result is consumed on the next turn (one-turn lag, acceptable because the
next question comes from the discriminator table, not from the judge). Static theory tables go in a cached
prefix. Expected: p50 turn ≈ today's route+extract+compose (~15–30 s observed) with the ~30 s theory call
removed from the critical path.

## 4. What must change in the repo

- Freeze `type_function_mapping` (16 stacks) in `model-a-structure` v0.2 — currently `not_frozen`.
- Extraction schema: `element_observations` (new task; today's PRD lists extraction/theory contracts out of scope).
- New ledger table keyed by `confirmation_id` (reuse legacy `InformationObservation` shape).
- Theory adapter contract v2 (judge I/O above); `InferenceState` gains `undecided_between`, `element_profile_digest`.
- Planner: consume `distinguishing_element/attitude` → discriminator template → compose.
- Evaluation: element-level agreement metric, leader-stability, margin trajectory.

## 5. Decisions needed from the owner

D1 Freeze the standard Model A stacks (yes/no). Without it no element→type reasoning is possible.
D2 Sufficiency: deterministic coverage gate first (recommended) vs Bayesian tempered posterior from day one.
D3 Judge output includes `undecided_between` as a legitimate final result (yes/no).
D4 Discriminator bank keyed by element/position contrast (recommended) vs by type pair.
D5 Judge off the turn path with one-turn lag (yes/no).
D6 Scope: new Trellis task after the current one is committed (recommended).
