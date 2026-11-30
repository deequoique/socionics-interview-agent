# Implement: deferred judge, convergence rule, probe planner

Design: `design.md` in this directory. Read it first — this is the ordered execution of its §1-§7.

## Ordered checklist

1. **`socionics_agent/interview/judge.py` (new)** — `JudgeProvider` protocol, `PairwiseNote`, `Judgement`
   (with `top1`/`top2` properties), `JUDGE_OUTPUT_JSON_SCHEMA`, `build_request()`, `_validate_judgement()`,
   `DeterministicJudge`. No `InterviewState` import (takes `state`/`profile`/`last_judgement` as plain
   values into `build_request`, mirrors `theory.py`'s `RegistryTheoryAdapter.infer` shape).
2. **`socionics_agent/interview/judge.py`** — `JudgeRunner` (single-worker `ThreadPoolExecutor`, `submit`/
   `poll`/`close`, replace-not-yet-started-future semantics, §2). Unit-testable standalone with a fake
   `JudgeProvider` and no `InterviewCoordinator`.
3. **`socionics_agent/interview/convergence.py` (new)** — `ConvergenceParams`, `decide()`, `select_probe()`,
   `FinalReport`, `build_final_report()`. Imports `judge.Judgement`, `sufficiency.GateResult`,
   `observations.ElementProfile`, `probe_bank.ProbeBank`/`ProbeItem`, `model_a.contrast`; never imports
   `orchestrator`/`InterviewState`.
4. **`socionics_agent/interview/progress.py`** — add `OutstandingProbe` dataclass and
   `ConversationProgress.outstanding_probe`/`asked_probe_ids`/`answered_probe_ids` fields; extend
   `__post_init__`, `to_dict`/`from_dict`.
5. **`socionics_agent/interview/models.py`** — add `judgements`/`pending_judge_trigger`/
   `last_judge_attempt_digest` to `InterviewState` (`__post_init__`, `to_checkpoint_dict`,
   `from_checkpoint_dict`); add `"probe"` to `_EXPRESSION_INTENT_KINDS`; add the `"final_report"` key to
   `to_safe_dict()` (via `convergence.build_final_report`, only when `status == "completed"`).
6. **`socionics_agent/interview/extractor.py`** — `ProviderFactExtractor.extract_reflection()` and
   `DeterministicFactExtractor.extract_reflection()` (§5 R6). Reuse the existing `element_observations`
   schema fragment; do not touch `_candidate_schema()`/`_force_candidate_boundary` (those are unchanged).
7. **`socionics_agent/interview/conversation_provider.py`** — add `"probe"` to `_QUESTION_KINDS`; add the
   `"probe"` instruction branch in `compose()`. No change to `validate_expression`'s logic, only its input
   set.
8. **`socionics_agent/interview/renderer.py`** — `render_probe(probe, context, state)`, fallback
   `probe.prompt_zh` verbatim.
9. **`socionics_agent/interview/store.py`** — branch `_validate_state`'s `element_observations` loop on
   `source_kind` (§5 store-validation amendment): `reflective_probe` rows validate against `turns_by_id`,
   not `confirmed_fact_by_confirmation_id`.
10. **`socionics_agent/interview/orchestrator.py`** — the integration step:
    - `__init__` gains `judge: JudgeProvider | None = None` (default `DeterministicJudge()`) and
      `probe_bank: ProbeBank | None = None` (default `load_probe_bank()`); builds `self._judge_runner =
      JudgeRunner(self.judge)` and `self._probe_bank_by_id = {item.item_id: item for item in
      self._probe_bank.items}`.
    - Add `_drain_judge_runner()`, `_maybe_submit_judge()`, `_plan_and_render()`, `_render_probe()`,
      `_check_probe_answer()`, `_extract_reflection()`.
    - Call `_drain_judge_runner()` first inside `handle_user_input`, `submit_narrative`, `start()`.
    - Rewire the three `_run_inference` call sites per design §3's table (`_continue_after_acceptance`,
      `verify()`'s `needs_inference` branch, `retry_inference()`). Do **not** delete `_run_inference` itself.
    - Add resume re-submission (`__init__`'s `resume=True` branch, after `recover_incomplete_candidates`).
    - Add the `outstanding_probe` branch to `_response_for_state()`.
    - Wire `_check_probe_answer()` into `submit_narrative`'s acceptance loop.
11. **`socionics_agent/interview/natural_flow.py`** — call `_check_probe_answer()` from
    `_conversation_reply` for non-event-contribution routes.
12. **`socionics_agent/cli.py`** — add `--reveal-type` to the interview subcommand; print the extra line
    from `state.to_safe_dict()["final_report"]` only on `status=="completed"` and only when set.
13. **`.trellis/spec/backend/conversation-first-interview.md`** — add a bullet documenting the deferred
    judge/planner/probe/final-report behavior, and extend the regression-suite list with the new test
    module names (project convention, done by every child that lands tests).
14. Write new tests (mapping below), then run full validation.

## Validation commands

```
python3 -m compileall -q socionics_agent
python3 -m pytest tests -q
```
If slow, narrow first with:
```
python3 -m pytest tests/test_judge_runner.py tests/test_convergence.py tests/test_probe_planner.py \
  tests/test_fact_interview.py tests/test_fact_interview_store.py tests/test_conversation_first_interview.py \
  tests/test_present_and_continue.py tests/test_conversation_provider.py -q
```
then run the full `tests -q` once before finishing.

## Live smoke script (outline, `scratchpad/smoke_judge.py`, not committed)

Pattern from the earlier `scratchpad/smoke2.py` (see `.trellis/tasks/09-19-natural-interview-flow/
implement.md`'s pause note): drive `InterviewCoordinator` with `ProviderFactExtractor.from_env()` and a real
`judge` client (e.g. `RegistryTheoryAdapter`-style `OpenAI` wrapper implementing `JudgeProvider.infer`),
print one JSON line per turn (`status`, `response.kind`, elapsed ms around `handle_user_input`, `gate.open`,
`gate.missing`, whether a `Judgement` was just drained, `judgements[-1].top3` if present). Tell 6+ distinct
events across >=3 life domains, answer at least one probe when offered, then `:finish`. Expect: no judge
call in the first few turns (gate closed), exactly one `judgement_recorded` audit right after the gate opens
(watch `safe_summary()["audit_event_count"]` deltas), a contrast probe offered afterward, no `[状态]` lines,
final `:finish` -> `completed` prints a `final_report` in the safe dict.

## Risky files and rollback points

- `orchestrator.py` — the busiest file in this child (three rewired call sites, five new private methods).
  Commit after step 10 alone works if steps 1-9 already landed and passed tests, so a broken integration
  can be reverted without touching `judge.py`/`convergence.py`.
- `store.py` — restore validation is a hard boundary (ledger child's own note applies here too): test the
  "old checkpoint, no judge/probe keys" path and the "reflective_probe row, tampered span" rejection path
  explicitly before testing the happy path.
- `JudgeRunner`'s single-slot replace semantics (`judge.py`) — a bug here either drops a real submission
  silently or leaks threads across coordinator instances; cover with an explicit
  "submit twice fast, only the second's trigger is ever polled" test, and call `close()` in every test's
  teardown.
- Rollback unit = this child's commit(s). `_run_inference`/`InferenceState`/`QuestionPlanner`/
  `RegistryTheoryAdapter` stay untouched and exported, so legacy 24Q/`interactive`/`graph-interactive` paths
  are unaffected by a revert either way (design §8).

## Test list mapped to PRD acceptance criteria

| PRD acceptance criterion | Test(s) to add |
|---|---|
| No judge call before gate opens; called once when it opens; visible to the planner next turn; a contrast probe for top-2 follows | New `tests/test_judge_runner.py` / extend `tests/test_conversation_first_interview.py`: deterministic fixtures driving 5+ events across 3 domains with a `DeterministicJudge`; assert zero `judgement_recorded`/`judgement_failed` audits before the 5th accepted event, exactly one right after, and the *next* `submit_narrative`/`handle_user_input` call renders a `"probe"`-kind question for the judge's top-2 contrast. |
| Judge failure -> `judgement_failed` audit, reply still a question, retried on next trigger | New test: `DeterministicJudge(function=lambda req: (_ for _ in ()).throw(RuntimeError()))`; assert the audit, that the turn's response is a normal question (not an error), and that a subsequent accepted event (new profile digest) triggers a second submission. |
| Two identical leaders, margin 0.2, no available probe -> `concluded`; leader flips 4x -> `undecided`; 12 events without conclusion -> `undecided_between` in the final report | New `tests/test_convergence.py`: pure `Judgement`/`ElementProfile` fixtures for each `decide()` branch (no coordinator); a coordinator-level test drives `:finish` after 12 synthetic events and asserts `to_safe_dict()["final_report"]["outcome"] == "undecided"`. |
| No user-visible text contains type codes or element names | Extend the existing `tests/test_conversation_provider.py`/`validate_expression` suite with a `"probe"`-kind case (label leak still rejected; a normal rephrase still requires the question mark). |
| Turn path never waits on the judge thread (sleeping judge, turn < 1s) | New `tests/test_judge_runner.py` case: local `SleepingJudgeProvider(delay=5.0)`; assert `submit_narrative(...)`/`handle_user_input(...)` returns in under 1s with deterministic extraction fixtures. |
| Planner priority and probe bookkeeping | New `tests/test_probe_planner.py`: pure `select_probe()` fixtures for each priority branch (uncovered element, contrast probe, bank exhausted -> `None`); a coordinator-level test asserts `asked_probe_ids`/`answered_probe_ids` update correctly for a `situational_open` probe answered by a real event and a `reflective_open` probe answered by a non-event reply. |
| Reflective probe observations never become an `EventFact`; weight 0.5; store validation | Extend `tests/test_element_observations.py` (or new): a reflective answer yields `ElementObservation(source_kind="reflective_probe", confidence=raw*0.5)` with no new `ConfirmedFact`; round-trip through `store.save`/`load` succeeds; a tampered span or a tampered `confirmation_id` (pointing at a non-existent turn) fails restore. |
| Resume re-submits a pending trigger | New test: commit a state with `pending_judge_trigger` set (simulate a crash between submit and poll), construct a fresh `InterviewCoordinator.resume(...)`, assert the new `JudgeRunner` has a submission in flight (e.g. via an injected judge whose `infer()` records call count). |
| `--reveal-type` gates only the CLI's extra line | New `tests/test_cli.py` (or extend existing) case: `:finish` to completion without the flag prints no type text; with the flag, prints the `final_report` line; the chat reply text is identical either way. |
| Full suite passes | `python3 -m pytest tests -q` (final step). |

## Live smoke record (main session, 2026-09-19)

Four live runs against the real provider drove four fix batches. Final run (`scratchpad/smoke_judge4.out`):
10 user events → 8 accepted (2 became drafts the script never answered), 21 observations (Ni/Ne/Fe covered
by background observation extraction), gate opened after two Ti probes were asked, judge submitted off the
turn path and consumed next turn (ILI 0.58 / LIE 0.27 / EII 0.15), final report `undecided_between
["ILI","LIE"]`. Per-turn 15–26 s with provider ping 3.3–4.5 s; extraction median 11.7 s, routing 4.0 s,
expression 2.8 s. Zero extraction or persistence failures.

Known polish items (not blocking):
- `safe_summary()["sufficiency_gate"]` is computed without `asked_probe_counts`, so it can show an element
  as missing after it was probed twice and the gate actually opened.
- Probe paraphrases of 24Q reflective items are sometimes awkward ("你以前介绍等级制度时举过什么例子");
  consider composing element probes from an element brief instead of 24Q text.
- The script never answers draft field questions; a real user would, so accepted-event yield is higher live.
