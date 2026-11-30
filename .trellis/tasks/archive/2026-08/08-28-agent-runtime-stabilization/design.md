# Runtime 分层收敛与 Quadra 复核设计

参考资料：[`docs/theory/quadra-language-reference.md`](../../../../../docs/theory/quadra-language-reference.md)

冻结规则：[`data/rules/quadra-language-rules.v0.1.json`](../../../../../data/rules/quadra-language-rules.v0.1.json)

## 1. Boundary

```text
current answer
  -> model observation + registered language signal
  -> runtime-owned evidence/provenance
  -> system scoring and provisional type convergence
  -> QuadraRules cumulative assessment
  -> policy: continue unused 24Q or set final latch
```

模型负责观察当前可见回答，但不能提交 answer/evidence/signal ID、score、candidate changes 或最终类型。runtime 负责 provenance、合并、评分和持久化；`QuadraRules` 负责独立语言象限判断；policy 负责是否允许最终停止。

## 2. Frozen signal contract

每个 observation 可选提交最多三条 `language_signals`：

```text
axis_id: registered axis
polarity: positive | negative | mixed | unknown
strength: weak | moderate | strong
```

v0.1 注册轴：

- `quadra.object_vs_relation`：民主 / 贵族；
- `quadra.affect_atmosphere`：欢快 / 严肃；
- `quadra.decision_tempo`：审慎 / 果断。

runtime 补充 `signal_id`、`source_question_id`、`source_answer_id`。原始回答文本不进入 signal ledger。

## 3. Qualitative assessment

`QuadraRules.evaluate()` 从累计 ledger 生成：Quadra ranking、Top Quadra、Top-1 类型所属 Quadra、定性 confidence、consistency、status 和 conflict reasons。

- 单轴或单问题证据保持 low；
- 两轴且来自不同问题可为 medium；
- 三轴且来自至少三个问题、没有反向证据时可为 high；
- mixed、unknown、未注册轴、同轴正反证据和跨层不一致均保留为不确定或冲突；
- Quadra assessment 不改写 16 型 score/ranking。

## 4. Layered stop gate

```text
score threshold reached
  -> provisional only
  -> no/highly uncertain Quadra evidence: continue
  -> type Quadra != language Quadra: continue
  -> high confidence + agreement: final latch
```

`first_convergence` 保留评分层首次收敛；`final_convergence_turn_id` 记录后来真正通过 Quadra gate 的回合。最终 latch 仍是不可逆的。

## 5. Diagnostic budget

问题来源始终是尚未回答的冻结 24Q。模型继续通过现有 `next_question.discrimination_intent` 说明鉴别目的。v0.1 不生成题库外问题，不使用 RAG，也不增加总题数。

24Q 用完仍有未解决 Quadra assessment 时，policy 拒绝把 `all_24_completed` 当成确定结论，只允许 `insufficient_information` 并保留两层冲突。

## 6. Checkpoint and safety

Checkpoint 持久化 signal ledger、assessment、conflict history 和 final convergence turn。policy semantic config 包含 Quadra registry version/digest；规则或 tool schema 变化时 resume 失败，不静默采用新规则。

safe state/trace 只暴露结构化信号结论和计数，不暴露回答原文、source quote、隐藏标签或 provider body。

## 7. Deferred extensions

通用 retain/exclude/restore constraints、上升/下降 verifier、数值置信度、题库外生成问题、RAG 和正式 Pilot 审计需要独立版本与测试集，不属于 v0.1。
