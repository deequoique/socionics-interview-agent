# 英文化：访谈循环和护栏

父任务 `12-01-english-locale`。设计依据见父任务的 `design.md` D1–D4、D7；文件和行号清单见父任务的 `research/interview-and-guardrails.md`，第 5(b) 节是改动顺序。

**开工前提**：`12-01-en-locale-web` 的第一块（`locale.py`、测试默认 `zh`）已经合入。

## 范围

只处理网页自由对话链路上的模块：
- `free_coordinator`、`free_flow`、`interviewer`、`analyst`、`review`；
- `orchestrator.py:1999` 的共用报错文案；
- `conversation.py` 的离线路由、`conversation_provider.py` 的路由提示词；
- `guardrails/**`、`prompt_roles.py`、`data/guardrails/**`、`data/fewshot/**`。

旧流程（`renderer`、`natural_flow`、`draft_flow`、`recovery`、`extractor`、旧 `judge`、`observation_extractor`、`graph/`、CLI trace）不动。

## 需求

- R1 **长提示词英文版**：
  - 访谈员、分析员、复核、护栏判官四份提示词移到同目录的 `*_prompts.py`，各含 `ZH` / `EN` 两份；
  - 原模块提供 `system_prompt()`，在调用时取语言；
  - 被测试按名字导入的常量保留为中文别名；
  - 英文版要意思完整对等，不是摘要，规则编号保持一致。
- R2 **短文案**：
  - 新建 `interview/texts.py`，存放兜底回复、收尾语、复核卡引导语、错误文案、分析员和复核的重试提示，以及离线假数据里的文案；
  - `prompt_roles` 的数据说明（`DATA_NOTICE_ZH`）按语言分表。
- R3 **长度限制**按语言分表，数值见 design D4，提示词里写的数字跟着换。`review._first_clause` 要支持英文句号。
- R4 **护栏**：
  - `rules.v2.json` 加 `replies_en` / `helpline_en`，求助电话号码与中文版相同；
  - `check.reply_for` 按语言取；
  - PII 占位符按语言分表，判官提示词里列出的占位符同步切换；
  - 危机回复引用的按钮名必须与 `strings.en.js` 一致，加一个测试交叉检查。
- R5 **英文输入**：
  - `conversation.py` 离线识别补齐英文缺口（确认、更正、跳过、结束、换话题）；
  - 路由提示词里那一条中文示例换成按语言取；
  - `data/fewshot/` 补约 20 条英文示例，覆盖每种路由类型，原有行不动。
- R6 `*_zh` 字段名不改；`rationale_zh` 在英文提示词里写明 "in English"。

## 验收

- [ ] `en` 下用假适配器跑一段完整自由对话：开场、几轮问答、一次跳过、一次护栏拦截、复核卡。回复和复核里没有中文，用户原话除外。
- [ ] 新增测试：四份英文提示词里没有中文；`pick` 在两种语言下取到对应版本；英文长度限制生效；危机按钮名两边一致。
- [ ] `zh` 下全量测试通过，中文断言不改。
- [ ] 主会话通读四份英文提示词后才能合入。
