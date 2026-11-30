# Runtime 分层收敛与 Quadra 复核执行记录

## Phase 0 — Baseline and inventory

- [x] 固定 loop/state/tools/checkpoint 基线并保持原有测试通过；
- [x] 复用 single-turn observation/evidence/scoring 边界，不让模型写 score 或最终标签；
- [x] 只运行 synthetic/no-network 验证，不触碰真实受访者 checkpoint。

## Phase 1 — Freeze v0.1 vocabulary

- [x] 冻结民主/贵族、欢快/严肃、审慎/果断三条语言轴；
- [x] 冻结 Alpha/Beta/Gamma/Delta 与 16 型映射；
- [x] 采用跨问题、跨轴、无未解决反证的定性置信度；
- [x] 规则写入 `data/rules/quadra-language-rules.v0.1.json`；
- [x] 理论说明写入 `docs/theory/quadra-language-reference.md`；
- [x] 当前只允许从剩余冻结 24Q 选题，不生成题库外问题，不启用 RAG。

## Phase 2 — Runtime integration

- [x] 增加 provider-neutral `QuadraSignal`、`QuadraAssessment`、`QuadraRules`；
- [x] single-turn observation 可提交受限 `language_signals`，provenance 和稳定 ID 由 runtime 补充；
- [x] 跨回答合并 Quadra signal ledger，并重新计算 Quadra assessment；
- [x] 评分收敛只形成第一层结果；没有 Quadra 证据、低置信度或冲突时不设置最终 latch；
- [x] 只有类型所属 Quadra 与高置信语言 Quadra 一致时记录 final convergence turn 并停止；
- [x] 24Q 用完仍冲突时拒绝 `all_24_completed` 确定结论，只允许不确定结论；
- [x] registry version/digest 和 tool schema 纳入 checkpoint identity；
- [x] safe summary 只显示信号数量、assessment 和冲突数量，不显示回答原文。

## Phase 3 — Validation

- [x] 覆盖四象限映射、正向、未知、单轴低置信、跨层冲突和同轴反向证据；
- [x] 覆盖 runtime-owned provenance、checkpoint round-trip 和 registry digest mismatch；
- [x] 覆盖“评分已收敛但无 Quadra 证据仍继续”；
- [x] 覆盖“评分初步收敛早于 Quadra final convergence”的审计投影；
- [x] 覆盖 q24 仍冲突时必须以 `insufficient_information` 结束；
- [x] 完整 unittest：134 tests passed；
- [x] `python3 -m compileall -q socionics_agent`；
- [x] `python3 -m socionics_agent tool-check`：24/24 completed；
- [x] single-turn full-replay ambiguous smoke：24/24 uncertain；
- [x] single-turn threshold smoke：score 在 q2 初步收敛，Quadra 在 q3 通过后最终停止。

## Deferred

- 通用 theory dimension 的 exclude/restore registry；
- 上升/下降等第三层 verifier；
- 数值化 Quadra 置信度；
- 题库外现场生成诊断题；
- RAG、独立测试集和正式 Pilot 准确率审计。

这些内容需要新的规则来源、测试集和单独任务，不属于 Quadra v0.1 runtime gate。
