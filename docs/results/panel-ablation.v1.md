# Panel ablation (panel-ablation.v1)

Generated 2026-11-30; subset `frozen`, 20 documents, 2 independent runs. Single model: deepseek-ai/DeepSeek-V4.1-Flash; panel: deepseek:deepseek-ai/DeepSeek-V4.1-Flash, glm:zai-org/GLM-4.5-Air, qwen:Qwen/Qwen3.6-35B-A3B.

| Group | Method | Verdict stability | Kind stability | Exact vs reference | Top-3 hit |
|---|---|---|---|---|---|
| G1 | single model, sample 0 of the five-sample vote | 50.0% | 100.0% | 12.5% | 42.5% |
| G2 | single model, five samples with a vote | 45.0% | 50.0% | 12.5% | 45.0% |
| G3 | panel round 0 only, majority vote | 35.0% | 60.0% | 12.5% | 30.0% |
| G4 | full panel with discussion | 15.0% | 60.0% | 12.5% | 37.5% |
| Baseline | always the most frequent type | n/a | n/a | 10.0% | 30.0% |

## Discussion dynamics (G4)

- Documents with discussion data: 39 (panel fallbacks: 1)
- Documents with any position change: 22; changes: 30 (wrong to right 3, right to wrong 3, wrong to wrong 24)
- Unanimous at round 0: 3; unanimous at the end: 14
- Verdict improved by discussion: 1; worsened: 1

## Cost

- G2: 5.0 calls per document, mean latency 42683 ms
- G4: 5.95 calls per document, mean latency 68521 ms

## Notes

- data/calibration/24q_direct was not reused: it used the direct-typer contract on a render_full document, so both prompt and document differ from the report path.
- All groups use the same panel-rendered documents (question text kept, element tags removed, type codes masked).
- G1 and G3 are derived from the same runs as G2 and G4; they add no calls.
- Undecided verdicts never count as agreement in stability or as a hit in reference agreement.
- Results are overall only; per-type tables are not reported because several types have one respondent.
