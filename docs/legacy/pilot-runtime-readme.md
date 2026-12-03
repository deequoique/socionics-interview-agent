# Historical runtime notes (not part of the graded submission)

> This was the project README before the CA6123 free-conversation interview. It documents the earlier 24-question and fact-gated runtime, the LangGraph path and their evaluation harness. That code is kept for reference and its tests still run, but it is not what we submit for grading. The current system is described in the top-level README.md.

# Socionics Agent Pilot

This repository contains the local A1-skeleton for the Socionics pilot. It is
deliberately an agent runtime and evaluation harness, not a production
classifier. The new runtime boundary uses a compiled LangGraph graph around
the provider-neutral state/tools domain: the Agent emits small tool calls,
while the workflow owns the frozen 24Q bank,
reversible candidate ledger, evidence references, durable batch-analysis state,
assessment policy, and atomic checkpoints.

## Run locally

```bash
python3 -m unittest discover -s tests -v
python3 -m socionics_agent demo
python3 -m socionics_agent single-turn-check
```

### LangGraph runtime and local Agent Server

Install the base package for the compiled graph and SQLite checkpointer. Add
the server extra when developing a future Web client:

```bash
python3 -m pip install -e .
python3 -m pip install -e '.[server]'
langgraph dev --no-browser --host 127.0.0.1 --port 8123
```

The graph is registered as `socionics_a1` in `langgraph.json`. The local Agent
Server exposes thread/run APIs and SSE streaming; its API documentation is at
`http://127.0.0.1:8123/docs`. The development server has no production auth and
must remain bound to localhost. A future Web frontend should consume the
versioned graph `custom` events rather than request `updates` or parse internal
checkpoint state. The `updates` stream is an operator/debug surface and may
contain private graph state.

LangGraph checkpoints use a new `a1-langgraph.v1` state identity. Pre-graph
`*.checkpoint.json` files are intentionally unsupported and are not migrated.
The CLI remains supported, and supported A1 CLI and Agent Server paths use the
compiled graph. The explicit `legacy-interactive` command remains available
only as a diagnostics, parity, and rollback oracle.

The default terminal flow is graph-native (`graph-interactive` is an alias):

```bash
python3 -m socionics_agent interactive \
  --adapter openai \
  --checkpoint-dir data/checkpoints-langgraph \
  --respondent-id local_respondent_01

# Resume the same LangGraph thread after :pause or process restart.
python3 -m socionics_agent interactive \
  --adapter openai \
  --checkpoint-dir data/checkpoints-langgraph \
  --respondent-id local_respondent_01 \
  --resume
```

This command stores graph and redacted domain snapshots in `langgraph.sqlite`,
pauses at a LangGraph answer interrupt, and resumes with
`Command(resume=...)`. `:back` forks from the prior answer interrupt in graph
checkpoint history. The old implementation is available only through the
explicit `legacy-interactive` rollback command.

For Web integration, create a UUID thread with `POST /threads` and `{}`, then
start a run by POSTing this body to
`/threads/{thread_uuid}/runs/stream`:

```json
{
  "assistant_id": "socionics_a1",
  "input": {
    "request": {
      "operation": "live_assessment",
      "run_id": "web_run_01",
      "respondent_id": "respondent_01",
      "adapter": "fake",
      "mode": "threshold-stop"
    }
  },
  "stream_mode": ["custom"],
  "durability": "sync"
}
```

After the `answer_required` interrupt, resume the same thread by POSTing:

```json
{
  "assistant_id": "socionics_a1",
  "command": {
    "resume": {
      "schema_version": "a1-answer-submission.v1",
      "question_id": "q01",
      "submission_id": "submission-opaque-01",
      "answer": "respondent answer"
    }
  },
  "stream_mode": ["custom"],
  "durability": "sync"
}
```

The verified response returns a safe `run_paused` custom event and interrupts
again with the next `answer_required` payload. The `question_id` must match
that interrupt and `submission_id` is an idempotency key; resubmitting the same
envelope does not advance the run again. A bare string is accepted only by the
local CLI compatibility wrapper. Browser clients must not
subscribe to `values`/`updates` or call state/debug endpoints as end-user APIs;
those are private operator surfaces. Agent Server UUID thread IDs are
transport IDs and need not equal local CLI run IDs.

The demo uses synthetic text and a deterministic fake adapter. It requires no
network access, model SDK, or API credential.

### Fact-gated interview (new entry point)

The new three-layer runtime is started with `interview`. It is the only CLI
entry point in this repository that represents the fact-gated interview
architecture:

```bash
python3 -m socionics_agent interview --run-id local_fact_interview
```

The `interview` command keeps only per-invocation flags (`--run-id`,
`--resume`, `--json`, `--output`); every operational setting lives in an
environment variable read through `socionics_agent/config.py` -- copy
`.env.example`, or run `python3 -m socionics_agent config` to see the
effective value and source (shell environment, a local `.env` file, or
default) of every one, with secrets masked; every CLI subcommand loads a
local `.env` first, without overriding an already-exported shell variable.
`SOCIONICS_INTERVIEW_ADAPTER` (default `openai`) selects the
conversation/extraction/theory adapters: `fake` is an offline fixture;
`openai` uses structured semantic routing and contextual expression with the
configured provider, alongside extraction and theory adapters, and falls
back to `fake` with a one-line notice when `OPENAI_API_KEY` is not
configured. Ordinary conversation, uncertainty, and topic changes do not
require fact extraction. Short event fragments accumulate privately until
complete.

A complete event is accepted as soon as it is told (present-and-continue):
there is no read-back confirmation prompt and no need to say "yes". The
assistant reflects a short clause of it and keeps asking one forward
question. You can still object at any time — "不对，其实是…" replaces the
event with a new accepted version, and a bare denial withdraws it and asks
what actually happened; either can target one of the last few events you
told, not only the newest. Say `结束`/`差不多了` (or `:finish`) to get a final
recap of everything accepted, with one chance to correct it before the
interview completes. Explicit commands remain available for API-compatible,
non-natural verification of a still-pending draft/candidate:

```text
:confirm <candidate_id>
:deny <candidate_id>
:correct <candidate_id> {"outcome":"..."}
:retry
:finish
:pause
```

Use `--resume` with the same checkpoint directory and run ID after a pause or
provider failure. A pending candidate from that explicit path (or an older
checkpoint) is re-presented before natural assent can verify it. The
checkpoint is private fact-gated state, and `--json` or `--output` emits only
a safe summary without raw narrative text.

Mixed requests have separate conversational and verbatim factual spans: only
the latter reach extraction. Fact-eliciting questions carry the actual
missing field and, when available, an exact whole user-source quote chosen
locally; a provider only phrases the question and cannot choose the field or
add factual premises. Invalid selections use a local fallback wording.
Provider extraction output is recursively checked against its complete JSON
schema before normalization. Skipping or changing topics suspends unfinished
work; it is not silently reintroduced after another event is accepted.
Offline and injected-provider tests do not establish real-model conversation
quality.

The existing `interactive`, `graph-interactive`, and `legacy-interactive`
commands remain legacy 24Q compatibility/parity paths. They are not the new
three-layer product entry point, do not migrate old checkpoints, and do not
auto-confirm old 24Q data. No claim is made here that the legacy A1 path has
been migrated to the fact-gated runtime.

### Web service

An optional FastAPI + uvicorn web service ships alongside the CLI, serving
its API and the static frontend from the same process:

```bash
python3 -m pip install -e '.[web]'
python3 -m socionics_agent serve
```

The same process also serves a small static frontend under
`socionics_agent/web/static/` (plain HTML/CSS/ES modules, no build step,
no CDN): a login page, an interview page (a pre-start panel for the
optional questionnaire import/prior-result/demographics fields, the chat
itself, and a collapsible "thinking" panel fed by the turn trace), and a
history page with report cards. Try it end to end offline with the fake
adapter and the development log sender, reading the printed verification
code from stderr:

```bash
SOCIONICS_INTERVIEW_ADAPTER=fake SOCIONICS_CODE_SENDER=log python3 -m socionics_agent serve
```

Host, port, and the data directory are environment variables, not flags --
see `python3 -m socionics_agent config` and `.env.example`. `serve` always
runs a single worker: the interview run registry is in-memory and does not
survive a second process. `socionics_agent` and its CLI import cleanly
without the `web` extra installed; only `socionics_agent.web` (and
therefore `serve`) requires it, and importing it without the extra raises a
clear error naming the install command above.

Login has no passwords: a client requests a 6-digit verification code for an
email address and verifies it within 10 minutes. Codes are printed to
stderr by the development-only log sender (`SOCIONICS_CODE_SENDER=log`,
the default); a real deployment switches to `SOCIONICS_CODE_SENDER=smtp` and
the SMTP variables in `.env.example`. Every state-changing request (`POST`,
`PUT`, `DELETE`) under `/api` must carry `X-Requested-With: soc-web`, or it
is rejected with 403 `csrf_header_missing` -- the frontend is same-origin
only, and this service never emits CORS headers.

A logged-in, consented user starts an interview with `POST /api/runs` and
exchanges turns through `POST /api/runs/{run_id}/turns`; each turn is queued
and processed off the request path (a slow provider call never ties up an
HTTP connection), and `GET /api/runs/{run_id}/transcript` reads the result,
optionally long-polling for it. A user who closes the tab and comes back
later simply keeps talking to the same run: its coordinator (and the
in-memory record of whether it is mid-turn) lives in the single process's
run registry while active, a background sweeper closes one that has sat
idle past `SOCIONICS_WEB_RUN_IDLE_SECONDS`, and the next request against
that run id transparently rebuilds it from its private, per-run checkpoint
under `SOCIONICS_CHECKPOINT_DIR` -- the same store the `interview` CLI
command itself resumes from. Nothing about a run is ever kept only in the
browser. The database (`SOCIONICS_WEB_DIR/app.sqlite3`) never holds
transcript, questionnaire, or report text; only the private checkpoint does.

A user who already completed the 24-question questionnaire can import it when
starting a run: `POST /api/runs` accepts an `import_file` (`.docx`/`.txt`,
2 MB) or `import_text` (60,000 characters) multipart field. The answers are
parsed with the same question-marker rules as the calibration corpus, kept
only in the run's private directory (`import.json`), turned into
questionnaire-source element observations by a background job so the
interview concentrates on what the questionnaire did not cover, and
acknowledged by a fixed sentence in the opening line. An unparseable text is
kept as free text for the report and the interview simply proceeds.

When a run finishes, a background job (`SOCIONICS_REPORT_ENABLED`, default
on) reads the same private, per-run document -- questionnaire import plus
interview turns and accepted events, masked of any type code -- with a
provider "document typer" `SOCIONICS_REPORT_SAMPLES` (default 5) independent
times, and turns the votes into a report card: a judged (or, below
`SOCIONICS_REPORT_MIN_SHARE`, "leaning") type with a Chinese display name,
reasons quoted verbatim from the respondent's own words, and the vote share
as a plainly-labelled probability. `GET /api/runs/{run_id}/report` answers
202 while it is generating, 200 once ready, and 404 if report generation is
disabled outright; the interview's own observation-based verdict is
untouched and still only reachable through the thinking panel/trace, for
comparison.

### Interactive CLI

Run the local terminal questionnaire with the approved question bank:

```bash
python3 -m socionics_agent interactive \
  --adapter openai \
  --reasoning-effort low \
  --checkpoint-dir data/checkpoints-interactive \
  --respondent-id local_respondent_01 \
  --output data/runs/my-result.json
```

Answers are multiline drafts. Finish the text, start a new line, type `:submit`
by itself, and press Enter; only then does the model analyze the evidence and
select the next question. While drafting, use `:clear` to start over or
`:pause`/`:quit` to stop without submitting the draft (the run checkpoint is
kept, but the unsubmitted draft is not saved). At the following question, use `:back` with
an empty draft to restore and edit the previous answer; the discarded decision
is retained only in the local checkpoint history for recovery/audit. Resume a
paused run with:

```bash
python3 -m socionics_agent interactive \
  --adapter openai \
  --checkpoint-dir data/checkpoints-interactive \
  --respondent-id local_respondent_01 \
  --resume
```

Use `--json` for a single machine-readable result on stdout; prompts remain on
stderr. OpenAI mode uses the Responses streaming API and prints safe lifecycle
progress plus the structured tool-decision JSON as it is generated. The
`source_quote` value is replaced in the terminal preview so the respondent's
answer is not echoed; observations, candidate references, ranking, and next
question remain visible. It never prints private chain-of-thought. Exit codes are
`0` for completion, `2` for a saved pause or user interrupt, `3` for invalid
arguments/checkpoint data, and `4` for provider, runtime, or persistence
failure. The default/OpenAI mode requires the optional SDK and local API
credentials described below. Use `--adapter fake` for deterministic, no-network
testing. Graph checkpoints are private operational data and must remain local.
The domain snapshot recursively redacts respondent text, and submitted answers
never enter the graph request. Live answers and replay cases use bounded,
expiring, thread-scoped process-memory hand-offs; checkpoints contain only safe
metadata and opaque random tokens. A replay source must be supplied again after
a process restart or hand-off expiry. State/debug access still requires
authentication and per-thread authorization in any future deployment. The
`data/checkpoints*` directories are ignored by Git.

In the current single-turn protocol, the model does not choose numeric scores
or submit candidate updates. It extracts answer-grounded observations and their
candidate scopes; the runtime deterministically applies the evidence and
derives support/counterevidence links and score changes. A semantic decision
can be repaired up to four times after the initial submission. Checkpoints from
the earlier protocol are intentionally
incompatible: start with a new respondent ID instead of silently reusing the
old scoring ledger.

## Theory knowledge MCP server

A read-only stdio MCP server over the project's own theory material (`docs/theory/`, `data/rules/`, probe metadata). Tools: `search_theory`, `get_element`, `get_model_a_position`, `get_type_profile`.

```bash
python3 -m pip install -e '.[mcp]'
python3 -m socionics_agent.knowledge.mcp_server        # stdio
npx @modelcontextprotocol/inspector python3 -m socionics_agent.knowledge.mcp_server
```

## OpenAI adapter

The optional OpenAI adapter uses the Responses API with strict Structured
Outputs and `store=False`. Install the official SDK, then export credentials in
your local shell. Never place a real key in this repository.

```bash
python3 -m pip install -e '.[openai]'
export OPENAI_API_KEY='...'
export SOCIONICS_OPENAI_MODEL='gpt-5.6-luna'

# One synthetic request checks credentials, model access, and output schema.
python3 -m socionics_agent openai-check \
  --question-bank data/question-banks/core_24q.v1.json

# The legacy whole-response adapter/replay remains available for migration
# tests, but is not the A1 acceptance path.
python3 -m socionics_agent replay agent-visible.jsonl \
  --adapter openai \
  --question-bank data/question-banks/core_24q.v1.json \
  --include-reasoning \
  --output data/runs/development-smoke.json

# A1 tool-calling replay (result is checkpointed in LangGraph SQLite).
python3 -m socionics_agent tool-replay agent-visible.jsonl \
  --adapter openai \
  --question-bank data/question-banks/core_24q.v1.json \
  --checkpoint-dir data/checkpoints \
  --output data/runs/development-tools-smoke.json

# Resume the same A1 run after an interrupted provider/process call.
python3 -m socionics_agent tool-replay agent-visible.jsonl \
  --adapter openai \
  --question-bank data/question-banks/core_24q.v1.json \
  --checkpoint-dir data/checkpoints \
  --resume
```

The first connectivity check sends no participant answers. `tool-replay` now
uses the same compiled graph facade and `langgraph.sqlite`; old per-run JSON
checkpoints are unsupported. A tool replay sends
only the selected participant answers after a successful `ask_questions` tool
transaction; run it only after the project's data-use and consent boundary is
approved. `single-turn-check` is the supported synthetic, no-network compiled
LangGraph smoke path. `tool-check` and `scoring-check` remain explicitly
isolated legacy batch diagnostics; they are not supported A1 runtime paths.
The CLI also loads a local `.env` automatically. For a compatible proxy, set
`OPENAI_BASE_URL` (the removed `API_URL` alias is no longer read); the
endpoint must support the Responses API and strict Structured Outputs.
Reasoning traces can contain sensitive paraphrases or quotes, so `data/runs/`
is gitignored and should remain a controlled local artifact.

### Per-stage reasoning effort (fact-gated interview)

The fact-gated interview (`SOCIONICS_INTERVIEW_ADAPTER=openai`, the default)
makes five kinds of Responses API calls: routing, contextual response, fact
extraction, background observation extraction, and judgement. Each stage
reads its own optional environment variable; an unset per-stage variable
inherits `SOCIONICS_OPENAI_REASONING_EFFORT` (default `low`) instead of the
provider's own default. The legacy
`interactive`/`graph-interactive` 24Q adapters, and the fact-gated
interview's own theory-inference call, read only
`SOCIONICS_OPENAI_REASONING_EFFORT` directly (the old per-stage
`SOCIONICS_THEORY_REASONING_EFFORT` variable was removed).

```text
SOCIONICS_OPENAI_REASONING_EFFORT=low          # shared default every stage inherits
SOCIONICS_ROUTE_REASONING_EFFORT=minimal       # conversation routing
SOCIONICS_RESPONSE_REASONING_EFFORT=low        # contextual expression
SOCIONICS_EXTRACTION_REASONING_EFFORT=low      # fact extraction
SOCIONICS_OBSERVATION_REASONING_EFFORT=low     # background element-observation extraction
SOCIONICS_JUDGE_REASONING_EFFORT=medium        # background type judgement
```

Allowed values are `minimal`, `low`, `medium`, or `high`; any other value
(for the default or any per-stage override) fails fast with a provider
configuration error.

## Optional LangSmith tracing

LangSmith tracing is an observability side channel for a real OpenAI
evaluation run. It is off by default and is never enabled by ambient
`LANGCHAIN_TRACING_V2`, `LANGCHAIN_PROJECT`, or other process-wide LangChain
settings. Install it explicitly only when the extra is needed:

```bash
python3 -m pip install -e '.[openai,langsmith]'
export SOCIONICS_LANGSMITH_API_KEY='...'
python3 scripts/run_frozen_pilot.py \
  --adapter openai \
  --checkpoint-dir data/runs/evaluation/checkpoints \
  --output-prefix data/runs/evaluation/result \
  --langsmith-enable \
  --langsmith-project socionics-agent-evaluation \
  --langsmith-experiment baseline-vs-a1
```

The equivalent project-scoped environment switch for enabling/naming the
project is:

```bash
export SOCIONICS_LANGSMITH_ENABLED=1
export SOCIONICS_LANGSMITH_PROJECT='socionics-agent-evaluation'
```

`--langsmith-experiment`, `--langsmith-run-name`, `--langsmith-endpoint`, and
`--langsmith-hide-io` are script-only CLI options; they are never read from
the environment. The runner still requires `--adapter openai`; fake runs and
`--preflight-only`
are always local-only and do not create a LangSmith client. Traces include the
raw input/output of each Graph/Runnable boundary so the run can be inspected
end to end: respondent answers, model output, tool arguments, rankings, and
errors are intentionally visible when tracing is explicitly enabled. API keys
and authentication headers are redacted before values reach the tracer, with a
second client-side redaction boundary as a safeguard. Run metadata is still
limited to the allowlist (`arm`, opaque `pair_id`, split, model identity,
experiment, attempt, and run ID).

To restore the all-hidden input/output mode for a sensitive environment, pass:

```bash
python3 scripts/run_frozen_pilot.py ... --langsmith-hide-io
```

Keep the LangSmith API key and any local checkpoint/artifact files out of the
repository. Tracing failures are best-effort observability failures and must
not change the measured arm result.

## B0 versus A1 evaluation boundary

`socionics_agent.pilot_evaluation` contains the provider-neutral paired
evaluation harness. It joins the smoke-excluded frozen visible cases, private
label sidecar, manifest, and freeze metadata with fail-closed membership and
digest checks. B0 is a single full-24Q ranking call; the formal harness rejects
B1. A1 must be a completed current `single_turn_threshold_stop` run, so score
convergence and the Quadra gate are measured from runtime-owned state rather
than reimplemented in the evaluator.

The harness writes evaluator-private JSON plus safe JSON/Markdown as one
rollback-capable artifact set. Safe artifacts contain mechanism, failure, and
operational measurements but no labels, correctness, predictions, answer
text, source metadata, or free reasoning. Building the harness does not run
the formal frozen Pilot; that remains a separate explicit action.

## Adapter boundary

The A1 adapter boundary is `ToolCallingAdapter.respond(request)`. The bundled
`OpenAIResponsesToolCallingAdapter` translates Responses API
`function_call` items (`name`, `call_id`, `arguments`) into provider-neutral
`ToolCall` values and sends subsequent tool results as
`function_call_output` items. Requests use strict function tools,
`parallel_tool_calls=False`, and `store=False`. The adapter never uses
`previous_response_id`; each request includes the safe state summary and the
previous tool results needed by the loop.

Implement `AgentAdapter.step(request)` in `socionics_agent.adapters`. The
request contains only an anonymous respondent ID, the frozen question bank,
questions still available, answers already selected, the candidate ledger, and
the versioned operating protocol. It never contains a reference label, source
path, filename, or type directory. The adapter may return an
`AgentResponse` or a JSON-compatible object with:

* one `selected_question_id` while questions remain;
* a `discrimination_intent` naming candidates and the observation to examine;
* a complete `candidate_ranking` covering all 16 types in the model's explicit
  order (the controller never fills ties from a package constant);
* evidence items that cite already visible `answer_id` values;
* candidate updates with reasons, including reversible soft exclusion;
* `agent_would_stop` and a rationale.

The legacy controller always replays all 24 questions in v0, even when the
adapter says it would stop. It performs one finalization call to analyze the
answer to the last selected question. Supported A1 work runs through the
compiled LangGraph runtime, which owns lifecycle ordering, interrupts,
answer-visibility boundaries, and checkpoint persistence. `ToolLoop` remains
only as a legacy diagnostics, parity, and rollback seam. `AssessmentPolicy`
and `ToolExecutor` continue to own assessment rules, action legality, and
atomic domain transactions:

```text
Compiled LangGraph runtime
        |
        v
domain execution seam
        |
        +-- AssessmentPolicy   (assessment rules)
        +-- ToolExecutor       (validated domain transactions)
        +-- ToolLoop           (legacy diagnostics/parity/rollback seam)
```

`BaseFullReplayPolicy` does not expose scores or convergence thresholds. For
each small batch, every answer must receive an observation and then at least
one explicit candidate-analysis action (`revise_candidates`,
`set_current_ranking`, or `record_open_discriminations`). Only an analyzed
batch may be followed by another question batch. `propose_stop` records a
counterfactual decision but never ends the run; all 24Q and the last batch
analysis are required before a complete 16-type ranking can be finalized.
Policy name/version/config and the strict tool-schema digest are checkpointed,
so a resume rejects changed assessment semantics instead of silently adopting
new defaults. A future threshold policy can add scoring without changing the
runtime transaction or answer-visibility boundaries.

## Normalized data boundary

The data helpers consume internal JSONL records such as:

```json
{
  "respondent_id": "r_<opaque-hash>",
  "respondent_group_id": "g_<opaque-hash>",
  "questionnaire_version": "core_24q.v1",
  "answers": [{"question_id": "q01", "answer_id": "a_<opaque-hash>", "text": "..."}],
  "final_type": "IEE",
  "source_sha256": "<64 hex characters>",
  "quality_status": "core_24q"
}
```

`CoreDataset.export_visible()` removes `final_type`, source metadata, and
paths. `export_labels()` writes evaluator-only labels separately. Keep the
original DOCX/PDF/JPG/TXT files in their controlled source location; this
package does not overwrite or ingest them implicitly. Use a secret salt with
`anonymous_id()` when deriving IDs from source names.

```bash
python3 -m socionics_agent validate normalized.jsonl
python3 -m socionics_agent freeze normalized.jsonl \
  --manifest freeze-manifest.json \
  --visible agent-visible.jsonl \
  --labels evaluator-labels.jsonl
python3 -m socionics_agent replay agent-visible.jsonl --index 0
```

To create the controlled local dataset artifacts from the supplied DOCX/TXT
corpus, run the read-only normalizer:

```bash
python3 -m scripts.normalize_questionnaires
```

It writes internal records, issue/audit files, a development-only IEE smoke
case, and a smoke-excluded stratified freeze under `data/normalized/`. The
directory is intentionally ignored by Git because internal records contain
participant answers. Images, PDFs, legacy DOC, OCR, and LLM extraction are not
part of this command.

The freeze rule is respondent-level and stratified: at least one respondent
per available type, and two when that type has at least seven respondents.
Same-person retests remain in one respondent group. The manifest has opaque IDs,
partition, and source hashes only; it does not contain type labels or answers.

## Theory extension seam

`dichotomies.py` defines `DichotomyProvider` for the later, source-verified
Gulenko dichotomy phase. A1-skeleton intentionally makes no claims about
ascending/descending, center/periphery, rotation, or any type mapping. Those
must be supplied and versioned only after the source materials are reviewed.

## Privacy and evaluation boundary

Safe result serialization omits answer text and free-form reasoning by default.
Use `include_reasoning=True` only in a controlled human-review environment.
The evaluator calls `score_run(result, reference_type)` separately; the
reference label is never part of an adapter request. Pilot records must not be
placed in RAG, few-shot prompts, or a case library.
