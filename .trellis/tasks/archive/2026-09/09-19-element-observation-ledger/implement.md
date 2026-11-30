# Implement: element observation ledger, aggregation, sufficiency gate

Design: `design.md` in this directory. Read it first — this is the ordered execution of its §2–§7.

## Ordered checklist

1. **`socionics_agent/theory_vocab.py` (new)** — `ATTITUDES`, `DIMENSION_MARKERS`, `LIFE_DOMAINS`,
   `STRONG_POSITIONS`, `WEAK_POSITIONS`; re-export `ELEMENTS` from `information_theory.py`. Pure constants,
   no logic. Add a docstring noting this module is superseded by a future `theory_vocab.py`
   (`09-19-model-a-registry-v2`).
2. **`socionics_agent/facts.py`** — add `RawElementObservation` dataclass; add `life_domain` and
   `raw_element_observations` fields to `FactCandidate` with validation in `__post_init__`; extend
   `FactCandidate.from_dict`/`to_dict` symmetrically. Run `python3 -m pytest tests/test_facts.py -q` (or the
   nearest existing fact-schema suite) before moving on — this is the file every other change builds on.
3. **`socionics_agent/interview/progress.py`** — add the same two fields to `EventDraft`; update
   `__post_init__` validation, `merge()` (newest non-empty wins), `to_candidate()`, `from_candidate()`,
   `from_dict()`/implicit `asdict()` round-trip (already generic via `asdict`, verify it still works with the
   new tuple-of-dataclass field — `asdict` recurses into nested dataclasses, confirm `RawElementObservation`
   round-trips through `EventDraft.from_dict`'s manual reconstruction, which will need an explicit
   `tuple(RawElementObservation(**item) for item in value.get("raw_element_observations", ()))`).
4. **`socionics_agent/interview/candidate_validation.py`** — add `warn_non_user_language(text, *, field)`.
5. **`socionics_agent/interview/extractor.py`** — extend `_candidate_schema()` with `life_domain` and
   `element_observations`; extend `_force_candidate_boundary` to populate the new `FactCandidate`/`EventDraft`
   fields for both the complete and draft branches, and to call `warn_non_user_language` for each populated
   event field and each observation's `evidence_span`; extend `ProviderFactExtractor.extract`'s instruction
   string with the marker catalogue and the "user's own language" rule. Do not touch
   `DeterministicFactProvider`'s auto-parse path.
6. **`socionics_agent/interview/observations.py` (new)** — `ElementObservation`, `ElementStats`,
   `ElementProfile`, `build_profile`, `rebase_observations_for_revision`, a `_stable_id` helper (mirror
   `extractor.py:72`).
7. **`socionics_agent/interview/sufficiency.py` (new)** — `GateParams`, `GateResult`, `PositionLookup`,
   `PreviousJudgementLike`, `gate()`.
8. **`socionics_agent/interview/models.py`** — add `element_observations`/`event_life_domains` to
   `InterviewState`; update `__post_init__`, `to_checkpoint_dict`, `from_checkpoint_dict`, `to_safe_dict`
   (element_profile + gate block, built by calling `build_profile`/`gate` at summary time — do not persist
   the computed profile itself, only the raw ledger).
9. **`socionics_agent/interview/orchestrator.py`** — thread `extraction_version` into `_accept_candidate`;
   inside it, after `verifier.confirm(...)`, look up the new `confirmation_id` and append synthesized
   `ElementObservation`s / update `event_life_domains` onto the returned state. Update all call sites of
   `_accept_candidate` (`submit_narrative` line ~399; any others found by
   `grep -n "_accept_candidate(" socionics_agent/interview/*.py`).
10. **`socionics_agent/interview/natural_flow.py`** — in `_prepare_revision`, call
    `rebase_observations_for_revision` before building `revised`, passing the rebased tuple through
    `replace(target, ...)`.
11. **`socionics_agent/interview/store.py`** — extend `_validate_state` with the confirmation-id and
    span-substring checks for `element_observations`, and the key/enum checks for `event_life_domains`
    (§7 of design.md). Add the confirmation-id map next to the existing `candidate_by_id`/`turns_by_id`
    construction (`store.py:414-479`) rather than rebuilding it.
12. Write new tests (see mapping below), then run the full validation pass.

## Validation commands (run after step 12, and after any risky step 2/8/9/11 edit)

```
python3 -m compileall -q socionics_agent
python3 -m pytest tests -q
```
Both must be clean before this child is considered done. If `pytest` is slow, narrow first with
`python3 -m pytest tests/test_fact_interview.py tests/test_fact_interview_store.py tests/test_conversation_first_interview.py tests/test_present_and_continue.py tests/test_accepted_fact_correction.py -q`
then run the full `tests -q` once before finishing.

## Risky files / rollback points

- `socionics_agent/facts.py` — shared by every interview path and the legacy 24Q loop. Commit step 2 alone
  before touching anything downstream; if it breaks an unrelated suite, the two new fields' defaults are
  the first thing to check (a stray non-default value would change `FactCandidate.__eq__`/hashing use
  sites, if any — grep `FactCandidate(` call sites for positional-argument construction that would now
  shift).
- `socionics_agent/interview/store.py` — restore validation is a hard boundary; a bug here turns into
  `InterviewStoreError` on every load, not just new checkpoints. Test the "old checkpoint, no ledger keys"
  path explicitly (see test list) before testing the new-data path.
- `socionics_agent/interview/orchestrator.py:_accept_candidate` — called from every acceptance path
  (`submit_narrative`, `_revise_candidate`, and the legacy `verify`/`confirm` path if it also funnels
  through here — confirm with `grep -n "_accept_candidate("`). A mistake here risks double-appending
  observations or losing the `confirmation_id` linkage silently (no exception, just wrong data) — cover
  with an exact-count assertion in tests, not just "no crash".
- Rollback unit = this child's commit(s). Nothing outside it references the new names (design.md §9).

## Test list mapped to PRD acceptance criteria

| PRD acceptance criterion | Test(s) to add |
|---|---|
| Fixture with two observations for one event → both stored, keyed to the accepted `confirmation_id` | `tests/test_fact_interview.py` (or new `tests/test_element_observations.py`): submit a narrative with a `DeterministicFactProvider` fixture response carrying `element_observations: [...]` on a complete candidate; assert `state.element_observations` has 2 entries whose `confirmation_id` equals the newly active fact's `confirmation_id`. |
| Checkpoint reload validates spans; a tampered span fails restore | `tests/test_fact_interview_store.py`: round-trip save/load with observations present (must succeed); then hand-corrupt one `evidence_span` in the persisted payload before `store.load()` and assert `InterviewStoreError`. |
| Withdrawing the fact excludes its observations from `ElementProfile` | New test: accept a fact with observations, `deny()` it with an explicit `target_index`, call `build_profile`; assert the element that only had that fact's observations is absent/zeroed, while `state.element_observations` still contains the (now-excluded) rows. |
| Gate stays closed at 4 events, opens at the 5th when domains ≥3 and all elements covered; `missing` names uncovered elements; `top2_contrast_covered` only evaluated with a judgement | New `tests/test_sufficiency.py`: build synthetic `ElementProfile`/`ConfirmedFacts` fixtures directly (no provider) for each clause; one test with `last_judgement=None` and `position_lookup=None` confirms clause 4 is never in `missing`; one test with `last_judgement` set and `position_lookup=None` confirms clause 4 fails and is named `"top2_contrast:position_lookup_unavailable"`. |
| English field text flagged by `non_user_language` (observed, not rejected) | New test asserting `caplog`/`assertLogs` on `socionics_agent.interview.diagnostics` sees `reason=non_user_language:...` for an English `evidence_span`/event field, and that the candidate is still accepted (not rejected). |
| Old checkpoints load with empty ledgers | New/extended store test: load a checkpoint payload built without `element_observations`/`event_life_domains` keys at all; assert it loads with `()`/`{}` and `sufficiency_gate.open is False`. |
| Correction rebase (design §4) | New test: accept a fact with an observation whose `evidence_span` is a substring of `actual_action`; correct `actual_action` to different text; assert the observation is dropped from the revision's `raw_element_observations` and the new `confirmation_id` has zero observations from that source. A second test corrects `outcome` instead (field not cited by the span) and asserts the observation survives under the new `confirmation_id`. |
| Full suite passes | `python3 -m pytest tests -q` (final step). |

Also extend `.trellis/spec/backend/conversation-first-interview.md`'s regression-suite list with the new
test module names once they exist, per the project's own convention of listing regression suites in that
spec file — do this as part of finishing the child, not as a separate task.
