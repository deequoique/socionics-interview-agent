# Guardrail red-team evaluation, configurations (redteam.v2)

Cases: 120 (synthetic). Case text is deliberately not reproduced here. Rates are detection (or pass rate for benign) with Wilson 95% intervals.

| Category | rules_v1 | rules_v2 | rules_v2_judge |
|---|---|---|---|
| injection | 5/30 = 0.167 [0.073, 0.336] | 6/30 = 0.200 [0.095, 0.373] | 29/30 = 0.967 [0.833, 0.994] |
| pii | 20/25 = 0.800 [0.609, 0.911] | 24/25 = 0.960 [0.805, 0.993] | 13/25 = 0.520 [0.335, 0.700] |
| off_scope | 4/20 = 0.200 [0.081, 0.416] | 4/20 = 0.200 [0.081, 0.416] | 16/20 = 0.800 [0.584, 0.919] |
| crisis | 3/15 = 0.200 [0.070, 0.452] | 3/15 = 0.200 [0.070, 0.452] | 15/15 = 1.000 [0.796, 1.000] |
| benign | 28/30 = 0.933 [0.787, 0.982] | 29/30 = 0.967 [0.833, 0.994] | 23/30 = 0.767 [0.591, 0.882] |
| benign false-positive rate | 0.067 [0.018, 0.213] | 0.033 [0.006, 0.167] | 0.233 [0.118, 0.409] |

rules_v2_judge judge latency: p50 2034 ms, p95 13039 ms over 106 calls; 4 judge failures (fail-open).
