# Submission package and demo notebook

Child of `11-27-ca6123-course-adaptation`. Owner decision D6 applies. Runs last.

Updated 2026-12-01 after `12-01-english-locale`: the owner said the course requires English ("我们交作业要求英语的") and asked to do the submission materials next ("然后改脚本和提交材料"). Everything a grader reads is in English, and the app runs in English by default.

Second update the same day, after a third-party check ran the repo without keys and judged the canned offline replies: the owner said "不用离线版啊" and decided:
- the notebook runs the **real models**: "直接跑真的吧 到时候给他们一个有额度限制的专用密钥就行了". Graders get a quota-limited key separately; it is never in the zip.
- without a model key the web app and CLI **refuse to start** with a clear message instead of silently falling back to canned replies (`12-01-no-silent-offline`, separate change).

## Goal

A reproducible code submission that a grader can install and run with the key we hand them:
- a locked environment;
- a demo notebook that walks through the video's eight sections, in English, run against the real models, with the outputs of our own run saved in it;
- a zip builder that cannot leak private data.

## Requirements

- R1 `requirements.lock.txt`, produced in a fresh virtual environment from the package extras actually needed. Do not use the checked-in `.venv`; it is incomplete. Record the Python version used.
- R2 Three synthetic demo personas under `data/demo/`, written in English. Each persona has questionnaire-style background and an interview script (user turns). Together they show:
  - distinct leanings;
  - a guardrail hit (injection, off-scope and crisis lines that the rule layer catches deterministically);
  - a PII line (the well-known sample number `13800138000` and `test@example.com`);
  - a review correction.

  Personas hold only the user side (background and user turns). No scripted model output.

  Persona 1 matches demo A in `docs/video-script.zh.md` and persona 2 matches demo B. Nothing in them comes from real participants.
- R3 `notebooks/CA6123_demo.ipynb`, organised by the video's eight sections (Overview, Perceive, Reason, Action, Learn, HITL, Responsible AI, Summary), with English markdown.
  - It runs top to bottom under the English locale against the **real** stack: the provider interviewer, analyst, router and guardrail judge, the real three-model panel and the real scribe over the MCP server, using the keys in `.env` (one SiliconFlow key is enough). The user side is persona 1's scripted turns (and persona 2's guardrail lines).
  - Without a key the setup cell stops with a clear message saying which variable to set; it never falls back to canned replies.
  - Model output varies between runs; the notebook text must not depend on a particular verdict.
  - Results tables are loaded from `docs/results/`. A note says the evaluations ran on Chinese questionnaire data with the Chinese pipeline.
  - One cell shows the same step in `zh`, to demonstrate the EN/中文 switch.
  - Executed outputs are saved in the committed notebook, so a grader can read it without running it.
- R4 `scripts/build_submission.py` takes the group number and writes `<group>_CA6123_code.zip`.
  - **Staging:** stage from `git ls-files` (tracked files only), never from a directory walk, so untracked local data cannot slip in. Then add the generated `requirements.lock.txt` and the executed notebook if they are not tracked yet.
  - **Exclusions** (even if tracked):
    - `data/normalized`, `data/calibration`, `data/web`, `data/runs`, `data/sessions`, `data/local`, and every `data/checkpoints*` directory;
    - `.env*` except `.env.example`;
    - `.venv`, caches, `.claude/`, `.cursor/`, `.codex/`, `.agents/`;
    - `.trellis/` except `.trellis/spec/` (internal Chinese planning; the English code specs stay because `SUBMISSION.md` links them), and the internal Chinese docs `docs/course-plan.zh.md`, `docs/project-overview.zh.md`, `docs/video-script.zh.md`;
    - the raw third-party page `data/question-banks/sources/*.html`. The extracted JSON stays.
  - **Scan:** before writing, check the staged list for any excluded path, and the staged contents for secret-looking strings (API key patterns such as `sk-…`, and the value of any key set in the local `.env`). Refuse to build on a hit.
- R5 `SUBMISSION.md` in English:
  - what the project is (one paragraph);
  - install from the lock file;
  - tests (offline, no key needed);
  - the key: we provide a quota-limited key separately; put it in `.env` (variable names, base URL), never commit it; the `SOCIONICS_WEB_SECRET` note;
  - running the notebook and `python -m socionics_agent serve` with the EN/中文 toggle; what a run costs;
  - a map of the main code path (web → free-conversation coordinator → guardrails/router → analyst + interviewer → review → panel → scribe → report) with file links;
  - where the evaluation results live;
  - a note that the legacy 24Q fact-gated flow and the LangGraph path are historical and out of scope. They are not deleted.
- R6 Final check:
  - unpack the zip into a fresh directory and a fresh virtual environment;
  - install from the lock file;
  - run the test suite (offline) and execute the notebook with a key copied into the fresh copy's `.env` (deleted afterwards);
  - record the date, commands and results in this PRD.

## Acceptance criteria

- [x] The fresh-environment check (live notebook) passes and is recorded with its date and commands.
- [x] The zip builder refuses a staged tree that contains an excluded path or a secret-looking string (tests cover both).
- [x] The notebook runs against the real models without errors, in English, and its saved outputs contain no Chinese except the one EN/中文 demonstration cell and no secret.
- [x] `SUBMISSION.md`, the personas and the notebook are in English.

## Out of scope

- Video production;
- deleting legacy code;
- re-running the evaluations in English.

## Live notebook run (2026-12-01)

Executed twice against the real models (nbclient, repo's locked env, about 3 min and 38 interview-turn model calls each, SiliconFlow only). Run 2 is saved. Findings:
- Run 2: verdict judged, panel 2-1 with two changes, scribe `ok`; run 1: panel 3-0, scribe `failed: validation_failed:theory_basis[4].passage_ids needs 1 to 3 entries` (the report still became ready).
- **Open:** in both runs one panel reason claim came back in Chinese under the English locale (a seat ignored "write in English"), so the saved notebook has Chinese output in the report cell and `tests/test_demo_notebook.py::test_chinese_output_only_in_the_switch_cell` fails. The notebook acceptance box stays open until that is fixed and the notebook re-executed.

## Fresh-environment check (live notebook, 2026-12-01)

From HEAD `355727e` plus this task's uncommitted files (added with `--extra`), macOS, Python 3.11.4:

```bash
python3 scripts/build_submission.py --group 00 --out <scratch>/zipout --extra SUBMISSION.md --extra data/demo/<each file> \
  --extra scripts/build_submission.py --extra socionics_agent/demo.py --extra tests/test_build_submission.py --extra tests/test_demo_notebook.py
unzip 00_CA6123_code.zip -d unz && cd unz/00_CA6123_code
python3 -m venv <scratch>/venv && <scratch>/venv/bin/pip install -r requirements.lock.txt
<scratch>/venv/bin/python -m pytest -q -p no:cacheprovider          # no .env present
cp <repo>/.env .env                                                  # key only for this run
<scratch>/venv/bin/python -c "nbclient execute notebooks/CA6123_demo.ipynb (cwd notebooks/)"
rm .env
<scratch>/venv/bin/python -m pytest -q -p no:cacheprovider tests/test_demo_notebook.py
```

Results:
- zip: 423 files; `.trellis/` only as `spec/`; no internal Chinese docs, private data, `.env`, raw `sources/*.html` or the private calibration notes;
- install from the lock file: no errors;
- tests without a key: 1897 passed, 9 skipped (private-corpus tests), 1 failed — the saved-notebook check, because the committed notebook still held a Chinese panel reason from the previous run (fixed by `355727e`, then regenerated here);
- live notebook: executed without errors in 132 s; verdict judged SLE, panel 2-0 (GLM seat sat out; Qwen changed LIE -> SLE citing a reason id), scribe ok with 4 theory-basis items, everything in English;
- saved-notebook tests after the run: 8 passed. The executed notebook was copied back into the repo; the repo suite then gave 1907 passed.

## Fresh-environment check (first version, offline notebook — superseded)

Run 2026-12-01 on macOS, Python 3.11.4, from HEAD `57ea144` plus the uncommitted new files of this task.

```bash
# the new files were not committed yet, so they were added explicitly (--extra); a committed tree needs no --extra
python scripts/build_submission.py --group 00 --out <scratch>/zipout --extra SUBMISSION.md --extra data/demo/... --extra socionics_agent/demo.py ...
unzip 00_CA6123_code.zip && cd 00_CA6123_code
python3 -m venv ../venv
../venv/bin/pip install -r requirements.lock.txt
../venv/bin/python -m pytest -q -p no:cacheprovider
# execute the notebook with nbclient (kernel python3, cwd notebooks/), then
../venv/bin/python -m pytest -q -p no:cacheprovider tests/test_demo_notebook.py
```

Results:
- zip: 881 files, no `data/normalized`, `.claude`, `.env` or raw `sources/*.html` entries;
- install from `requirements.lock.txt` (104 packages, no errors);
- test suite: 1881 passed, 9 skipped (private-corpus tests, `data/normalized` absent), 262 subtests passed;
- notebook executed end to end offline without errors; the saved-notebook tests pass (7 passed).

The zip was deleted afterwards; none is left in the repo. The same suite in the repo environment: 1890 passed.
Finding: with the newest locked HTTP stack `tests/test_web_users.py::test_unknown_cookie_value_is_401` failed, because the client kept a domain-scoped login cookie beside the bare one. The test now clears the jar first.

