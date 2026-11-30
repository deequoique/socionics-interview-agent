# Single-turn assessment loop optimization

## Goal

把当前“模型微操多个工具、一次可提多题”的运行方式，改成符合真实判型对话的一问一答循环：模型第一次只选择一道题；此后每收到一个回答，只进行一次模型判断，同时提交该回答的证据分析、候选调整、当前排序以及下一题建议。Workflow 负责验证、计算收敛、持久化并决定是否真的继续提问。

本任务优化运行时交互和调用效率，不重新设计 Socionics 评分含义，也不校准正式阈值。

## Product Behavior

1. 用户界面每次只能看到并回答一道问题。
2. Agent 第一次只从冻结 24Q 中选择一道最有判别价值的问题。
3. 用户回答后，Agent 基于当前回答和已压缩的判型状态，在同一次模型调用中：
   - 提取一个或多个回答证据；
   - 对候选类型做 `-2..+2` 的证据评分或状态调整；
   - 更新当前候选排序和待区分点；
   - 建议下一道问题。
4. Workflow 在模型判断后计算权威收敛状态：
   - ThresholdStop 模式已收敛时，忽略模型预先建议的下一题并进入最终输出；
   - 未收敛时，只允许展示一道人选合法、尚未询问的问题；
   - ScoredFullReplay 模式即使曾达到阈值，也继续逐题回放至 24Q，用于观察反转。
5. 24Q 离线回放必须模拟同一过程：系统虽然持有全部答案，但每回合只向 Agent 暴露当前问题对应的一个回答。

## Requirements

### R1. 单题、单回答、单决策是新的运行单位

- 新协议不得暴露多题 `question_ids`；选题参数是单数 `question_id`。
- 新状态使用 durable `AssessmentTurnState` 表达当前回合，而不是把单题伪装成 `AnalysisBatchState`。
- 每个 turn 只绑定一个 question 和至多一个 answer；状态按 `awaiting_answer → pending_decision → decided` 推进。
- 旧 batch 协议、旧 `AnalysisBatchState` 和旧 checkpoint 保持可读，不在本任务中隐式迁移或改写。

### R2. 模型每个回答只提交一次完整回合判断

- 新增等价于 `submit_turn_decision` 的复合工具。最终工具名可在 design 中冻结，但语义必须是一笔完整回合事务。
- 工具输入至少包含：observations、candidate changes、当前 ranking、open discriminations 和可空的 next-question proposal。
- 所有 observation 自动绑定当前 answer；模型不再查询或填写 answer ID。
- candidate changes 使用本次 observation 的局部索引引用证据；Workflow 生成 durable evidence ID 并完成索引映射。
- 模型不再通过 `record_observations → revise_candidates → set_current_ranking → ask_questions` 多次调用来完成一个回答。

### R3. Workflow 是权威状态与收敛执行者

- Workflow 必须在一个可回滚事务中：验证 observation、生成 evidence、映射引用、防重复评分、更新候选和 ranking、写 open discriminations、推导收敛、处理 next question、保存 checkpoint。
- 一项校验失败时，本回合分析、评分、排序和下一题均不得部分提交。
- ThresholdStop 的 durable latch 继续是单向的；一旦收敛，模型建议的下一题不能重新打开问卷。
- 未收敛且仍有剩余题时，next question 必须存在、未使用且只有一个；否则返回稳定错误并让模型重提整笔 turn decision。
- 每个 answered turn 的首次 decision 被拒绝后，最多允许 2 次模型纠错；纠错使用同一 current turn/answer 和未改变的语义状态。超过预算后以可恢复的 `decision_repair_exhausted` 失败，不重新提问。
- 模型纠错与 provider HTTP retry 必须分别计数和记录；可确定的文本规范化可以由 Workflow 完成，但下一题等语义判断不得由 Workflow 擅自替模型选择。

### R4. 每个 phase 只给模型当前合法动作

- 初始选题阶段只暴露单题选择工具。
- 回答分析阶段只暴露 `submit_turn_decision`。
- 最终输出阶段只暴露 finalize 工具。
- `inspect_state`、`get_answer_refs`、`list_remaining_questions` 以及原有细粒度写工具不进入新协议的正常工具列表，只保留给 legacy、恢复诊断或开发检查。

### R5. Workflow 主动投影必要上下文

- 每次模型请求由 Workflow 直接提供：当前 question/answer、压缩候选状态、当前 ranking、关键证据摘要、待区分点、收敛摘要和剩余问题目录。
- 当前 answer 是该请求中唯一新暴露的回答；不得包含未来答案、隐藏类型标签或 evaluator label。
- 完整 tool log、checkpoint history、历史回答原文和 provider payload 不发送给模型。
- 不使用 provider conversation state：继续 `store=False`，不使用 `previous_response_id`，本地 `RunState + checkpoint` 是唯一权威状态。

### R6. 评分双模式保持可比较

- 单回合协议同时支持 ScoredFullReplay 和 ThresholdStop 两种模式，并复用同一证据评分规则。
- 收敛改为按连续 answered turns 计算；配置和日志不得继续称为 stable batches。
- 新的 per-turn scoring/convergence 语义必须使用新的 policy/protocol version，不能用旧版本身份恢复旧 checkpoint。
- 正式阈值校准不属于本任务；synthetic 值只用于验证流程。

### R7. 性能和日志必须可审计

- OpenAI SDK 内建重试关闭，由 ToolLoop 保留一层显式、可记录的重试策略，避免双层不透明重试。
- 每个 provider 请求记录：请求序号、phase、开始/结束、latency、request bytes、input/output tokens（provider 提供时）、retry 次数、HTTP/失败分类和返回的 tool action。
- 性能日志不得保存 API key、base URL、provider body 或未授权回答原文。
- 中文 Markdown 运行日志按“回合”展示问题、观察、评分变化、收敛和下一动作，不再以多题 batch 为主体。

## Acceptance Criteria

- [ ] live 和 replay 主路径都严格遵守“一次展示一题、一次接收一个回答”；replay 不会提前暴露后续答案。
- [ ] 初始模型响应只能选择一个问题；每个已回答 turn 只需一个 `submit_turn_decision` 模型响应即可完成分析和下一题建议。
- [ ] 正常单回合运行中 `inspect_state=0`、`get_answer_refs=0`、`list_remaining_questions=0`，原有细粒度 observation/candidate/ranking 工具调用均为 0。
- [ ] `batch_too_large=0`、`duplicate_scoring_answer=0`；新协议 schema 中不存在多题 question array。
- [ ] observation index → evidence ID → score application 的映射确定、可审计，并保持 candidate × answer 去重。
- [ ] 复合事务任一字段非法、checkpoint 写失败或 policy hook 失败时，证据、分数、ranking、收敛和 next question 全部回滚。
- [ ] decision validation error 返回字段级稳定错误和合法选项；同一回答最多 2 次纠错，耗尽后 checkpoint 可从该回答恢复，且不产生重复评分或重新提问。
- [ ] ThresholdStop 在首次合法收敛后忽略 next-question proposal、永久关闭提问并允许最终排序修正；ScoredFullReplay 继续逐题至 24Q。
- [ ] 对 N 个回答，正常 provider 模型 turn 不超过 `N + 2`（首次选题 + N 次回合判断 + 可选 finalize）；不计显式记录的 provider retry。
- [ ] 请求上下文大小保持有界，不随完整 tool/checkpoint history 线性增长；每轮仅发送需求中列出的 state projection。
- [ ] provider telemetry 能解释每次实际 HTTP 尝试、延迟和 token；SDK 与 ToolLoop 不再形成两层重试。
- [ ] 中文 trace 按单个回合展示，JSON 与 Markdown 的 question、evidence、score、convergence 和 next action 可通过稳定 ID 对应。
- [ ] legacy BaseFullReplay、旧 scoring 协议及其现有 checkpoint 不被静默迁移；新旧协议 checkpoint 混用时明确拒绝。
- [ ] deterministic synthetic full-replay、threshold-stop、reversal、ambiguous 和 live pause/resume 均通过；完整单元测试、compileall 与既有 legacy smoke 无回归。
- [ ] 本任务的自动测试不调用真实 provider，不发送真实 IEE 问卷；真实 smoke 另行获得执行确认。

## Out of Scope

- 调整 `-2..+2` 的语义或正式收敛阈值。
- 从 24Q 之外由模型生成新问题。
- UI 视觉设计、真人受试者招募和 benchmark 准确率结论。
- 旧 batch checkpoint 到新 turn checkpoint 的自动迁移。
- 使用 provider conversation state。

## Notes

- 父任务：`08-28-agent-runtime-stabilization`。
- 依赖已归档的 evidence scoring / threshold latch 作为领域规则基线，但新协议必须重新建立 per-turn contract。
- 计划获用户 review 前保持 `planning`，不修改产品代码。
