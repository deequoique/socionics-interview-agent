# Implementation plan: shadow information observations

1. Keep the frozen `core_24q.v1.json` question bank unchanged and load
   `data/question-banks/core_24q.theory-metadata.v1.json` as a versioned sidecar.
2. Add a runtime-only `InformationObservation` record whose fields contain
   source provenance, information kind/status, element/parameter, and notes,
   but no candidate, effect, score, type, or function-position fields.
3. Add an independent `information_observation_ledger` to `RunState`, including
   validation, serialization, checkpoint round-trip, transaction snapshots, and
   policy/checkpoint identity binding.
4. Add a dedicated `record_information_observations` tool. It validates the
   current answer quote and question metadata, writes only the shadow ledger,
   and returns an auditable observation-gap/next-question suggestion without
   changing evidence, scores, ranking, convergence, or stop state.
5. Keep parameter language aligned with the confirmed rules:
   - past/current change is EX or ST when applicable, not TM;
   - TM requires repeated new information and sustained revision of understanding, prediction, or standards;
   - element-internal space/time content is not dimensional proof.
6. Validate JSON syntax, question coverage, duplicate IDs, bank-version match,
   and digest match.
7. Add deterministic tests for schema separation, quote/metadata validation,
   rollback, checkpoint round-trip, and complete state invariance after a
   shadow observation call. Run the existing information/runtime regression
   suite and a 24Q synthetic smoke that exports a human-readable ledger.

Rollback: disable the shadow tool and remove only the new sidecar/ledger
artifacts; the frozen question bank and legacy scoring path remain untouched.
