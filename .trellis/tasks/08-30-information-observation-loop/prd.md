# Inline information judgment in the single-turn loop

## Goal

让 A1 在保持“一题一次 submit”边界的前提下记录信息量判断，并由
runtime 保存独立的信息理论账本，支持后续按信息量换题。

## Requirements

- `submit_turn_decision` 可携带可选的信息特征和信息量判断；
- 信息量判断包含 `low` / `moderate` / `high`、原因和建议题目路线；
- runtime 将信息判断与类型证据、Quadra 信号分开保存；
- 低信息判断更新连续低信息计数，但不作为负面类型证据；
- A1 analyzing 阶段默认只暴露 `submit_turn_decision`，不要求模型协调第二个工具；
- 下一题仍由模型在 `next_question` 中提出，runtime 负责合法性校验。

## Acceptance Criteria

- [x] 普通 A1 流程每个回答只需要一次决策工具调用；
- [x] 信息特征可被 schema 暴露并由 runtime 映射、持久化；
- [x] 信息量判断可 round-trip 保存，并出现在后续状态摘要；
- [x] 信息判断不改变候选证据、Quadra 信号或评分语义；
- [x] 全部现有测试及新增专项测试通过。

## Notes

- Keep `prd.md` focused on requirements, constraints, and acceptance criteria.
- Lightweight tasks can remain PRD-only.
- For complex tasks, add `design.md` for technical design and `implement.md` for execution planning before `task.py start`.
# Connect Information Observation Loop

## Goal

让 A1 在每个回答决策中真正记录信息元素观察，并由 runtime 更新独立的信息理论账本。

## Scope

- Pilot 使用的 A1 policy 默认开启 `record_information_observations`；
- provider schema、protocol text 和 policy 的可用工具保持一致；
- 信息观察先提交，再提交类型决策，且不改变候选分数或 Quadra；
- 验证低信息 streak、伦理方向切换和信息信号持久化；
- 不改 24 题题库、不运行 Pilot、不引入 RAG。

## Acceptance Criteria

- A1 analyzing 阶段同时暴露信息观察工具和类型决策工具；
- 模型可以提交 EX/NR/ST/TM 参数观察，runtime 保存 answer-scoped 信息记录；
- 普通 `submit_turn_decision` 不再承载或吞掉信息观察；
- 连续低信息后建议切换路线，有有效信息后 streak 正确归零；
- checkpoint round-trip 保留信息观察和 assessment；
- 全部现有测试及新增专项测试通过。
