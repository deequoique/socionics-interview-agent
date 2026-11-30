# Formal frozen B0 versus A1 Pilot execution

## Goal

在已冻结的 20 个 respondent group 上，正式运行 B0 与当前 A1，并生成可审计的配对结果。B0 和 A1 使用相同 visible case；正确类型只在 evaluator-private sidecar 中使用。

## Requirements

### Execution boundary

- 只运行 `data/normalized/agent-visible.core_24q.iee-smoke-excluded.frozen.jsonl` 中的 20 个案例；
- B0 使用一次性完整 24Q adapter；A1 使用当前 `SingleTurnThresholdStopPolicy` 和 Quadra gate；
- 不运行 B1，不修改 A1 规则，不把 label、source hash/path 或答案以外的内部字段送给模型；
- B0 与 A1 使用同一模型版本、reasoning effort 和超时配置；SDK 隐式重试关闭，runtime retry 可观测；
- 每个案例使用稳定 pair ID；单侧失败保留并分类，不静默从 cohort 删除。

### Artifacts

- evaluator-private JSON：含 labels、准确率、confusion matrix、逐 case 配对结果和完整运行身份；
- safe JSON/Markdown：不含 labels、correctness、predictions、answers、source metadata 或 free reasoning；
- A1 checkpoint/traces 保存在 gitignored local directories；原始问卷只读；
- 产物写入完成后做 digest、membership、privacy 和 cross-arm consistency review。

### Go/No-Go

- Go：20-case cohort 完整加载，B0/A1 identity 一致，报告成功写入，失败分类和安全扫描通过；
- No-Go：cohort drift、identity mismatch、label leakage、artifact rollback failure 或无法解释的 evaluator error；
- 评测成绩本身不自动决定是否发布 A1，Go/No-Go 只描述本轮执行质量。

## Acceptance Criteria

- [ ] 20 个 frozen case 成功通过 visible/labels/manifest/metadata 校验；
- [ ] B0/A1 成对运行完成或按稳定 failure code 记录；
- [ ] private/safe JSON 与 Markdown 产物存在且可复现；
- [ ] Top-k、配对改进/回退、A1 题数/收敛/Quadra/uncertain 和成本指标可复核；
- [ ] 无 label、answer、source path/hash、source quote 泄漏到模型请求或 safe artifact；
- [ ] 运行失败、provider retry、checkpoint 和 evaluator error 有明确 Go/No-Go 结论；
- [ ] 本轮不修改或重新冻结数据，不运行 B1 或其他 ablation。

## Notes

- Keep `prd.md` focused on requirements, constraints, and acceptance criteria.
- Lightweight tasks can remain PRD-only.
- For complex tasks, add `design.md` for technical design and `implement.md` for execution planning before `task.py start`.
