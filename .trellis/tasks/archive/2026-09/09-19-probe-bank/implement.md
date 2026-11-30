# Implement: unified probe bank (24Q + Augusta + contrast probes)

Design: `design.md` in this directory. Read it first.

## Ordered checklist

1. **`socionics_agent/label_safety.py` (new)** — move `TYPE_LABEL_RE`/the regex behind
   `conversation_provider._labels_and_ids_are_safe` (`socionics_agent/interview/conversation_provider.py:44-50`)
   into `contains_type_label(text)`; add `ELEMENT_RE`, `ORIENTATION_TERMS`, `FUNCTION_WORDS`,
   `FUNCTION_CONTEXT`, and `contains_probe_label_leak(text)`.
2. **`socionics_agent/interview/conversation_provider.py`** — refactor `_labels_and_ids_are_safe` to call
   `label_safety.contains_type_label` instead of its inline regex. No other line changes. Immediately run
   `python3 -m pytest tests/test_conversation_provider.py tests/test_conversation_first_interview.py -q` —
   this must be a no-op change; do not proceed until it passes.
3. **`socionics_agent/theory_vocab.py`** — reuse if `09-19-element-observation-ledger` already created it
   (`ELEMENTS`, position names); otherwise create the subset this child needs (`ELEMENTS`, the 8 Model A
   position names, `ATTITUDES`) here and let the other child import it later. Check with
   `test -f socionics_agent/theory_vocab.py` before writing.
4. **`socionics_agent/probe_bank.py` (new)** — `ProbeSource`, `ProbeReview`, `ProbeItem`, `CoverageReport`,
   `ProbeBank`, `load_probe_bank`. Write this against a small in-memory fixture bank first (no file I/O) so
   the schema/enum/label-leak/coverage logic is unit-tested before any real data exists.
5. **`scripts/import_24q_probes.py`** — deterministic; reads `core_24q.v1.json` +
   `core_24q.theory-metadata.v1.json` via `theory_metadata.load_theory_metadata` (reuse, don't re-parse);
   writes `data/question-banks/sources/24q.fragment.json`.
6. **`scripts/fetch_augusta_source.py`** — `curl` (or `urllib`) fetch with a `--refresh` flag; writes/uses
   `data/question-banks/sources/augusta_scs_2016.html`. Run this once manually now (network + sandbox
   permission required) and commit the cached HTML — do not make CI or tests fetch it.
7. **`scripts/extract_augusta_items.py`** — parse the cached HTML (stdlib `html.parser`, no new
   dependency, matching the from-scratch parsing style already used in
   `scripts/normalize_questionnaires.py`); hardcode `_SECTION_ELEMENT_ORDER` after manually reading the
   fetched page once to confirm section order; writes
   `data/question-banks/sources/augusta_scs_2016.extracted.json` (40 items).
8. **`scripts/translate_augusta_probes.py`** — LLM-assisted, `OPENAI_API_KEY` required, strict JSON schema
   output; writes `..._translated.json`. Run manually, then hand-review the output before step 10.
9. **`scripts/draft_contrast_probes.py`** — LLM-assisted; embeds the 32-key table (design.md §6) and the
   confusable-relations table from `external-methods.md` §2.1 as prompt context; writes
   `..._contrast_drafted.json` (≥3 items per key, 96+ items). Run manually, then hand-review.
10. **`scripts/build_probe_bank.py`** — deterministic merge of the three fragments into
    `data/question-banks/probes.v0.1.json`; calls `probe_bank.load_probe_bank` on its own output before
    exiting 0, so a failing merge never leaves a broken file committed.
11. **`scripts/probe_bank_coverage.py`** — thin CLI wrapper: `load_probe_bank()` then print
    `coverage_report()`.
12. Run steps 6–10 for real (this requires the sandboxed network permission for step 6 and an API key for
    steps 8–9 — flag to the user if either is unavailable in this environment; the deterministic steps
    1–5, 7 (parse-only), 10, 11 and all of `probe_bank.py`'s unit tests do not need either).
13. Pin `EXPECTED_PROBE_BANK_SHA256` in `probe_bank.py` to the digest of the committed
    `probes.v0.1.json` once it stops changing.
14. Write tests (see mapping below), then run full validation.

## Validation commands

```
python3 -m compileall -q socionics_agent scripts
python3 -m pytest tests -q
```
Also, as a data-integrity check (not part of `pytest`, but part of "done"):
```
python3 -c "from socionics_agent.probe_bank import load_probe_bank; b = load_probe_bank(); print(len(b.items), b.digest)"
python3 scripts/probe_bank_coverage.py
```
Confirm the coverage script's output shows zero `UNDER` lines before finishing (PRD acceptance).

## Risky files / rollback points

- `socionics_agent/interview/conversation_provider.py` — the only touch to a live conversation-path file
  in this child. Land it as its own commit (step 2) with the no-op test run passing before any other
  change, so it can be reverted independently of everything else if needed.
- `scripts/fetch_augusta_source.py` — the only script here that hits the network. If the sandbox blocks
  outbound `curl`, the cached HTML must be fetched by the user out-of-band and placed at
  `data/question-banks/sources/augusta_scs_2016.html`; the script's `--refresh`-only-on-demand design means
  a missing cache file is a clear, early failure (`FileNotFoundError`), not a silent empty bank.
- `data/question-banks/probes.v0.1.json` — treat as generated output of `build_probe_bank.py`, not
  hand-edited; if a hand edit is ever needed, re-run `probe_bank.load_probe_bank()` on it immediately
  (step 12's first command) before committing, so a leak or schema break is caught locally, not by CI.
- Rollback unit = this child's commits, except step 2 which is safely revertible alone (design.md §8).

## Test list mapped to PRD acceptance criteria

| PRD acceptance criterion | Test(s) to add |
|---|---|
| Bank loads; 24 + 40 + ≥96 items; every `prompt_zh` passes label-leak; sha256 pinned | `tests/test_probe_bank.py`: `load_probe_bank()` on the real committed file; assert `len(items) >= 160`, assert `sum(1 for i in items if i.source.origin=="core_24q") == 24`, `== 40` for `augusta_scs_2016`, `>= 96` for `authored`; assert `bank.digest == EXPECTED_PROBE_BANK_SHA256`. |
| `select("contrast_probe", element="Se", contrast=("vulnerable","suggestive"))` returns ≥3 items | Same file: direct call, assert `len(...) >= 3` and every result has `role == "contrast_probe"` and `element == "Se"`. |
| Coverage report shows zero contrast keys below 3 items | Same file: `bank.coverage_report().under_covered_contrasts == ()`. |
| A fixture item containing "Se" or "ILE" in `prompt_zh` is rejected by the loader | `tests/test_probe_bank.py`: build an in-memory bank dict with one item's `prompt_zh` containing `"Se"`, and a second with `"ILE"`; assert `ProbeBank.from_dict`/`load_probe_bank` raises for both. Also unit-test `label_safety.contains_probe_label_leak` directly for each term class (type code, element code, `内向`/`外向`, and `逻辑`/`功能` adjacency vs. `逻辑` alone with no nearby function-context word, which must pass). |
| Legacy `core_24q` loader and metadata registry unchanged; full suite passes | Run the existing `tests/test_*` suites touching `theory_metadata`/`core_24q` unmodified; `python3 -m pytest tests -q` at the end. |
| (Implicit) `conversation_provider` refactor is behavior-preserving | `tests/test_conversation_provider.py` and `tests/test_conversation_first_interview.py` pass unmodified (step 2). |

Also extend `.trellis/spec/backend/conversation-first-interview.md`'s regression-suite list with
`tests.test_probe_bank` once it exists, per the project's convention.

## Follow-up (main session, 2026-09-19, after live regeneration bc607d9)

Bank = 184 items, all 32 contrast keys >= 3, 34 tests green. One generated item is corrupt in content while
schema-valid: `probe_authored_ti_leading_vs_creative_01` has prompt sentences in both poles' `markers`
(6 marker strings end with "？" / exceed 60 chars; no other item affected). Pending fix, to bundle with the
next probe-bank pass: loader rule "marker must not end with ?/？, must be <= 60 chars, must not equal any
prompt_zh"; then `python3 scripts/draft_contrast_probes.py --keys leading_vs_creative` + build + repin.
