# 英文化：理论库和 MCP

父任务 `12-01-english-locale`。设计依据见父任务的 `design.md` D1、D6；文件、编号规则和字数统计见父任务的 `research/panel-scribe-theory.md`，第 3、5 节。

**开工前提**：
- `12-01-en-locale-web` 的第一块（`locale.py`、测试默认 `zh`）已经合入；
- 类型英文名也归本任务：`data/rules/type-display.v0.1.json` 的 16 个类型各加 `name_en` / `one_line_en`；`report/type_display.py` 按 `locale.language()` 返回显示名，返回的字段名不变（报告卡、书记员输入、语料库都经过它）。

## 需求

- R1 **英文理论文档**：
  - `docs/theory/en/information-theory-reference.md`（约 930 字）和 `docs/theory/en/quadra-language-reference.md`（约 3,640 字）；
  - 标题层级和顺序与中文版逐一对应，内容完整翻译，不是摘要；
  - 术语采用英文 Socionics 社区的通行译法：information element 用 Ne/Ni/…，位置名用 leading / creative / role / vulnerable / suggestive / mobilizing / ignoring / demonstrative，quadra 用 Alpha/Beta/Gamma/Delta。
- R2 **探针标记英文版**：
  - 新建 `data/question-banks/probes.v0.1.markers.en.json`，按 `item_id` 和标记在原数组里的位置，与原文件的 `expected_observations` 结构一一对应（约 906 条，2 万字）；
  - 格式：顶层 `{"version", "language": "en", "source", "items"}`，`items` 以 `item_id` 为键，值的结构与原题的 `expected_observations` 相同，但只保留 `markers`，丢掉 `attitude`：`{"markers": [...]}` 或 `{"a": {"markers": [...]}, "b": {"markers": [...]}}`；
  - 翻译在 12-01 先做：三个子代理分三段（`items[0:61]`、`[61:121]`、`[121:181]`）写进 `work/markers-part-N.json`，主会话合并成正式文件后删掉 `work/`；
  - 原探针文件不改；
  - 加一个测试检查对齐：每条中文标记都有对应的英文，数量和位置相同。
- R3 **语料库和工具按语言选择**：
  - `DOC_SOURCES` 按语言取；`ALLOWED_SOURCES` 包含两种语言的文档；
  - `ELEMENT_DOC_HEADING`、位置名按语言分表；
  - `tools.py:52` 写死的中文编号改掉；
  - `probe_intents` 和 `probe:` 段落在英文下读英文标记；
  - 类型段落用加载器按语言返回的名字；
  - 缓存（`get_corpus`、`_index`、`_by_id`）以语言为键。
- R4 **编号**：
  - `zh` 下所有段落编号与改动前逐字相同，由测试固定一份抽样；
  - `en` 下编号不含中文，文档段落的序号前缀和中文对齐；
  - `rules:*`、`type:*`、`probe:*` 两种语言相同。
- R5 BM25 不改。

## 验收

- [ ] `en` 下五个 MCP 工具（`search_theory`、`get_element`、`get_model_a_position`、`get_type_profile`、`probe_intents`）的返回里没有中文。直接调用和通过 MCP 服务端调用都要测。
- [ ] `zh` 下编号抽样与改动前一致，现有知识库测试不改断言。
- [ ] 英文文档和探针标记文件里没有中文字符（grep 检查）。
- [ ] 主会话抽查翻译质量：两份文档通读，探针标记抽 30 条。
