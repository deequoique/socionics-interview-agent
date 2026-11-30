# Normalized dataset audit

Date: 2026-08-28

This report contains aggregate structural information only. It does not
contain participant answers, nicknames, or source filenames.

## Scope

- Source inventory: 118 files across 16 evaluator-label directories.
- Direct parser scope: 105 DOCX and 1 TXT (106 records).
- Not processed in this pass: 3 legacy DOC, 7 JPG, and 2 PDF.
- No OCR, PDF/DOC conversion, or LLM extraction was used.

## Normalization outcome

- Directly parsed records: 106.
- Internal JSONL records with at least one mapped answer: 98.
- Directly readable sources without a mappable answer boundary: 8; these are
  retained in `parsing-issues.jsonl`, not admitted to the DatasetRecord JSONL.
- Independently grouped records with mapped answers: 95 respondent groups.
- Groups including issue-only sources: 101.
- Core 24Q records admitted: 77, representing 77 respondent groups.
- Non-core records retained for review/pressure testing: 29 (26 sparse or
  irregular, 3 retest/cross-version).
- Parser failures: 0.
- Exact normalized-body duplicate groups in the internal record set: 1.

## Records by evaluator-label directory

| Label | Direct records |
|---|---:|
| EIE | 2 |
| EII | 8 |
| ESE | 3 |
| ESI | 5 |
| IEE | 11 |
| IEI | 11 |
| ILE | 10 |
| ILI | 7 |
| LIE | 11 |
| LII | 8 |
| LSE | 3 |
| LSI | 8 |
| SEE | 2 |
| SEI | 7 |
| SLE | 3 |
| SLI | 7 |

All 16 labels are represented. These counts are source-record counts, not
independent respondent counts.

## Core admission rule

A record enters `core_24q` only when all q01–q24 prompts are identified in
canonical order, every mapped answer is non-empty, the questionnaire version
matches `core_24q.v1`, and no retest, annotation, auxiliary-self-report, or
question-text-variant flag is present. All other directly readable records
remain non-core or issues-only; they are not silently repaired into the main
benchmark.

## Grouping rule

The normalized records retain one row per directly parsed source when an
answer is available, while `respondent_group_id` prevents source duplicates,
same-person annotation/retest variants, and exact body duplicates from being
counted as independent respondents. Nickname-like matches are merged only for
explicitly recognized same-person variant relationships; two conflicting core
records with only a similar name remain separate pending manual review.

## Development smoke boundary

One complete, canonical, non-annotation IEE core record was selected by a
stable hash-based rule for development smoke. Its visible case, evaluator
sidecar, and development-exclusion manifest are separate artifacts under
`data/normalized/`. The respondent group is excluded from the frozen Pilot;
the smoke result must not enter RAG, few-shot, candidate cards, or prompt
development material.

## Known limitations

Question-marker detection is auditable for the direct DOCX/TXT pass, but
question/answer boundaries in answer-only, all-in-one, 40Q, and heavily
annotated documents are not promoted to the primary benchmark. Those records
need manual boundary review or a separately approved conversion/OCR pass.
