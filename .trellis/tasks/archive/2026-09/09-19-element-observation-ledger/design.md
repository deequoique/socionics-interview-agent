# Design: element observation ledger, aggregation, sufficiency gate

Parent: `09-19-element-evidence-typing/design.md` §3, §6. Depends on `09-19-model-a-registry-v2`
(`socionics_agent/model_a.py`) only for the `top2_contrast_covered` gate clause; that module does not
exist yet (`task.json.status="in_progress"`, no `model_a.py` in the tree), so this design isolates that
one dependency behind an injected protocol (§5) instead of an import.

## 1. Architecture and boundaries

New modules, under the existing layering (`interview/*` depends on top-level `facts.py`/`theory_vocab.py`,
never the reverse):

- `socionics_agent/theory_vocab.py` (new, top-level, dependency-free): `ATTITUDES`, `DIMENSION_MARKERS`,
  `LIFE_DOMAINS`, `STRONG_POSITIONS`, `WEAK_POSITIONS` (parent design §1 vocabulary this child needs now).
  Reuses `information_theory.ELEMENTS` (`information_theory.py:17`). Once `09-19-model-a-registry-v2` lands
  `theory_vocab.py`, these five names re-export from there (migration note, §7).
- `socionics_agent/facts.py` (additive): `RawElementObservation` (frozen dataclass, extractor-facing, no
  `observation_id`/`confirmation_id`/`source_kind` — synthesized at acceptance) and two new `FactCandidate`
  fields (`life_domain`, `raw_element_observations`), following the existing per-candidate
  `auxiliary_signals: AuxiliarySignals | None` precedent (`facts.py:316`).
- `socionics_agent/interview/observations.py` (new): `ElementObservation`, `ElementStats`/`ElementProfile`,
  `build_profile`, `rebase_observations_for_revision`.
- `socionics_agent/interview/sufficiency.py` (new): `GateParams`, `GateResult`, `PositionLookup` protocol,
  `PreviousJudgementLike` protocol, `gate()`.
- `extractor.py`, `models.py`, `store.py`, `orchestrator.py`, `natural_flow.py`, `progress.py`,
  `candidate_validation.py` (additive changes only — §3–§6).

No change to `EventFact`, acceptance semantics, or withdrawal semantics (X1). The ledger is a second,
append-only tuple hanging off `InterviewState`, never consulted by `_run_inference`/`InferenceEngine`.

## 2. Data contracts

### 2.1 `RawElementObservation` (`facts.py`, extractor output, pre-acceptance)

```python
@dataclass(frozen=True, slots=True)
class RawElementObservation:
    element: str              # ELEMENTS
    attitude: str              # ATTITUDES = acted_with | sought_from_others | avoided | silent_competent | unclear
    dimension_marker: str      # DIMENSION_MARKERS = precedent_only | cites_norms | situational_adaptation |
                                #                      temporal_framing | unknown
    evidence_span: str         # verbatim user text, non-empty
    confidence: float          # 0..1
```

`FactCandidate` gains (defaults preserve old call sites and old checkpoints):
```python
life_domain: str | None = None                                   # LIFE_DOMAINS, only meaningful for event_fact
raw_element_observations: tuple[RawElementObservation, ...] = ()  # only meaningful for event_fact
```
Validated in `FactCandidate.__post_init__`: `life_domain in LIFE_DOMAINS or None`; non-empty
`raw_element_observations` only when `candidate_kind == "event_fact"`.

`progress.EventDraft` (`progress.py:37`) gains the same two fields with the same defaults. `merge()`
(`progress.py:112`) takes the newer contribution's value when non-empty, matching the existing
`fields = {name: getattr(contribution, name) or getattr(self, name) ...}` rule — each extractor call
re-sees the whole scoped dialogue (`submit_narrative`, `orchestrator.py:300-305`), so the latest call's
observations already reflect the full accumulated text; no cross-turn merging of individual observations
is needed. `to_candidate()`/`from_candidate()` pass the fields through unchanged.

### 2.2 Extraction schema (`extractor.py`)

`_candidate_schema()` (`extractor.py:508`) gains two required-but-nullable keys, sibling to the existing
per-candidate `auxiliary_signals`:
```json
"life_domain": {"type": ["string", "null"], "enum": [...LIFE_DOMAINS, null]},
"element_observations": {"type": "array", "items": {
  "type": "object", "additionalProperties": false,
  "properties": {
    "element": {"type": "string", "enum": [...ELEMENTS]},
    "attitude": {"type": "string", "enum": [...ATTITUDES]},
    "dimension_marker": {"type": "string", "enum": [...DIMENSION_MARKERS]},
    "evidence_span": {"type": "string", "minLength": 1},
    "confidence": {"type": "number", "minimum": 0, "maximum": 1}
  },
  "required": ["element", "attitude", "dimension_marker", "evidence_span", "confidence"]
}}
```
`_force_candidate_boundary` (`extractor.py:152`) parses these onto `FactCandidate.life_domain`/
`.raw_element_observations` for both the complete-candidate branch (`extractor.py:214-225`) and the draft
branch (`extractor.py:178-201`, which builds `EventDraft` from the same `candidate_payload`).

`ProviderFactExtractor.extract`'s instruction (`extractor.py:628-636`) gains a Chinese marker catalogue
(≥2 examples per attitude and per dimension marker, from `external-methods.md` §1.1–§1.2, e.g. `avoided`:
"回避","找借口拖着"; `cites_norms`: "按规矩来","大家都这么做") and the rule "write every `evidence_span` and
free-text field in the user's own language, never translate to English." `DeterministicFactExtractor`/
`DeterministicFactProvider` (`extractor.py:288-332`) stay unchanged in auto-parse mode (no observations);
fixture-supplied dicts may include `element_observations`/`life_domain` directly, since both paths funnel
through `_force_candidate_boundary` (PRD: "deterministic extractor returns none unless a fixture supplies them").

### 2.3 `non_user_language` validator (new, `candidate_validation.py`)

```python
def warn_non_user_language(text: str, *, field: str) -> None
```
Heuristic: count CJK codepoints vs. total letters; if the text has ≥4 consecutive Latin letters and CJK
ratio < 0.3, call `observe("extraction", f"non_user_language:{field}")` (`diagnostics.py:11`). Never raises
(observe-only, per the diagnostics module's "must never change behavior" contract). Called from
`_force_candidate_boundary` for each populated `EVENT_FIELDS` value and each observation's `evidence_span`.

### 2.4 `ElementObservation` (ledger-side, `interview/observations.py`)

```python
@dataclass(frozen=True, slots=True)
class ElementObservation:
    observation_id: str        # stable_id("obs", confirmation_id, index, element, evidence_span)
    confirmation_id: str        # ConfirmedFact.confirmation_id this observation is tied to
    element: str
    attitude: str
    dimension_marker: str
    evidence_span: str
    confidence: float
    source_kind: str            # "event_fact" | "reflective_probe"
    probe_item_id: str | None   # required iff source_kind == "reflective_probe", else must be null
    extraction_version: str
```
No `withdrawn` field (§4 explains why). `InterviewState` (`models.py:322`) gains:
```python
element_observations: tuple[ElementObservation, ...] = ()
event_life_domains: Mapping[str, str] = field(default_factory=dict)   # confirmation_id -> LIFE_DOMAINS
```
Both are additive with empty/`{}` defaults — an old checkpoint loads with an empty ledger (compatibility, §7).
`to_checkpoint_dict`/`from_checkpoint_dict`/`__post_init__` gain the symmetric entries, following the exact
pattern already used for `audit_events`/`narrative_refs` (`models.py:341-343, 421-445, 512-560`).

### 2.5 `ElementProfile` (pure aggregation)

```python
@dataclass(frozen=True, slots=True)
class ElementStats:
    attitude_counts: Mapping[str, int]
    dimension_counts: Mapping[str, int]
    event_count: int      # distinct confirmation_ids contributing >=1 observation for this element
    probe_count: int      # observations with source_kind == "reflective_probe"
    mean_confidence: float
    evidence_spans: tuple[str, ...]   # kept only on this in-process object, never in safe_summary (§6)

@dataclass(frozen=True, slots=True)
class ElementProfile:
    total_events: int          # active event_fact confirmed facts (regardless of observation count)
    distinct_domains: int      # distinct non-null life_domain among those active facts
    by_element: Mapping[str, ElementStats]
    profile_digest: str        # sha256 of a canonical JSON projection, no spans

def build_profile(
    observations: tuple[ElementObservation, ...],
    confirmed_facts: ConfirmedFacts,
    event_life_domains: Mapping[str, str],
) -> ElementProfile: ...
```
`build_profile` is pure: no I/O, no randomness, deterministic given its three inputs — testable with plain
fixtures.

## 3. Withdrawal: derived, not stored

`ElementObservation` carries no `withdrawn` flag. `build_profile` derives liveness from state the fact
ledger already tracks: `ConfirmedFacts.denied_candidate_ids` and `.superseded_confirmation_ids`
(`facts.py:683-684`). Algorithm: (1) build `confirmation_id -> candidate_id` from `confirmed_facts.all_facts()`;
(2) an observation is **excluded** from aggregation iff its `candidate_id` is in `denied_candidate_ids` or
its own `confirmation_id` is in `superseded_confirmation_ids`; (3) excluded observations are never deleted
from `state.element_observations` (the tuple only grows), so "kept for audit, excluded from aggregation"
(PRD R1) holds without a second mutable status field that could drift from the fact ledger it depends on —
mirroring how `ConfirmedFacts.active_facts()` itself works (`facts.py:722-731`). Trade-off: `build_profile`
must always be called with `confirmed_facts` in hand; an `ElementObservation` alone has no liveness.

## 4. Where observations attach in the acceptance transaction

`_accept_candidate` (`orchestrator.py:729`) is extended: after `verifier.confirm(...)` (line 760) returns,
the new `confirmation_id` is read off `verifier.confirmed_facts.active_facts()` (match by `candidate_id`).
For each `candidate.raw_element_observations`, synthesize a full `ElementObservation` (new `observation_id`,
this `confirmation_id`, `source_kind="event_fact"`, `probe_item_id=None`, `extraction_version` — threaded in
as a new keyword parameter from the caller, since today only `FactCandidates.extraction_version` carries it,
not the individual `FactCandidate`). Append to `new_state.element_observations`; if `candidate.life_domain`
is set, add it to `new_state.event_life_domains[confirmation_id]`. This happens on `new_state`/`trial_state`
*before* any of the three call sites that later run `self._commit(...)` (`orchestrator.py:428, 538, 816`,
plus `natural_flow._revise_candidate`) — i.e. observations ride in the same `InterviewState` value that is
persisted by `_commit`, never a separate `store.save` call. No behavioural change to `_commit` itself.

`submit_narrative` (`orchestrator.py:398-399`) passes `extracted.extraction_version` through to
`_accept_candidate` for each `complete_candidates` entry.

### Corrections / revisions

`natural_flow._prepare_revision` (`natural_flow.py:278`) builds `revised = replace(target, ...)` from the
previously-accepted `target` (itself a `FactCandidate`, so it already carries the old
`raw_element_observations`). Before that `replace()`, call:
```python
rebase_observations_for_revision(target.raw_element_observations,
                                  corrected_field=route.correction_field,
                                  previous_field_value=getattr(target.fact, route.correction_field))
```
which drops any raw observation whose `evidence_span` is a substring of the *old* value of the corrected
field (str, or for `decision_factors` any tuple element) and keeps the rest. The survivors ride through
`replace(target, ..., raw_element_observations=<rebased>, missing_fields=())`; `_accept_candidate` then
mints them fresh `ElementObservation`s under the new `confirmation_id`, exactly as for a first acceptance —
the "copies with the new confirmation id when the corrected field is not cited by the span" branch of PRD
R3. **Scope decision:** this child does not re-invoke the extractor during a correction (`_prepare_revision`
never calls the extractor today — the corrected value is a verbatim quote already route-validated);
"re-extracts observations for the revision" (R3's other clause) is deferred to a later child. See §8.

## 5. Sufficiency gate

```python
@dataclass(frozen=True, slots=True)
class GateParams:
    min_events: int = 5
    min_domains: int = 3

@dataclass(frozen=True, slots=True)
class GateResult:
    open: bool
    missing: tuple[str, ...]              # e.g. "min_events", "min_domains", "element:Ne", "top2_contrast"
    next_probe_targets: tuple[str, ...]    # elements failing elements_covered

class PositionLookup(Protocol):
    def position_of(self, type_code: str, element: str) -> str: ...

class PreviousJudgementLike(Protocol):
    top1: str
    top2: str

def gate(
    profile: ElementProfile,
    params: GateParams = GateParams(),
    last_judgement: PreviousJudgementLike | None = None,
    *,
    position_lookup: PositionLookup | None = None,
) -> GateResult: ...
```
Four clauses (parent design §3), each contributing to `missing` on failure:
1. `min_events`: `profile.total_events >= params.min_events`.
2. `min_domains`: `profile.distinct_domains >= params.min_domains`.
3. `elements_covered`: for every element in `ELEMENTS`, either some non-`unclear`-attitude observation
   exists, or `by_element[element].probe_count >= 2`. Elements failing this feed `next_probe_targets`.
4. `top2_contrast_covered`: only evaluated when `last_judgement is not None`. Requires `position_lookup`;
   when `last_judgement` is given but `position_lookup is None`, the clause is treated as **failed** (not
   skipped) and `"top2_contrast:position_lookup_unavailable"` is added to `missing` — conservative, so the
   gate never opens on an unverifiable claim while `model-a-registry-v2` is unmerged. When both are present:
   for each element with ≥1 active observation, compute `pos1 = position_lookup.position_of(top1, element)`,
   `pos2 = position_lookup.position_of(top2, element)`; satisfied iff one of `(pos1, pos2)` is in
   `STRONG_POSITIONS` and the other in `WEAK_POSITIONS`.

`open = clauses 1-3 hold, and (last_judgement is None or clause 4 holds)` — matches PRD "evaluated only when
a judgement is supplied". **Registry-v2 stub:** until `model_a.py` exists, every caller of `gate()` in this
child (incl. its tests) passes `position_lookup=None`; the judge-planner child is the first caller that will
ever pass `last_judgement`, so clause 4 is inert today and its wiring is verified by unit-testing only the
`PositionLookup is None` branch — no code here imports `socionics_agent.model_a`. `STRONG_POSITIONS`/
`WEAK_POSITIONS` need no registry at all: they are static position-name sets from parent design §1
(`{leading, creative, ignoring, demonstrative}` / the other four), independent of any type's stack, and are
defined directly in `theory_vocab.py`.

## 6. `safe_summary()` additions

`InterviewState.to_safe_dict()` (`models.py:447`) gains, after `acceptance_counts`:
```python
"element_profile": {
    "total_events": profile.total_events,
    "distinct_domains": profile.distinct_domains,
    "by_element": {el: {"attitude_counts": ..., "dimension_counts": ...,
                         "event_count": ..., "probe_count": ..., "mean_confidence": ...}
                   for el, stats in profile.by_element.items()},
    "profile_digest": profile.profile_digest,
},
"sufficiency_gate": {"open": ..., "missing": [...], "next_probe_targets": [...]},
```
No `evidence_span`/`evidence_spans` key anywhere in this block — `ElementStats.evidence_spans` is
deliberately excluded when building the safe-dict projection (it exists on the in-process `ElementStats`
object for the future judge child's citation needs, but a JSON-safe rendering never emits it).

## 7. Restore validation and compatibility

`PrivateInterviewStore._validate_state` (`store.py:396`) gains, alongside the existing candidate/confirmed-fact
loop (`store.py:475-544`):
- A `confirmation_id -> ConfirmedFact` map built from `confirmed.all_facts()` (not just `active_facts()`,
  so withdrawn observations can still be validated against their original fact).
- For each `state.element_observations` entry: `confirmation_id` must be a key of that map (else
  `InterviewStoreError("element observation confirmation id is unavailable")`); `evidence_span` must be a
  substring of at least one of that fact's `source_turns`' text, read from `turns_by_id` (mirrors the
  existing `_validate_fact_sources` style, `store.py:576-591`); a tampered/rewritten span fails this check.
- `state.event_life_domains` keys must be a subset of the same confirmation-id set; values must be in
  `LIFE_DOMAINS`.

Compatibility: both new `InterviewState` fields default to empty; `from_checkpoint_dict` reads them with
`value.get(..., ())`/`value.get(..., {})`. A pre-existing checkpoint (no ledger keys at all) loads with
empty ledgers and an immediately-closed gate (0 events < 5) — no crash, no behavior change until the next
accepted fact fills the ledger. Migration once `theory_vocab.py` moves into `model-a-registry-v2`'s
`theory_vocab.py`: re-export the five names from there; stored JSON values are plain strings, not tied to
which module defines the enum, so no stored data changes shape.

## 8. Trade-offs

- Deriving withdrawal instead of storing it (§3) trades a small recomputation cost (already needed for
  `total_events`/`distinct_domains`) for eliminating a second place withdrawal state could drift.
- Correction does not re-run the extractor (§4): a corrected field's observations are dropped, but other
  fields' observations from the same event are kept even though the correction may have changed their
  context. Accepted here; flagged for judge-planner or a follow-up child if it proves to matter.
- Multi-turn drafts carry only the *latest* extractor call's observations (§2.1) — correct given the
  extractor re-sees full scope text each call, but a hiccup on the final turn can silently yield zero
  observations for an otherwise-complete event; `total_events` still counts the fact, so the gate is only
  slowed, never wrong.
- `position_lookup=None` defaulting clause 4 to "failed" rather than "skipped" (§5) is deliberately
  conservative: it can only make the gate harder to open while registry-v2 is missing, never falsely open it.

## 9. Rollback

Every change is additive (new modules, optional dataclass fields with defaults, optional JSON-schema keys
with `null`/`[]` defaults, new `safe_summary` keys). Rollback = revert this child's commit(s) as a unit; no
other child or legacy path (24Q tool loop, `interactive`, `graph-interactive`,
`model-a-structure.v0.1` readers) references any name introduced here. The extraction-schema edit in
`extractor.py` can also be reverted alone if needed — ledger fields simply stay empty, same as an old
checkpoint (§7).

## Amendment (main session, 2026-09-19)

`model-a-registry-v2` is a hard dependency and lands first, so there is no separate `element_vocab.py`:
all shared enums (`ATTITUDES`, `DIMENSION_MARKERS`, `POSITIONS`, `STRONG_POSITIONS`, `WEAK_POSITIONS`,
`LIFE_DOMAINS`) come from `socionics_agent/theory_vocab.py` created by that child, and the gate's
`PositionLookup` default is `socionics_agent.model_a.position_of`. Keep the protocol so tests can inject a
stub, but do not ship a "registry not merged" branch.
