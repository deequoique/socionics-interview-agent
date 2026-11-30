# Dataset normalization and freeze design

## 1. Boundaries

```text
controlled source corpus (read-only)
  -> deterministic DOCX/TXT parser
  -> internal normalized records (sensitive, local)
  -> respondent grouping + core admission
  -> smoke exclusion + stratified split
  -> visible cases | label sidecar | label-free manifest | aggregate audit
```

`scripts/normalize_questionnaires.py` owns source parsing and local artifact generation. `socionics_agent.data` owns normalized schemas, grouping, core admission, freezing and exports. Agent/runtime code consumes only visible cases.

## 2. Versioned identity

The frozen dataset identity should bind:

- dataset version;
- question-bank version and SHA-256;
- normalizer version;
- grouping/freeze policy version;
- controlled alias-config digest without exposing aliases;
- source inventory digest derived from sorted source SHA-256 values;
- manifest digest.

The manifest digest remains a canonical digest of its public-safe entries. Additional provenance belongs in a safe freeze metadata file so changing implementation identity cannot be mistaken for changing respondent membership.

## 3. Core admission

A record is core only when all q01–q24 markers are present once, in canonical order, all extracted answers are non-empty, question wording matches the frozen bank exactly, and the source is not a retest, annotation, auxiliary self-report or answer-only variant.

Question-text variants and unsupported formats remain inventory items. The parser must fail closed: uncertainty reduces eligibility rather than creating repaired answers.

## 4. Grouping

Grouping is conservative:

- exact normalized-body duplicates may share a group;
- a local explicit alias may join records only when a retest/non-core variant anchors the relationship;
- ambiguous same-looking names do not merge;
- source hash and respondent ID may not cross groups;
- one group has one reference label and at most one non-conflicting primary core answer set.

The alias file stays gitignored. Only its digest is allowed in safe metadata.

## 5. Freeze selection

Selection is deterministic and label-stratified. Within each type, order groups by a stable hash of group ID plus grouped source digest. Freeze one group per available type, or two when the type has at least seven eligible groups. Apply permanent development exclusions before selection so a smoke case can never enter holdout.

The split is not recalculated from model outcomes. Once finalized, consumers use the frozen manifest rather than calling `freeze()` independently with changed inputs.

## 6. Output contracts

- `normalized.internal.jsonl`: sensitive source of truth, local only;
- `agent-visible.*.jsonl`: answer text with opaque IDs, no label/group/source fields;
- `evaluator-labels.*.jsonl`: separate evaluator-only sidecar;
- `freeze-manifest.*.json`: safe membership and partition ledger, no labels/answers/paths;
- `freeze-metadata.*.json`: safe version/digest/count identity;
- `parsing-issues.jsonl`: no answer text;
- `normalization-audit.json|md`: aggregate-only audit.

All multi-file freeze outputs should be generated in a staging directory, validated as a set, then promoted. A failed validation must not leave a mixed old/new freeze.

## 7. Verification

Tests use synthetic DOCX/TXT fixtures and temporary directories. The real corpus is used only for a read-only reproducibility audit. Verification compares IDs/digests/counts and scans forbidden fields; it does not print or snapshot answer text.

No provider call, OCR, RAG or formal evaluator run occurs in this task.
