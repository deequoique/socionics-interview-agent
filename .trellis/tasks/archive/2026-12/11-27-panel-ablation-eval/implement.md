# Implement: panel ablation on the 24Q corpus

Read `prd.md`, then `design.md`. It builds on `report/panel/`, `report/document_typer.py`, `report/sampling.py`, `context/build_questionnaire.py`, `context/render.render_panel` and `calibration/signal_cache.py` (the cache pattern).

No env variables, no live calls, no commits. Never put real respondent data in tests or committed files.

## Checklist
1. [ ] `calibration/panel_ablation.py`:
   - document building (labels kept separate);
   - group runners with injected typer and panelists;
   - the cache and resume layer;
   - the scorer and aggregate builder.
2. [ ] `scripts/evaluate_panel_ablation.py`: `--subset frozen|all` (default frozen), `--runs`, `--workers`, `--out` (default `docs/results/`), `--fake`.
3. [ ] Tests on 3 synthetic records with fakes: groups and metrics, scripted change dynamics, resume, no label in requests, a privacy test on the aggregates.

## Validation

```bash
python3 -m unittest tests.test_panel_ablation -v
python3 scripts/evaluate_panel_ablation.py --fake --out /tmp/panel-ablation-check
python3 -m unittest discover -s tests
```

## Review gate

Report back:
- the aggregate JSON from the fake run;
- the cache layout;
- the full-suite result.

The live run (frozen 20, 2 runs) happens only after the owner approves it.

## Rollback

New files only, so delete them.
