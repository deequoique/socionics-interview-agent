# Assessment Policy Extraction and Full-Replay Loop

## Goal

把判型流程规则从 `ToolLoop / ToolExecutor` 中抽成独立 `AssessmentPolicy`，并实现一个不含评分的 `BaseFullReplayPolicy`。该策略必须让 synthetic Agent 严格完成：

```text
问一批 → 观察本批全部回答 → 完成候选分析动作 → 问下一批
```

24Q 全部完成且最后一批已分析后才能 finalize。这个子任务的成功标准是“循环可靠跑通”，不是“判型结果准确”。

## Confirmed Facts

- 当前 `ToolLoop` 和 `ToolExecutor` 直接持有 score threshold、follow-up gate 和 early-finalize 逻辑，runtime 与判型策略耦合。
- 现有 follow-up gate 只检查历史 ranking/score，不能证明最新一批回答已经分析。
- 无状态 OpenAI 请求在 provider 失败后需要通过 `get_answer_refs` 重新读取已暴露回答；当前没有 durable batch-analysis 状态指导恢复。
- 当前 deterministic adapter 会把 `answer_id` 与 `evidence_id` 比较，可能重复观察旧回答；24/24 smoke 只能证明循环结束，不能证明逐批处理正确。
- 父任务已决定：full replay 模式记录 counterfactual stop，但始终完成 24Q；threshold stop 由后续 scoring 子任务实现。

## Requirements

### R1. 建立 AssessmentPolicy 边界

- 新增 provider-neutral `AssessmentPolicy` contract；`ToolLoop` 和 `ToolExecutor` 通过 policy 做流程合法性判断，不再读取 score、margin 或 Top-k 来推进基础循环。
- Policy 至少控制：工具 schema、提问前校验、工具提交后的批次状态更新、finalize 前校验，以及进入 checkpoint digest 的语义配置。
- Runtime 继续负责执行顺序、answer visibility、幂等、事务、checkpoint 和 provider error；policy 不直接落盘或调用模型。
- `ThresholdStopPolicy` 只保留清楚的扩展位置，不在本子任务创建伪实现或阈值默认值。

### R2. 建立 durable batch-analysis state

- 每次成功 `ask_questions` 创建一个稳定 batch，记录 batch ID、question IDs、answer IDs、状态和相关 tool-call sequence。
- Live 模式在提交完整回答批次后进入 `pending_analysis`；replay 模式在成功返回回答后直接进入 `pending_analysis`。
- `record_observations` 必须让当前批次的每个 answer ID 至少出现一次；`ambiguous` 是合法观察，不强迫所有回答支持某一类型。
- 当前批次全部回答被观察后，还必须发生至少一个候选分析动作：`revise_candidates`、`set_current_ranking` 或 `record_open_discriminations`。
- 只有上述两项都满足，batch 才进入 `analyzed`；状态必须随 checkpoint round-trip，不能只存在内存中。

### R3. BaseFullReplayPolicy 强制完整回放

- 首批问题可以在没有 prior analysis 时提出；之后每次 `ask_questions` 都要求上一批为 `analyzed`。
- 不要求早期 Top-4、完整 ranking 或非零分数。
- `propose_stop` 只记录 counterfactual stop 及当时已问题数，不能改变 phase 或允许提前 finalize。
- 24Q 未全部回答、存在 pending answers、或最后一批尚未 analyzed 时，`finalize_assessment` 必须拒绝。
- 24Q 全部回答且最后一批 analyzed 后，finalize 仍要求模型提交完整、无重复的 16 型 ranking；不确定时可以携带 uncertainty 并使用 `insufficient_information`。

### R4. FullReplay 工具协议不得泄漏 scoring 语义

- FullReplay tool definitions 不包含 `score_delta`、score threshold 或 `score_threshold_reached`。
- 即使调用者绕过 provider schema 直接执行含 score 参数的工具，policy/executor 也必须拒绝，而不是静默忽略。
- Runtime state 可以保留未来扩展容器，但 FullReplay state summary 不输出候选分数或收敛 leader。
- FullReplay 的 policy name、version、batch 配置和 tool-schema digest 必须写入 checkpoint；resume 时不一致必须拒绝。

### R5. Synthetic adapter 必须真实验证循环

- Fake adapter 只观察当前 `pending_analysis` batch，不重复处理以前的 answer ID。
- 每批严格产生：覆盖全部回答的 observations、至少一个分析动作、然后才是下一次 ask。
- Fake adapter 可以使用固定完整 ranking 完成 plumbing 测试，但报告必须标记为 synthetic，不具有判型含义。
- Smoke 全程不访问网络，不读取真实 IEE，不修改 v0.2 run5 checkpoint。

## Acceptance Criteria

- [ ] 架构呈现 `ToolLoop / ToolExecutor → AssessmentPolicy → BaseFullReplayPolicy`，runtime 文件中不再硬编码 score threshold 或 early-stop 判断。
- [ ] 当前 batch 有 durable `pending_answers / pending_analysis / analyzed` 状态并通过 checkpoint round-trip。
- [ ] 未覆盖本批全部 answer observations 时，下一批提问被稳定错误码拒绝。
- [ ] 只有 observations、没有候选分析动作时，下一批提问仍被拒绝。
- [ ] `propose_stop` 后 loop 继续；24Q 未完成时 finalize 被拒绝。
- [ ] FullReplay schema 和 direct-call tests 均拒绝 scoring 参数及 threshold stop reason。
- [ ] Provider 失败后从 `pending_analysis` checkpoint 恢复，重新读取当前 batch answers 后可以继续，不重复 ask。
- [ ] 每个 synthetic answer ID 恰好被当前 adapter 观察一次；24 个回答对应 24 个唯一 observed answer IDs。
- [ ] Synthetic smoke 完成 24/24，最终 phase 为 `completed`，且每个 question batch 都有 analyzed checkpoint。
- [ ] Full runtime tests、compileall 和 `tool-check` 通过；没有真实 provider/受访者数据调用。

## Out of Scope

- `-2..+2` 加分、证据重复计分规则、概率或置信度校准。
- `ThresholdStopPolicy` 的实际 class、阈值、稳定轮数和提前结束实现。
- OpenAI 真实 IEE smoke、准确率、数据冻结、Gulenko 二分法和 RAG。

## Risks

- 当前 scoring WIP 已散落在 loop、tools、schemas、protocol、CLI 和 tests；实现必须按 FullReplay 路径隔离，不能误删后续 scoring child 需要的研究结论。
- “每个回答至少一个 observation”会增加 tool payload，但能够明确证明本批已读；初版优先正确性，后续再优化批量 observation 大小。
- 当前目录没有可用 Git metadata；实现前必须建立文件级 baseline 和可回退修改清单。
