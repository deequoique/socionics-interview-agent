# Submission package and demo notebook

Child of `11-27-ca6123-course-adaptation`. Owner decision D6 applies. Runs last.

## Goal

A reproducible code submission that a grader can install and run offline: a locked environment, a demo notebook that walks through the course's eight sections, and a zip builder that cannot leak private data.

## Ordering

After all other children. The notebook skeleton may start earlier.

## Requirements

- R1 `requirements.lock.txt`, produced in a fresh virtual environment from the package extras actually needed (the checked-in `.venv` is incomplete and must not be used).
- R2 Three synthetic demo personas under `data/demo/`, each with questionnaire answers and an interview script, written to show distinct types, a guardrail hit, a correction and a panel disagreement.
- R3 `notebooks/CA6123_demo.ipynb`, organised by the video's eight sections, with markdown explanations. It runs offline from top to bottom with fake adapters, fake panelists, the fake scribe and the real MCP server. Results tables are loaded from `docs/results/`. Live cells are optional, clearly marked and skipped without keys.
- R4 `scripts/build_submission.py` takes the group number and writes `<group>_CA6123_code.zip`. It excludes:
  - `data/normalized`, `data/calibration`, `data/web`, `data/runs`, `data/sessions`, `data/local`;
  - every `data/checkpoints*` directory;
  - `.env`, caches, `.venv` and `.trellis/workspace`.

  It scans the staged files for any excluded path and for known private markers, and refuses to build on a hit.
- R5 `SUBMISSION.md`: install, offline run, optional live run (which keys are needed), and a map of the main code path. The legacy 24Q and LangGraph paths are marked as historical and out of scope; they are not deleted.
- R6 Final check: unpack the zip into a fresh environment, install from the lock file, run the test suite and the notebook.

## Acceptance criteria

- [ ] The fresh-environment check passes and is recorded with its date and commands.
- [ ] The zip builder refuses a staged tree that contains an excluded path (a test covers this).
- [ ] The notebook runs offline without errors.

## Out of scope

Video production; deleting legacy code.
