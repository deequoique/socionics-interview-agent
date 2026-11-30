# Dataset normalization and freeze implementation plan

## Phase 0 — Baseline

- [x] Record safe source inventory, parser counts, core counts, type counts and current manifest digest;
- [x] Run current unit suite and CLI validation baseline;
- [x] Confirm source corpus and `data/normalized/` are not staged or committed.

## Phase 1 — Contract hardening

- [x] Add explicit normalizer/grouping/freeze policy versions and safe input digests;
- [x] Add a freeze metadata schema and deterministic serialization;
- [x] Centralize field allowlists for visible, label, manifest, issue and audit outputs;
- [x] Validate cross-file ID/count/partition consistency before promotion;
- [x] Make multi-file local freeze promotion atomic or safely rollback-capable.

## Phase 2 — Parser and grouping tests

- [x] Add synthetic TXT fixtures for canonical 24Q and paragraph boundaries;
- [x] Existing parser/data tests cover missing marker, empty answer, wording variant, reordered question and retest/annotation exclusion;
- [x] Existing data tests cover exact duplicate/group integrity and conservative alias behavior;
- [x] Existing data tests cover conflicting labels, conflicting answers and source-hash cross-group rejection.

## Phase 3 — Freeze and privacy tests

- [x] Cover deterministic selection and `>=7 -> 2` stratification;
- [x] Cover permanent smoke exclusion before split selection;
- [x] Assert no group crosses development/frozen/excluded partitions;
- [x] Assert visible/label/manifest allowlists and ID alignment;
- [x] Assert audits/issues contain no answer text, source path, nickname or per-case label linkage;
- [x] Fault-inject staged output validation and verify old freeze survives.

## Phase 4 — Read-only real-corpus audit

- [x] Run normalizer against the controlled source root into a temporary directory;
- [x] Compare source inventory, core admission, type counts, unsupported inventory and manifest membership/digest;
- [x] Investigate ID drift as a normalizer/grouping-policy identity issue without overwriting the current local freeze;
- [x] Promote only after all invariants pass; otherwise retain both outputs and document the reason.

## Phase 5 — Validation and handoff

- [x] Run full unittest and compileall;
- [x] Run CLI `validate` and `freeze` in a temporary directory;
- [x] Update backend data-boundary spec and safe project documentation;
- [x] Record final safe counts/digests in the task without participant content;
- [x] Review, complete and archive the task without bundling unrelated dirty-worktree changes.

## Final read-only audit

- Source inventory: 118 files (`doc` 3, `docx` 105, `jpg` 7, `pdf` 2, `txt` 1).
- Direct parser: 106 records; normalized: 98; core 24Q: 77; respondent groups: 95.
- Quality: 77 `core_24q`, 3 `retest_cross_version`, 26 `stress_sparse_or_irregular`.
- Core type coverage: all 16 types; frozen: 20 groups; development: 56 groups (plus one permanently smoke-excluded group).
- Source inventory digest: `9ebc68f1944fa9e6aa879395f85c666889cfbb1781010f3f6a96729408520ea1`.
- Question-bank digest: `33f45cc642533c05b81c9aa32050db313e88b1cc1368f1c48a76a94d72a514a5`.
- Frozen manifest digest: `55b08174a0424fc7da704b7832406a31139b04dec62032b30ca949049ef5fed1`.
