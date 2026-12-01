# Locale (EN / 中文)

> Every user-visible or model-facing text follows the language of the request
> that caused the work. Introduced by `12-01-english-locale` (2026-12-01).

## Scenario: per-request language

### 1. Scope / Trigger

- The web page has an EN / 中文 toggle; switching mid-interview changes the
  AI's language from the next turn; a report is written in the language it was
  confirmed in.
- Cross-layer: browser storage → HTTP header → middleware → ContextVar →
  worker threads → SQLite column → MCP subprocess env. Any new text, prompt,
  limit, thread entry point or subprocess must follow this contract.

### 2. Signatures

```python
# socionics_agent/locale.py  (imports only config)
LANGUAGES = ("en", "zh"); DEFAULT_LANGUAGE = "en"
def language() -> str            # ContextVar > config.language_fallback() > "en"
def normalize(value) -> str      # untrusted value -> "en" | "zh" (unknown -> "en")
def use(lang: str)               # context manager; ValueError on unsupported lang
def bound(fn) -> fn              # captures language() NOW; wrapper runs fn under use(captured)
def pick(table: Mapping[str, T]) -> T   # table[language()]; KeyError if the key is missing

# socionics_agent/config.py
def language_fallback() -> str | None   # env SOCIONICS_LANGUAGE (internal channel only)
```

- Web: `web/app.py` middleware `_request_language` (innermost), header
  constant `LANGUAGE_HEADER = "X-Socionics-Language"`.
- DB: migration `0006_report_language.sql` → `reports.language TEXT NULL`.
- Frontend: `strings.js` exports `STRINGS`, `LANGUAGE`, `LANGUAGES`,
  `LANGUAGE_STORAGE_KEY = "socionics.language"`; `strings.en.js` exports `EN`;
  `components/language-toggle.js` exports `mountLanguageToggle`,
  `switchLanguage`, `takeStashedDraft`.

### 3. Contracts

| Boundary | Contract |
|---|---|
| Browser | `localStorage["socionics.language"]` ∈ {en, zh}, default en (all access in try/catch). Switching saves, stashes the unsent composer text in `sessionStorage["socionics.language_draft"]`, reloads. |
| Request | `api.js` sends `X-Socionics-Language` on every request. |
| Middleware | Header ∈ LANGUAGES → whole request runs under `use(header)`. Missing/unsupported → **sets nothing** (fallback applies). |
| Worker threads | `run_registry` submits `locale.bound(fn)`; analyst runner inherits through `interview/trace.py:background_context` (a `contextvars` snapshot); panel seats and panelist threads use `locale.bound`. |
| Reports | Insert stores `locale.language()` of the confirming request; `ReportRunner._generate` runs under `use(stored)`; NULL/unknown → `"zh"` (pre-feature rows). Retries and `resume_pending` reuse the stored value. |
| MCP subprocess | `report/scribe/loop.py:_server_params()` passes `env = get_default_environment() + {"SOCIONICS_LANGUAGE": language()}` (scribe and analyst share it). The server resolves language from that env. |
| Env | `SOCIONICS_LANGUAGE` is NOT user configuration and NOT in `.env.example` (`tests/test_config.py:_INTERNAL_NAMES`). Set only by our subprocess launch, `tests/conftest.py` (`setdefault zh`) and `scripts/*` (`setdefault zh`, evaluation data is Chinese). |
| JSON keys | `*_zh` keys (`claim_zh`, `notes_zh`, `caveats_zh`, `name_zh`, `rationale_zh`, `message_zh`, …) are historical names and carry the current language. Never rename them; English schema descriptions say "in English". |

**Where text lives** (pick at call time, never at import time):

| Layer | Chinese | English |
|---|---|---|
| Frontend | `strings.js` (ZH table) | `strings.en.js` (same key shape, no CJK) |
| Web server | `web/texts.py` constants | accessors `email_subject()`, `email_body()`, `import_opening_notice()` |
| Report card | `report/texts_zh.py` | `report/texts_en.py` (chosen in `builder.py`) |
| Interview | `interview/*_prompts.py` `ZH` | same file `EN`; short texts + limits in `interview/texts.py` |
| Guardrails | `rules.v2.json` `replies`/`helpline`; `guardrails/judge_prompts.py` | `replies_en`/`helpline_en`; `EN` |
| Panel document | `context/doc_labels.py` `ZH` | `EN` — the same table feeds `render.py` and `report/panel/prompts.py` |
| Panel / scribe | `report/panel/prompts.py`, `report/scribe/prompts.py` | same files |
| Theory corpus | `docs/theory/*.md`, probe bank markers, `name_zh` | `docs/theory/en/*.md`, `probes.v0.1.markers.en.json`, `name_en` |

**Per-language limits** (English needs ~2.5× the characters): options 12/32,
review item 80/200, analyst fields ×2.5, judge rationale 80/240, panel quote
200/500 (`schemas.max_quote_chars()`), truncated-repair claim 40/120, scribe
summary 300/800, short reply 8 chars / 3 words. A number quoted inside a prompt
must equal the table value for that language (tests check this).

### 4. Validation & Error Matrix

| Condition | Result |
|---|---|
| Header `en`/`zh` | request runs in it |
| Header missing / `fr` / empty | no override → env fallback → `en` in production, `zh` under tests |
| `use("fr")` | `ValueError` |
| `SOCIONICS_LANGUAGE=fr` | `language()` raises `ValueError` (internal channel, our bug) |
| `pick({"zh": …})` under en | `KeyError` naming the missing language (no silent fallback) |
| `reports.language` NULL | report generated in `zh` |
| type-display entry missing `name_en` under en | `SchemaError` |

### 5. Good / Base / Bad Cases

- Good: user switches to EN on turn 3 → turn 4 reply, analyst intent and later
  report are English; turns 1-3 stay Chinese in the transcript.
- Base: no header (CLI, curl) → English in production.
- Bad: a new `ThreadPoolExecutor.submit(fn)` without `locale.bound` → the worker
  silently uses the fallback (English in production, Chinese in tests).

### 6. Tests Required

- `tests/test_locale.py`: fallback order, `use` nesting, `bound` across threads,
  `pick` KeyError.
- `tests/test_web_locale.py`: header decides the turn thread's language and a
  mid-run switch; missing header falls back; report stores and reuses language.
- `tests/test_web_locale_frontend.py`: EN/ZH key-path, type and arity parity
  (Node), no CJK in `strings.en.js`, header sent by `api.js`.
- `tests/test_en_*`: no CJK in English prompts/texts/labels; label ↔ prompt
  consistency in both languages; crisis reply quotes `resumeAfterSupport`.
- `tests/test_knowledge_locale.py`: zh passage ids/digest pinned; en tools
  return no CJK (also via the MCP subprocess).
- `tests/test_en_end_to_end.py`: suite fallback zh + header `en` through the
  whole web flow → no CJK in fixed texts (catches any entry point that loses
  the language).

### 7. Wrong vs Correct

#### Wrong

```python
SYSTEM_PROMPT = PROMPTS[locale.language()]          # import time: .env/header not known yet
executor.submit(self._generate, run_id)              # worker loses the request language
label = f"{name}（{POSITION_NAMES_ZH[i]}位）"          # Chinese hard-coded into shared text
```

#### Correct

```python
def system_prompt() -> str:
    return locale.pick({"zh": ZH, "en": EN})          # call time
executor.submit(locale.bound(self._process_turn), handle, run_id, seq, text)
label = f"{name}（{local}位）" if locale.language() == "zh" else name
```

## Common Mistakes

- **Forcing `en` for a missing header** in middleware: overrides the test
  fallback and turns every header-less Chinese test English (fixed in
  7d6d595). Missing/unsupported header must set nothing.
- **Changing zh text while adding en**: zh prompts and labels are
  byte-identical aliases (`SYSTEM_PROMPT`, `ROUND0_SYSTEM`, `MASK_TOKEN`, …);
  existing tests pin them.
- **Translating only the output-language sentence**: the interviewer and
  analyst prompts have none — their output follows the prompt language, so the
  whole prompt needs an English version.
- **Prompt labels drifting from the document**: panel prompts name document
  labels ("Question (not evidence)", "Q:", "(Choice)"); read them from
  `context/doc_labels.py`, never retype them.
