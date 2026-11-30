# Evidence Scoring and Convergence — Design

## 1. Target architecture

```text
ToolLoop
  │ provider turns / ordered tools / pause-resume
  ▼
ToolExecutor
  │ transactions / visibility / persistence / idempotency
  ▼
AssessmentPolicy
  ├─ BaseFullReplayPolicy          no scoring; runtime smoke
  ├─ ScoredFullReplayPolicy        scoring + counterfactual convergence
  └─ ThresholdStopPolicy           scoring + accepted early stop
             │
             ▼
   EvidenceScoringRules
     ├─ validate score application
     ├─ candidate × answer dedup
     └─ derive convergence snapshot
```

`EvidenceScoringRules` 是确定性 domain component，不调用模型、不执行工具、不落盘。Policy 选择工具 schema、决定停止语义，并在 committed event 后调用共享规则更新 policy-owned state。

## 2. Why three concrete policies

不直接给 `BaseFullReplayPolicy` 加评分，原因是它已经成为可用的 runtime plumbing contract：旧 synthetic smoke、协议和 checkpoint 都依赖“无评分”。静默改变它会让历史运行无法解释。

新增两条 scoring policy 可以同时满足：

- 保留一个最小无评分回归基线；
- 在完整 24Q 中观察评分轨迹和反转；
- 将相同评分规则用于未来真实对话提前停止；
- 避免复制两套 score validation/convergence 算法。

## 3. Policy configuration

建议共享冻结配置：

```python
@dataclass(frozen=True)
class EvidenceScoringConfig:
    score_deltas: tuple[int, ...] = (-2, -1, 0, 1, 2)
    min_leader_score: int = 3
    min_margin: int = 2
    min_stable_batches: int = 2
```

Policy semantic config 还包括：policy name/version、stop mode、question budget、initial/max batch size、tool schema digest。所有字段规范化后进入 checkpoint digest。

默认阈值只用于 synthetic 和开发轨迹；正式 Pilot 前从开发集结果冻结新版本，而不是原地修改同一 policy version。

## 4. Durable score application ledger

在 `RunState` 增加 append-only `score_application_history`：

```yaml
- application_id: score_...
  candidate_type: IEE
  score_delta: 2
  answer_ids: [a_...]
  evidence_ids: [ev_...]
  batch_id: batch_...
  tool_call_id: call_...
  committed_sequence: 17
  score_before: 1
  score_after: 3
```

`application_id` 由 run/candidate/tool-call 确定性生成。去重的语义键是 `(candidate_type, answer_id)`，不能依赖 Evidence ID。

一次 update 可以引用多个 evidence，但所有 evidence 都必须：

- scope 包含目标 candidate；
- 方向与 delta 符号一致；
- 来源 answer 可见；
- 对该 candidate 尚未消费；
- 来自当前已观察 batch 或已经合法暴露但尚未消费的回答。

任一引用失败则整个 candidate update 拒绝；一个 tool call 中任一 update 失败则整个事务回滚。

## 5. Batch analysis semantics

基础 batch transition 不改变：

```text
pending_analysis
  → observe every answer
  → one later effective analysis action
  → analyzed
```

scoring policy 的 effective analysis action：

- 非零 score application 或其他真实 candidate revision；
- 明确 ranking；
- 非空 open discrimination。

因此全模糊批次可以使用 observations + open discrimination 完成，不强制 `+1/-1`。

当 batch 首次变为 analyzed，policy 生成一条 convergence snapshot。一个 batch 只生成一次，即使 checkpoint resume 或后续只读调用也不会重复。

## 6. Convergence state

建议新增：

```yaml
convergence_history:
  - batch_id: batch_...
    answered_question_count: 9
    leader_type: IEE | null
    leader_score: 4
    runner_up_score: 2
    margin: 2
    tied_leaders: []
    stable_leader_batches: 2
    ranking_aligned: true
    threshold_reached: true
    blockers: []
first_convergence:
  batch_id: batch_...
  answered_question_count: 9
  leader_type: IEE
  leader_score: 4
  margin: 2
```

稳定计数只按连续 analyzed batches 计算；leader 改变、并列、被 soft-excluded 或 ranking 冲突时重置。分数下降但 leader 不变时，可以保留连续 leader 计数，但只有当前 snapshot 同时满足所有阈值才算 converged。

## 7. Stop-mode state machine

### ScoredFullReplayPolicy

```text
batch analyzed
  → derive convergence
  ├─ not reached → select next batch
  └─ reached → record first_convergence → still select next batch

24Q + final batch analyzed + complete ranking
  → finalize(all_24_completed | insufficient_information)
```

后续 snapshot 与 first convergence 对比，从日志可计算 leader reversal、threshold loss 和 final recovery，不需要模型自报。

### ThresholdStopPolicy

```text
batch analyzed
  → derive convergence
  ├─ not reached and questions remain → select next batch
  ├─ not reached and 24Q exhausted → finalizing
  └─ reached → finalizing; reject subsequent ask_questions

complete 16-type ranking aligned with score leader
  → finalize(score_threshold_reached)
```

Policy 不自动生成 ranking。如果模型给出的 Top-1 与唯一 score leader 不一致，返回稳定错误并保留状态，让下一 provider turn修正或解释，但不继续提问。

## 8. Tool schema and protocol isolation

- `BaseFullReplayPolicy` 继续使用 `a1-tools.full-replay.v1`，无 score 字段。
- scoring policies 使用新的明确版本（实施时冻结，例如 `a1-tools.scoring.v1`），包含 `score_delta`、score summary 和 `score_threshold_reached`。
- tool definitions 仍由 policy 提供；ToolLoop request 不能调用全局默认 schema。
- scoring protocol 文本明确：分数未校准、证据方向要求、同 candidate-answer 不得重复、模糊批次可零分、完整 ranking 仍由 Agent 提交。

旧 FullReplay checkpoint 只能由相同 Base policy 恢复；实验性 v0.3 checkpoint 不做隐式 migration。

## 9. Agent-visible state

scoring policy 的 `state_summary` 可增加：

```yaml
candidate_scores: {IEE: 3, IEI: 1}
score_summary:
  leader_type: IEE
  leader_score: 3
  runner_up_score: 1
  margin: 2
  stable_leader_batches: 2
  threshold_reached: true
  blockers: []
scored_answer_ids_by_candidate: {...}
```

只暴露非零分和必要去重引用，不返回回答文本、reference label 或 evaluator 结果。完整 reasoning 仅进入获授权的本地 trace。

## 10. Human-readable trace projection

完整 JSON 仍是唯一 source of truth。在此之上增加确定性 `TraceSummaryRenderer`（具体名称实施时冻结），从 `RunState`、batch history、score applications、convergence history 和 tool-call log 生成 Markdown，不在 renderer 中重新推导或修改评分状态。

建议摘要结构：

```markdown
# Run summary
- Policy / protocol / model / synthetic
- Questions answered / batches / stop reason
- Final Top-4 and scores
- First convergence / reversals / final alignment

## Batch 1 · q01–q03
- Asked for: discrimination intent
- Observed: answer/evidence references and concise observations
- Score changes: IEE +2 (0 → 2), IEI -1 (0 → -1)
- Current leaders: IEE 2, EII 1, ...
- Convergence: no — leader score below 3; stability 1/2
- Next: unresolved discrimination / next question IDs
```

Renderer 只消费已验证的结构化字段，并在每一行保留相应 ID 或锚点。默认 safe Markdown 不嵌入回答原文；详细本地模式可以列出 source-span 引用，但仍不复制未授权内容。

CLI 输出保持短：展示关键状态和两个落盘路径。详细内容进入：

```text
<run>.json        complete auditable state and tool results
<run>.summary.md  deterministic human-readable projection
```

生成 JSON 与 Markdown 必须是同一次成功 run 的原子交付；summary 生成失败不能把不完整摘要伪装成成功结果。摘要字段顺序固定，便于 Git/diff 和人工比较。

## 11. Deterministic validation adapters

新增可脚本化的 synthetic adapter/fixture，至少支持三条轨迹：

1. `steady_convergence`：IEE 连续得分，FullReplay 在早期记录收敛但完成 24Q；ThresholdStop 在相同位置停止。
2. `reversal_after_convergence`：早期 IEE 收敛，后续 ILI 反超；只用于 FullReplay 验证反转记录。
3. `ambiguous_no_convergence`：所有 observation ambiguous、无非零分，完整跑完后信息不足。

这些 fixture 验证 workflow，不模拟真实 Socionics 判断。

## 12. Compatibility and rollback

- 先新增 shared rules 和新 policies，不修改 Base policy 的已验收行为。
- 每个 state/schema 变化都做 round-trip 和 old checkpoint isolation test。
- ToolExecutor 现有实验性 scoring mutation 逐步收口到 shared validation；在新 policy focused tests 通过前不删除旧诊断代码。
- 回滚边界是停止选择 scoring policy；BaseFullReplay 和当前 synthetic smoke 始终可运行。
- 可读摘要是 JSON trace 的派生投影；必要时可以关闭 renderer 而不影响 checkpoint、resume 或评分语义。
- 本任务不调用真实 provider，不触碰真实 IEE checkpoint。
