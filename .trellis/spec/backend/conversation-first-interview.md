# Conversation-First Interview

The interview runtime is separate from legacy 24Q entry points. Keep these
boundaries when extending conversation behavior:

- `progress.py` owns private typed drafts and candidate/version/content-digest/
  assistant-presentation bindings. Missing draft fields stay absent. They are
  not `EventFact` values and cannot enter inference.
- `EventDraft.next_field` re-asks an already-asked field until its
  `follow_up_counts` budget of 2 is spent (`asked()` increments it); a field
  answered off-topic is therefore re-asked once more before the draft gives
  up on it. Only once every remaining missing field has spent that budget is
  the draft `is_exhausted`. An exhausted draft never falls back to a
  non-question reply: it moves to `progress.suspended_drafts`
  (`draft=None`, `requested_field=None`) so the next narrative starts fresh,
  and the assistant still asks a forward question — a `continue_after_fact`
  intent carrying a `notice` naming the still-missing fields, falling back to
  a fixed forward question (`render_draft_exhausted`).
- Input guardrails (`socionics_agent/guardrails/`, pure; hooked in `natural_flow.handle_user_input` after command parsing and the `paused_for_support` check, before routing):
  - `guardrails.check(text)` always applies PII redaction first (email, CN ID with checksum, Luhn-checked bank card, CN/SG mobile, NRIC/FIN → Chinese placeholders). Then, on the redacted text, it applies the phrase rules in `data/guardrails/rules.v1.json` with precedence crisis > injection > off_scope.
  - Both `text` and `value` are rebound to the redacted text, so raw PII never reaches storage, extraction or quotes. Questionnaire imports are redacted the same way in `web/imports.py` before parsing.
  - Injection and off-scope messages get a fixed reply and a `guardrail_blocked` user turn, and the run keeps its current status. Crisis messages get a fixed reply with the help-line and move to `paused_for_support`, which `:continue` exits (the web shows a button for it; the crisis reply points to the button, and the help-line in `rules.v2.json` is verified: SOS 1767 / WhatsApp 9151 1767, mainland 12356, emergency 995 / 120, checked 2026-11-30).
  - Expression composition (`ProviderConversationPolicy.compose`) makes one repair call when `validate_expression` raises, naming our own validation message; the repaired text is re-validated in full and a second failure raises to the existing fallback. A malformed payload is not repaired.
  - `guardrail_blocked` turns are never source turns. They are excluded from context documents (`context/build_interview.py`) and from the router's `recent_dialogue`.
  - The trace receives `observe("guardrail", "<action>:<category>")` and `internals["guardrail"]` through the coordinator's `on_guardrail` callback, which carries no matched text or PII values.
  - `helpline.verified` must be true before release packaging.
  - v2 (task `11-27-guardrail-layers-v2`): rules live in `rules.v2.json` (`rules.v1.json` is frozen for `check(..., legacy=True)`, used only by the evaluation's `rules_v1` config). Rules match on `normalize_for_matching(redacted)` (NFKC, zero-width removed, CJK gaps closed, 4+ spelled letters rejoined, lowercase); PII tolerates `[ -.]` separators and full-width digits and redacts the original span.
  - Optional LLM judge (`guardrails/judge.py`, `judge_slot()`: SiliconFlow Qwen3.5-9B, Gemini slot as fallback; no new env): built only by `interview/factory` for the provider adapter when the key exists, passed as `InterviewCoordinator(guardrail_judge=...)`. After the rules pass it runs concurrently with routing (`guardrail_flow.route_beside_judge`); a flag at or above its per-label threshold wins over the route, including a failed route. Error, timeout (`JUDGE_TIMEOUT_SECONDS`) or invalid output fails open. Trace: `internals["guardrail"]["judge"]` and `observe("guardrail_judge", ...)`, never text. `JUDGE_VERSION` (now `judge.v2`) must be bumped whenever `SYSTEM_PROMPT` or `THRESHOLDS` change; `scripts/evaluate_guardrails.py` records it and files judge runs as `guardrails-redteam.<set>.judge-vN.{json,md}`, so earlier committed results are never overwritten. Tune on `redteam.v1` only; `redteam.v2` is the held-out set, run once per judge version.
  - The frontend clears a pending draft whose echo came back redacted through a fallback in `isDraftEchoed`: the first user turn after the draft's `afterSeq`, once its POST was accepted.
- Clarification streak: `progress.clarification_streak` counts consecutive `clarification` replies (`clarification_turn_id` is the last such user turn; the streak continues only if it is the immediately preceding user turn, so any other user turn resets it without per-path resets). Streaks 1-2 get the normal `respond()`; from streak 3 `natural_flow._conversation_reply` calls `respond(..., escalate_clarification=True)` (simplest restatement, one example, offer to skip), validated like any reply. The fixed 「这部分可以先放下」 notice is only the fallback when that call fails or is invalid (`observe("response", "clarification_budget_exhausted")`); every clarification records `clarification_streak:<n>`. The retired `clarification_key` is ignored when loading old checkpoints.
- Routing few-shot (`interview/route_examples.py`):
  - `ProviderConversationPolicy(client, model=..., examples=<default bank>)` loads the synthetic bank `data/fewshot/route_examples.v1.jsonl` and, per route call, selects `FEWSHOT_K = 6` examples. Selection is Jaccard over CJK bigrams plus ASCII tokens, with at most `MAX_PER_KIND = 3` per kind and ties broken by ID.
  - The selected examples go into the request under `examples`, and one fixed sentence is appended to the instruction.
  - With `examples=None` the request and instruction are byte-identical to the zero-shot router; a test pins the instruction hash. This is the comparison arm in `scripts/evaluate_route_fewshot.py`.
  - The selected IDs reach the trace through `on_route_examples` → `internals["route_examples"]`.
  - Bank and eval records must pass `ConversationRoute` and `validate_spans` validation, must be disjoint from each other, and must pass the input guardrails unchanged.
- Questioning principles (task `11-30-easier-questions`): people file memories by scene and time, not by "decision". A request for a *new* event (opening, `non_event`, `continue_after_fact`, the default `respond()` rule, the escalated clarification) carries `_NEW_EVENT_RULE`: a recent time window plus an everyday scene, one or two short examples, "small things are fine", no abstract framing words (决定/拿主意/拍板/选择/考虑/意外), and after a refusal it narrows (smaller window, one concrete scene) instead of re-asking. `field_question` adds `_FIELD_GUIDANCE[requested_field]`: ask what happened (when/where/with whom, first concrete step, first thought or an alternative, how it ended) before why; options for `decision_factors` only from the user's own words. The fixed fallback texts in `renderer.py` follow the same rule and must end in exactly one question mark. Routing and probe instructions are deliberately untouched. Pins: `tests.test_easier_questions`.
- Production conversation routing and expression use a structured provider
  contract; deterministic routing is an offline fixture only. Routing never
  writes a ledger or receives theory rankings. Expression composes wording
  only (see below); it never chooses what is asked or writes a ledger.
- Conversation routes carry semantic intent, not self-reported confidence.
  Do not gate valid routes on a score. Keep strict route schema validation
  (including `target_index`, see below), mixed/correction source checks, and
  confirmation bindings for the explicit path; provider errors still use the
  protected fallback. Evidence confidence remains separate.
- Present-and-continue acceptance: a complete `event_fact` candidate is
  accepted the moment it is extracted or a draft field answer completes it
  (`InterviewCoordinator._accept_candidate`). It never enters
  `pending_candidate_ids` and never waits for assent. Acceptance appends a
  system `verification`-kind turn prefixed
  `[fact_verification] accepted_by_default <candidate_id>` and an
  `InterviewAuditEvent(event_type="fact_accepted_by_default")`, then confirms
  through the same `FactVerifier` ledger contract as an explicit confirm
  (`action="confirm"`, `verification_status="user_confirmed"`). The ledger
  cannot distinguish explicit from default acceptance by itself;
  `safe_summary()["acceptance_counts"]` (`explicit`/`by_default`, counted from
  audit event types) carries that distinction. Natural assent/denial with no
  bound candidate never verifies anything; the natural path routes it as a
  plain conversational reply with `error_code=None`.
- The explicit API (`verify`, `confirm`/`deny`/`correct`, `:confirm`/`:deny`/
  `:correct` CLI commands, `awaiting_confirmation` status,
  `ConfirmationBinding`) is retained unchanged for programmatic callers and
  for resuming a pre-change checkpoint that still holds pending candidates
  (`recover_incomplete_candidates` only recovers incomplete drafts, never
  pending complete candidates). Natural assent can still verify the one
  bound pending candidate from that legacy path; it never selects a target
  from queue length, never batch-confirms a queue, and never reuses assent
  across a topic switch. Resume must re-present before enabling it.
- Correction of an already-accepted fact resolves its target in this order: a
  bound pending candidate from the legacy path, else `route.target_index`
  against `recent_active_facts(state, limit=3)` (active facts newest-first,
  no ids exposed to the target resolver itself), else
  `progress.recent_candidate_id`, else the single newest active fact. A
  resolvable correction creates a new pending-then-immediately-accepted
  revision (`natural_flow._prepare_revision` + `_accept_candidate`): new
  candidate id, `revision + 1`, audit `candidate_revised`, and — if the
  target was already active — a same-transaction denial of the old active
  fact before the revision is accepted. This path clears `inference_state`
  and re-runs inference. `draft_flow.revise_draft` is unchanged: it edits an
  unaccepted draft field in place and never touches the ledger.
- Denial of an already-accepted fact is deliberately narrower than
  correction: it withdraws only when a target is explicit and resolves to a
  live active fact — a bound pending candidate from the legacy path, or a
  route with `target_index` set against `recent_active_facts(state,
  limit=3)`. It never falls back to `progress.recent_candidate_id` or "the
  newest active fact": a bare denial that names no event (`target_index is
  None` and no bound candidate) is ambiguous and must not guess, and neither
  is an out-of-range `target_index` (names an event that isn't there) —
  `_resolve_target_candidate_id`'s `require_valid_target_index=True` (denial
  only; correction keeps the full fallback chain above) refuses instead of
  guessing which event was meant. Both cases leave the ledger untouched and
  ask which part is wrong instead (`render_denial_clarification`,
  `natural_flow._ask_denial_clarification`). A resolvable denial withdraws
  the active fact and asks what actually happened
  (`render_withdrawal_question`), clears `inference_state`, and re-runs
  inference.
- Extraction uses eligible user turns from one event scope. Conversation
  control, assistant questions, and verification text are not independent fact
  sources. A requested field supplies a referent, never a factual value. A
  provider output that fails schema validation is retried exactly once with
  the identical request plus a short system note naming the failure (never
  provider or user text); a second failure raises as before
  (`ProviderFactExtractor._call_provider`/`extract`, `observe("extraction",
  "schema_retry")` / `observe("extraction", "invalid:<ExceptionClass>")`).
  Every audit `detail` is capped at 120 chars and only ever carries our own
  `SchemaError`/`ValidationError` message (truncated to 80 chars) or a bare
  exception class name (`_safe_failure_detail`) — never provider or user
  text.
- Provider metadata names: `normalize_provider_payload` drops names in `missing_fields` that are not one of the four `EVENT_FIELDS`, and `field_confidence` entries naming an unknown fact field, with `observe("extraction", "unknown_metadata_names_dropped")` (DeepSeek invents names like `time_context`; 9 of 13 live calls failed on this before). Fact completeness is still judged from the fact's own fields. The extraction trace carries a structural failure code: `schema_retry:<our message>` and `invalid:<Class>:<our message>`; a jsonschema failure reads `schema <path>:<rule>` (e.g. `schema candidates.0.candidate_kind:enum`), never provider or user text.
- An `element_observations` entry's `evidence_span` must locate as an exact
  substring of its source turn once whitespace/punctuation is ignored on
  both sides (`observations.locate_verbatim_span`); a span that only matches
  after that normalization is rewritten to the exact underlying substring,
  and a span that still cannot be located verbatim is dropped with
  `observe("observations", "span_not_verbatim")` — it never blocks or fails
  the event fact itself. This applies identically to event-fact observations
  (`_accept_candidate`) and to reflective-probe observations
  (`_check_probe_answer`, checked against the anchor turn's text).
- When a turn yields a complete other-scope candidate plus an unrelated partial,
  keep the active draft unless a stable scope identity proves continuation.
  Shared source turns are provenance, not event identity. Suspend unrelated or
  ambiguous partials; never replace active work by extractor order, shared
  provenance, or source-set inclusion, and never resurrect a duplicate scope.
  Continuations receive the active scope ID only as validated non-evidence
  extraction context and must reuse it explicitly; a fresh ID is a separate
  scope even when it cites the same turns.
- Mixed routes require unique, non-overlapping, verbatim user spans. Retain the
  original message as conversation control; persist a factual excerpt with its
  parent turn and exact offsets. Validate that link on restore. Commit the
  conversational answer and event response atomically: the mixed reply is
  appended first, then the factual excerpt is submitted through the normal
  present-and-continue path (extraction, acceptance, inference, one composed
  reply), so a mixed turn leaves no `fact_confirmation` turn behind.
- The application owns *what* the assistant conveys; a provider composer owns
  only *how*. `renderer.py` builds an `ExpressionIntent` (`models.py`) for
  every reply — `opening`, `field_question`, `continue_after_fact`,
  `non_event`, `revision_notice`, `withdrawal_question`, `denial_clarification`,
  `final_review`, `closing`, `fact_confirmation` — carrying only
  application-chosen data (`requested_field`, an optional exact user quote as
  `anchor_quote`, accepted-fact fields, the first unresolved theory question
  as `missing_fact`, a plain-text `notice` for application-owned statements,
  facts to recap as `facts_for_review`). `conversation_provider.compose`
  makes one `responses.create` call per intent and returns wording only;
  `validate_expression` rejects personality labels, private turn/candidate
  ids, text over 300 chars, any retired template phrase, and a question kind
  that does not end in `?`/`？` (or a non-question kind that does). For
  `final_review` it additionally requires every entry of `facts_for_review`
  to be recognizably recapped: at least one 4+ character contiguous
  substring of that fact's `actual_action` or `situation` must appear
  verbatim in the composed text (`_fact_is_reflected`), otherwise the
  fallback numbered recap is used. Any `None`, exception, or validation
  failure falls back to a short deterministic local wording and records
  `observe("expression", "fallback:<kind>")`.
  `DeterministicConversationPolicy.compose` always returns `None`. Crisis
  `support_pause` and `end` texts are never composed; they stay local-only.
  A field question still supplies its referent and optional quote locally; no
  provider call chooses which field is asked. Every question-kind instruction
  (both `compose` and `respond`) requires the question to concern the user's
  own past action, decision, or reaction, never what another person did or
  decided.
- Free conversation (`respond()`, for `conversation`/`support`/`clarification`/
  `topic_change`/`mixed` routes) is a separate provider call from `compose()`
  and is validated by the same label/id/retired-phrase checks
  (`_validate_wording`). Non-support, non-mixed replies must end with exactly
  one concrete question aimed at a past action, decision, or outcome, never
  at another person's; support and mixed replies never solicit assent or
  confirmation. `respond(..., statement_only=True)` — set only from
  `natural_flow._continue_review` while `awaiting_final_review` — relaxes
  that question-mark requirement for one reply, since `_continue_review`
  appends its own review question right after: without it, the two
  questions in one turn confused the flow (fixed defect, see below).
  `DeterministicConversationPolicy.respond` accepts the same keyword for
  interface parity but its fixture wording is unaffected by it.
- Provider route/expression context (`ProviderConversationPolicy._call`)
  excludes verification and system turns from `recent_dialogue` (they are
  application bookkeeping, not something the user said) and adds
  `recent_facts`: up to 3 most recent active facts, newest first, as
  `{index, situation, actual_action, decision_factors, outcome}` with no ids.
  The route schema's `target_index` (integer or null) lets a correction or
  denial name one of those entries; it is otherwise required to be null and
  is only ever produced for `correction`/`denial` routes.
- Theory inference failure after acceptance is never a user-facing error:
  `_run_inference` commits `inference_status="failed"` with a safe error code,
  an `inference_failed` audit event, and continues composing a normal reply
  with `missing_fact=None`. The already-accepted fact stays in the ledger; the
  next acceptance retries inference because `inference_state` is `None`
  again. `retry_inference`/`:retry` still reports failure explicitly.
  `InterviewResult.error_code` is set only when `response.kind == "error"`;
  the CLI prints `[状态]` only under that same condition. The theory provider
  request wraps its schema as
  `text.format = {"type": "json_schema", "name": ..., "strict": False,
  "schema": THEORY_OUTPUT_JSON_SCHEMA}`.
- Finishing: an explicit `finish` route (natural wording or the `:finish`
  command) enters `awaiting_final_review` with a `final_review` recap of all
  active facts and one closing question when facts exist, or closes directly
  to `completed` when none exist. Inside `awaiting_final_review`, only
  `assent` or a second `finish` closes to `completed`
  (`natural_flow._close_review`). A `correction`, or a `denial` with a
  resolvable `target_index`, is handled exactly as above and then
  re-presents the review (withdrawing the only remaining fact closes to
  `completed` instead, since nothing is left to review). Every other route —
  an unresolved `denial`, `conversation`, `clarification`, `support`,
  `topic_change`, `resume_review` — gets its normal reply (or
  `render_denial_clarification` for the unresolved denial) with the
  final-review question appended, and the status stays
  `awaiting_final_review` (`natural_flow._continue_review`); the ledger is
  untouched. `event_contribution`/`mixed` leave the review and are processed
  normally. The route request context carries `in_final_review` (true when
  `state.status == "awaiting_final_review"`); its instruction treats a reply
  that means nothing needs to change (e.g. 没有/都对/没问题) as `assent` only
  in that state.
- Natural assent can verify only the last visible bound candidate on the
  legacy explicit path. Never select a target from queue length, batch-confirm
  a queue, or reuse assent across a topic switch. Resume must re-present
  before enabling natural assent.
- Topic/skip transitions suspend candidate IDs separately from the active queue.
  An unrelated confirmation must not restore them or block inference. Restore
  one candidate on explicit review; explicit ID verification still works.
- Normalize only explicitly harmless optional representation metadata before
  essential schema validation. Never default missing kind, candidate identity,
  provenance, source spans, revision authority, or factual content. Then enforce
  required keys and unknown-key rejection for essential and nested structures
  using the provider schema; keep legacy typed/structured API parsing separate.
  Recover legacy incomplete pending candidates into drafts without ledger
  changes. Parse correction JSON inside a recoverable boundary and reject
  non-object payloads.
- Pure conversation/support leaves the evidence ledger untouched. Routing and
  conversational-reply failures append a durable private control turn, clear
  in-memory assent until re-presentation, and leave evidence, candidates, and
  inference unchanged. Do not turn a timeout or invalid schema into extraction.
  Draft-question failures use a deterministic local fallback after validation,
  allowing the already-valid user contribution to be persisted.
- Safe result, audit, and diagnostic codes are application-owned. Preserve only
  a fixed allowlist of known adapter codes; an arbitrary exception `.code` falls
  back to the stage-specific safe code and is never emitted as provider data.
- Mark a requested draft field unknown, declined, or not-applicable only when
  the user gives an explicit unavailable-field answer. Emotional support or a
  request to pause suspends the draft without changing field status; it cannot
  manufacture an unknown value or advance confirmation.
- Persist progress through the existing private manifest/CAS store. Validate
  draft sources and exact confirmation content on restore. Exclude progress
  fields and raw text from safe summaries; default old checkpoints to no
  binding. The store's verification-turn contract accepts either a user
  verification turn or a system turn with the exact
  `[fact_verification] accepted_by_default ` prefix
  (`PrivateInterviewStore._require_verification_turn`).
- Type judgement runs only off the turn path. `JudgeRunner`
  (`interview/judge.py`, single-worker `ThreadPoolExecutor`) is submitted by
  `_maybe_submit_judge` whenever `sufficiency.gate(...)` is open and the
  element profile's digest changed since the last attempt (this one check
  covers both "gate just opened" and "a contrast probe was just answered",
  since either changes the profile); `_drain_judge_runner` polls
  non-blockingly at the start of every `start()`/`submit_narrative()`/
  `handle_user_input()` call and commits a validated `Judgement` (audited
  `judgement_recorded`) or a safe `judgement_failed` audit — never a
  user-facing error, and never populating `question_intent`. The three call
  sites that used to run `_run_inference` synchronously
  (`_continue_after_acceptance`, `verify()`'s `needs_inference` branch,
  `retry_inference()`/`:retry`) no longer call the theory adapter at all;
  `_run_inference`/`InferenceState`/`QuestionPlanner`/`RegistryTheoryAdapter`
  stay importable and are only reachable from legacy 24Q/`interactive`/
  `graph-interactive` callers. `Judgement` validation
  (`judge._validate_judgement`) requires every cited observation id to be
  live and every pairwise contrast to equal `model_a.position_of(...)`
  exactly (fail-closed). `pairwise`'s first entry must always compare
  top3[0]/top3[1]; its second entry may compare top3[1]/top3[2] **or**
  top3[0]/top3[2] (a live judge sometimes finds the top1/top3 contrast more
  informative than the adjacent one) — both entries are still validated
  against `model_a.position_of(...)` independently of which pair is named,
  so a mismatched contrast or an out-of-`top3` type still fails closed.
- `convergence.decide(...)` classifies `concluded` (same leader two
  judgements running, margin `>= 0.15`, and either no contrast probe remains
  for the top-2 or the last probe barely moved the margin), `undecided`
  (>=12 confirmed events without concluding, or the leader changed more than
  3 times), or `continue`. The planner (`_plan_and_render`) tries, in order:
  an open draft field (unchanged) → an element probe for
  `GateResult.next_probe_targets` → (once a judgement exists and the
  interview has not concluded) a contrast probe for the judgement's top-2 →
  the existing generic forward question. An element probe is only offered
  once the gate's base coverage floor (`min_events`/`min_domains`) is
  already satisfied — asking a probe-bank question after one or two events
  reads as an abrupt jump into a questionnaire, so `_plan_and_render` clears
  `next_probe_targets` while either clause is still missing and falls
  through to the generic forward question instead; a contrast probe is
  unaffected since it only appears once a judgement exists. Among the
  available items for a targeted element, `convergence.select_probe` always
  prefers a `situational_open` item over a `reflective_open` one, falling
  back to `reflective_open` only once no situational item remains for that
  element. The gate's `elements_covered` "probed twice counts as covered"
  clause counts probes actually *asked* for an element
  (`InterviewCoordinator._asked_probe_counts`, resolving
  `progress.asked_probe_ids` through the probe bank), never reflective
  observations recorded on that element. A rendered probe's wording reaches
  `compose`/`validate_expression` as `ExpressionIntent(kind="probe",
  notice=probe.prompt_zh, facts_for_review=<up to 3 recent active facts>)`;
  the fallback is `probe.prompt_zh` verbatim (already validated, situated,
  and label-free at bank-load time). A composed `probe` reply may quote a
  fragment in `“…”`/`"…"` only when that exact fragment appears verbatim in
  `notice` or in one of `facts_for_review`'s field values
  (`_quoted_spans_are_grounded`) — it can never fabricate user history. A
  composed `probe` or `continue_after_fact` reply is also rejected if it
  characterizes the user's style/tendencies/traits (a fixed phrase list:
  像是/似乎/倾向于/说明你/看得出你) instead of restating facts and asking; other
  question kinds (e.g. `field_question`) are unaffected by that guard.
  `ConversationProgress.outstanding_probe`/`asked_probe_ids`/
  `answered_probe_ids` track what was asked; `_check_probe_answer` marks a
  probe answered when the next accepted `event_fact` yields an observation on
  its element, or — for a `reflective_open` probe only, and only on a
  non-event conversational reply — via one bounded synchronous
  `extract_reflection` call; otherwise the probe is cleared without credit
  (one-shot). A reflective answer's observations
  (`ElementObservation.source_kind="reflective_probe"`) carry `confidence`
  scaled by 0.5, `confirmation_id=None`, and a required `anchor_turn_id`
  (the user turn whose text contains `evidence_span`) instead of an owning
  fact; they are never an `EventFact` and are dropped from the profile once a
  live `event_fact` observation covers the same element (dedup). A
  `final_review` composed reply is only required to recap the first 6
  entries of `facts_for_review` verbatim (`validate_expression`'s grounding
  check caps at `facts_for_review[:6]`); interviews with more than 6
  accepted facts are not forced into the fixed numbered-recap fallback just
  because a later fact's wording was paraphrased.
- On completion, `to_safe_dict()["final_report"]` (`None` while the
  interview is open) reports the concluded type or `undecided_between`,
  per-element attitude/dimension counts, uncovered contrast keys, and
  judgement/event counts (`convergence.build_final_report`). This is a
  JSON/CLI-only projection — `inference.candidate_ranking` already exposes
  type codes unconditionally there — so the rendered chat closing text stays
  label-free unconditionally regardless of this. `interview --reveal-type`
  is the only thing gated by it: without the flag nothing type-shaped reaches
  the terminal; with it, one extra `[类型]`/`[未定]` line prints after the
  normal (identical either way) closing reply.
- The probe bank and its background judge/orchestrator dependency degrade
  defensively: `InterviewCoordinator` loads `load_probe_bank()` lazily (only
  when a probe is actually needed) and caches a load failure as "no probes
  available" rather than raising, so a corrupt or absent bank file can never
  break an ordinary turn; `to_safe_dict()`'s `final_report` similarly
  swallows a bank load failure to `None`. A bank item's `prompt_style` may
  also be `"task"` (instructs the respondent to perform a live exercise,
  e.g. 24Q's q14 word-association item, rather than recount or describe a
  past experience); `ProbeBank.select(...)` excludes `"task"` items by
  default and only returns them with `include_tasks=True`, so the planner
  never offers one as an ordinary conversational probe.
- Element observations are extracted off the turn path, in a dedicated call
  per accepted `event_fact`, separate from fact extraction (design amendment:
  embedding `element_observations` in the fact-extraction call starved
  coverage and slowed the already-slowest stage). `FACT_EXTRACTION_JSON_SCHEMA`'s
  `element_observations` is nullable and no longer described in the fact
  extractor's instruction (a fixture that still supplies it keeps working;
  `normalize_provider_payload` maps a provider's `null` to `[]`).
  `ObservationRunner` (`interview/observation_extractor.py`, same
  single-worker-thread shape as `JudgeRunner` but one future per
  `confirmation_id`, since several facts can be accepted in one turn) is
  submitted by `_accept_candidate` for every accepted `event_fact` and
  drained by `_drain_observation_runner`, called first inside
  `handle_user_input`/`submit_narrative`/`start()` (before
  `_drain_judge_runner`, so newly merged observations can open the gate and
  trigger a judge submission in the same drain). A completed result is
  span-verified against the fact's own source turns exactly like an
  accept-time observation (`locate_verbatim_span`, dropping a non-verbatim
  span with `observe("observations", "span_not_verbatim")`) and appended as
  `ElementObservation(source_kind="event_fact")`, audited
  `observations_recorded` (with a `count=` detail) or, on failure,
  `observations_failed` with a safe code — never a user-facing error. A
  result for a fact that was since denied/superseded (not in
  `confirmed_facts.active_facts()`) is dropped silently: its pending id is
  cleared with no observations and no audit event. `InterviewState.
  pending_observation_ids` (additive/defaulted) tracks confirmation ids
  awaiting a result; `to_safe_dict()["pending_observations"]` reports its
  length; on resume, every still-pending id has its request rebuilt from the
  loaded state and re-submitted. `InterviewCoordinator.__init__` defaults
  `observation_extractor` the same way it defaults `judge` (a provider
  client on the fact extractor implies `ProviderObservationExtractor` on
  that same client/model; otherwise `DeterministicObservationExtractor`);
  `close()` shuts down both the judge and observation runners.
- The final review and fact-confirmation fallback wordings (used when no
  composer is configured or a composed reply fails validation) build one
  non-overlapping recap line from `situation`/`actual_action`/`outcome`
  (`renderer._recap_line_for_fact`): a clause already said verbatim in an
  earlier clause (e.g. a real event's `actual_action` restating part of its
  own `situation`) is dropped instead of repeated, the joined line never
  contains doubled punctuation (`。。`/`，，`/`。，`/`；，`), and the line is
  capped at 90 characters by truncating the situation clause with `…`.
  `validate_expression`'s length cap for `kind="final_review"` scales with
  how many facts it must recap (`min(1800, 60 + 130 * len(facts_for_review))`)
  instead of the fixed 300-character cap every other kind uses; the
  grounding check still only requires the first 6 entries to be recapped
  verbatim.
- Prompt role separation (`socionics_agent/prompt_roles.py`): every product-path call sent through `responses.create` carries exactly one system message (instruction verbatim, then any retry note, then the fixed `DATA_NOTICE_ZH` sentence) and one user message holding only the request data via `data_only(request)` (`instruction` and `output_schema` removed, other keys and order unchanged). The schema is enforced by `text.format`, not the prompt. Injected seams (`conversation`, `extract*`, `infer`, plain callables) still receive the full request dict. New provider call sites must use `system_text`/`data_only`; `tests.test_prompt_role_separation` covers all of them.

Regression suites: `tests.test_conversation_first_interview`,
`tests.test_conversation_provider`, `tests.test_fact_gate`,
`tests.test_fact_interview`, and `tests.test_fact_interview_store`.

Additional regressions: `tests.test_mixed_interview`,
`tests.test_interview_review_regressions`, `tests.test_expression_layer`,
`tests.test_present_and_continue`, `tests.test_accepted_fact_correction`,
`tests.test_finish_review`, `tests.test_probe_bank` (covers the shared
`socionics_agent.label_safety.contains_type_label` helper that
`conversation_provider._labels_and_ids_are_safe` delegates to),
`tests.test_element_observations` (element observation ledger acceptance,
restore validation, withdrawal exclusion, and correction rebase),
`tests.test_sufficiency` (the deterministic sufficiency gate),
`tests.test_judge_runner` (judge contract v2 validation and the background
`JudgeRunner`), `tests.test_convergence` (the pure convergence rule, probe
planner core, and final report), `tests.test_deferred_judge_planner`
(coordinator-level: gate-to-judge-to-probe sequencing, judge failure/retry,
convergence outcomes, probe-answer detection including the reflective
fallback, resume resubmission, and `--reveal-type`), and
`tests.test_provider_judge` (`ProviderJudge`'s strict-schema request/response
contract and the coordinator's provider-vs-deterministic judge default
selection), and `tests.test_observation_extractor` (the background
observation-extraction request/runner contract, coordinator-level merge/
span-drop/failure/resume behavior, and the never-blocks-the-turn-path
latency check), and `tests.test_typing_evaluation` (the typing-evaluation
metrics -- `events_to_gate_open`, `events_to_conclusion`, `undecided_rate`,
`leader_reversals`, `margin_trajectory`, `element_agreement`,
`probe_efficiency`, `shadow_agreement_at_1`, `shadow_entropy_trajectory` --
and `scripts/evaluate_typing.py`'s deterministic replay of the three seed
scenarios under `tests/fixtures/typing/`, including a non-empty shadow
entropy trajectory for each seed). Live semantic quality and naturalness
remain unverified and require evaluation beyond injected-provider tests, and
`tests.test_pipeline_bug_sweep` (a statement-only conversational reply
during `awaiting_final_review`, the honoured 0-5
`SOCIONICS_OPENAI_MAX_RETRIES` range, denial refusing an out-of-range
`target_index` instead of falling back, and the observation/judge drain
commit-failure trade-off leaving state unchanged with resume resubmission).
`tests.test_bayes`, `tests.test_shadow_posterior`, and
`tests.test_bayes_calibrate` cover the Bayesian shadow posterior (see
`./element-evidence-pipeline.md`'s Shadow posterior section): the shadow
guarantee (planner/gate/convergence never import `bayes`), recompute/history
behavior, substitution hints, the `:label` command and
`SOCIONICS_REFERENCE_TYPE`, calibration export, and
`scripts/bayes_calibrate.py`'s aggregation. `tests.test_interview_cli_config`
additionally covers the `--reveal-type` shadow-posterior printing block.

## Turn trace

Source: `.trellis/tasks/09-26-turn-trace/{prd,design}.md`. Passive, additive
instrumentation for the web layer's "thinking" panel; never changes
conversational or ledger behaviour, and the CLI's `interview` stderr
diagnostics stay byte-identical whether or not anything below is in use.

- `interview/trace.py` adds nothing to the turn path itself: it is a
  `logging.Handler` (`TraceHandler`) attached to the same
  `socionics_agent.interview.diagnostics` logger the CLI's own stderr
  handler attaches to (both coexist; `ensure_trace_handler_installed()` is
  idempotent like `cli._enable_diagnostics_logging`). Installing it also
  raises the diagnostics logger's level to `INFO` (needed so
  `observe`/`measured` actually build `LogRecord`s at all) and sets
  `propagate = False` on it, exactly like the CLI's own setup: without
  that, a process that never otherwise touches this logger (the web
  server) would suddenly leak every `interview_stage` line up to the root
  logger's own handlers the moment any `TurnTrace` is constructed.
  `unittest.assertLogs` forces its own `propagate=False` for the duration
  of its capture regardless, so this changes nothing for the many existing
  tests that assert against this logger directly. While a `TurnTrace` is
  active for the current `contextvars.ContextVar`-tracked context
  (`TurnTrace.activate(turn_seq, thread_role=...)`), every
  `diagnostics.observe`/`measured` emission — whatever stage it names — is
  captured as a content-free `TraceRecord` (`stage`, `reason`, `attempts`,
  `elapsed_ms`, `at`, `background`, `thread_role`, `turn_seq`); a bare
  `observe(...)` call with no timing keeps `elapsed_ms=0` rather than being
  dropped. Nothing outside `trace.py` needs to know a trace exists: every
  existing `observe`/`measured` call site is unchanged.
- Background attribution: `JudgeRunner.submit`/`ObservationRunner.submit` run
  their worker-thread callable (`_timed_infer`/`_timed_extract`, each newly
  wrapped in `measured("judge_infer")`/`measured("observation_infer")`)
  through `trace.background_context(role)`, which snapshots whatever
  trace/turn_seq is active on the *submitting* thread via
  `contextvars.copy_context()`, overriding `thread_role`/`background` for
  the worker call. A measurement taken inside the worker thread is therefore
  attributed to the turn that *submitted* the background job, never
  whatever turn happens to be running in the foreground when the call
  actually completes; when nothing is active at submit time (a resume-time
  resubmission inside `InterviewCoordinator.__init__`, or any CLI run), this
  is a no-op and the worker emits no trace records, exactly as before this
  child existed.
- Planner hook: `InterviewCoordinator.__init__` takes an optional `on_plan`
  constructor keyword (`Callable[[GateResult, ProbeItem | None], None]`,
  no-op default) invoked from `_plan_and_render` immediately after
  `select_probe`'s result is known (`None` when no bank is loaded or nothing
  was selected). It is a pure side effect with no return value read; the
  main session's own `tests.test_turn_trace.OnPlanCaptureAndParityTests`
  proves byte-identical state/response between a run with the hook set and
  one without.
- `turn_total`: `start`, `submit_narrative`, and `handle_user_input` are each
  wrapped by a module-level `_timed_turn` decorator (`orchestrator.py`) that
  times the *call*, not the body — no method needed re-indenting and no
  control flow changed. `handle_user_input` (`natural_flow.py`) calls
  `coordinator.submit_narrative(...)` for an `event_contribution`/`mixed`
  route, so one logical HTTP turn can reach `_timed_turn` twice on the same
  call stack; the decorator is re-entrant (a `threading.local` depth
  counter), so only the outermost call on the current thread is timed —
  exactly one `turn_total` record exists per processed turn regardless of
  whether it took the nested `submit_narrative` path
  (`tests.test_turn_trace.TurnTotalTests`).
- New stage coverage closed by this task (see `09-26-turn-trace/implement.md`'s
  "Stage audit" for the full list and line numbers): `judge_infer`,
  `observation_infer` (the actual worker-thread provider calls, previously
  only their near-instant submit/poll scheduling was timed), `turn_total`,
  `gate_evaluation` (both call sites), `probe_selection`, `store_commit`
  (wraps `PrivateInterviewStore.save`), and real `elapsed_ms` added to the
  pre-existing `draft_response`/`local_grounded_question` marker. No
  existing `(stage, reason)` pair was renamed or removed.
- Web persistence (`web/run_registry.py`): one `TurnTrace` per `RunHandle`,
  built alongside its coordinator and wired in as `on_plan=trace.record_plan`.
  Activated as `trace.activate(0, thread_role="turn")` around
  `start(persist_opening=True)` in `_build_handle` (a pseudo-turn naming the
  coordinator build/resume itself, distinct from any real client turn, which
  start at seq 1) and as `trace.activate(seq, thread_role="turn")` around
  `handle.coordinator.handle_user_input(text)` in `_process_turn`. After each
  activation, `_persist_turn_trace` diffs `before`/`after` state
  (`TurnTrace.snapshot`) and drains the buffered records (`TurnTrace.drain`).
  Every drained record — this turn's own plus any *late* one, i.e. a
  judge/observation call submitted by an earlier turn that only finished
  mid-way through this one — is appended, in arrival order and each tagged
  with its true `turn_seq`, to `<run dir>/trace.jsonl` via `_append_trace_jsonl`
  (a true `O_APPEND` write, `0600`, never a read-modify-rewrite of the whole
  file). This turn's own `<run dir>/thinking/<seq>.json` (`{seq,
  sequence_before, sequence_after, timings, internals, summary}`,
  owner-only — contains evidence spans and fact text), though, is written
  through the store's atomic-write helper with `timings`/`summary` filtered
  to only the records whose `turn_seq == seq`: a late record is never
  written back into an earlier turn's already-persisted file. A capture or
  persistence failure is logged `observe("trace", "failed")` and swallowed:
  a trace must never be the reason a turn fails.
- `GET /api/runs/{run_id}/trace?after_seq=<n>&after_record=<k>`
  (`web/trace_api.py`, owner-only through `runs.owned_run`) reads
  `thinking/*.json` files with `seq > after_seq` (the default `after_seq=0`
  therefore excludes the seq-0 build/resume pseudo-turn, matching every
  other `after`-style cursor in this service) and the full `trace.jsonl`
  ledger, returning `{turns: [{seq, timings, summary, internals?}], records,
  records_total, visibility}`. A turn's `timings` is exactly what its own
  file holds (own-turn records only, per the write-time filter above); its
  `summary` (`trace.summarize_turn`) is instead recomputed at request time
  over that file's own records unioned with every `trace.jsonl` record
  sharing the same `turn_seq` (deduplicated by exact content — the file's
  own records are always already a subset of `trace.jsonl`'s, so this is a
  defensive union, not two independent sources of truth) — so a late
  arrival still counts in `{total_ms, provider_calls, slowest_stage}` even
  though it was never written back into that turn's own file.
  `slowest_stage` excludes `turn_total` itself (it always nests every child
  stage and would otherwise trivially "win"). `records` is `trace.jsonl`
  parsed to dicts, sliced after the `k`-th line (`records_total` is the
  full line count, so a client's next poll can pass `after_record=<the
  records_total it just saw>` to get only what's new since); every field in
  a record is already content-free, so `records` is included regardless of
  visibility mode, unlike `internals`. Visibility is
  `config.thinking_panel_mode()` (`SOCIONICS_WEB_THINKING_PANEL`, default
  `full`): `full` includes `internals`, `timings` omits it, `off` refuses
  the endpoint outright (403 `thinking_panel_disabled`) before touching the
  filesystem.

Regression suites: `tests.test_turn_trace` (runtime-side: handler capture
and content-free key set, `ensure_trace_handler_installed`'s level/propagate
handling, re-entrant `turn_total` on a turn that reaches `submit_narrative`,
`judge_infer`/`observation_infer` background attribution including the
no-active-trace-at-submit no-op case, `on_plan` capture/reset-per-turn and
behaviour parity, snapshot diffing on both a real accepted-fact coordinator
run and hand-built states, and `summarize_turn`) and `tests.test_web_trace`
(persistence of `trace.jsonl` and `thinking/*.json` after real fake-adapter
turns including a full gate-opening-then-judgement-drain flow, a late
background record excluded from its own turn's file but folded into that
turn's recomputed `summary` and delivered via `records`, `after_record`
pagination returning only new lines, `trace.jsonl` growing by true append
with owner-only `0600`/`0700` permissions throughout, API visibility modes
including 403 for `off`, non-owner 404, `after_seq` filtering, and the
stage-set parity between one fake turn processed through the registry and
the same turn driven directly on a coordinator with the CLI's stderr
formatter attached).

## Free-conversation flow (default web/CLI path)

Task `11-30-free-conversation-interview`. `FreeInterviewCoordinator` (`interview/free_coordinator.py`, subclass of `InterviewCoordinator`; pure helpers in `interview/free_flow.py`) is what `factory.py`, the web run registry and the CLI build. The fact-gated `InterviewCoordinator`, `natural_flow` and their tests remain in code but are no longer wired; the sections above describe that legacy path unless they say otherwise. No feature switch exists.

- **Per-turn order**: input guardrails (rules, then the optional judge beside routing; unchanged) → intent route (few-shot; unchanged) → `finish` enters review, any other route is only a hint → interviewer (one synchronous call) → the single output check → reply → the dialogue is submitted to the analyst in the background.
- **Analyst** (`interview/analyst.py`, `analyst_runner.py`): runs off the turn path like `JudgeRunner`; the interviewer uses the latest finished analysis, so it lags about one turn (`internals.analyst.status` `stale`/`failed`/`absent` says so; failure never blocks a reply). Structured output: `leaning`, `key_evidence`, `unresolved`, `next_intent {learn, kind_of_experience, anchor}`, `enough_to_type`. It uses MCP tools (theory search plus `probe_intents`, at most `MAX_TOOL_CALLS = 4`, `ANALYST_TIMEOUT_SECONDS`). `key_evidence` quotes must be verbatim user text, otherwise the entry is dropped. `leaning` goes only to the notebook's technical details: it never reaches the interviewer prompt, the panel document or the user. A topic the user declined must not appear in `unresolved` or `next_intent`. The latest analysis, including `retrieved_passages` (at most 8), lives in `progress.analysis`.
- **Interviewer** (`interview/interviewer.py`): a friendly, curious conversation partner; may react and share a response, asks at most one question and need not ask every time; turns `next_intent` into a natural question (anchored on what the user already said first, otherwise a concrete everyday experience). It never advises, counsels, diagnoses, judges character, names types or theory, or invents user history; advice requests are gently steered back, declined topics are dropped without pushing. Output `{reply, used_intent, reply_kind}` with `reply_kind` in `follow_up|new_story|acknowledge|wrap_up_offer`. The only hard check is no type label or internal id (`_labels_and_ids_are_safe`): one rewrite with `REWRITE_NOTE`, then `FALLBACK_REPLY`. A wrap-up is offered when the analyst says `enough_to_type` or after `MAX_USER_TURNS = 20` user turns, with a `WRAP_UP_COOLDOWN_TURNS` pause after a declined offer; the user can finish at any time.
- **Review (HITL)**: `finish` moves the run to `awaiting_final_review` and writes 3-5 one-sentence "things I noted" (user's own content only) into `progress.review = {items: [{item_id, text, removed}], confirmed}`. Commands: `:review_remove <item_id>` marks an item removed; `:review_confirm` confirms and completes the run (the report hook fires). Plain text during review is a correction: it is recorded in the dialogue and the items are regenerated. Removed items stay out of the panel's summary block; the user's words stay in the dialogue. `:continue` and crisis pause are unchanged.
- **Trace `internals`**: `analyst {status, learn, kind_of_experience, anchor_quote, unresolved, tool_calls[{tool, query}], enough_to_type, leaning}` (the analysis the interviewer actually used) and `interviewer {reply_kind (also "review"), used_intent, repaired}`, next to the existing `guardrail`, `route_kind`, `route_examples`.
