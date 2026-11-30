# Interview configuration consolidation

## Goal
Lean startup command and one well-commented `.env`: the fact-gated `interview` command keeps only
per-invocation flags, every operational setting lives in an environment variable read through one config
module, overlapping variables collapse to one name each, and `.env.example` documents each variable in Chinese
with allowed values and defaults.

## Background
- Owner direction (2026-09-20): 「可以往 env 里放的就往 env 里放，没有必要留的就去掉，env 的注释也要写好」;
  「env 里面也有好几个参数是互相重合的」.
- Current `interview` flags: adapter, model, style, checkpoint-dir, run-id, conversation-id, resume, json,
  output, reveal-type (`socionics_agent/cli.py` ~1051). Variables read today: OPENAI_API_KEY, OPENAI_BASE_URL /
  API_URL, SOCIONICS_OPENAI_MODEL, SOCIONICS_OPENAI_REASONING_EFFORT + per-stage ROUTE/RESPONSE/EXTRACTION/
  OBSERVATION/JUDGE/THEORY, SOCIONICS_OPENAI_MAX_OUTPUT_TOKENS + BASELINE variant, SOCIONICS_OPENAI_TIMEOUT_SECONDS,
  SOCIONICS_OPENAI_MAX_RETRIES, SOCIONICS_JUDGE_FINISH_WAIT_SECONDS, SOCIONICS_LANGSMITH_* (8) + LANGSMITH_API_KEY /
  LANGCHAIN_API_KEY fallbacks.
- Independent of the Bayesian tasks; those add `SOCIONICS_POSTERIOR_MODE` through the config module this task
  creates, so this task lands first.

## Requirements
- C1 The `interview` command keeps only per-invocation flags: `--run-id`, `--resume`, `--json`, `--output`.
  Removed flags and their new homes: `--adapter` → `SOCIONICS_INTERVIEW_ADAPTER` (`openai` | `fake`,
  default `openai`; `fake` when no API key is configured, with a one-line notice); `--model` →
  `SOCIONICS_OPENAI_MODEL` (already exists); `--style` → `SOCIONICS_INTERVIEW_STYLE` (`warm` | `concise`,
  default `warm`); `--checkpoint-dir` → `SOCIONICS_CHECKPOINT_DIR` (default `data/checkpoints-fact-gated`);
  `--reveal-type` → `SOCIONICS_REVEAL_TYPE` (`0` | `1`, default `0`); `--conversation-id` dropped (derived
  from the run id). The planned `--reference-type` is not added; labelling uses the `:label <TYPE>` command
  only. Legacy `interactive` / `graph-interactive` flags are untouched.
- C2 Environment variables are the single place for operational settings. New: `SOCIONICS_POSTERIOR_MODE`
  (`shadow` | `advisory` | `primary`, default `shadow`; `advisory` adds the posterior's top-2 and entropy to
  the undecided report; `primary` is reserved and refused until the calibration report exists — it raises a
  configuration error naming the report path). Bayesian model parameters (tables, tau, weights) stay in the
  rules JSON, not in env.
- C3 `.env.example` rewritten with a comment per variable (Chinese, with the allowed values and default),
  grouped: connection; model and reasoning effort (default plus per-stage overrides ROUTE / RESPONSE /
  EXTRACTION / OBSERVATION / JUDGE / THEORY); interview behaviour (adapter, style, checkpoint dir, reveal
  type, judge finish wait, posterior mode); tracing (LangSmith); legacy-only variables marked as such.
  Variables the code no longer reads are removed from the example; `README.md` command examples updated to
  the lean form.

- C4 Overlapping variables are collapsed to one name each (the code stops reading the others; `.env` is
  migrated; a startup notice names any removed variable still present):
  | Keep | Remove / fold in | Rule |
  |---|---|---|
  | `OPENAI_BASE_URL` | `API_URL` | one API root; `.env` value moved over |
  | `SOCIONICS_OPENAI_REASONING_EFFORT` + per-stage `SOCIONICS_{ROUTE,RESPONSE,EXTRACTION,OBSERVATION,JUDGE}_REASONING_EFFORT` | `SOCIONICS_THEORY_REASONING_EFFORT` (legacy theory adapter reads the default) | an unset per-stage value inherits the default instead of the provider default |
  | `SOCIONICS_OPENAI_MAX_OUTPUT_TOKENS` | `SOCIONICS_OPENAI_BASELINE_MAX_OUTPUT_TOKENS` (legacy baseline reads the main one) | one output cap |
  | `SOCIONICS_LANGSMITH_ENABLED`, `SOCIONICS_LANGSMITH_API_KEY`, `SOCIONICS_LANGSMITH_PROJECT` | bare `SOCIONICS_LANGSMITH`, `LANGSMITH_API_KEY`, `LANGCHAIN_API_KEY` fallbacks; `SOCIONICS_LANGSMITH_{RUN_NAME,EXPERIMENT,ENDPOINT,HIDE_IO}` become script-only options documented in the legacy section | three tracing variables |
  Legacy `interactive` / `graph-interactive` code paths keep working through the kept names.
- C5 `socionics_agent/config.py`: one module that reads, validates and defaults every variable (typed accessors,
  a `describe()` used by a `socionics-agent config` subcommand that prints the effective configuration with
  secrets masked); all other modules import from it instead of calling `os.getenv` directly (tests assert no
  stray `getenv` outside `config.py` for `SOCIONICS_*` / `OPENAI_*`).

## Acceptance criteria
- [ ] AC9 `python3 -m socionics_agent interview --help` lists only run-id / resume / json / output; every
      removed flag's behaviour is reachable through its env variable (tests set env and assert the
      coordinator wiring: adapter, style, checkpoint dir, reveal type, posterior mode); `.env.example`
      names every `SOCIONICS_*` / `OPENAI_*` variable the code reads and nothing else, and none of the removed names in C4 is read anywhere (test compares the
      example's keys with a grep of the source); `SOCIONICS_POSTERIOR_MODE=primary` fails fast with the
      documented message.
- [ ] `socionics-agent config` prints every variable with source (env / default) and masks keys.
- [ ] Full suite passes; legacy `interactive` / `graph-interactive` still run with the kept names.

## Out of scope
Any behaviour change of the interview itself; Bayesian settings (next tasks).
