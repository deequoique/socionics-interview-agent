# CA6123 code submission

Start with [README.md](README.md) for what the system does, how it is built and why. This file is how to install, run and reproduce it.

## What the project is

An agentic personality interviewer for Socionics. Instead of a fixed questionnaire, the app holds a natural conversation. Every message goes through guardrails and PII masking and an intent router (Perceive). A background typing analyst decides what to learn next and an interviewer turns that into one easy question (Reason). Agents act through tools on our own MCP theory server (Action). After the user reviews and confirms what was noted (human in the loop), a panel of three models from different vendors debates the type in up to two rounds, and a scribe writes a grounded explanation. The evaluations of routing, guardrails and the panel feed back into the design (Learn). The web app runs in English by default and has an EN/中文 toggle.

## Install (from the lock file)

Python 3.10 or newer; the lock file was produced with Python 3.11.4.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.lock.txt
```

Run every command below from the repository root (the package is imported from there; `pip install -e . --no-deps` also works).

## Tests (offline, no key needed)

```bash
python -m pytest -q -p no:cacheprovider
```

Tests that need private questionnaire data skip themselves when `data/normalized/` is absent (it is never shipped). No test calls a model.

## The model key

The app and the notebook call real models. We hand out a quota-limited key separately; it is never in this zip. Copy `.env.example` to `.env` and set (never commit `.env`):

```
SOCIONICS_SILICONFLOW_API_KEY=<the key we gave you>
OPENAI_BASE_URL=https://api.siliconflow.cn/v1
SOCIONICS_OPENAI_MODEL=deepseek-ai/DeepSeek-V4.1-Flash
SOCIONICS_OPENAI_STRUCTURED_OUTPUT=chat
SOCIONICS_WEB_SECRET=<any long random string>
```

With these, every role uses SiliconFlow: the interviewer, analyst, router and guardrail judge, the three panel seats (DeepSeek, Qwen, GLM) and the scribe. `SOCIONICS_WEB_SECRET` signs login codes and sessions; if unset, a one-time secret is generated and all logins die when the process restarts. `OPENAI_API_KEY`, `SOCIONICS_PANEL_CLAUDE_API_KEY` and `SOCIONICS_PANEL_GEMINI_API_KEY` are optional extra providers and are not needed. Without a key the web app and the CLI refuse to start and say which variable is missing; there is no offline fallback.

## Run the notebook and the app

- `notebooks/CA6123_demo.ipynb` walks through the video's eight sections (Overview, Perceive, Reason, Action, Learn, HITL, Responsible AI, Summary) in English. **The committed copy already contains the outputs of our own run, so you can read it without running it.** To re-run it you need the key above and `pip install jupyter`; execute it from the repository root or the `notebooks/` folder (`jupyter nbconvert --to notebook --execute --inplace notebooks/CA6123_demo.ipynb`). The user side is scripted from the synthetic personas in [data/demo/](data/demo/); everything else is the real stack, driven in-process by [socionics_agent/demo.py](socionics_agent/demo.py). Model output varies, so a re-run will not match the saved text word for word.
- The web app: `python -m socionics_agent serve`, then open http://127.0.0.1:8000. Log in with any email; with the default `SOCIONICS_CODE_SENDER=log` the 6-digit code is printed in the terminal. Use the **EN / 中文** toggle in the page header to switch language, also in the middle of an interview.
- Cost: one notebook run is about one interview of eight turns plus one report (three panelists, up to three rounds, a scribe) and the guardrail-judge calls, a few hundred thousand tokens on small SiliconFlow models and about 3 to 5 minutes (our two runs took under 3 minutes each). Please re-run sparingly. Live smoke scripts (`scripts/panel_smoke.py`, `scripts/scribe_smoke.py`) cost real calls too.

## Map of the main code path

1. Web app, auth, run API and static page: [socionics_agent/web/app.py](socionics_agent/web/app.py), [runs.py](socionics_agent/web/runs.py), [run_registry.py](socionics_agent/web/run_registry.py), [static/](socionics_agent/web/static/).
2. Free-conversation coordinator (one per run): [socionics_agent/interview/free_coordinator.py](socionics_agent/interview/free_coordinator.py), with pure helpers in [free_flow.py](socionics_agent/interview/free_flow.py).
3. Guardrails and PII masking: [socionics_agent/guardrails/check.py](socionics_agent/guardrails/check.py), [pii.py](socionics_agent/guardrails/pii.py), [judge.py](socionics_agent/guardrails/judge.py); rules in [data/guardrails/rules.v2.json](data/guardrails/rules.v2.json). Intent router and few-shot examples: [socionics_agent/interview/conversation_provider.py](socionics_agent/interview/conversation_provider.py), [route_examples.py](socionics_agent/interview/route_examples.py).
4. Typing analyst and interviewer: [analyst.py](socionics_agent/interview/analyst.py), [analyst_runner.py](socionics_agent/interview/analyst_runner.py), [interviewer.py](socionics_agent/interview/interviewer.py).
5. End-of-interview review: [review.py](socionics_agent/interview/review.py).
6. Review panel (three seats, moderator, verdict): [socionics_agent/report/panel/](socionics_agent/report/panel/), started by [report/runner.py](socionics_agent/report/runner.py).
7. Scribe over MCP: [socionics_agent/report/scribe/loop.py](socionics_agent/report/scribe/loop.py); the MCP server and its corpus: [socionics_agent/knowledge/mcp_server.py](socionics_agent/knowledge/mcp_server.py), [tools.py](socionics_agent/knowledge/tools.py).
8. Report card: [socionics_agent/report/builder.py](socionics_agent/report/builder.py).

The EN/中文 mechanism is in [socionics_agent/locale.py](socionics_agent/locale.py). Design notes are in [.trellis/spec/backend/](.trellis/spec/backend/) and in the README's design section.

## Evaluation results

Under [docs/results/](docs/results/) (`.md` summaries and `.json` data):

- `route-fewshot.v1.*`: intent routing, zero-shot versus few-shot;
- `panel-ablation.v1.*`, `panel-ablation.v2.*`: single model, five-sample vote and the discussion panel, before and after the robustness fixes;
- `guardrails-redteam.*`: red-team results for rules only and rules plus the judge model.

These evaluations ran on Chinese questionnaire data and Chinese messages with the Chinese pipeline. They were not re-run in English, and the raw questionnaire data is not part of this submission.

## Historical code (out of scope)

The legacy 24-question fact-gated interview flow and the LangGraph path (`socionics_agent/graph/`, the `interactive` and `graph-interactive` CLI commands and the 24Q scoring code) are historical. They are kept, not deleted, but are not part of what we submit for grading.
