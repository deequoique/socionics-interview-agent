# Assessment Policy + BaseFullReplayPolicy — Design

## 1. Target architecture

```text
ToolLoop
  │ builds request / executes ordered calls / pauses or resumes
  ▼
ToolExecutor
  │ transactions / visibility / state mutation / checkpoints
  ▼
AssessmentPolicy
  ├─ BaseFullReplayPolicy      ← implement now
  └─ ThresholdStopPolicy       ← future scoring child
```

Policy 是 workflow rule object，不是第二个 Agent，也不调用 LLM。它只根据 state 和 tool event 返回 allow/reject/transition decision。

## 2. Proposed policy contract

最小 contract 应覆盖以下能力；实施时可以调整方法名，但不能重新把语义塞回 executor：

```python
class AssessmentPolicy(Protocol):
    name: str
    version: str

    def tool_definitions(self) -> tuple[dict[str, Any], ...]: ...
    def validate_tool_call(self, state: RunState, call: ToolCall) -> None: ...
    def on_tool_committed(
        self,
        before: RunState,
        after: RunState,
        call: ToolCall,
        result: Mapping[str, Any],
    ) -> None: ...
    def semantic_config(self) -> Mapping[str, Any]: ...
```

`ToolExecutionError` 仍由 runtime 统一转成安全 ToolResult。Policy 抛出的错误必须使用稳定 code，不包含回答文本。

## 3. Batch state

用结构化 `AnalysisBatchState` 替代松散布尔值：

```yaml
batch_id: batch_0003
question_ids: [q07, q08, q09]
answer_ids: [a_..., a_..., a_...]
observed_answer_ids: [a_..., a_..., a_...]
analysis_action_call_ids: [call_...]
status: pending_answers | pending_analysis | analyzed
created_sequence: 14
analyzed_sequence: 17 | null
```

`RunState` 保存 `current_batch` 和轻量 `batch_history`。Batch ID 由 run ID、question IDs 和 tool call ID 确定性生成。

### State transitions

```text
ask in live mode
  → pending_answers
  → submit exact batch
  → pending_analysis

ask in replay mode
  → answers returned
  → pending_analysis

record observations covering all current answer IDs
  + later candidate-analysis action
  → analyzed
```

Observation 可以分多次提交。Policy 从 evidence ledger 计算 coverage，不信任模型自行提交 `analyzed=true`。

## 4. What counts as a candidate-analysis action

FullReplay 接受三种显式动作：

- `revise_candidates`：候选状态、tier、证据引用或未决问题发生有效变化；
- `set_current_ranking`：提交至少一个合法候选前缀；
- `record_open_discriminations`：记录当前仍需区分的差异。

动作必须发生在当前 batch 创建之后。失败、拒绝、只读调用和 `propose_stop` 不算完成分析。

如果回答完全模糊，合法路径是：为每个 answer 写 `ambiguous` observation，再记录 open discrimination；不必伪造候选变化或 Top-4。

## 5. FullReplay validation

### Before ask

- no pending live answers；
- question IDs 来自剩余 24Q；
- 首批允许；非首批要求 current batch `analyzed`；
- question count 符合 frozen batch config。

### Before finalize

- 无 pending answers；
- 24 个 question IDs 全部 answered；
- current batch 为 `analyzed`；
- candidate order 是完整 16 型 permutation；
- stop reason 仅允许 `all_24_completed` 或 `insufficient_information`。

`propose_stop` 更新 counterfactual fields，但 BaseFullReplayPolicy 永远返回 `continued=true`，不会授予 finalize 权限。

## 6. Tool schema ownership

Tool definitions 从 policy 提供或由基础 schema + policy extension 合成。BaseFullReplayPolicy 的 schema：

- 保留现有 10 个工具；
- `revise_candidates` 没有 `score_delta`；
- `finalize_assessment.stop_reason` 没有 `score_threshold_reached`；
- strict mode 的 required/nullable 规则保持有效。

ToolLoop 必须调用当前 policy 的 definitions，不能无参数调用全局最新 schema。

## 7. Stateless recovery path

当 provider 在 answer exposure 后、analysis 前失败：

```text
resume checkpoint
→ state summary: current batch = pending_analysis
→ Agent calls get_answer_refs(current batch question IDs)
→ record observations
→ candidate-analysis action
→ policy marks batch analyzed
→ next ask allowed
```

Runtime 不自动把回答原文塞进 checkpoint。`get_answer_refs` 只对已经 asked/answered 的 question IDs 重新暴露，因此仍符合隐私边界。

## 8. Deterministic adapter

Fake adapter 不再用 `answer_id not in evidence_ids` 判断新回答。它只读取 `current_batch`：

- `pending_analysis`：获取/使用本批回答，逐 answer 写一个 synthetic ambiguous observation；
- coverage 完成后：写 open discrimination 或固定 ranking；
- `analyzed`：选择下一批；
- 24Q + analyzed：提交完整 synthetic ranking 并 finalize。

测试额外统计每个 answer ID 被 observation 覆盖的次数，要求恰好一次。

## 9. Checkpoint compatibility

FullReplay semantic config 至少包含：

```json
{
  "policy": "base_full_replay",
  "policy_version": "1",
  "question_budget": 24,
  "initial_batch_size": 3,
  "max_batch_size": 3,
  "tool_schema_digest": "..."
}
```

旧 v0.2 checkpoint 无此配置，保持可读但拒绝自动 resume。真实 run5 不参与 migration test。

## 10. Rollback boundary

优先新增 policy 和 batch contract，再逐个把 executor 中的硬编码门迁移过去。每迁移一个 gate 就运行 focused tests；在 policy smoke 通过前，不删除旧路径的诊断依据，也不运行真实 provider。

