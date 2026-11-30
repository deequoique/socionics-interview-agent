# Conversation-First Interview Acceptance Matrix

This is a reviewer checklist for the main coordinator. Each trajectory is an
observable contract, not an implementation prescription. `handle_user_input`
is the public natural-language boundary; `submit_narrative`, `verify`, and
`InterviewCoordinator.resume` remain useful for low-level/API contract tests.

## Provider boundary

- **Production gate:** conversation routing and contextual expression must use
  the structured semantic provider contract. The provider may classify intent,
  but it must not write `ConfirmedFacts`, confirm candidates, or invoke theory
  directly. Invalid, unavailable, or schema-invalid provider output
  must take a safe conversational/clarification path and leave durable evidence
  unchanged. Valid semantic routes proceed without a self-reported confidence
  score; ambiguous intent uses clarification, not a numeric threshold.
- **Offline gate:** regex routing and `DeterministicFactProvider` are allowed
  only as deterministic fixtures for state-machine, persistence, privacy, and
  verifier tests. Passing fixture tests does not establish production semantic
  quality, paraphrase coverage, or bilingual intent recognition.
- Provider-backed acceptance should inject a fake structured provider with
  explicit responses and failures; do not use keyword matching as evidence that
  the production provider requirement is met.

## Trajectories

| ID | Conversation trajectory | Required invariant / observable result | Likely test location |
|---|---|---|---|
| A1 | Start a new session: `最近工作里有什么让你印象深刻的小事？` | Opening contains one concrete everyday question, no four-field checklist, IDs, JSON, or assumption that an event exists. | `tests/test_conversation_first_interview.py`; coordinator `start()`/renderer contract |
| A2 | `Can you explain what this means?` then `给我几个想法` | Pure explanation/idea requests receive relevant replies; no extraction, candidate, theory call, or ledger mutation. Paraphrases, Chinese/English, and short fragments must behave alike. | `tests/test_conversation_first_interview.py`; injected extractor/theory/semantic provider spies |
| A3 | `我买了一个新键盘` -> `for my desk` -> `后来发现不合适` | Fragment becomes one scoped draft. Ask exactly one grounded missing detail at a time; do not invent motive/outcome or enter confirmation dead end. Later turns enrich the same event. | `tests/test_conversation_first_interview.py`; draft/progress tests in coordinator |
| A4 | `项目提前了` -> `I rearranged my work` -> `时间不够` | Mixed-language, fragmentary contributions build one event and retain source turn IDs. Unrelated facts are not merged into it; absent fields remain absent rather than placeholder prose. | `tests/test_conversation_first_interview.py`; `tests/test_fact_interview.py` for candidate/provenance |
| A5 | `我想聊旅行，不是这件事` while a complete candidate is pending | Topic switch suspends unfinished work, invalidates the current assent target, and does not confirm, deny, or edit any candidate. Reply naturally on the new topic. | `tests/test_conversation_first_interview.py`; coordinator progress/state tests |
| A6 | User alternates `yes`, `嗯`, `sure`, `可以` after one displayed summary | Assent is bound only to the one displayed candidate/version and presentation turn. It must never batch-confirm the pending queue or an older target. Ambiguous/unscoped assent asks for clarification and leaves facts unchanged. | `tests/test_conversation_first_interview.py`; `tests/test_fact_interview.py` verifier history/turn IDs |
| A7 | Two candidates are pending while one canonical summary is visible; user says `确认` / `confirm` | Confirm exactly the bound visible candidate. Leave every hidden candidate pending; do not batch-confirm or select from queue order. Without a visible binding, return a safe clarification/error and leave all facts unchanged. | `tests/test_conversation_first_interview.py`; coordinator `handle_user_input` |
| A8 | User says `不对，结果不是按时完成，是延期了` after a displayed candidate | Natural correction creates a revised, unconfirmed version, presents it again, and requires fresh assent. Original history/provenance remains; old confirmation binding cannot confirm the revision. | `tests/test_conversation_first_interview.py`; `tests/test_fact_interview.py` correction/inference invalidation |
| A9 | Confirm a fact, then correct an active outcome | Correction invalidates affected inference and removes stale theory output until the revised fact is verified. Corrected content must cite eligible user source turns only. | `tests/test_fact_interview.py`; theory/inference assertions |
| A10 | Complete candidate pending confirmation, then restart and call `InterviewCoordinator.resume(...)`; continue with `yes` | Resume preserves topic, draft, pending candidates, presentation scope, and conversation context. It must re-present the pending target before accepting assent; no old generic `yes` targets an unrelated prompt. | `tests/test_fact_interview.py` resume tests; `tests/test_fact_interview_store.py` |
| A11 | User replies `I don't know`, `不确定`, `不方便说`, or `先跳过` to a missing detail | An explicit unavailable answer is handled without fabricated facts, forced extraction, or implicit denial. The draft remains safe/suspended as appropriate; one useful next step or pause is offered. Emotional support or a pause request alone must not set an unknown field status. | `tests/test_conversation_first_interview.py`; `tests/test_conversation_provider.py`; coordinator support/pause tests |
| A12 | User says `换个话题`; assistant asks a new question; user answers `yes` | Assistant/control turns are not evidence. A generic assent after a topic change cannot confirm the suspended candidate; only the newly displayed, explicitly scoped target may be verified. | `tests/test_conversation_first_interview.py`; `Dialogue.source_user_turn_ids` and verifier tests |
| A13 | User asks a mixed turn: `解释一下这个想法，同时我买了键盘` | Conversation portion gets a relevant reply while factual content remains eligible for scoped extraction. No theory runs from a draft; no conversational wording becomes evidence. | `tests/test_conversation_first_interview.py`; injected routing/extractor spies |
| A14 | English correction: `No, the outcome was delayed`; Chinese confirmation: `对，就是这个版本` | Intent recognition is language-agnostic at the production semantic boundary. Correction and later assent apply to the same displayed version only, with renewed binding after correction. | Provider contract tests near `conversation.py`; coordinator acceptance test |
| A15 | Semantic provider returns malformed JSON, unknown intent, timeout, or raises `AdapterError` | Safe fallback/clarification is natural and bounded. Durable state, pending IDs, confirmed facts, audit privacy, and inference state remain unchanged; no provider failure becomes confirmation. Valid event/conversation/assent routes need no confidence score. | Provider failure tests in `tests/test_conversation_provider.py`; extractor/theory adapter failure tests |
| A16 | Provider receives dialogue containing assistant question, control text, and verification text | Provider payload may use context, but only user narrative turns are eligible provenance. Assistant/control/verification text cannot become an independent fact source or be copied into confirmed evidence. | `tests/test_conversation_first_interview.py`; `models.py` `Dialogue.source_user_turn_ids`; `tests/test_fact_interview.py` |
| A17 | Inspect `safe_summary()` after private Chinese/English narrative and correction | Safe summary/audit output contains IDs, statuses, and error codes only where intended; raw narrative, correction text, and sensitive source quotes stay in the private narrative store, not safe output. | `tests/test_fact_interview.py`; `tests/test_fact_interview_store.py` |
| A18 | Failure during extraction, confirmation persistence, or theory after a valid confirmation | Transactional boundary keeps the previous durable state loadable. No half-confirmed candidate, stale inference, or lost draft is exposed; retry/resume follows the last committed presentation scope. | `tests/test_fact_interview.py`; `tests/test_fact_interview_store.py` |
| A19 | CLI user enters ordinary natural text, Chinese/English assent, correction, and topic switch | CLI delegates normal lines to coordinator routing and does not require an ID/JSON gate. Explicit low-level commands remain compatible; legacy 24Q behavior/checkpoints remain unchanged. | `tests/test_interactive_cli.py`; CLI coordinator integration tests |
| A20 | Run the same A1-A14 corpus with deterministic regex fixture, then with semantic provider fixture | Regex fixture proves deterministic offline state transitions only. Semantic fixture proves structured provider request/response without confidence, unknown-intent handling, bilingual paraphrase intent, and provider failure policy. Neither fixture is accepted as a substitute for the other gate. | `tests/test_conversation_first_interview.py`; provider adapter contract tests |

## Review gates

- [ ] Every natural turn has exactly one routing outcome: conversation,
  contribution, verification, correction, support, or topic switch; mixed
  intent may produce both a reply and a scoped contribution without merging
  their evidence paths.
- [ ] No draft, raw chat, assistant text, or pending candidate feeds theory;
  only active `ConfirmedFacts` do.
- [ ] Every confirmation has an immutable candidate/version and presentation
  turn binding; corrections and topic changes invalidate the old binding.
- [ ] Provider failures are tested with durable-state equality before/after,
  not only response text assertions.
- [ ] Offline regex results are labeled fixture coverage in review reports;
  production acceptance requires the semantic provider contract and its
  failure/privacy tests.
