# Implementation Handoff

## Changes

- `progress.py`: typed optional event fields, active/suspended drafts and candidate
  queues, exact mixed-message source spans, private
  topic/question scope, immutable candidate/revision/digest/presentation binding.
- `conversation.py` / `conversation_provider.py`: deterministic offline fixture
  versus strict production semantic routing and contextual expression contracts.
  Production auto-wires from the provider extractor; no theory/ledger authority.
- `natural_flow.py`: natural assent and denial for one visible version; revised
  candidates requiring renewed assent; active correction withdrawal; support,
  topic switches, and review/draft resumption without extraction.
- `orchestrator.py` / `extractor.py`: source-scoped accumulation, truthful missing
  fields, complete-candidate promotion, preserved pending queues, transactional
  presentation and resume. Explicit verification APIs retain their semantics.
- `models.py` / `store.py`: default-compatible private progress persistence and
  restore checks for sources, content, and presentation turns; safe output omits it.
- `candidate_validation.py` / `compatibility.py`: recursive full provider schema
  validation before normalization, domain metadata checks, and recovery of legacy
  incomplete confirmation queues. `jsonschema>=4.23,<5` is a declared dependency.
- `renderer.py` / `cli.py`: one question, one faithful confirmation summary,
  no IDs/source metadata in confirmation prose, and unified natural dispatch.
- Regression suites cover fragments, source isolation, topic/support interruption,
  correction, queue scope, resume, save/provider failure, privacy, and CLI assent.

## Acceptance Status

A1-A19 have focused contract coverage, including mixed input, the initial four
P2 reproductions, and the final two P2 findings. A20 has distinct offline and structured-provider suites, but not
a complete duplicated bilingual A1-A14 corpus. No live-provider quality claim
is made, and no live paid providers were invoked.

A13 is implemented. Typed mixed routes select distinct, verbatim conversational
and factual spans. The original message stays non-evidence; extraction receives
only the factual excerpt. Exact parent-turn offsets are retained and validated
on restore. The answer and event follow-up commit atomically. Generated answers
stay separate from the deterministic confirmation presentation; they cannot
confirm a candidate or supply inferred evidence.

Fact-eliciting draft wording is application-rendered from the requested missing
field. The provider can only select an optional exact whole user-source quote
from the active scope; it cannot supply questions or factual premises. Extra
prose keys, altered fields, fabricated quotes, and substrings omitting source
context/negation are rejected. Invalid selections use the unquoted field question.
Flexible conversational expression remains separate; live semantic routing and
naturalness remain unverified. Support/skip suspends unfinished work.

## Reviewer Fixes

- Malformed partial metadata (including missing IDs and invalid confidence
  types) is rejected before any state mutation.
- Legacy incomplete pending candidates recover into drafts on resume/start/review.
- `:correct ID []`, `3`, `null`, and string payloads return recoverable errors;
  CLI tests verify subsequent valid confirmation commands still work.
- Topic switches suspend old candidate IDs. Confirming B no longer restores A
  or blocks B's inference; A returns only via explicit review/ID action.
- Fresh valid pending and active correction tests inspect the actual revised
  state offered to a failing save, then assert full rollback.
- Full provider schema validation rejects omitted `candidate_kind` and unknown
  `fact.unsupported`, as well as missing/extra keys at every nested object tested
  in complete and partial payloads. Structured legacy parsing still works.
- The exact unsupported price/return question is rejected, even with a valid
  source quote. Tests verify application-rendered questions for all four fields.

## Validation

- Focused command in `implement.md`: 135 passing tests.
- `python3 -m unittest discover -s tests`: 365 passing tests.
- `python3 -m compileall -q socionics_agent tests`: passed.
- `git diff --check`: passed.
- Interview help smoke: passed; legacy 24Q compatibility text retained.
- Static synthetic evaluator: passed; report at
  `/tmp/conversation-first-interview-evaluation.json`. This validates evaluator
  contracts, not runtime/live-model naturalness or fact accuracy.

The earlier help assertion was fixed for argparse line wrapping. The contextual
question addition required updating one scripted provider's response sequence.
Both focused and full suites are green. No configured lint/type-check command exists.
No agents were spawned, no commits were created, and unrelated AGENTS.md,
quality-guidelines.md, and docs/diagrams changes were preserved.
The parent instructed this implementation agent not to commit. The parent still
owns independent review and presenting the project's commit plan for user approval.
