# 评分日志默认中文输出

## Goal

让人工审阅者无需理解英文 runtime 术语，就能直接阅读评分运行的 Markdown 日志和终端结束摘要；同时保持完整 JSON、稳定 ID、协议枚举和 checkpoint 契约不变，避免本地化破坏机器审计与历史兼容性。

## Background and Confirmed Facts

- `render_scoring_markdown` 当前把标题、字段标签、状态说明、收敛 blocker 和下一步提示写成英文。
- `scoring-check` 的终端输出当前是 JSON object，字段名和内部枚举均为英文机器标识。
- 完整 `<run>.json` 是审计 source of truth；`<run>.summary.md` 是确定性人类可读投影。
- Markdown 已包含 batch、question/answer/evidence/tool/application/convergence ID，不展示回答原文或隐藏 reference label。
- 用户已决定今后的评分日志使用中文。

## Requirements

### R1. Markdown 默认使用简体中文

- 将评分摘要的标题、字段标签、段落标题、空值说明、警告、下一步提示和自然语言解释改为简体中文。
- 每批仍按“本批问题 → 回答引用 → 观察 → 分数变化 → 收敛判断 → 下一步”展示。
- `reason` 是 Agent 生成的原始理由：renderer 不擅自翻译其内容，只将标签“原因”中文化，避免改变推理证据。
- `candidate_type`、question/answer/evidence/tool/application/convergence ID、policy/protocol/version、文件名和数值保持原样。
- `effect`、blocker、stop reason 等机器枚举保持原始 code，同时在 Markdown 中提供稳定的中文释义；未知 code 回退为原值，不报错。

### R2. CLI 提供中文可读结束摘要

- `scoring-check` 成功后默认输出简洁中文摘要，而不是要求用户阅读英文 JSON 字段。
- 摘要至少包含：运行状态、模式、场景、完成题数、批次数、评分次数、Top-4、首次收敛位置、反转次数、停止原因、JSON 路径和 Markdown 路径。
- CLI 中 policy/mode/scenario/stop reason 等机器值可保留在中文标签后，保证排错和复现实验时仍能精确复制参数。
- 完整运行 JSON 文件结构、字段名和枚举不本地化；现有 API/程序化消费者不受影响。

### R3. 确定性、隐私与兼容性

- 中文 Markdown 对同一 RunState 必须确定性一致，字段和候选顺序稳定，可用于 diff。
- JSON 与 Markdown 中的 score/convergence 稳定 ID 必须继续一一对应。
- 默认 Markdown 和 CLI 不包含回答原文、隐藏 reference label 或 provider 私有 payload。
- JSON/Markdown 成对写入与失败回滚语义保持不变。
- BaseFullReplay、scoring policy、checkpoint、协议版本和评分/收敛逻辑不得因本任务改变。

## Acceptance Criteria

- [ ] `scoring-check` 生成的 `.summary.md` 主体标题与说明均为简体中文，不再出现原英文 UI 标签。
- [ ] 每个 batch 能用中文看出问题、观察、加减分原因、收敛 blocker 和下一步。
- [ ] effect、blocker、stop reason 显示“中文释义 + 原始 code”，未知 code 安全回退。
- [ ] Agent 原始 `reason`、所有稳定 ID、类型代码、protocol/policy 和数值保持不变。
- [ ] CLI 默认输出中文标签并覆盖运行状态、Top-4、首次收敛、反转、停止原因和两个日志路径。
- [ ] 完整 JSON artifact 的 schema、字段名、枚举和内容不因本地化改变。
- [ ] 中文 Markdown 仍通过确定性、JSON↔Markdown ID、tie、reason、隐私和 paired rollback 测试。
- [ ] 全量测试、compileall、BaseFullReplay smoke、Scored FullReplay smoke 和 ThresholdStop smoke 通过。

## Out of Scope

- 翻译 Agent 自由文本 reason、受访者回答或 Socionics 类型代码。
- 建立通用 i18n 框架、语言选择参数、英文/中文双语切换或 UI。
- 修改 JSON schema、协议文本、tool schema、评分、收敛阈值或停止策略。

## Key Decision

本任务采用“人类投影中文化、机器契约保持英文 code”的最小方案。这样中文日志可读，同时不会把本地化扩散到 checkpoint、评测器和其他程序化消费者。
