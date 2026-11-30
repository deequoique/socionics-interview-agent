# Single-turn Assessment Loop — Design

## 1. Target flow

```text
首次模型调用
  └─ select_question(question_id, intent)
       ├─ live: 展示一题并暂停
       └─ replay: 只读取该题答案

每次收到一个回答
  └─ Workflow 构造 TurnContext
       └─ 单次模型调用 submit_turn_decision(..., next_question?)
            └─ ToolExecutor 原子执行
                 ├─ 验证并生成 evidence IDs
                 ├─ 应用 candidate changes / score
                 ├─ 更新 ranking / open discriminations
                 ├─ AssessmentPolicy 推导 convergence
                 ├─ converged: 忽略 next question，进入 finalizing
                 └─ not converged: 验证并展示/回放一道人选下一题
```

模型负责“如何理解回答、下一步最值得问什么”；Workflow 负责“这些判断是否合法、状态如何确定地变化、是否已经达到停止条件”。

## 2. Protocol and compatibility boundary

新增协议身份，规划冻结为：

```text
a1-tools.single-turn-scoring.v1
```

新协议只服务单题评分模式。旧协议继续保留：

- `a1-tools.full-replay.v1`：legacy 无评分 batch smoke；
- `a1-tools.scoring.v1`：legacy scoring batch traces/checkpoints。

新 checkpoint 必须绑定 protocol、policy name/version、turn config、scoring config、question bank digest 和 tool schema digest。旧 checkpoint 不自动补 turn 字段，也不能由新 policy 恢复。

新 concrete policy 建议为：

```text
SingleTurnScoredFullReplayPolicy
SingleTurnThresholdStopPolicy
```

两者共享单回合证据/评分规则和 tool schema，只在收敛后是否继续提问上不同。现有 Base/Scored/Threshold policies 留作 legacy regression，不原地改变版本语义。

## 3. Durable turn state

新协议使用独立的 durable state：

```yaml
turn_id: turn_...
question_id: q07
answer_id: a_...
status: awaiting_answer | pending_decision | decided
evidence_ids: [ev_...]
decision_call_id: call_...
next_question_id: q13 | null
created_sequence: 12
decided_sequence: 14 | null
```

`RunState` 为新协议持有 `current_turn` 和 append-only `turn_history`。旧 `current_batch/batch_history` 只由 legacy 协议使用；同一 run 不得同时推进两套状态。

收敛历史使用 turn identity 和 `stable_leader_turns`，不把单个回答称为 batch。既有 batch trace 的字段保持不变，新的 turn trace 使用新 schema/version，避免历史含义被重写。

## 4. Phase-specific tool surface

### `select_question`

只在 `selecting_seed` 暴露：

```json
{
  "question_id": "q07",
  "discrimination_intent": {
    "target": "要区分的候选或二分",
    "reason": "为什么现在问它"
  }
}
```

参数是单数 question ID。Workflow 从冻结题库取得题面；模型不能自行改写 24Q。

### `submit_turn_decision`

只在 `pending_decision/analyzing` 暴露。规划 schema：

```json
{
  "observations": [
    {
      "observation": "对当前回答的简洁判断",
      "effect": "supports",
      "candidate_scope": ["IEE", "EII"],
      "alternative_explanations": [],
      "strength": "moderate",
      "source_quote": "当前回答中的原句"
    }
  ],
  "candidate_changes": [
    {
      "candidate_type": "IEE",
      "score_delta": 2,
      "support_observation_refs": [0],
      "counter_observation_refs": [],
      "status": "active",
      "tier": "leading",
      "reason": "为什么调整"
    }
  ],
  "candidate_order": ["IEE", "EII", "ILE", "IEI"],
  "ranking_rationale": "当前排序依据",
  "open_discriminations": ["仍需区分 IEE 与 EII"],
  "next_question": {
    "question_id": "q13",
    "discrimination_intent": {
      "target": "IEE vs EII",
      "reason": "当前最有信息价值"
    }
  }
}
```

`next_question` 字段必需但值可为 null。模型提交的是建议；Workflow 完成评分后才有权决定是否采用。

所有 observation 都隐式绑定 `current_turn.answer_id`。模型用本次数组索引引用 observation，不接触 evidence ID。`source_quote` 由 Workflow 在当前回答内定位并生成 span；supports/contradicts 需要可定位引用，ambiguous observation 可不带引用。这样消除模型手写字符 offset 导致的 `invalid_source_span`。

### `finalize_assessment`

只在 `finalizing` 暴露。继续要求显式完整 ranking 和 uncertainty；ThresholdStop 的 Top-1 必须与合法 score leader 对齐。最终输出保持与现有报告兼容，新增 turn trace identity。

### Debug/legacy tools

`inspect_state`、`get_answer_refs`、`list_remaining_questions`、`ask_questions`、`record_observations`、`revise_candidates`、`set_current_ranking` 和 `record_open_discriminations` 不属于新协议正常工具定义。它们可以继续服务旧协议或显式诊断入口，但不能被新 Agent 自由调用。

## 5. TurnContext projection

每次 provider 请求是独立、无状态的。Workflow 构造有界上下文：

```yaml
run:
  phase: analyzing
  policy: single_turn_threshold_stop
current_turn:
  question_id: q07
  question_text: ...
  answer_id: a_...
  answer_text: ...
candidates:
  # 16 型的 status/tier/score/evidence counts；不含完整历史
ranking: [IEE, EII, ILE, IEI]
key_evidence:
  # 近期或当前领先候选的简洁、已持久化摘要
open_discriminations: [...]
convergence:
  leader, margin, stable_leader_turns, blockers, thresholds
remaining_questions:
  - question_id: q13
    question_text: ...
```

当前回答直接进入 `current_turn`，因此 resume 后也不需要模型调用 `get_answer_refs`。Workflow 只允许从已绑定 AnswerSource 重新取得该 answer；未来答案永不进入 projection。

完整工具日志、checkpoint history、旧回答原文和 provider function-call replay 不进入下一次语义请求。`store=False` 且无 `previous_response_id`；每次请求都可由本地 checkpoint 和 AnswerSource 重建。

## 6. Atomic decision transaction

`submit_turn_decision` 不通过嵌套调用旧 executor 工具实现，因为那会产生多次提交和部分状态。实现应提取/复用纯验证函数，在 cloned state 上分阶段执行：

1. 验证 current turn 处于 `pending_decision` 且 answer 可见；
2. 验证 observations，只允许引用当前 answer；
3. 为 observations 确定性生成 evidence IDs，并把 local refs 映射为 IDs；
4. 验证所有 candidate changes，包括 effect/scope/sign/reason 和 candidate × answer 去重；
5. 在 staged state 应用 evidence、score applications、candidate status/tier；
6. 验证并更新 candidate ranking 和 open discriminations；
7. policy 从 staged state 生成本 turn convergence snapshot；
8. 根据 stop mode 决定 ignore / require / validate next question；
9. 更新 current turn/history 和下一 turn；
10. 写一个 tool transaction checkpoint；失败则恢复 transaction 前 state。

若未收敛但 next question 缺失、重复或非法，整笔 decision 拒绝。这样不会出现“评分已落盘、选题失败后又重复分析同一回答”的半提交状态。

拒绝结果提供 safe、字段级错误，例如 `question_not_available`、字段路径和 remaining question IDs。语义状态保持 transaction 前不变；拒绝审计记录可以单独持久化，但不能进入证据、评分、ranking 或 convergence ledger。模型继续看到同一 TurnContext，并用新的 call ID 重提完整 decision。

每个 answered turn 允许首次提交加最多 2 次纠错。耗尽后 run 进入可恢复的 `failed/decision_repair_exhausted`，current turn/answer 仍处于 pending decision，resume 不重新选题或读取其他回答。HTTP retry 是另一计数维度，不消费 decision repair budget。

## 7. Live and replay behavior

### Live

`select_question` 或合法的 `next_question` 将状态推进为 `awaiting_answer` 并暂停。外部只可提交该 question 的一个 answer；提交后变为 `pending_decision` 并恢复 loop。

### Replay

选择问题后，AnswerSource 只读取该 question 的一个 answer，并推进到 `pending_decision`。下一次模型请求只携带这个 turn 的问答。虽然 fixture 内含完整 24Q，其他 answer 在被选中前不可访问。

两种模式共用相同 state/policy/executor；差异只在 AnswerSource 是否立即返回当前 answer。

## 8. Convergence and finalization

SingleTurnScoredFullReplayPolicy 每个 decided turn 都记录 counterfactual convergence，但始终逐题继续到 24Q。SingleTurnThresholdStopPolicy 在第一个合法 threshold snapshot 设置 durable latch：

- 忽略同一 decision 中预先提交的 next question；
- phase 进入 `finalizing`；
- 以后永久拒绝任何 select/next question；
- 允许模型在 finalize 阶段修正完整 ranking；
- ranking mismatch 不能重新开放问卷。

若未达到阈值但 24Q 已用尽，同样进入 finalizing，stop reason 根据最终信息决定。

## 9. Provider retry and telemetry

OpenAI SDK client 使用 `max_retries=0`。ToolLoop 负责唯一重试层，并为每次 HTTP attempt 记录：

```yaml
provider_request_id
model_turn_index
attempt_index
phase
started_at / finished_at / latency_ms
request_bytes
input_tokens / output_tokens / total_tokens
provider_status / safe_error_code
returned_tool_names
```

provider 响应解析需保留 usage 和 request metadata 的安全子集。日志不记录 request/response body、base URL、key 或 answer text。中文 Markdown 聚合为“模型调用”和“回合”两类视图，从而区分业务 turn、模型 turn 和 HTTP retry。

Decision validation rejection 另记 `decision_attempt_index` 和 stable error code；首次提交后最多 2 次 repair。只有 provider 调用本身失败时才进入 HTTP attempt/retry 统计。

## 10. Call-count contract

对于 N 个已回答问题：

```text
1 次 initial selection
+ N 次 submit_turn_decision
+ 0 或 1 次 finalize
= 最多 N + 2 个正常 model turns
```

显式 retry 单列，不伪装成新的业务 turn。完整 24Q 最多 26 个正常模型调用；如果第 6 题收敛，最多 8 个。工具调用与模型调用应近似一一对应，不再出现一次 run 84 个细粒度工具调用。

## 11. Trace projection

JSON 是 audit source。新中文 Markdown 按 turn 渲染：

```markdown
## 回合 6 · q07
- 问题：...
- 回答引用：a_...
- 观察：...
- 评分：IEE +2（2 → 4）
- 当前排序：IEE, EII, ...
- 收敛：否；差距不足
- 下一题：q13；用于区分 IEE / EII
```

安全默认日志不复制回答原文，只保留 answer ID、模型显式 observation/reason 和 source quote 的定位 ID。获授权的本地详细 JSON 可保存当前可见数据，但不能记录隐藏 chain of thought。

## 12. Rollback strategy

- 新协议、新 state 和新 policies 与 legacy 并存；最小回滚是停止选择 single-turn protocol。
- 实现阶段先增加新 contract tests，再接入 CLI；旧 CLI/smoke 默认行为在新路径稳定前不替换。
- 所有 schema/checkpoint 改动先做 round-trip 和 cross-protocol rejection tests。
- 不用 destructive Git 操作；每个阶段独立提交或保持可用的 patch 回退点。
