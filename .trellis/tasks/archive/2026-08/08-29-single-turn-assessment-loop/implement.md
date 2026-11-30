# Single-turn Assessment Loop — Implementation Plan

> Planning artifact only. Do not start implementation until the user reviews and explicitly approves this plan.

## Phase 0 — Freeze baseline and contracts

- [ ] 记录当前 full test、compileall、BaseFullReplay 和 scoring synthetic smokes 基线。
- [ ] 保存真实 IEE 失败 run 的只读调用统计，作为优化前对照；不恢复或再次发送真实数据。
- [ ] 为“一题、一答、一 decision”写失败优先的 contract tests。
- [ ] 冻结新 protocol/policy/version 名称及 cross-protocol checkpoint rejection 行为。

Validation: legacy tests/smokes unchanged; no network.

Rollback point: only task/tests/contracts, no production behavior change.

## Phase 1 — Add single-turn schemas and context projection

- [ ] 新增 `AssessmentTurnState`、per-turn convergence identity 和 provider telemetry schema。
- [ ] 在 `RunState` 增加 new-protocol-only `current_turn/turn_history`，并防止 batch 与 turn 状态同时活跃。
- [ ] 实现 `TurnContext` projection，只包含当前 QA、压缩候选、关键证据、收敛和剩余问题。
- [ ] 增加 replay/live answer visibility、serialization、privacy 和 resume round-trip tests。
- [ ] 保持 legacy checkpoint 读取；新旧协议 resume 必须明确拒绝混用。

Validation: schema tests, privacy negative assertions, replay only-current-answer assertions.

Rollback point: schemas are unused by legacy path.

## Phase 2 — Add phase-specific single-turn tools

- [ ] 冻结 `select_question` 和 `submit_turn_decision` strict schemas。
- [ ] `select_question` 只接受单数 question ID，接入 frozen 24Q 和 live/replay source。
- [ ] 从现有 observation/candidate/scoring handlers 提取可复用的 pure validation/apply helpers；不在复合工具内部嵌套提交旧工具。
- [ ] 实现 observation local refs → evidence IDs、source quote 定位、candidate × answer 去重和 ranking/open-discrimination validation。
- [ ] 实现整笔 decision 的 staged mutation、单 checkpoint commit 和全量 rollback。
- [ ] 实现字段级安全拒绝结果、per-turn decision attempt 计数、最多 2 次纠错和可恢复 `decision_repair_exhausted`。
- [ ] 增加非法 ref、quote、sign/scope、duplicate answer、ranking、next question、纠错耗尽和 checkpoint failure 测试。

Validation: one decision produces one durable tool record/checkpoint; all injected failures leave state byte-equivalent before transaction.

Rollback point: new tools still not exposed by public loop.

## Phase 3 — Add single-turn policies and convergence

- [ ] 实现共享 single-turn scoring policy base，复用已经验收的 EvidenceScoringRules 不变量。
- [ ] 实现 `SingleTurnScoredFullReplayPolicy`：每 turn 记录收敛，24Q 前永不停止。
- [ ] 实现 `SingleTurnThresholdStopPolicy`：首次合法收敛设置 durable latch、忽略 next proposal、永久关闭提问。
- [ ] 把稳定性改为连续 turns，使用 new-version semantic config/digest。
- [ ] 验证 tie、leader change、ranking mismatch、soft exclusion、reintroduction 和 reversal。

Validation: full-replay/threshold state matrices and cross-policy checkpoint mismatch tests.

Rollback point: callers continue selecting legacy policies.

## Phase 4 — Simplify ToolLoop and provider requests

- [ ] 按 phase 只构造当前合法工具列表；正常路径完全隐藏 inspect/get/list 和细粒度写工具。
- [ ] 每次请求直接放入 TurnContext，移除新协议对 previous function-call history 的语义依赖。
- [ ] live 在一题后暂停、一答后恢复；replay 每次只暴露被选中的一个 answer。
- [ ] 处理 `submit_turn_decision` 的 next-question proposal：收敛时 ignore，未收敛时 require/validate。
- [ ] 把 SDK `max_retries` 设为 0，并在 ToolLoop 建立单层显式 retry/telemetry。
- [ ] 分离 HTTP retry、decision repair 和业务 turn 计数，确保模型字段纠错不被记成网络重试。
- [ ] 保留 legacy ToolLoop path，避免现有 checkpoint/smoke 被新语义重写。

Validation: N-answer call-count tests, resume after provider failure, no duplicate semantic replay, request-size projection tests.

Rollback point: single-turn entry point can be disabled independently.

## Phase 5 — Turn-based trace and CLI

- [ ] 新增 single-turn JSON/Markdown projection，标题和字段使用中文“回合”。
- [ ] 增加 provider request/attempt 性能表，区分业务 turn、模型 turn 和 retry。
- [ ] 保持 JSON/Markdown pair-write rollback 和 deterministic ordering。
- [ ] 增加 CLI/synthetic entry 选择 two stop modes；不改 legacy smoke 默认入口。
- [ ] CLI 安全摘要展示 answered turns、model calls、HTTP attempts、latency、tokens、retries、first convergence 和 artifact paths。

Validation: JSON↔Markdown fact correspondence, privacy snapshots, second-file failure rollback.

## Phase 6 — Synthetic and live quality gate

- [ ] deterministic 单题 ScoredFullReplay：24 个回答、最多 26 model turns、24 decision transactions。
- [ ] deterministic 单题 ThresholdStop：在冻结 synthetic turn 收敛且以后没有问题被读取。
- [ ] reversal：FullReplay 继续并正确记录 leader reversal。
- [ ] ambiguous：24Q、零非零评分、信息不足。
- [ ] live pause/resume：每次 pending 只有一个 question，逆序/额外 answer 被拒绝。
- [ ] 断言正常路径 `inspect/get/list/record/revise/rank/ask_questions` 调用均为 0。
- [ ] 运行 full unit suite、compileall、legacy Base/scoring smokes。
- [ ] 独立 reviewer 检查事务原子性、隐私、checkpoint compatibility、call count 和缺失负例。

Suggested validation:

```bash
python3 -m unittest tests.test_single_turn_policy tests.test_single_turn_loop -v
python3 -m unittest discover -s tests -v
python3 -m compileall -q socionics_agent tests
python3 -m socionics_agent tool-check
```

No real provider and no real questionnaire data.

## Phase 7 — Documentation and handoff

- [ ] 把已实现的 single-turn policy、错误码、telemetry 和测试约定回写 backend spec。
- [ ] 记录优化前后 synthetic 调用数、request-size 和 checkpoint 数对照。
- [ ] 由独立 reviewer 关闭 findings 后提交、归档 child，并更新父任务状态。
- [ ] 若用户随后确认真实 smoke，另开执行记录并沿用既有数据发送授权；不把真实调用混入本任务自动 gate。

## Review gates

- [ ] 用户 review `prd.md`、`design.md` 和 `implement.md`。
- [ ] 用户明确批准后才执行 `task.py start`。
- [ ] 实现交给 implementation sub-agent；测试与代码审查交给独立 review sub-agent。
- [ ] 任一 compatibility/privacy/atomicity finding 未关闭时不得 commit/archive。

## Risky areas

- `socionics_agent/tools.py`：复合事务不能通过嵌套旧工具形成多 checkpoint。
- `socionics_agent/policy.py` / `scoring.py`：从 stable batches 改为 stable turns 时不能污染 legacy policy。
- `socionics_agent/schemas.py`：batch/turn 状态互斥与旧 checkpoint round-trip。
- `socionics_agent/loop.py`：无状态请求、live pause/resume、call count 和 retry 所有权。
- `socionics_agent/openai_tools_adapter.py`：usage/telemetry 提取且不泄漏 provider body。
- `socionics_agent/trace.py`：per-turn 历史不能回填最终状态，也不能把回答原文写进默认日志。
