# Evidence scoring and convergence policy

## Goal

在已经稳定的 `loop / state / tools / AssessmentPolicy` runtime 上加入可审计的粗粒度证据评分，并把“如何评分”与“何时停止”拆成两个独立概念。

本任务要交付两条可比较的评分运行模式：

- `development_scored_full_replay`：每批回答都可以更新 `-2..+2` 分数；达到阈值时记录“此处本可停止”，但仍继续跑完 24Q。
- `interactive_threshold_stop`：使用相同评分规则；达到冻结阈值后停止继续提问，要求形成完整排序并结束。

本任务的产品价值不是证明分数等于概率，而是让 Agent 的候选变化、收敛位置和后续反转变得可观察、可复验。

## Background and Confirmed Facts

- `BaseFullReplayPolicy` 已完成并通过 synthetic 24Q smoke。它故意不暴露 `score_delta`，只验证“问一批 → 观察全部回答 → 完成分析动作 → 问下一批”的循环可靠性。
- 当前 runtime 已有 `AssessmentPolicy` seam、durable `AnalysisBatchState`、checkpoint policy/tool digest、事务回滚和 answer visibility 边界。
- 代码中已有未接入 FullReplay 的实验性能力：`CandidateState.score`、`CandidateUpdate.score_delta ∈ {-2,-1,0,+1,+2}`、v0.3 scoring tool schema，以及候选修订时的基础证据方向校验。
- 当前 synthetic FullReplay 结果中全部候选为 `0.0` 是预期行为；它没有验证 Agent 判型或评分能力。
- 人工判型不是机械元素计数。粗分只表示相对支持/反对强度，不能称为校准概率，也不能单独替代模型的候选比较和完整排名。
- 父任务已批准双停止语义：开发回放达到阈值仍继续；交互策略达到阈值后真正停止。冻结 Pilot 主准确率使用完整回放，并额外报告 counterfactual stop 位置与后续反转。
- 初始实验阈值已有工作假设：leader score 至少 `3`、领先第二名至少 `2`。这些值必须可配置并进入 checkpoint identity；在开发集校准前不得表述为最终产品阈值。

## Requirements

### R1. 评分与停止策略正交

- 保留 `BaseFullReplayPolicy` 的无评分语义和 checkpoint 兼容性，不把现有 runtime smoke 静默改成 scoring run。
- 新增共享的 evidence-scoring 规则组件，由 `ScoredFullReplayPolicy` 和 `ThresholdStopPolicy` 使用；ToolExecutor 不得重新成为阈值或停止语义的所有者。
- `ScoredFullReplayPolicy` 达到阈值后只记录 workflow 计算出的 counterfactual convergence，继续允许后续 24Q 批次。
- `ThresholdStopPolicy` 达到阈值后不再允许提出新问题，进入 finalizing；模型仍需提交完整 16 型排序，workflow 不替模型编造最终排名。
- 主观 `propose_stop` 与 workflow 阈值收敛必须分别记录，不能互相冒充。

### R2. 粗粒度证据评分

- scoring policy 的 `revise_candidates` 支持 `score_delta ∈ {-2,-1,0,+1,+2}`；非零值代表相对支持变化，不代表概率或跨个案可比较的绝对置信度。
- 正分只能引用 `effect=supports` 的证据，负分只能引用 `effect=contradicts` 的证据；模糊证据不得产生非零分。
- 每个非零 score delta 必须引用当前或已暴露回答生成的证据、给出理由，并写入 revision/score application 轨迹。
- Agent 可以在没有可计分证据时保持所有分数不变，但必须完成本批 observations，并显式记录仍未解决的差异；不得为了通过 batch gate 伪造分数。
- 候选的 status/tier、语义 ranking 与 score 保持相关但不等价。完整排序由 Agent 明确提交；workflow 不按分数机械生成 Top-4。

### R3. 防止重复计分和跨批绕过

- workflow 以 `candidate_type × source answer_id` 作为最低去重边界，而不是只看可重新生成的 `evidence_id`。
- 同一个候选不能通过为同一回答创建新 Evidence ID、混合 old/new evidence 或重复提交 tool call 来再次获得非零分。
- 一次非零更新引用的所有来源回答都必须对该候选尚未计分；若包含已计分来源，整次更新原子拒绝，不做部分加分。
- 每次 score application 至少记录 candidate、delta、answer IDs、evidence IDs、batch ID、tool call ID 和提交序号，并可随 checkpoint round-trip。
- 幂等重放同一 tool call 返回原结果，不追加第二条 score application。

### R4. 每批分析与收敛计算

- scoring policy 复用当前 durable batch gate：本批全部回答必须先被 observation 覆盖，再发生有效候选分析动作，才允许下一批或 finalize。
- 有效动作可以是非零评分/候选变化、显式 ranking，或非空 open discrimination；全模糊批次不被迫产生分数。
- 每个 analyzed batch 后由 policy 从 workflow-owned ledger 计算 leader、runner-up、margin、并列状态和稳定批次数；模型不得直接提交 `converged=true`。
- 收敛配置至少包含 `min_leader_score`、`min_margin` 和 `min_stable_batches`，均为有限正整数并写入 policy digest。
- 收敛只在唯一 score leader、leader 未 soft-excluded、达到最低分与分差、且同一 leader 满足稳定批次数时成立。
- 若 Agent 当前 ranking 非空，收敛时 ranking Top-1 必须与 score leader 一致；不一致时保持未收敛并暴露安全诊断，不能提前结束。

### R5. 双模式停止语义

- `development_scored_full_replay` 第一次收敛时记录题数、leader、分数、margin 和 batch；之后继续 24Q，并记录 leader 反转、跌破阈值和最终是否恢复。
- Full replay 仍只允许在 24Q 全部回答、最后一批 analyzed、完整 ranking 存在后 finalize；stop reason 使用 `all_24_completed` 或 `insufficient_information`。
- `interactive_threshold_stop` 达到收敛后拒绝新的 `ask_questions`，允许以 `score_threshold_reached` finalize。
- 若阈值始终未达到，threshold policy 继续直到 24Q 用尽，并以 `all_24_completed` 或 `insufficient_information` finalize。
- Threshold finalize 的完整 ranking Top-1 必须与当前有效 score leader 一致；leader 已 soft-excluded、存在并列或 ranking 不完整时拒绝结束。

### R6. 协议、状态、日志与恢复

- scoring tool schema、协议文本和 policy name/version 必须与 FullReplay v1 隔离，不能让旧 checkpoint 静默采用新评分语义。
- checkpoint identity 包含 scoring protocol、评分范围、阈值、稳定批次数、batch 配置和 tool schema digest；任一项改变都拒绝 resume。
- Agent-visible state summary 只暴露继续决策所需的候选分数、leader/margin、收敛状态和已消费证据引用，不暴露回答原文或隐藏 reference label。
- 完整本地日志保存 score applications、convergence history、counterfactual stop、主观 propose-stop 和最终报告；安全输出明确标注分数是未校准相对分。
- provider failure 后从最后已提交 checkpoint 恢复，不重复 ask、observation 或 score application。

### R7. 提高日志可读性

- 原始 JSON 继续作为完整、机器可审计的 source of truth；同时从同一份 RunState/事件账本生成面向人工 review 的摘要，不能维护第二套独立状态。
- 人类可读日志按 batch/时间顺序展示：本轮问题、回答引用、关键 observations、候选加减分、分数前后变化、当前 Top 候选、未决差异、收敛 blocker 和下一步动作。
- 每条摘要记录必须保留可回查 ID，包括 batch ID、question/answer/evidence ID、tool call ID 和 checkpoint sequence；可读性增强不能牺牲审计链。
- 默认安全摘要不展示回答原文和隐藏 reference label；获授权的本地详细 trace 可以通过稳定引用查看原始回答片段。
- CLI 结束摘要至少显示运行模式、完成题数/批次数、当前 Top-4 与分数、首次收敛位置、最终停止原因、反转次数以及 JSON/可读摘要文件路径。
- 人类摘要优先输出 Markdown；字段顺序和候选排序必须确定性稳定，保证不同运行之间可以 diff。

### R8. 验证边界

- 新增 deterministic scoring adapter/fixtures，覆盖可预测的加分、拒绝重复计分、收敛、继续回放、提前停止和后续反转。
- synthetic 验证不得读取真实 IEE、不得调用 OpenAI、不得把固定分数轨迹解释为判型能力。
- 本任务通过后才能另行授权真实开发样本 smoke；真实 IEE 结果与本任务的 plumbing 验收分开。

## Acceptance Criteria

- [ ] `AssessmentPolicy` 下存在明确隔离的 `BaseFullReplayPolicy`、`ScoredFullReplayPolicy` 和 `ThresholdStopPolicy`；后两者复用同一个评分/收敛规则实现。
- [ ] BaseFullReplay 的现有 schema、24Q smoke 和 checkpoint 语义保持不变，仍拒绝所有 scoring 参数。
- [ ] ScoredFullReplay 完成 24Q，每个 batch analyzed，并生成非零、可追溯的 score application 与 convergence history。
- [ ] 正/负分证据方向错误、模糊证据计分、无理由计分和未知引用均以稳定安全错误码拒绝。
- [ ] 同一 `candidate × answer` 通过相同 Evidence ID、新 Evidence ID、old+new 混合或幂等重放均不能重复计分。
- [ ] 全模糊 batch 可以零分完成分析并继续，不需要伪造候选变化。
- [ ] 收敛只由 workflow 根据冻结配置计算；leader 不唯一、分数/分差不足、稳定批次不足、leader 被排除或 ranking Top-1 不一致时均不收敛。
- [ ] ScoredFullReplay 首次达到阈值后继续完成 24Q，并保留 first convergence 与后续反转信息。
- [ ] ThresholdStop 达到阈值后拒绝新问题，只接受与 score leader 一致的完整 ranking 和 `score_threshold_reached` finalize。
- [ ] 两种 scoring policy 在 24Q 用尽仍未收敛时都能安全完成并明确输出信息不足。
- [ ] scoring checkpoint 在阈值、稳定批次、协议、policy 或 tool schema 改变时拒绝 resume；正常恢复不重复计分。
- [ ] 每次 scoring smoke 同时生成完整 JSON 和人类可读 Markdown 摘要；摘要可以按 batch 顺序看出“问了什么 → 观察到什么 → 哪些候选为何加减分 → 是否收敛 → 下一步是什么”。
- [ ] Markdown 中的每个 score delta 和 convergence event 都能通过稳定 ID 回查 JSON；默认摘要不泄露回答原文或 reference label。
- [ ] CLI 结束输出提供 Top-4、首次收敛、反转、停止原因和两个日志路径，不需要人工翻阅 65KB JSON 才能判断运行是否正常。
- [ ] focused tests、全量 tests、compileall 和无网络 synthetic scoring smoke 全部通过；不调用真实 provider。

## Out of Scope

- 把粗分校准为概率、跨受访者可比较置信度或科学量表分数。
- 在本任务中确定最终 Pilot 阈值；这里只实现可冻结、可回放、可校准的机制和初始实验配置。
- Gulenko 二分法的来源、映射和评分规则；该内容属于独立子任务。
- 真实 IEE 调用、正式准确率、数据冻结、B0/B1/A1 对比、RAG、题库外问题生成和 UI。
- 用机械分数自动替代 Agent 的语义比较、Top-k 排序或人工轨迹审阅。

## Risks and Deferred Decisions

- `-2..+2` 颗粒度只是首版实验折中。日志必须足够完整，以便后续比较更细粒度或只用等级/排序的方案。
- 初始阈值建议以 `min_leader_score=3`、`min_margin=2` 开始；`min_stable_batches` 作为配置实现。具体冻结值在开发集轨迹出现后 review，不在代码里宣称已校准。
- 分数与模型显式 ranking 可能冲突。MVP 选择“冲突时不允许阈值停止、但保留两者供审阅”，避免 workflow 悄悄覆盖模型判断。
