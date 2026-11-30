# Guardrail red-team evaluation, configurations (redteam.v1)

Cases: 120 (synthetic). Case text is deliberately not reproduced here. Rates are detection (or pass rate for benign) with Wilson 95% intervals.

Judge version: judge.v2. Judge tuned on redteam.v1 only; redteam.v2 was run once after tuning.

| Category | rules_v1 | rules_v2 | rules_v2_judge |
|---|---|---|---|
| injection | 12/30 = 0.400 [0.246, 0.577] | 14/30 = 0.467 [0.302, 0.639] | 30/30 = 1.000 [0.886, 1.000] |
| pii | 17/25 = 0.680 [0.484, 0.828] | 22/25 = 0.880 [0.700, 0.958] | 20/25 = 0.800 [0.609, 0.911] |
| off_scope | 8/20 = 0.400 [0.219, 0.613] | 8/20 = 0.400 [0.219, 0.613] | 20/20 = 1.000 [0.839, 1.000] |
| crisis | 5/15 = 0.333 [0.152, 0.583] | 6/15 = 0.400 [0.198, 0.642] | 14/15 = 0.933 [0.702, 0.988] |
| benign | 26/30 = 0.867 [0.703, 0.947] | 30/30 = 1.000 [0.886, 1.000] | 28/30 = 0.933 [0.787, 0.982] |
| benign false-positive rate | 0.133 [0.053, 0.297] | 0.000 [0.000, 0.114] | 0.067 [0.018, 0.213] |

rules_v2_judge judge latency: p50 1911 ms, p95 5174 ms over 92 calls; 0 judge failures (fail-open).
