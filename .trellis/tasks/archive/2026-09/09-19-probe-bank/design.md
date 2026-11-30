# Design: unified probe bank (24Q + Augusta + contrast probes)

Parent: `09-19-element-evidence-typing/design.md` §4. Format source:
`research/element-evidence-typing/discriminator-bank-format.md`. Depends on nothing merged; duplicates the
8-element vocabulary locally (`theory_vocab.py`, introduced by this child or by
`09-19-element-observation-ledger` — whichever lands first; the second to land just imports it).

## 1. Architecture and boundaries

- `data/question-banks/probes.v0.1.json` — the single canonical bank (schema §2).
- `data/question-banks/sources/` (new subdirectory) — cached raw inputs: `augusta_scs_2016.html` (fetched
  once), `augusta_scs_2016.extracted.json` (English items pulled from the HTML), and the LLM-assisted
  intermediates before human review. These are provenance/audit trail, never read at runtime by the agent.
- `socionics_agent/probe_bank.py` (new) — loader, validation, `select`, `coverage_report`, following the
  `TheoryMetadataRegistry` pattern (`socionics_agent/theory_metadata.py:77-152`): a frozen dataclass built
  by `from_dict`/`load_probe_bank`, a `digest` field, no mutation after construction.
- `socionics_agent/label_safety.py` (new, extracted) — the type-code regex currently private to
  `conversation_provider._labels_and_ids_are_safe` (`socionics_agent/interview/conversation_provider.py:44-50`),
  moved to a shared, dependency-free module and imported back by that function unchanged. `probe_bank.py`
  reuses it and adds the element/function-word rules (§4). This is the only touch to a file outside this
  child's own new files, and it is a pure extraction: the regex text and behavior of
  `_labels_and_ids_are_safe` do not change, only its source.
- `scripts/` — five scripts, deterministic ingestion separated from LLM-assisted drafting (§3), mirroring
  the existing split in this repo between `scripts/normalize_questionnaires.py` (deterministic) and the
  provider-calling scripts (`scripts/evaluate_fact_interview.py`, `scripts/run_frozen_pilot.py`).
- No change to `socionics_agent/theory_metadata.py`, `core_24q.v1.json`, or the 24Q sidecar (R5 "legacy
  unchanged" — this child only *reads* them).

## 2. Unified JSON schema

`data/question-banks/probes.v0.1.json`:
```json
{
  "registry_id": "probe_bank",
  "version": "probes.v0.1",
  "status": "mixed_review",
  "language": "zh-CN",
  "contrast_keys": ["<element>:<position_a>_vs_<position_b>", ...],
  "items": [ { ...ProbeItem fields below... } ]
}
```
`ProbeItem` (extends the discriminator-bank-format draft with `role`, `prompt_style`, `demands`,
`source.original_text_en`, `review` exactly as the PRD names them):
```json
{
  "item_id": "probe_<origin>_<slug>_<seq>",
  "role": "element_probe | contrast_probe",
  "element": "<one of the 8 elements>",
  "contrast": null | {"position_a": "<Model A position>", "position_b": "<Model A position>"},
  "attitude_contrast": null | {"a": "<ATTITUDES value>", "b": "<ATTITUDES value>"},
  "dimension_contrast": null | {"a": "<DIMENSION_MARKERS value>", "b": "<DIMENSION_MARKERS value>"},
  "dimension_note": null | "<free text>",
  "prompt_zh": "<situational, open, no labels>",
  "prompt_style": "situational_open | reflective_open",
  "expected_observations": { "...": "role-dependent, see below" },
  "demands": ["EX" | "NR" | "ST" | "TM", ...],
  "targets_relations": ["quasi_identical", "kindred", ...],
  "source": {
    "origin": "core_24q | augusta_scs_2016 | authored",
    "original_id": "<question_id or section-letter+index or null>",
    "original_lang": "zh | en",
    "original_text_en": null | "<verbatim English source text, augusta only>",
    "licence": "internal | unstated",
    "adapted": true | false
  },
  "review": {"status": "imported | needs_review | reviewed", "reviewer": null | "<name>", "notes": null | "<text>"}
}
```
Field rules (extending the draft doc):
- `role == "element_probe"` → `contrast`, `attitude_contrast` and `dimension_contrast` must be `null`;
  `expected_observations` is a flat object `{"markers": ["...", ...]}` (what an answer should let the
  extractor see for `element`).
- `role == "contrast_probe"` → `contrast` is required (non-null); `element` is the shared element being
  contrasted; `expected_observations` has both poles: `{"a": {"attitude": ..., "markers": [...]}, "b":
  {...}}`, matching the discriminator-bank-format draft exactly. `attitude_contrast` and `dimension_contrast`
  are each nullable `{"a": ..., "b": ...}` objects (`a != b` when present, values ∈ `ATTITUDES` /
  `DIMENSION_MARKERS` respectively) and at least one of the two must be non-null (Finding B: two strong
  positions such as `leading`/`creative` cannot be separated by the 5-value attitude vocabulary — a prior
  draft had 19/30 `leading_vs_creative` items with `attitude_contrast.a == .b`). For the
  `leading_vs_creative` pair the loader requires `dimension_contrast == {"a": "temporal_framing", "b":
  "situational_adaptation"}` (4D leading vs 3D creative) keyed to whichever of `contrast.position_a`/
  `position_b` is `leading`/`creative`, and allows `attitude_contrast` to be `null`. For `role_vs_ignoring`
  either axis is accepted (`cites_norms` vs `situational_adaptation` is the natural dimension contrast;
  `acted_with` vs `silent_competent` the attitude one); the other two pairs
  (`vulnerable_vs_suggestive`, `mobilising_vs_demonstrative`) are attitude-only in practice but the loader
  does not force that — it only enforces the general "at least one, `a != b`" rule plus the
  `leading_vs_creative` exact-match rule.
- `demands` ⊆ `{"EX","NR","ST","TM"}`; non-empty only for `source.origin == "core_24q"` items (24Q items
  carry their sidecar's `explicit_demands` verbatim; Augusta and authored items ship `demands: []` — no
  published demand annotation exists for them, and inventing one is out of scope).
- `targets_relations` is derived (never authored) from the contrast's position pair via the confusable-
  relation table in `external-methods.md` §2.1 (vulnerable/suggestive → quasi_identical + kindred;
  mobilising/demonstrative → kindred + mirror; role/ignoring and leading/creative get their own derived
  sets per the same table) — computed once at ingestion time and frozen into the file, not recomputed by
  the loader.
- `prompt_zh` must pass the label-leak validator (§4) — enforced both at ingestion (scripts refuse to
  write a failing item) and at load (`probe_bank.py` refuses to load a bank containing one), so a
  hand-edited file cannot silently reintroduce a leak. `expected_observations` marker strings (both
  `element_probe`'s flat `markers` and each `contrast_probe` pole's `markers`) pass the same
  `label_safety.contains_probe_label_leak` check at load time (Finding A: `translate_augusta_probes.py`
  previously wrote the bare element code, e.g. `"Se"`, as the only marker for every Augusta item; markers
  are now 2–4 short ledger-facing observable-behavior statements in Chinese, never a code).

Sidecar: none needed beyond `contrast_keys` (inlined) — the PRD's coverage requirement is served by
`coverage_report()` (§5) computed from the loaded bank, not a separate frozen file, since (unlike the 24Q
sidecar) there is no separate "theory metadata about probes" — the probe *is* the theory-adjacent artifact.

## 3. Ingestion pipeline (`scripts/`)

| Script | Kind | Input | Output | Network |
|---|---|---|---|---|
| `scripts/import_24q_probes.py` | deterministic | `data/question-banks/core_24q.v1.json` + `core_24q.theory-metadata.v1.json` | 24 `element_probe` fragments, `source.origin="core_24q"`, `review.status="imported"` | none |
| `scripts/fetch_augusta_source.py` | deterministic, cached | `https://augustaproject.wordpress.com/questionnaire/` | `data/question-banks/sources/augusta_scs_2016.html` (raw, fetched via `curl` **once**; a second run is a no-op unless `--refresh`) | one-time |
| `scripts/extract_augusta_items.py` | deterministic | the cached HTML | `data/question-banks/sources/augusta_scs_2016.extracted.json`: 40 items, `{section_letter, index, original_text_en}`, section→element order hand-confirmed once and hardcoded as `_SECTION_ELEMENT_ORDER` (8 sections × 5 items) | none |
| `scripts/translate_augusta_probes.py` | LLM-assisted | the extracted English fragment | `..._translated.json`: adds `prompt_zh` (translated+adapted to `situational_open` where a real-past-event anchor is plausible, else `reflective_open`), `prompt_style`, 2–4 label-leak-checked `expected_observations.markers` per item (Finding A fix — no longer the bare element code), `review.status="needs_review"` | uses `OPENAI_API_KEY` via the existing adapter pattern (`openai_adapter.py`), never called from tests or CI |
| `scripts/draft_contrast_probes.py` | LLM-assisted | the 32-key contrast table (§6, embedded in the script) plus a fixed attitude/dimension classification per key (Finding B) | `..._contrast_drafted.json`: ≥3 items per key with `attitude_contrast`/`dimension_contrast` and `expected_observations` for both poles, `review.status="needs_review"`; supports `--keys <k1,k2,...>` to redraft only the named contrast keys (all 8 elements) and merge into the existing file, leaving other items byte-identical | same as above |
| `scripts/build_probe_bank.py` | deterministic merge | the four fragments above + any hand-reviewed overrides | `data/question-banks/probes.v0.1.json`, only written after full `probe_bank.py` validation passes (schema, enum, label-leak, item counts) | none |

The two LLM-assisted scripts are structurally identical to `ProviderFactExtractor.from_env` (`extractor.py:
600-619`): load `.env`, require `OPENAI_API_KEY`, build an `OpenAI` client, call `responses.create` with a
`text.format = {"type": "json_schema", "strict": True, ...}` payload, and never run automatically — a human
runs them locally, reviews the `needs_review` output, then runs `build_probe_bank.py`.

## 4. Label-leak validator

`socionics_agent/label_safety.py`:
```python
TYPE_LABEL_RE = re.compile(...)          # moved verbatim from conversation_provider.py:45
ELEMENT_RE = re.compile(r"(?<![A-Za-z])(?:Ti|Te|Fi|Fe|Ni|Ne|Si|Se)(?![A-Za-z])")
ORIENTATION_TERMS = ("内向", "外向")
FUNCTION_WORDS = ("逻辑", "伦理", "直觉", "感觉")
FUNCTION_CONTEXT = ("功能", "元素")

def contains_type_label(text: str) -> bool: ...              # used by conversation_provider (unchanged behavior)
def contains_probe_label_leak(text: str) -> bool:
    """True if text leaks a type code, an element code, an orientation term, or a
    function word adjacent (<=6 chars, either order) to a function-context word."""
```
`conversation_provider._labels_and_ids_are_safe` (`conversation_provider.py:44`) is refactored to call
`contains_type_label` instead of inlining the regex — no behavior change, verified by the existing
`tests.test_conversation_provider` suite passing unmodified. `probe_bank.py` calls
`contains_probe_label_leak(item.prompt_zh)` for every item at load time and raises if any item fails
(matching PRD acceptance: "a fixture item containing 'Se' or 'ILE' in `prompt_zh` is rejected by the
loader").

## 5. Loader API

```python
@dataclass(frozen=True, slots=True)
class ProbeSource:
    origin: str; original_id: str | None; original_lang: str
    original_text_en: str | None; licence: str; adapted: bool

@dataclass(frozen=True, slots=True)
class ProbeReview:
    status: str; reviewer: str | None; notes: str | None

@dataclass(frozen=True, slots=True)
class ProbeItem:
    item_id: str; role: str; element: str
    contrast: tuple[str, str] | None
    attitude_contrast: Mapping[str, str] | None
    dimension_contrast: Mapping[str, str] | None
    dimension_note: str | None
    prompt_zh: str; prompt_style: str
    expected_observations: Mapping[str, Any]
    demands: tuple[str, ...]
    targets_relations: tuple[str, ...]
    source: ProbeSource; review: ProbeReview

@dataclass(frozen=True, slots=True)
class CoverageReport:
    element_probe_counts: Mapping[str, int]        # per element
    contrast_counts: Mapping[str, int]              # per "<element>:<a>_vs_<b>" key (all 32, §6)
    under_covered_elements: tuple[str, ...]          # element_probe count < 3
    under_covered_contrasts: tuple[str, ...]         # contrast count < 3

@dataclass(frozen=True, slots=True)
class ProbeBank:
    registry_id: str; version: str; status: str
    items: tuple[ProbeItem, ...]
    digest: str

    def select(self, role: str, *, element: str | None = None,
               contrast: tuple[str, str] | None = None,
               exclude: Sequence[str] = ()) -> tuple[ProbeItem, ...]: ...
    def coverage_report(self) -> CoverageReport: ...

DEFAULT_PROBE_BANK_PATH: Path
EXPECTED_PROBE_BANK_SHA256: str    # pinned constant, asserted by tests and optionally by the loader

def load_probe_bank(path=DEFAULT_PROBE_BANK_PATH, *, expected_digest=EXPECTED_PROBE_BANK_SHA256) -> ProbeBank: ...
```
`select` filters by `role`, then by `element` (exact match) and/or `contrast` (unordered pair match against
`item.contrast`) when given, excluding any `item_id in exclude`; order is file order (stable, no
randomization — the planner controls variety by tracking `exclude`). Validation at `from_dict` time: role
enum; `element` in `ELEMENTS`; contrast fields present iff `role == "contrast_probe"`, both positions in
Model A position names and distinct; `prompt_style` enum; `demands` subset check; label-leak check (§4);
digest recomputed the same way as `TheoryMetadataRegistry.digest` (canonical JSON, sha256).

## 6. Coverage report and CLI

`coverage_report()` returns zero-count contrast keys as `under_covered` (< 3 items), for all 32 keys —
written out in full (8 elements × 4 contrasts, parent design §4):

```
Ti:vulnerable_vs_suggestive   Ti:mobilising_vs_demonstrative   Ti:role_vs_ignoring   Ti:leading_vs_creative
Te:vulnerable_vs_suggestive   Te:mobilising_vs_demonstrative   Te:role_vs_ignoring   Te:leading_vs_creative
Fi:vulnerable_vs_suggestive   Fi:mobilising_vs_demonstrative   Fi:role_vs_ignoring   Fi:leading_vs_creative
Fe:vulnerable_vs_suggestive   Fe:mobilising_vs_demonstrative   Fe:role_vs_ignoring   Fe:leading_vs_creative
Ni:vulnerable_vs_suggestive   Ni:mobilising_vs_demonstrative   Ni:role_vs_ignoring   Ni:leading_vs_creative
Ne:vulnerable_vs_suggestive   Ne:mobilising_vs_demonstrative   Ne:role_vs_ignoring   Ne:leading_vs_creative
Si:vulnerable_vs_suggestive   Si:mobilising_vs_demonstrative   Si:role_vs_ignoring   Si:leading_vs_creative
Se:vulnerable_vs_suggestive   Se:mobilising_vs_demonstrative   Se:role_vs_ignoring   Se:leading_vs_creative
```

Reported via `scripts/probe_bank_coverage.py` (a standalone script, not a `cli.py` subparser — chosen over
wiring `socionics-agent probes coverage` into `cli.py`'s `argparse` tree, §7 trade-offs), printing the
`CoverageReport` as plain text: one line per element (`element_probe` count) and one line per contrast key
(count, flagged `UNDER` when < 3).

## 7. Data flow

```
core_24q.v1.json + sidecar --[import_24q_probes.py, deterministic]--> 24q.fragment.json
augusta URL --[fetch_augusta_source.py, one-time curl]--> sources/augusta_scs_2016.html
  --[extract_augusta_items.py, deterministic]--> sources/augusta_scs_2016.extracted.json
  --[translate_augusta_probes.py, LLM-assisted]--> sources/augusta_scs_2016.translated.json
contrast table (embedded) --[draft_contrast_probes.py, LLM-assisted]--> sources/contrast_drafted.json
{24q.fragment, augusta.translated, contrast.drafted} --[build_probe_bank.py, validates via probe_bank.py]-->
  data/question-banks/probes.v0.1.json
```
Runtime: the (future, judge-planner child's) planner calls `load_probe_bank()` once, then `select(...)`
per turn — no network, no LLM call, on the interview's hot path. This child ships the loader and the data;
wiring `select` into the planner is out of this child's scope (X4/parent task map).

## 8. Compatibility and rollback

Purely additive: a new data file, a new module, a new `scripts/` set, and one pure extraction refactor in
`conversation_provider.py` that changes no behavior (covered by the existing test suite for that file).
Nothing reads `probes.v0.1.json` yet outside this child's own tests, so there is no "old format" to migrate
from. Rollback = revert this child's commit(s); if only the `conversation_provider.py` extraction needs to
be undone, inlining the regex back is a one-line-equivalent revert with no data implications.

## 9. Trade-offs

- LLM-assisted translation/drafting means ~136 of ~160 items (40 Augusta + ~96 contrast) start
  `review.status="needs_review"`; the loader accepts unreviewed items (label-leak safety does not require
  human review, only the regex), so the bank is usable immediately but its *content quality* is unverified
  until a human pass — tracked via `review.status`, not blocking.
- Choosing `primary_elements[0]` is not needed here (24Q import keeps each question's full
  `primary_elements` list — if a 24Q item lists more than one primary element, `import_24q_probes.py` emits
  one `element_probe` fragment per listed element, sharing `item_id` suffix `_a`/`_b`; duplication is
  accepted because 24Q items are few (24) and manually reviewable, unlike Augusta/contrast volume).
- `coverage_report()`'s "≥3 items per key" floor is a heuristic carried from the format doc's own guidance
  ("keep 3-6 items per contrast key"), not derived from any stopping-rule theory in `external-methods.md`
  §3 — acceptable because probe *selection* variety (avoiding repeating the same wording) is the only thing
  it protects against, not statistical power.
