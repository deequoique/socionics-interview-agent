# B0 versus current A1 evaluation design

## 1. Boundary

```text
frozen visible cases + private label sidecar + safe freeze metadata
                         |
             pair by opaque respondent ID
                  /                  \
        B0 full-24Q request      current A1 runtime
        one model response       adaptive question loop
                  \                  /
              evaluator-only paired scoring
                         |
               private JSON audit -> safe projection
```

The evaluator owns pairing and labels. B0 and A1 receive only an `AgentCase`. No runtime component may import or query the label sidecar.

## 2. Protocol identity

B0 is exactly one full-questionnaire classification with no frozen protocol text. It must produce a complete 16-type ranking.

A1 is not reimplemented in the evaluator. The harness calls the existing current runtime using `SingleTurnThresholdStopPolicy`. Its checkpoint identity already binds policy configuration, tool schema, question bank and Quadra registry. The evaluator extracts observable state after completion: answered question count, first convergence, final convergence/gate turn, Quadra assessment, stop reason, uncertainty and safe telemetry.

## 3. Pair records

Each pair record has one stable `pair_id`/respondent ID and two arms. An arm is either:

- success: complete ranking plus arm-specific outcome/trajectory/telemetry;
- failure: stable failure class and safe error code, without provider body or answer text.

Pair accuracy is computed only when both arms succeeded. Arm-level accuracy uses each arm's successful denominator. Overall reporting also includes cohort size, each arm's failures and unpaired-success counts.

## 4. Metrics

Shared outcome metrics: Top-1/3/4, confusion matrix and paired improved/regressed/unchanged/net.

A1 mechanism metrics: questions consumed; first convergence question count; final gate question count; stopped before q24; q24 uncertain; Quadra confidence/match/conflict; stop reason.

Operational metrics are nullable: model turns, HTTP attempts, latency, input/output/total tokens. Aggregate only observed values and always publish the observed denominator.

## 5. Privacy

Private evaluation JSON may contain reference labels but never answer text, source quote/path/hash or free reasoning. Safe projection removes reference labels, correctness booleans, confusion matrices and per-case evaluator linkage. Both forms retain only opaque IDs and mechanism/operational measurements.

## 6. Reproducibility

The report header binds dataset version, freeze manifest digest, question-bank digest, B0/A1 model identity and A1 policy/config/tool-schema/Quadra digests. Mismatched cohort or identity fails before aggregation.

## 7. Failure and rollout

The first implementation is provider-neutral and exercised with synthetic adapters. It writes no formal Pilot result. Real-provider execution is a later explicit action using frozen cases and local gitignored output.
