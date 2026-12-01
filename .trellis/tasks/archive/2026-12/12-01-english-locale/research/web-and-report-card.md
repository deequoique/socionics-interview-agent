# Research: web layer and report-card fixed wording (English locale)

- **Query**: inventory every Chinese literal in the web frontend, web backend and report-card fixed wording; how the frontend could learn a language setting
- **Scope**: internal (read-only)
- **Date**: 2026-12-01

## 1. Frontend (`socionics_agent/web/static/`)

### 1.1 `strings.js` (353 lines, ~273 lines / ~294 string literals containing Chinese)
Single `STRINGS` object plus two constants; every page/component imports it statically (`import { STRINGS } from "../strings.js"` in login.js:7, history.js:5, report.js(page):7, components/report.js:5, components/thinking.js:16, interview.js:7, api.js:6). All on the web demo path. Sections:
- strings.js:1-5 header comment; 13 `CONSENT_VERSION = "v4"` (not Chinese; must equal config default; see test); 20-23 `SOCIONICS_TYPE_CODES` (codes only).
- 27-31 `nav` (访谈/历史记录/退出登录), 32-35 `common`.
- 36-52 `login` (title, code flow, consent prefix `我已阅读并同意`, link text `《用户协议与数据使用授权》`, `consentProviderNotice` line 51 provider-disclosure sentence naming DeepSeek/通义千问/智谱 GLM/硅基流动).
- 53-253 `interview`: pre-start form (import section, prior result with `priorResultSource` {自测,他人测评,小组讨论}, demographics with `ageBandOptions`, `genderOptions`), composer/buttons, banners, import outcome functions (`importOutcomePartial(n)` line 103), thinking toggles, `notebook` sub-table (lines 108-225, ~110 lines: section names carry `{zh, en}` pairs at 115-118 so English already exists for Perceive/Reason/Act/Learn; guardrail/route/response kinds; function-valued templates e.g. `turn(n)` 110 `第 ${n} 轮`, `judgeLine`, `piiRedacted`, `callsValue`), `internals` 232-245, `review` 246-253 (review card: 我记下的几件事, 删掉, 确认，生成报告 ...).
- 255-266 `history`; 267-284 `reportPage` (loading stages, eta `大约需要 1～2 分钟` with fullwidth tilde); 285-317 `report` (verdict labels, share sentences, panel/vendor names incl. `通义千问`, `智谱 GLM`, grid, scribe titles).
- 318-350 `errors`: error_code -> Chinese message (api.js:22-27 always uses this map, never server `message_zh`).
- Functions in the table take a count and build a sentence (Chinese-order assumptions): `panelShareSentence` 296 (`两位/三位`), `singleShareSentence` 298, `panelMinoritySentence` 311, `turnCount` 260, `panelRoundLabel` 306, `unresolvedLine` 203.

### 1.2 Chinese literals OUTSIDE strings.js
| Location | Text | Kind | Path |
|---|---|---|---|
| index.html:2 | `<html lang="zh">` | lang attr | all |
| index.html:6 | `<title>Socionics 测试</title>` | fixed UI | all |
| index.html:13-15 | nav links 访谈 / 历史记录 / 退出登录 (static HTML; STRINGS.nav exists but is NOT applied to index.html; grep shows no code that rewrites nav text, so nav strings in strings.js nav.* appear unused and the HTML text is what renders) | fixed UI | all |
| components/thinking.js:141 | `（后台）` | fixed UI | notebook "技术细节" / raw panel |
| thinking.js:161-164 | `无`, `已开放/未开放`, `缺少：`, `下一个探测目标：` | fixed UI | raw tech panel |
| thinking.js:173 | `通用追问` | fixed UI | raw |
| thinking.js:185,189 | `；未决：`, `置信度`, `引用 N 条` | fixed UI | raw |
| thinking.js:198,221,228-236,249-252,262,268,275,286 | `熵`, `动作：`, `类别：`, `规则：`, `已脱敏：`, `判别器：`, `标签：`, `置信度：`, `已覆盖路由结果`, `运行状态：`, `回复类型：`, `已回退到模板表达`, `错误码：`, `（置信度…，来源…）`, `（探测项…）`, `（${reason}）` | fixed UI + fullwidth punctuation, inline template strings | raw "技术细节" body (`renderThinkingBody`, thinking.js:295), only reached when the notebook's tech-details block is shown (thinking panel setting) |
| thinking.js:294,410 | comments only | n/a | |
| pages/interview.js:634 | regex `/[^；。\n]+[；。]?/g` splits the care-card (support-pause reply) into one clause per line | format/punctuation logic | web path (support_pause); English `.` / `;` would not split (text stays one paragraph; harmless) |
| components/report.js:56 | `` `${code}（${name}）` `` fullwidth parentheses | format | report page |
| report.js:145 | `QUOTE_TRAILING_RE = /[\s。，！？.,!?；;、…]+$/u` (already includes ASCII punctuation) | punctuation logic | report page |
| report.js:248 | `` `${from} → ${top1}。${because.text}` `` aria-label with `。` | format | report page |
| report.js:319 | `.join("、")` list separator | format | report page |
| report.js:373 | `node.append("；")` | format | report page |
| report.js:404 | `` `${status}：${note}` `` fullwidth colon | format | report page |
| pages/login.js:114,171 | `` `${consentPrefix}${consentLinkText}。${providerNotice}` `` concatenation without spaces, fullwidth `。` | string concatenation assuming Chinese | login + consent fallback (pre-login, cannot call authenticated endpoints) |
| thinking.js:433 | `` `“${anchor_quote}”` `` curly quotes (neutral) | format | notebook |
| history.js:23 | `toLocaleString("zh-CN", {2-digit y/m/d h/m})` | date format | history page. Only date formatting in the frontend (grep: no other toLocale/Intl/localeCompare). |
| interview.js:84 `HELPLINE_NUMBER_RE` / `findHelplines` | Singapore helpline numbers (wa.me/65), language-neutral | n/a | |
| strings.js:152, 275 etc. | `“”`, `～` | punctuation inside strings | |

Fields returned by the backend that render as Chinese in the report page and are NOT fixed wording: `verdict.display.name_zh`, `display.one_line_zh` (report.js:55,195,221-222), `reason.claim_zh` (323,337,388), `scribe.discussion_summary_zh` (396), `item.note_zh` (404), `report.caveats_zh[]` (434-437), plus `quote` text (user's own words). The `_zh` suffix is in the JSON contract (builder.py:62,87).

### 1.3 CSS / fonts / IME
- styles.css:14 `--soc-font: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;` CJK-oriented stack but `-apple-system`/system fonts first, Latin renders fine. No `:lang()` selectors, no `writing-mode`, no `line-break`. `word-break: break-word` at 453 only. `letter-spacing` 0.04-0.14em at 122,177,232,1016 (uppercase eyebrows/buttons; check English look). Only Chinese in CSS: comment line 1340.
- IME: interview.js:891-904 `compositionstart/compositionend`, `isComposing`, `keyCode === 229`; language-neutral and pinned by tests (keep).
- maxLength values (interview.js:297 note 500, 333 occupation 100, 340 region 100) count UTF-16 units; no char-count logic tied to Chinese elsewhere.
- Service-side `static` files: `_revalidate_static` middleware (app.py:150) already sets revalidate on static.

## 2. Web backend (`socionics_agent/web/*.py`)

Only these files contain Chinese (grep): `texts.py`, `app.py`, `security.py`, `senders.py`, `__init__.py` (plus comment/docstring uses). `runs.py`, `reports.py`, `transcript.py`, `trace_api.py`, `auth.py`, `users.py`, `imports.py`, `run_registry.py` hold no literals; they raise via `texts.MSG_*` (counts of `texts.MSG` uses: auth 12, runs 7, imports 5, reports 3, run_registry 3, users 3, trace_api 1).

| File:line | Text | Kind | Path |
|---|---|---|---|
| web/texts.py:10-11 | `EMAIL_SUBJECT = "您的验证码"`, `EMAIL_BODY_TEMPLATE = "您的验证码是：{code}，10 分钟内有效，请勿泄露给他人。"` | email template | web login (SMTP sender only; `LogCodeSender` prints to stderr) |
| texts.py:13-27, 30-31, 36-42 | 25 `MSG_*` constants (contact, code, csrf, unauthenticated, consent, run, turn, report, import, invalid_request) | server error message | web. They go out as `message_zh` but the frontend IGNORES them (api.js maps error_code -> strings.js) so English server text is not needed for the UI. |
| texts.py:36 `MSG_IMPORT_OPENING_NOTICE` | `已收到你之前填写的问卷，接下来我们聊几件具体发生过的事` | assistant-visible text | used at run_registry.py:203 as the opening notice when a run was started from an imported questionnaire (legacy-ish: questionnaire import is optional; interview.js still offers it pre-start). It is shown in the chat, so it IS user-visible. |
| web/app.py:212 | `"请求参数无效。"` inline | server error | web |
| app.py:219 | `"服务器内部错误，请稍后重试。"` inline | server error | web |
| web/security.py:43-44 | startup stderr warning about missing SOCIONICS_WEB_SECRET | operator log | not user-visible |
| web/senders.py:39 | `[socionics-agent] 验证码已生成 ...` stderr (dev log sender) | operator log | not user-visible |
| web/__init__.py:20 | AdapterError `缺少 web 服务的可选依赖...` | operator error | not user-visible |
| web/errors.py | field/key named `message_zh` (contract `{"error_code","message_zh"}`) | contract | web; tests assert the key (test_web_foundation.py:260,286) |

Settings loading: `web/settings.py` -> `WebSettings.from_config()` reading only host/port/web_dir/db_path via `socionics_agent/config.py` accessors (`web_dir`, `web_host`...). All other settings are read lazily by `config.*()` accessors from env/.env (e.g. `config.consent_version()` config.py:726, `code_sender_kind`). `config.py:860-935` `_VARIABLE_DEFAULTS` lists documented variables with Chinese group comments; `tests/test_config.py:498-501` asserts `.env.example` documents exactly the variables the code references (so a new `SOCIONICS_LANGUAGE` needs a `_VARIABLE_DEFAULTS` entry and an `.env.example` entry together). No existing language setting (`grep language|LANGUAGE config.py` empty).

How the frontend could learn config today:
- `GET /api/me` (users.py:172-184) returns `consent_required`, `consent_version` etc., but requires a session (401 before login), so unusable for login/consent pre-login screens. strings.js:7-12 already documents this limitation for `CONSENT_VERSION`.
- `GET /api/health` (app.py:221-223) is unauthenticated: returns `{"status","schema_version"}`.
- The shell is served by a bare `FileResponse(_STATIC_DIR / "index.html")` at `/`, `/interview`, `/history`, `/report/{run_id}` (app.py:229-234); ES modules are served by `StaticFiles` mount (236). No template rendering today.
- Middleware `_revalidate_static` (app.py:150) exists for static caching.

## 3. Report card fixed wording (`socionics_agent/report/`)

| File:line | Text | Kind | Path |
|---|---|---|---|
| report/texts_zh.py:23-25 | `VERDICT_LABEL_JUDGED/LEANING/UNDECIDED` (判定为 / 倾向于 / 未能判定，候选为) | report fixed wording | defined but NOT referenced anywhere in `socionics_agent/` (only exported); the frontend duplicates them in strings.js:287-291 |
| texts_zh.py:27 | `CAVEAT_SELF_REPORT_BASIS` | report fixed wording | web: builder.py:147 puts it into JSON `caveats_zh` |
| texts_zh.py:28 | `CAVEAT_RETEST_STABILITY` | same | builder.py:147 |
| texts_zh.py:31 | `CAVEAT_NO_REASONS` | same | builder.py:150 (downgrade path) |
| texts_zh.py:34-37 | `sample_count_sentence(total, share_count)` -> `N 次独立判定中出现 K 次` | report fixed wording | not referenced by builder (frontend rebuilds it, report.js:18, strings.js:298); only exported |
| report/type_display.py:24-31, 59-65 | dataclass `TypeDisplay(code,name_zh,one_line_zh)`, loader validates `name_zh`/`one_line_zh` non-empty, `to_dict()` emits `{"name_zh","one_line_zh"}` | data contract | used by builder.py:36-39 (`_display_dict`, into `verdict.display` and each `candidates[].display`), report/scribe/input.py:48 (`name_zh` fed to the scribe input), knowledge/corpus.py:220-232 (type passages: `name:`, `description:` indexed for the theory search tool) |
| data/rules/type-display.v0.1.json | 16 entries `{code, name_zh, one_line_zh}`, e.g. EIE `感染洞察型` / `以外倾情感（Fe）调动现场氛围为主导表现，辅以内倾直觉（Ni）把握局势走向与长期趋势。`; header `status: draft_for_owner_review`; names mechanically derived from Model A leading+creative functions | data file field | web report card + corpus. **No English type names exist anywhere in this file** (no `name_en`, only codes like EIE/LII). Codes themselves are the English-friendly label. |
| report/builder.py (183 lines) | no Chinese literals; JSON keys `caveats_zh` (62,87,114,158), `display` | contract | |
| report/reasons.py:27 | `_TRAILING_PUNCTUATION = "。，！？.,!?；;、…"` for the verbatim-quote check | punctuation logic | language-neutral enough (both sets); reasons are checked as substrings of the user's own text |
| report/sampling.py, runner.py, document_typer.py | no Chinese literals found by grep | | document_typer builds the document/system prompt text from other modules (other agent's slice) |
| report/panel/{protocol,client,schemas}.py, report/scribe/{fake,loop,schema}.py | contain Chinese (prompt/schema) | out of my slice | other agents |

Where the rendered report card gets Chinese from, end to end: verdict labels and share sentences come from strings.js (frontend); type display names/one-liners and the 2-3 caveats come from the server JSON (type-display.v0.1.json + texts_zh.py); reasons, scribe summary, check notes come from the models (prompt language, other slice).

## 4. Tests asserting these strings
- `tests/test_web_frontend.py` (19 Chinese-containing lines): reads `strings.js` as text. Pins: `CONSENT_VERSION = "v4"` equal to config default (line ~70); the exact consent provider notice sentence `你的回答会发送给多家模型服务商（如 DeepSeek、阿里通义千问、智谱 GLM，经硅基流动平台中转）进行分析。` and names `DeepSeek`, `通义千问` (lines 72-77); every backend error code present as `"<code>"` in strings.js (150-160, regex over web/*.py and report/*.py); `STRINGS.report.panel*` names and vendor keys `gpt/claude/gemini` present (61-68); IME handlers in interview.js; static routes serve HTML. Any move of strings.js to a different file or key shape breaks these (they grep file text, not behaviour).
- `tests/test_report_scribe.py:385-391`: strings.js contains `理论依据`, `讨论纪要` and `STRINGS.report.scribe*` names; `tests/test_free_conversation_context.py:275-281`: strings.js has `optionsHint`.
- `tests/test_report_generation.py`: 3 assertions on `texts_zh.CAVEAT_NO_REASONS` (478), `verdict.display.name_zh` (503), `type_display` registry shape/validation (533-560: `name_zh`/`one_line_zh` key requirements, via JSON edit tests).
- `tests/test_web_reports.py` (8) and `test_web_reports_panel.py` (3): use `type_display.get_display`, Chinese claims/quotes as model fixtures; `claim_zh` key assertions.
- `tests/test_web_foundation.py:260,286`: literal `{"error_code": "internal_error", "message_zh": "服务器内部错误，请稍后重试。"}` and custom `message_zh` echo; 494,526 assert Chinese startup messages (operator, `Web 服务配置无效`, `Web 服务启动失败`, outside web UI).
- `tests/test_web_runs.py` (23), `test_web_imports.py` (12), `test_web_trace.py` (13), `test_web_users.py` (4): Chinese are mostly transcript/user-input fixtures, not wording of fixed UI; test_web_auth.py has none. `tests/test_web_*.py` do not assert the email template text; no test asserts `EMAIL_BODY_TEMPLATE` content (grep of test_web_auth 0 Chinese).
- No JS test runner; no node-based tests found in `tests/` (frontend is only checked by the Python source-grep tests).

## 5. (a) Recommended mechanism: how the frontend learns the language

Observed constraints: login/consent are pre-login so `/api/me` is not usable; the shell is a static `FileResponse`; strings are imported as static ES-module singletons by 7 modules.

Option A (server injects into the served HTML): app.py:229-234 index route returns the HTML with `<html lang="{lang}">` and a `<meta name="socionics-language" content="en">` (or `<script>window.SOCIONICS_LANGUAGE="en"</script>`), reading `config.language()` (new accessor in config.py + `_VARIABLE_DEFAULTS` + `.env.example`). `strings.js` then picks the table at load: `const LANG = document.documentElement.lang`; `STRINGS = LANG === "zh" ? ZH : EN` with the Chinese table moved verbatim into `strings.zh.js` (or kept in strings.js as `ZH`) and `strings.en.js` for English; every importer keeps `import { STRINGS } from "../strings.js"` (no change in 7 files). The same hook sets title and nav labels (index.html:6,13-15 text becomes server-substituted or set by app.js from STRINGS). Works pre-login, no extra round trip, no flash.
Option B (public endpoint): extend `GET /api/health` (unauthenticated, app.py:221) or add `GET /api/config` returning `{"language": "en"}`; `strings.js` would need `await` at top-level (`export const STRINGS = await load()`) or app.js would have to bootstrap before importing pages (all pages are imported statically in app.js:7-10; would need dynamic imports or top-level await). More touch points than A.
Option A touch points: `socionics_agent/config.py` (accessor `language()` validating en|zh default en; `_VARIABLE_DEFAULTS`), `.env.example` (test_config.py:498 requires both), `web/app.py` index handler (and maybe also expose language in `/api/me` for completeness), `web/static/index.html` (lang attr + placeholders), `web/static/strings.js` (+ `strings.en.js`), `web/static/pages/history.js:23` (locale from lang: `en-GB`/`en-US` vs `zh-CN`), `web/texts.py` (+ `texts_en.py` or dict by language for email subject/body, `MSG_IMPORT_OPENING_NOTICE`, `message_zh` strings), `web/senders.py:68-71` (pick template by language), `web/app.py:212,219` inline strings, `report/texts_zh.py` (+ `texts_en.py`, builder.py:147-150 pick by language), `report/type_display.py` + JSON (`name_en`/`one_line_en`, or a second registry file, with `to_dict()` still emitting keys the frontend reads), `components/report.js:55,195,221` (read `display.name`/`one_line` or keep `_zh` keys and fill with English), components/thinking.js hard-coded literals (move to STRINGS).
Keep tests passing for `zh`: tests read strings.js as text for the exact Chinese notice/names (test_web_frontend.py:72-77, test_report_scribe.py:389-390) and the `"<code>"` coverage; keeping the Chinese table in `strings.js` itself (and adding the English table in a new `strings.en.js`) is the layout that leaves those tests untouched. Server tests (`message_zh`, `CAVEAT_NO_REASONS`, `name_zh`) pass if zh remains the unchanged default code path when the language is `zh` (but the stated default is `en`, so tests that build the app without env need `SOCIONICS_LANGUAGE=zh` set in `tests/conftest.py` or similar; check conftest).

## 6. (b) Size estimate
- strings.js: ~294 Chinese literals on ~273 lines, of which ~85 are function templates or multi-part values; `notebook` ~110 lines + `internals`/`thinking*` ~25 lines (developer/"agent notebook" view); the end-user-critical set (nav, login/consent, interview pre-start/composer/review, history, reportPage, report, errors) is ~150 literals.
- Hard-coded in thinking.js: ~25 lines / ~35 fragments (raw tech details only).
- index.html: 4 strings + `lang`.
- web/texts.py: 27 constants (2 email, 1 opening notice, 24 error messages) + 2 inline in app.py.
- report/texts_zh.py: 3 caveats, 3 verdict labels (unused), 1 sentence function.
- type-display.v0.1.json: 16 names + 16 one-line descriptions (32 strings) + the `note` field (not user-visible).
- Total user-facing fixed wording roughly 330-350 strings (about 450 lines of translated text counting templates); excluding the technical details panel about 230.

## 7. (c) Risks / things to watch
- Static singleton: `STRINGS` is imported statically by 7 modules; language must be known before the first import evaluates (Option A satisfies this; a fetch-then-render approach does not without restructuring).
- Concatenation/word order: login.js:114,171 concatenates prefix+link+`。`+notice without spaces (English needs spaces/period; consider making `consentText` a single string key). `panelShareSentence` (`两位/三位评审 ${agreement} 意见`), `panelMinoritySentence`, `turnCount` (`${n} 轮`), `singleShareSentence` (`N 次独立判定中 K 次`), `unresolvedLine`, `toolLine`, `observationLine` are templates with Chinese word order/count words; need English plural handling (e.g. "1 turn" vs "2 turns", "Two of three judges agree").
- Fullwidth punctuation used in code, not only strings: report.js:56 `（）`, 248 `。`, 319 `、`, 373 `；`, 404 `：`; thinking.js many `：` and `（）`; interview.js:634 clause split on `；。`.
- `panelVendorNames` maps vendor ids to Chinese names (`通义千问`, `智谱 GLM`) and the consent notice names them; the test pins the consent sentence text and `通义千问`.
- Date: history.js:23 `zh-CN` with 2-digit y/m/d produces `2026/12/01 14:30`; English would need a locale choice; server stamps are UTC and shown in browser-local time.
- `message_zh` / `caveats_zh` / `name_zh` / `claim_zh` key names are part of the JSON contract and test assertions; adding English without renaming keeps tests working but means `_zh` keys would carry English when language=en (a naming wart, not a functional problem), alternatively add parallel `_en` keys.
- `texts_zh.VERDICT_LABEL_*` and `sample_count_sentence` are unused by runtime code; the frontend carries its own copies, so translating them is only needed for consistency.
- Type-display names are a single-language registry that also feeds the scribe input (`input.py:48`) and the theory corpus (`knowledge/corpus.py:229-232`), so a locale switch of the registry changes retrieval text and scribe prompts too (not only the card).
- Report card caveats and display text are stored/returned per report JSON; reports persisted earlier keep their language (stored JSON is not regenerated), relevant for the history page mixing languages if the setting is switched.
- `.env.example` / `_VARIABLE_DEFAULTS` must stay in sync (test_config.py:498-501).
- CSS: CJK-first font stack still works; heavy `letter-spacing` on eyebrow/uppercase elements (122,177,232,1016) designed for Chinese labels may look wide with English.
- Pre-login pages (login, consent) are the only screens that cannot read `/api/me`; language must come from the served HTML or an unauthenticated endpoint.

## Caveats / Not Found
- I did not run the app or tests; counts come from grep.
- Whether nav strings in `STRINGS.nav` are consumed anywhere: grep found no use besides index.html's literal text (not verified in a browser).
- Panel/scribe/guardrail/interview prompt Chinese (report/panel/*, report/scribe/*, interview) was left to the other agents.
