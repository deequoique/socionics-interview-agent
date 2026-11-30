# Panel ablation (panel-ablation.v2)

Generated 2026-11-30; subset `frozen`, 20 documents, 2 independent runs. Single model: deepseek-ai/DeepSeek-V4.1-Flash; panel: deepseek:deepseek-ai/DeepSeek-V4.1-Flash, glm:zai-org/GLM-4.5-Air, qwen:Qwen/Qwen3.6-35B-A3B.

| Group | Method | Verdict stability | Kind stability | Exact vs reference | Top-3 hit |
|---|---|---|---|---|---|
| G1 | single model, sample 0 of the five-sample vote | 50.0% | 100.0% | 12.5% | 42.5% |
| G2 | single model, five samples with a vote | 45.0% | 50.0% | 12.5% | 45.0% |
| G3 | panel round 0 only, majority vote | 30.0% | 45.0% | 17.5% | 37.5% |
| G4 | full panel with discussion | 45.0% | 90.0% | 25.0% | 45.0% |
| Baseline | always the most frequent type | n/a | n/a | 10.0% | 30.0% |

## Discussion dynamics (G4)

- Documents with discussion data: 40 (panel fallbacks: 0)
- Documents with any position change: 37; changes: 82 (wrong to right 13, right to wrong 3, wrong to wrong 66)
- Unanimous at round 0: 2; unanimous at the end: 23
- Verdict improved by discussion: 3; worsened: 0

## Cost

- G2: 5.0 calls per document, mean latency 42683 ms
- G4: 7.3 calls per document, mean latency 62008 ms

## Abstention and robustness by seat (panel turns)

- deepseek: 100 turns, 0 transient retries, 45 turns normalised (quotes_trimmed 8, reasons_trimmed 38)
- glm: 94 turns, 10 transient retries, 16 turns normalised (quotes_trimmed 10, reasons_trimmed 4, rebuttal_unknown_ref_dropped 2)
- qwen: 98 turns, 0 transient retries, 21 turns normalised (change_unknown_ref_nulled 2, quotes_trimmed 15, reasons_trimmed 4)
- deepseek abstention: round 0: 0.0% of 40, round 1: 0.0% of 38, round 2: 0.0% of 22
- glm abstention: round 0: 10.0% of 40, round 1: 5.7% of 35, round 2: 15.8% of 19
- qwen abstention: round 0: 5.0% of 40, round 1: 5.6% of 36, round 2: 0.0% of 22

## Notes

- data/calibration/24q_direct was not reused: it used the direct-typer contract on a render_full document, so both prompt and document differ from the report path.
- All groups use the same panel-rendered documents (question text kept, element tags removed, type codes masked).
- G1 and G3 are derived from the same runs as G2 and G4; they add no calls.
- Undecided verdicts never count as agreement in stability or as a hit in reference agreement.
- G1/G2 samples are reused from the v1 run (same documents, model and prompt); the panel arms (G3/G4) were re-run after the discussion-robustness fix (transient-error retries, lenient auxiliary-field normalisation, explicit citable reason ids).
- Results are overall only; per-type tables are not reported because several types have one respondent.
