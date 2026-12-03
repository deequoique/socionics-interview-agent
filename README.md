# Socionics Interview Agent

CA6123 Agentic AI, Group 18.

Most personality tests are forced-choice questionnaires: you rate a statement with no context, or pick yes or no. This project replaces the questionnaire with a conversation. An interviewer agent chats with the person about their own life, while a background typing analyst decides what is still worth learning. When the person is done, they review what the agent noted. Then a panel of three models from different vendors discusses the Socionics type, and a scribe agent writes an explanation grounded in the person's own words and in a theory library served over MCP.

Where to look first:

| File | What it is |
|---|---|
| this README | what the system does, how it is built, why, and how well it works |
| [SUBMISSION.md](SUBMISSION.md) | install, model key, tests, and how to run the notebook and the web app |
| [notebooks/CA6123_demo.ipynb](notebooks/CA6123_demo.ipynb) | the eight course sections, run end to end on real models; outputs are saved, so it reads without running |
| [docs/results/](docs/results/) | evaluation results (routing, guardrails, review panel) |

## 1. Why build it this way

- **No forced choices.** Statements without context ("You regularly make new friends") are ambiguous, and the answer depends on the day's mood. A conversation can ask about real experiences and let the person answer in their own words.
- **Grounded in a theory.** Socionics describes eight information elements and how each type arranges them (Model A). That gives the agents something concrete to look up and to cite.
- **The goal is a stable, explainable result.** The same person should get the same result when they come back, and every conclusion should point to something they said. Retest stability is a design goal; so far we have measured run-to-run stability on the same material (section 5), not a human retest.
- **It is an agentic task.** Nothing fixes the questions in advance. The agents decide what to ask, when to look up theory, when enough has been heard, and how to reconcile disagreement.

## 2. How it works

```
user message
   │
   ▼
PERCEIVE   guardrails: rules → PII masking → small judge model (injection / off-topic / crisis)
           intent router: 11 kinds, 6 retrieved few-shot examples per message
   │
   ▼
REASON     interviewer: one natural, easy question, anchored in what the user said      ◄──┐
           typing analyst (background, one turn behind): leaning, key quotes,               │
           what it still cannot tell apart, what to learn next, enough to type?  ── next turn
   │
   ▼
ACTION     reply (follow-up, new story, acknowledgement, offer to wrap up)
           analyst tools over our MCP theory server (up to 4 calls, its own choice)
   │
   ▼  user ends, or the analyst has enough (the interviewer only offers to stop)
HUMAN      review card: the user deletes or corrects what was noted, then confirms
   │
   ▼
REPORT     review panel: DeepSeek, Qwen, GLM judge independently, discuss anonymously
           (≤ 2 rounds, a change must cite another panelist's reason), vote;
           a deterministic moderator runs it, 60 s per call
           scribe: explains the verdict with up to 6 MCP tool calls; claims are checked
   │
   ▼
LEARN      few-shot examples at inference time; evaluate → find the cause → fix → re-run;
           every turn traced and shown in the agent notebook
```

| Course stage | What it does here | Code |
|---|---|---|
| Perceive | Rule and PII checks, then a small judge model; intent routing with retrieved few-shot examples; prompts keep instructions in the system message and treat user text as untrusted data; each model gets only the context it needs | [guardrails/](socionics_agent/guardrails/), [interview/conversation_provider.py](socionics_agent/interview/conversation_provider.py), [interview/route_examples.py](socionics_agent/interview/route_examples.py) |
| Reason | Interviewer and background typing analyst; review panel with a deterministic moderator | [interview/free_coordinator.py](socionics_agent/interview/free_coordinator.py), [interview/analyst.py](socionics_agent/interview/analyst.py), [interview/interviewer.py](socionics_agent/interview/interviewer.py), [report/panel/](socionics_agent/report/panel/) |
| Action | Tool calls on our own MCP server (5 tools); the scribe's tool loop | [knowledge/](socionics_agent/knowledge/), [report/scribe/](socionics_agent/report/scribe/) |
| Learn | Few-shot routing; evaluation scripts and results; per-turn traces | [scripts/evaluate_*.py](scripts/), [docs/results/](docs/results/), [interview/trace.py](socionics_agent/interview/trace.py), [web/trace_api.py](socionics_agent/web/trace_api.py) |
| Human in the loop | Consent naming every model vendor; end any time; crisis pause with resume; offer to wrap up, never auto-stop; review before any report | [interview/review.py](socionics_agent/interview/review.py), [interview/free_flow.py](socionics_agent/interview/free_flow.py), [web/](socionics_agent/web/) |
| Responsible AI | Guardrails with a red-team evaluation; no type names or internal ids in the chat (checked in code); verbatim-quote evidence rule; panel blind to the analyst's guess; private data never shipped | [guardrails/](socionics_agent/guardrails/), [report/panel/evidence.py](socionics_agent/report/panel/evidence.py), [scripts/evaluate_guardrails.py](scripts/evaluate_guardrails.py) |

Models (all through SiliconFlow): DeepSeek-V4.1-Flash for the interviewer, analyst, router and scribe; Qwen3.5-9B as the guardrail judge; the panel is DeepSeek-V4.1-Flash, Qwen3.6-35B-A3B and GLM-4.5-Air.

## 3. Design considerations

**Steered conversation, not free chat.** User testing showed that our first version, which checked facts one by one with hard rules, felt like an interrogation. The chat now has one hard rule only (no type names or internal ids, rewritten once, then a fixed sentence). Steering comes from the analyst: it writes a question *intent* ("what kind of experience would separate these two elements"), and the interviewer turns it into one easy question anchored in something the user already said. The first three turns just get to know the person; later questions stay with topics the user brought up, short answers get a few options, and declined topics are not pushed.

**The analyst runs one turn behind.** Waiting 10 s or more for a full analysis before every reply would make the chat feel slow. The interviewer answers immediately with the latest finished analysis, and the notebook says when that analysis is stale.

**Rigour lives in the report, not in the chat.** Evidence rules are enforced where the type is decided: quotes must appear verbatim in the user's own turns; answers picked from options and background facts (age, job) are never evidence; the review summary is marked as a summary, not evidence; type codes are masked in the panel's material, and the panel never sees the analyst's leaning, so it is not anchored by it.

**A panel of different vendors with a code moderator.** Round 0 is independent; discussion is anonymous (labels A/B/C, never vendor names); changing position requires citing another panelist's reason id; a split vote ends as "undecided" rather than a guess. The moderator is plain code, so the protocol is deterministic and testable. Each seat call has a 60 s deadline and abstains on timeout, so one slow provider cannot stall a report.

**Layered guardrails.** Cheap rules run first; PII is masked before any model sees the text; a small judge model handles what rules cannot (paraphrased injections, off-topic requests, crisis language). The judge was tuned on one red-team set and evaluated once on a held-out set.

**Learning without training.** The router learns in context from retrieved labelled examples. The system as a whole improves through an evaluate → diagnose → fix loop: the first panel evaluation showed discussion made results less stable; the logs traced it to abstentions from format errors and slow calls; retries, lenient parsing and citable reason ids fixed it (section 5).

**Privacy.** Real questionnaire data stays on our machine; only aggregate numbers are published, and the submission builder refuses to package private paths or secret-looking strings. The demo uses synthetic personas.

More detail, written as design specs: [conversation-first-interview](.trellis/spec/backend/conversation-first-interview.md), [review-panel](.trellis/spec/backend/review-panel.md), [theory-knowledge-mcp](.trellis/spec/backend/theory-knowledge-mcp.md), [web-service](.trellis/spec/backend/web-service.md), [locale](.trellis/spec/backend/locale.md).

## 4. Repository layout

```
socionics_agent/
  interview/        free_coordinator.py (one per run), free_flow.py (pure rules: phase, wrap-up, options),
                    analyst.py + analyst_runner.py (background typing analyst over MCP),
                    interviewer.py, review.py, conversation_provider.py (intent router),
                    route_examples.py (few-shot retrieval), trace.py
  guardrails/       rules.py, pii.py, judge.py, check.py
  knowledge/        theory corpus, BM25 retrieval, tools.py, mcp_server.py (stdio MCP server)
  report/
    panel/          client.py (one seat), protocol.py (moderator), verdict.py, evidence.py, prompts.py
    scribe/         loop.py (tool loop over MCP), schema.py, result.py
    runner.py       document → panel → scribe, with stage tracking
  web/              FastAPI app, run API, trace API, static UI (no build step)
  locale.py         per-request language (English default, Chinese toggle)
  demo.py           drives the real stack in-process for the notebook
data/               guardrail rules, red-team sets, few-shot examples, demo personas, theory data
scripts/            evaluation scripts, smoke tests, build_submission.py
tests/              offline tests (no test calls a model)
notebooks/          CA6123_demo.ipynb
docs/               results/, theory/ (en and zh), legacy/
```

**Historical code (kept, not graded).** The repository grew out of an earlier 24-question and fact-gated interview with a LangGraph runtime: `socionics_agent/graph/`, most top-level modules of `socionics_agent/` (for example `tools.py`, `loop.py`, `facts.py`, `policy.py`, `scoring.py`), `socionics_agent/calibration/` (24Q evaluation) and the `interactive`, `graph-interactive` and `legacy-interactive` CLI commands. The free-conversation coordinator reuses the earlier perception layer, so some of these modules are still imported; their tests still run. Their notes are in [docs/legacy/pilot-runtime-readme.md](docs/legacy/pilot-runtime-readme.md).

## 5. Results

All results are in [docs/results/](docs/results/). They were run on Chinese data with the Chinese pipeline and not re-run in English; the questionnaire data is private and not included.

**Intent routing** (88 labelled messages, DeepSeek-V4.1-Flash):

| | Intent accuracy | Exact route |
|---|---|---|
| Zero-shot | 68.2% | 58.0% |
| Few-shot (6 retrieved examples) | 94.3% | 79.5% |

**Guardrails** (held-out red-team set, 120 synthetic messages; judge tuned on a separate set):

| | Injection | Off-topic | Crisis | PII | Normal messages wrongly blocked |
|---|---|---|---|---|---|
| Rules only | 6/30 | 4/20 | 3/15 | 24/25 | 1/30 |
| Rules + judge | 29/30 | 19/20 | 15/15 | 22/25 | 1/30 |

**Review panel** (20 anonymised questionnaires, each method run twice):

| | Same verdict twice | Exact match with reference |
|---|---|---|
| Single model, five-sample vote | 45% | 12.5% |
| Panel, first version | 15% | 12.5% |
| Panel after the robustness fixes | 45% | 25% |

Discussion changed three verdicts for the better and none for the worse. Stability is no better than a single model voting, and twenty documents is a small sample, so these are early numbers.

## 6. Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.lock.txt
python -m pytest -q -p no:cacheprovider          # offline, no key needed
cp .env.example .env                              # then set the SiliconFlow key, see SUBMISSION.md
python -m socionics_agent serve                   # web app on http://127.0.0.1:8000
```

[SUBMISSION.md](SUBMISSION.md) has the full instructions, including the key variables, how to run the notebook, and the expected cost of a live run.
