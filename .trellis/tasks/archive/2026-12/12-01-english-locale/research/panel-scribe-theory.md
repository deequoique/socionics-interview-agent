# Research: panel + scribe + theory knowledge base (English-locale inventory)

- **Query**: Inventory Chinese text, ids, validation and tests in report/panel, report/scribe, knowledge/*, docs/theory, rule JSONs and probe bank, with translation volume.
- **Scope**: internal (read-only)
- **Date**: 2026-12-01

Web path legend: WEB = reached on free conversation -> panel -> scribe -> report. Note: the scribe starts the knowledge MCP server (`python3 -m socionics_agent.knowledge.mcp_server`) and also filters out `probe_intents` (analyst-only). The interview analyst (`interview/analyst.py`) also uses the same MCP tools, so the theory base is reached in the live interview too.

## 1. Panel (`socionics_agent/report/panel/`)

### 1.1 Prompts (all WEB)
| Location | Chinese text (abbrev.) | Kind |
|---|---|---|
| `protocol.py:35-41` `ROUND0_SYSTEM` | "你是一名社会人格学（Socionics）评审。请只根据受访者自己的回答判断其类型，输出概率最高的三个类型…（概率之和不超过 1）" | LLM prompt + output instruction |
| same | "文档中标注“提问（不是证据）”或以“问:”开头的行是提问文字，不是证据，不能作为引文" | prompt referencing document labels (see 1.3) |
| same | "每条理由必须逐字引用…（每条理由最多 3 段、每段不超过 200 字）" | prompt restating validation limits (MAX_QUOTES_PER_REASON=3, MAX_QUOTE_CHARS=200) |
| same | "生活状况（年龄、职业…）只是背景…" ; "标注“（选择）”的回答是受访者点选了提问方给的选项…不能作为引文" | prompt, references label `（选择）` |
| `protocol.py:42-50` `DISCUSSION_SYSTEM` | keep/change instructions, `changed_because`, `reason_ref`, "例如 B-r0-1，不加方括号", "rebuttals 最多 3 条" | LLM prompt |
| `protocol.py:187-201` `discussion_prompt` | "你是评审 {label}。", "你上一轮的结论：", "你上一轮的理由：", "评审 X 的最新结论：", "评审 X 的理由：", "可引用的理由编号（reason_ref 只能从中选择，不能引用你自己的理由）：", "（无）", "文档如下：" | prompt scaffolding |
| `protocol.py:155` `round0_prompt` | "文档如下：\n\n{document}" | prompt scaffolding |
| `protocol.py:131-142` `_format_position` / `_format_reasons` | joiner "；", "：", "引文：「…」", "（无）" | text embedded in discussion prompt (formatting only) |
| `client.py:25` `AUTO_TOOL_INSTRUCTION` | "必须调用函数 {name} 提交答案，不要用普通文本回答。" | LLM prompt (auto-tool mode) |
| `client.py:28-30` `TRUNCATED_REPAIR_PROMPT` | "上一次输出因过长被截断…最多 3 条理由…claim_zh 不超过 40 字，notes_zh 留空。" | LLM repair prompt; mentions "40 字" limit and field names `claim_zh`/`notes_zh` |
| `client.py:263` | f"上一次输出未通过校验：{exc}。请只修正这个问题并重新提交完整答案。" | LLM repair feedback; embeds the Chinese validator message |
| `client.py:243,363,374,377` | "输出被长度上限截断", "输出不是合法 JSON", "输出为空", "输出必须是 JSON 对象" | `_OutputInvalid` detail strings (diagnostics + may reach repair feedback via `exc`) |

`client.py:24` `TOOL_DESCRIPTION` is already English. `slots.py`, `evidence.py`(docstring English), `normalize.py`, `store.py`, `fake.py`, `verdict.py`: no Chinese literals (grep confirmed 0 hits). `fake.py`/`verdict.py` have no zh strings.

### 1.2 Schemas / validators (`schemas.py`)
- JSON schema field *names* are Chinese-locale-tagged: `claim_zh` (reasons), `notes_zh` (round0), `comment_zh` (rebuttals). No `description` fields in schemas (structural only). These names are also read by `normalize.py`, `verdict.py`, `scribe/input.py` (`reason["claim_zh"]`), `report/reasons.py` (`Reason.claim_zh`), so renaming is cross-layer; leaving the names and changing only the language of the value is the low-touch option.
- Validator messages in Chinese (become repair feedback to the model, i.e. LLM-facing): `schemas.py:104,107,110,112,114,119,123,125,150,153,157,163,165,167` (e.g. "top3 必须恰好包含 3 个类型", "引文不得超过 {MAX_QUOTE_CHARS} 字", "changed_because.quote 必须是受访者原话中的逐字引文（提问文字不算）"). Tests assert some by substring ("200", etc.).
- Char limits: `MAX_QUOTE_CHARS = 200` (`schemas.py:31`) counts Python `len()` characters; also enforced in `normalize.py:59` (over-long quotes silently dropped) and duplicated in `report/document_typer.py:45` (single-model path, not WEB). 200 chars is ~35 English words; English quotes are usually longer than Chinese in char count for the same content (Chinese 200 chars ~ 2-3 sentences). No limit change is required for correctness, but a quote > 200 chars is dropped by normalize, not repaired. `MAX_REASONS=6`, `MAX_QUOTES_PER_REASON=3`, `MAX_REBUTTALS=3` are language-neutral.

### 1.3 Panel "document" (the rendering the prompts refer to) - WEB
Built by `socionics_agent/context/render.py::render_panel` (`render.py:228-246`, called from `report/runner.py:458`), segments created by `context/build_interview.py:_user_turn_segment` (`build_interview.py:106-127`). `labels.py:26` `MASK_TOKEN = "[类型代码]"` (type codes in text are replaced by this token, also applied inside `evidence_bodies`).

Chinese strings that appear inside the document text the panel sees (all LLM-facing, all WEB):
- `render.py:70-72` `_header_line`: "来源: {问卷|访谈|混合} | 总片段数: N | 问答: | 导入文本: | 用户发言: | 事件:" (`_SOURCE_KIND_LABELS` `render.py:23`).
- `render.py:211` `_panel_segment_header`: "[第{n}轮 | 用户发言]" / "[用户发言]" (free-conversation turns; WEB). Answer header `[q07]`.
- `render.py:96-98` "[事件 N | 领域: …]" (accepted_fact; domain default "未知"), `render.py:85` "[导入文本 N]", `render.py:100` "[访谈复核摘要（用户确认过的转述，不能作为引文证据）]", `render.py:102` "[理论参考（检索结果）]" (non-panel roles; reached only if such segments exist).
- `render.py:110` questionnaire body: "问: {question}\n答: {answer}" (questionnaire path; prompt refers to "以“问:”开头的行").
- `render.py:221-223` user-turn body: "（选择）在「{options joined ' / '}」中选了「{text}」" and "提问（不是证据）: {question}\n回答: {answer}". These are the exact labels `ROUND0_SYSTEM` names. `render_full` (non-panel) headers at `render.py:80-93` ("元素:", "题面要求:", "可自然观察:", "无", "回应探针:") are NOT in the panel path (`_panel_segment_header` drops them).
- The respondent's own text and the interviewer's `question_text` are whatever language the interview ran in (so in `en` mode the question/answers become English automatically; only the structural labels above stay Chinese unless made locale-dependent).

Verbatim-quote validation (WEB): `evidence.py:evidence_bodies` keeps masked texts of segments with role in `user_turn/answer/accepted_fact/import_free_text` and excludes `answer_kind == "choice"`; `evidence_quote` -> `interview/observations.py:59-83 locate_verbatim_span` (exact substring, else match ignoring whitespace + punctuation). Language-agnostic (works on English), but the question text is excluded structurally (bodies = answer text only), not by the "提问" label, so the label is only an instruction to the model. Quote check is used in `validate_discussion` (`changed_because.quote`) and by the runner/verdict path via `filter_evidence_quotes`. English caveat: `_normalize_with_index_map` ignores punctuation+whitespace only; case is NOT folded (verified by docstring: "every other character must match identically"), so a model that re-cases an English quote fails the check.

### 1.4 Tests tied to panel/scribe/document strings (counts of lines containing CJK)
`tests/test_panel_document.py` (43; asserts exact `"[q07]\n问: …\n答: …"`, `"[第4轮 | 用户发言]\n提问（不是证据）: …\n回答: …"`, and assertNotIn "提问（不是证据）"), `test_free_panel_material.py` (15), `test_panel_protocol.py` (18; includes `"a"*201` -> "200" message check at line 257, `len(error_detail)<=200` at 208), `test_panel_robustness.py` (3), `test_panel_client.py` (1), `test_web_reports_panel.py` (3), `test_report_scribe.py` (12; zh fake output and `assertIn("已用完", ...)` at line 104). `test_panel_smoke/ablation/slots`: 0 CJK. These pass in `zh` mode if the zh strings are untouched.

## 2. Scribe (`socionics_agent/report/scribe/`) - all WEB

| Location | Chinese text | Kind |
|---|---|---|
| `loop.py:44-52` `SYSTEM_PROMPT` | "你是一名索奇尼克（Socionics）报告撰写助手…理论依据…讨论纪要（简短中文，概述评审过程；输入中没有评审讨论时留空字符串）…最多可调用理论工具 {6} 次…" | LLM prompt; explicitly instructs "简短中文" (output-language instruction) |
| `loop.py:53` `NUDGE` | "请调用函数 submit_report_sections 提交。" | LLM prompt |
| `loop.py:54` `SUBMIT_DESCRIPTION` | already English | tool description |
| `loop.py:259` `_refs_instruction` | "输入中没有评审理由，不要提交 checked_claims。" / "checked_claims 的 ref 只能取这些值：…；用不上就不要提交 checked_claims。" | LLM prompt |
| `loop.py:226` repair feedback | "上一次提交未通过校验：{exc}。请只修正这个问题，并重新调用 …" | LLM feedback |
| `loop.py:280-ish` tool-turn strings | "参数不是合法 JSON：…", "工具调用次数已用完，请调用 … 提交。", "未知工具 {name}", "工具调用失败：{type}" | tool-feedback strings to the model |
| `loop.py:` `_parse_arguments` | `ScribeOutputInvalid("参数不是合法 JSON")` | error text |
| `schema.py:85,87,90,97,100,102,104,106,127,137,140,145,147,157` | "passage_ids 需要 1 到 3 个", "引用了本次检索中没有返回过的段落编号", "discussion_summary_zh 不得超过 300 字", "...不能为空", "超过 5 条上限" etc. | validator messages reused verbatim in the repair turn (LLM-facing) |
| `schema.py:29-31` | `MAX_SUMMARY_CHARS = 300` measured with `len()` | limit stated as "300 字"; English summaries of ~300 chars are only ~50 words |
| `schema.py:45-70` | field names `claim_zh`, `discussion_summary_zh`, `note_zh` (no description text) | output schema names; consumed by report builder/web card |
| `fake.py:69-72` | "{type} 的类型画像与模型 A 功能位次一致。", "检索到的理论段落支持该判断的依据。", "评审团围绕该类型的证据进行了讨论。" | fake scribe output (offline/test) |
| `input.py`, `result.py` | no Chinese literals | - |

Scribe input (`input.py`) is JSON (`ensure_ascii=False`): keys English; values `claim_zh` (panel reason text, language of the panelist output), `name_zh` from `type_display` (Chinese type name; en needs an English name, see 3.4), quotes are verbatim respondent text.

Citations: `validate_sections` requires every cited `passage_id` to have been returned by a tool in the session (`seen_ids = state.titles.keys()`), titles are stored and later shown on the card (`ScribeResult.passage_titles`). So passage titles are user-visible in the report.

Tests: `tests/test_report_scribe.py` (12 CJK lines; uses passage ids `type:ILE`, `type:NOPE`; asserts "理论依据"/"讨论纪要" at 392-393 which are web strings, plus "已用完" at 104). `tests/test_theory_provider_request.py` 0 CJK.

## 3. Theory knowledge base (`socionics_agent/knowledge/`)

### 3.1 Code facts
- `corpus.py`: allowlisted sources `DOC_SOURCES` (3 md docs: heading levels `information-theory` ("##",), `quadra-language` ("##","###","####"), `type-display` ("##",)), 5 JSON files. `build_corpus()` -> `Passage(id, source, title, text)`; `get_corpus()` is `lru_cache(maxsize=1)` (process-wide, so language must be fixed at process start or cache keyed by language).
- Heading parse (`corpus.py:_doc_passages`): regex `^(#{1,6})\s+(.*\S)\s*$`, outside fences; one passage per heading at the allowed levels; `ordinal` increments for every kept heading (before empty-body skip). Passage id = `doc:{slug}/{ordinal:02d}-{_slug(heading)}` where `_slug` just replaces whitespace with `-`. **Ids therefore embed the Chinese heading text** for the two Chinese docs (e.g. `doc:information-theory/02-信息元素`, `doc:quadra-language/05-四象限（Quadra）映射`-style). Translating headings would change ids unless slug is decoupled.
- Hard-coded Chinese: `corpus.py:ELEMENT_DOC_HEADING = "信息元素"` (line 43) triggers `_element_row_passages` for the information-theory doc: table rows (`| Ti | …|`) -> passage id `doc:information-theory/02-信息元素/{El}` (needs the heading to equal the constant AND be the 2nd `##`). `tools.py:52` `get_element` hard-codes the id string `"doc:information-theory/02-信息元素/{element}"`.
- `POSITION_NAMES_ZH = ("主导","创造","角色","薄弱","暗示","激活","忽略","演示")` (`corpus.py:46`): used in `_model_a_rules` -> text `name: {name}（{zh}位）`, title `Model A position {i} {name}（{zh}位）`; and in `_type_profiles` -> stack lines `"{pos}（{zh}）: {element}"`.
- `_type_profiles` text: `name: {display.name_zh}`, `description: {display.one_line_zh}`, title `Type {code} {name_zh}`; data from `data/rules/type-display.v0.1.json` via `report/type_display.load_type_display` (no English fields exist: only `name_zh`, `one_line_zh`).
- `_probe_passages`: allowlisted fields only (`item_id, element, role, contrast, attitude_contrast, dimension_contrast, expected_markers`). Never `prompt_zh` or `source.original_text_en` (test pins this). `expected_markers` are Chinese in the bank.
- `corpus_digest()` = sha256 over `id\0text\0`. **No test pins a digest value** (only `test_digest_stable`: two builds equal). Nothing else in `socionics_agent/` or `tests/` references the digest literal (grep `corpus_digest`: only corpus.py and tests/test_knowledge_corpus.py:7,43).
- `bm25.py`: regex `[a-z0-9]+|[CJK ranges]+` on `text.lower()`; ASCII word tokens (lowercased) kept whole - NO stemming, NO stopword list; CJK runs -> overlapping bigrams (lone char = unigram). English queries/passages work as plain whole-word BM25 (K1=1.5, B=0.75; ties by id). Non-ASCII Latin letters (accents) would be split/dropped; hyphenated words split at `-`. `tests/test_knowledge_bm25.py:13-14` pins tokenization of `"Ni 在创造位"` and `"a意b"`.
- `tools.py`: 5 tools; error strings English (`unknown element 'X'; valid values: …`). Tool docstrings (= MCP descriptions seen by model) are English except none Chinese. `search_theory` description says "BM25, Chinese and English terms". `probe_intents` returns markers (Chinese) and `prompt_zh` is withheld.
- `mcp_server.py`: no Chinese. Server started via subprocess by scribe (`loop.py:_server_params`) and analyst, so language must pass via the environment (`SOCIONICS_LANGUAGE` is inherited by the child process by default) rather than a function argument.

### 3.2 What is Chinese, per source (CJK char counts via regex `[一-鿿]`)
| Source | CJK chars | State | Indexed/returned? |
|---|---|---|---|
| `docs/theory/information-theory-reference.md` | 928 (file 1552 chars) | fully Chinese, 6 `##` headings: 分层原则, 信息元素, 1D–4D（当前不由 runtime 自动判定）, 自适应换维度, 典型解释, 运行边界; tables with header 元素/可观察内容 | yes (`##` passages + 8 element-row passages) |
| `docs/theory/quadra-language-reference.md` | 3638 (file 7034) | fully Chinese, ~35 headings (##/###/####): 文档定位, 来源与状态, 核心对象, 功能与模型位置, 维度信号, 四象限（Quadra）映射, 三个可观察轴, 四象限组合, 16 型与四象限的标准映射, Alpha/Beta/Gamma/Delta, 信号卡：… x7, 理论约束与冲突记录, 诊断题参考, Runtime 接入建议, v0.2 已冻结边界. Contains the position table with Chinese names 主导/创造/角色/薄弱/暗示/激活/忽略/演示 (lines 29-38) | yes |
| `docs/theory/type-display-reference.md` | 38 (file 3723) | already English (a few Chinese example words only) | yes (`##` passages) |
| `data/rules/information-theory-rules.v0.1.json` | 0 | already English | yes (elements, dimensions, question_routes, constraints) |
| `data/rules/model-a-structure.v0.2.json` | 0 | already English | yes (position dimensions, interpretation_rules, constraints) |
| `data/rules/quadra-language-rules.v0.1.json` | 3 (only `source_document` "soc用ai指令.docx", provenance, filtered out) | already English | yes (quadras, axes, signal_semantics) |
| `data/rules/type-display.v0.1.json` | 550 (`name_zh` 80 = 16 names x5, `one_line_zh` 470 = 16 lines ~29 each) | Chinese only, no `_en` fields | yes via `type:{code}` passages (and the report card header) |
| `data/question-banks/probes.v0.1.json` | 30403 total, but indexed/returned part = `expected_observations` markers only: 906 marker strings across 179 non-task items, ~21,100 chars incl. punctuation (CJK: element-probe markers 1810, contrast a 9287, contrast b 8953 = 20,050) | markers Chinese; `prompt_zh` (10,353 CJK) never returned/indexed (no need to translate for theory tools); `source.original_text_en` exists for 40 of 181 items but is the probe question wording (never indexed by policy and tested), not markers | `probe:{item_id}` passages + `probe_intents` tool (probe_intents is analyst-only, NOT used by scribe: `ANALYST_ONLY_TOOLS`) |
| Code-embedded in corpus: `POSITION_NAMES_ZH` (8 words), `（{zh}位）` decoration, `（{zh}）` in stack lines | tiny | Chinese | yes |

Existing English: rule JSONs already English (the two Model A / information-theory / quadra rule files need no translation); `type-display-reference.md` English; probe `original_text_en` (40 items, question wording, not usable as markers); `contrast_keys` and element/position vocab are English.

### 3.3 Passage id inventory (how many depend on Chinese)
- `doc:information-theory/NN-<zh heading>` (6 + 8 element rows, rows' id also embeds heading), `doc:quadra-language/NN-<zh heading>` (~35), `doc:type-display/NN-<en heading>` (English already).
- Language-independent ids: `rules:information-theory/*`, `rules:model-a/position/*`, `rules:quadra/*`, `type:{CODE}`, `probe:{item_id}`.
- Titles shown to users (scribe `passage_titles`): doc titles are the Chinese headings; `Model A position 1 leading（主导位）`; `Type EIE 感染洞察型`.
- Tests that touch ids/text: `tests/test_knowledge_corpus.py` (ids unique; allowlist; no prompt_zh/original_text_en in blob; provenance absent; `test_type_profiles_match_model_a` asserts text contains `"{position}（"` and regex `{position}（[^）]+）: {element}`), `test_knowledge_tools.py` (line 31 `"leading（主导）: Fe"`; `search_theory("Ni 在创造位")` and "元素" queries; 8 CJK lines), `test_knowledge_bm25.py` (CJK tokenization), `test_knowledge_mcp_server.py` (`"Ni 在创造位"` query). All are zh-mode assertions; `en` mode would need parallel tests.

### 3.4 Related Chinese data the knowledge tools expose
`get_type_profile` returns type name + one-liner from `type-display.v0.1.json` (Chinese only; the report card also uses these via `report/type_display.py`, `scribe/input.py`).

## 4. Translation volume
| Item | Chinese size | Notes |
|---|---|---|
| information-theory-reference.md | ~930 CJK chars (~1,100 English words est.) | 6 sections + 2 tables |
| quadra-language-reference.md | ~3,640 CJK chars (~2,500-3,000 English words est.) | largest doc |
| type-display.v0.1.json names + one-liners | 16 names + 16 lines, 550 CJK chars (~350 words) | need `name_en`, `one_line_en` |
| probe markers (probe_intents + `probe:` passages) | 906 markers, ~20-21k CJK chars (~12k English words est.) | only needed if probes passages/`probe_intents` should read English; `probe_intents` is not used by scribe; analyst uses it |
| corpus code constants | 8 position names + decorations | trivial |
| panel prompts + validator messages + fixed labels | ~6 prompt blocks (~1,300 CJK chars) + ~15 validator strings | |
| scribe prompt + feedback + validator strings | ~600 CJK chars | |
| Rule JSONs (3 files) | 0 | already English |
Minimum for the owner's stated goal (English MCP theory passages): the two md docs (~4,570 CJK) + type-display (550) + code constants; probes (~20k) is the large optional item.

## 5. Recommendations (documented options, not implementation)

### (a) Mechanism for bilingual theory sources
Observed constraints: `corpus.py` is lru_cached and runs inside the MCP subprocess; the md parser is generic over headings but uses `ELEMENT_DOC_HEADING` and ordinal ids; JSON loaders read fixed paths; no digest is pinned.
- Docs: parallel files `docs/theory/en/<same-name>.md` with the same heading structure and order, selected by `SOCIONICS_LANGUAGE` in `DOC_SOURCES`. Keep passage ids aligned by making the id slug come from a language-neutral key: e.g. derive the slug from a fixed per-doc list indexed by ordinal (or an HTML comment anchor `<!-- id: element-table -->` beside each heading), because the existing ids embed Chinese headings and English headings would otherwise yield different ids (and `ELEMENT_DOC_HEADING` / `tools.py:52` hard-code the Chinese slug `02-信息元素`). Alternatively keep Chinese slugs for ids in both languages (the zh ids stay byte-identical, which keeps zh tests and any stored citations valid) and match the English doc's headings by ordinal only; then `ELEMENT_DOC_HEADING` is matched by ordinal/2nd-heading instead of text.
- `ALLOWED_SOURCES` must contain the en doc paths (test asserts every passage source is allowlisted).
- JSON: rule files need no change. For type-display add `name_en` / `one_line_en` fields in the same JSON (loader `report/type_display.py` selects by language), which keeps one file per registry. For probes either add `markers_en` next to `markers` inside `expected_observations` (a, b, flat) or ship a sidecar `data/question-banks/probes.v0.1.en-markers.json` keyed by `item_id` (the bank is 294k chars with nested dicts; a sidecar avoids editing a large reviewed file and keeps the loader `load_probe_bank` untouched); `_probe_markers` in `tools.py` and `_probe_passages` in corpus.py read from whichever is selected. `_render` of probe text uses key names (English), so only marker strings change.
- `POSITION_NAMES_ZH` becomes a language-keyed tuple; zh output `（{zh}位）` / `（{zh}）` stays identical for zh mode (existing tests).
- Language read once from env (`SOCIONICS_LANGUAGE`); cache key = language (or process-level since the MCP child inherits env). Digest differs per language by design (only a stability test exists).
- BM25 needs no change for English (lowercased whole ASCII tokens, no stemming/stopwords; queries like "creative position" match). If stemming is wanted it is an addition; plain tokens work.

### (b) Ordered file list to change
1. `docs/theory/en/information-theory-reference.md`, `docs/theory/en/quadra-language-reference.md` (new translations; type-display doc already English, reuse).
2. `data/rules/type-display.v0.1.json` (+ `report/type_display.py`) `_en` fields; probe marker English (sidecar or inline) if included.
3. `knowledge/corpus.py` (language-selected `DOC_SOURCES`, id slug decoupling, `ELEMENT_DOC_HEADING`, position names, type-profile and probe text), `knowledge/tools.py:52` (hard-coded id), `ALLOWED_SOURCES`.
4. `context/render.py` (panel labels: header line, `[第N轮 | 用户发言]`, `提问（不是证据）`, `回答`, `（选择）`, `问:`/`答:`, event/import headers) and `context/labels.py` `MASK_TOKEN`, then `report/panel/protocol.py` prompts (ROUND0/DISCUSSION + discussion scaffolding) so prompt wording refers to the same labels in each language.
5. `report/panel/client.py` (`AUTO_TOOL_INSTRUCTION`, `TRUNCATED_REPAIR_PROMPT`, `_OutputInvalid` details, repair feedback), `report/panel/schemas.py` (validator messages).
6. `report/scribe/loop.py` (system prompt, nudge, refs instruction, tool feedback), `scribe/schema.py` (validator messages, `MAX_SUMMARY_CHARS` semantics), `scribe/fake.py` (fake strings).
7. Tests: add en-mode counterparts; keep zh tests as is.

### (c) Size estimate
Translation: ~4.6k CJK chars of docs + 550 chars type display + ~2k chars of prompts/messages; probe markers ~20k chars is the big optional block. Code: roughly 8-10 Python files with small edits (a language-keyed string table module is a natural home, mirroring `report/texts_zh.py` and `web/texts.py`), plus 2 new md files and JSON fields.

### (d) Risks
- Verbatim quotes: validation is language-neutral but case-sensitive and punctuation/whitespace-insensitive only; English paraphrase-by-casing or smart-quote swaps (' vs ') are not ignored unless the punctuation normalizer treats them as punctuation (apostrophes/quotes are punctuation so likely ignored; confirm in `_normalize_with_index_map`). Evidence-body masking (`mask_text`) operates on both sides identically.
- Panel prompts reference literal document labels (`提问（不是证据）`, `问:`, `（选择）`); if render labels and prompt text diverge by language the model may quote question lines (the evidence check still rejects them structurally; `answer_kind=="choice"` excluded). Both must switch together from one table.
- Char limits stated in the prompts as "字" (200 for quotes, 40 for `claim_zh` in the truncated repair, 300 for summary) are counted with `len()`; English text consumes more characters per idea so models may over-run and get dropped (quotes > 200 are silently dropped by `normalize.py:59`) or hit repair turns. Limits in the prompt text must be restated in characters/words for `en`.
- Field names `claim_zh`/`notes_zh`/`comment_zh`/`note_zh`/`discussion_summary_zh`/`name_zh` stay (shared by builder, web card, store); in en mode they hold English text (naming is misleading but renaming spans report/web/store/tests).
- Passage ids: doc ids embed Chinese headings and `tools.get_element` hard-codes one; `rules:*`, `type:*`, `probe:*` ids are language-neutral. A change to the id slug scheme would alter zh-mode ids (and any saved reports' citations); keep the zh ids byte-identical.
- `get_corpus`/`_index`/`_by_id` caches are single-valued; tests that switch language in-process need cache clearing.
- Probe markers untranslated would leave Chinese in `search_theory`/`probe_intents` results (and the analyst's BM25 index) even in en mode; Chinese queries and English queries share one tokenizer so mixed text still works.
- Scribe passage titles (user-visible) include Chinese headings, `（主导位）`, and Chinese type names unless localized.
- `corpus_digest` unpinned: safe to change.

## Caveats
- Char counts are CJK-regex counts (punctuation excluded); English size estimates are rough.
- `locate_verbatim_span` punctuation handling for curly quotes/apostrophes was read only via its docstring; `_normalize_with_index_map` body was not inspected.
- Some line numbers for `loop.py` tool-turn strings are approximate (file read once; whole file listed in section 2).
