# Refocus tests on whole-Agent evaluation

## Goal

将当前以实现细节和旧运行时回归为主的 247 个 unittest，收敛为小而明确的
contract safety suite；同时建立真正经过 compiled LangGraph 正式路径的整 Agent
evaluate，用它衡量最终类型判断、轨迹、停止质量、失败率和成本。

首轮正式评测直接覆盖 manifest 中全部 76 个有效 case（56 个 development、
20 个 frozen），不按能力类型预先分层。永久 smoke exclusion 不进入评测；首轮每个
case 只运行一次。

本任务不以行覆盖率或单元测试数量为质量目标。每个保留测试必须对应一个仍在支持的
外部行为、数据完整性或隐私/持久化合同。

## Requirements

### R1. Separate contract tests from Agent evaluation

- `tests/` 只保留不可由整体验收替代的合同安全网：评测数据隔离、隐私、行为身份、
  SQLite checkpoint/resume、线程隔离、幂等、原子事务、严格 provider schema 和
  artifact 原子发布；
- 整 Agent 正确性使用独立 evaluate 入口和产物，不伪装成大量 helper/branch unittest；
- 建立 test-to-invariant inventory；无法说清保护哪条当前合同的测试应删除或合并；
- 不用 coverage 百分比反向要求保留低价值测试。

### R2. Delete superseded and duplicate tests

- 第一批删除旧 `Adaptive24QController`、batch policy、batch `ToolLoop`、旧 scoring
  loop/trace 的 54 个测试；
- `EvidenceScoringRulesTests` 在 compiled-graph 场景覆盖证据去重、score history、
  rollback 和 convergence 前暂时保留，替代完成后再删除或合并；
- direct `ToolLoop`、直接 node/helper、源码字符串、CLI 文案和重复 artifact 投影测试，
  必须先由 compiled-graph 外部行为测试覆盖，再分批删除；
- LangGraph cutover 完成前只保留一个最小 legacy parity smoke；是否删除 legacy
  production code 不属于本任务。

### R3. Evaluate the supported Agent

- A1 evaluate 必须通过 `GraphRuntime`、compiled graph、正式 replay runner 和
  LangGraph checkpointer；不得把直接 `ToolLoop` 结果当作当前 A1；
- evaluator 必须验证 graph schema/engine provenance、当前 single-turn threshold
  policy 和完整 behavior identity；
- 实际执行的 question bank digest 必须在任何 provider 调用前与数据集 metadata
  一致，否则 fail closed；
- B0 与 A1 使用相同 case、稳定 pair ID、模型和 reasoning 配置；reference label
  只能存在于 evaluator 边界。

### R4. Whole-Agent behavioral evaluation

- 离线 compiled-graph evaluate 至少覆盖：稳定收敛、全程模糊、收敛后反转、
  Quadra 冲突、非法决策/repair exhaustion、持久化失败；
- 每个场景验证外部结果：final ranking、Top-1/3/4、题数、stop reason、uncertain、
  Quadra gate、completion/failure 和安全产物；
- 不断言私有 node 调用次数或 helper 分支；
- graph result 必须通过统一、严格的 evaluator adapter 转换，不能依赖 legacy
  `ToolLoopResult` 类型。

### R5. Evaluation metrics

- 全量 cohort 的 case 状态必须互斥且覆盖全部分母：`success` 是合法完成且 Top-1
  命中，`partial` 是合法完成、Top-1 未命中但 reference 位于 Top-4，`incorrect`
  是合法完成但 reference 位于 Top-4 外，`failed` 是未合法完成；
- 报告 Top-1/3/4 的原始分子、分母和比例；
- 报告 B0/A1 paired improved、regressed、unchanged、net 和 prediction transition；
- 同时报告完成样本上的 conditional accuracy 与全 cohort 的 failure-aware
  effectiveness/coverage；
- A1 轨迹包括 label survival、first wrong exclusion、reference recovery、
  first/final convergence、稳定题数、停止题数与 q24 uncertainty；
- 报告 failure taxonomy、questions、tokens 和 latency 的 observed count、mean、
  median、P90；缺失值不能被当成 0；
- 缺少完整安全轨迹时，工具指标必须标记 unavailable/invalid，不能将缺失解释成
  零次非法调用、零冗余或零 loop；
- 小样本统计始终保留 raw `n`；20-case frozen 的逐型结果只作诊断。

### R6. Evaluation execution integrity

- availability retry 必须有预注册的最大次数和总时限；semantic/schema/policy/
  repair exhaustion 不得通过重新采样直到成功；
- 每个 provider attempt 和最终 failure 都进入审计及分母；
- B0 cache 和 A1 checkpoint 必须绑定 cohort、pair、question bank、model、reasoning、
  policy/tool-schema/Quadra 和 evaluator identity；
- 每个 pair 完成后原子保存，进程中断后可以验证身份并恢复；
- private/safe aggregate 在全部 pair 结束后从 per-pair records 确定性生成。

### R7. Dataset and release-evaluation boundary

- 全量 cohort 是 manifest 中全部 76 个有效 case；报告同时给出 overall、development
  和 frozen 三个视图，但三者使用同一套冻结的模型、参数、工具与 evaluator；
- development/frozen/permanent-smoke-exclusion 必须互斥；
- 首轮全量评测每个 case 只运行一次，不做能力分层或重复采样；
- frozen 20-case 只能在模型、policy、question bank、registry、retry 和 evaluator
  identity 全部冻结后执行；
- frozen 结果不得反向调 prompt、规则、阈值或题目选择；
- 先用 no-network/fake-adapter 验证 evaluator 自身，再运行真实 provider 的全量
  cohort；真实运行必须复用可恢复的 per-pair 记录，不能因单个 case 失败丢失全局结果。

### R8. Privacy canary

- 使用唯一 label/current-answer/future-answer/source-metadata sentinels；
- B0 request 可见完整回答，但不得包含 label/group/source metadata；
- A1 每轮只能看到当前回答，不能看到未来回答或 label；
- events、graph state/history、SQLite 原始 bytes、日志不得包含任何回答正文或回答 digest；
- private artifact 不得包含回答、source quote/path/hash；
- safe artifact 还必须排除 label、prediction、correctness 和 evaluator linkage。

### R9. Full-cohort Agent evaluation

- 首轮直接运行全部有效 case，不要求预先标注或汇总任何能力 strata；
- 基线与候选方案必须固定模型、推理参数、prompt/policy 版本、question bank、
  tool definitions、工具返回和异常注入环境；
- 首轮每个 case 运行一次；重复运行和稳定性评测留到首轮全量结果之后；
- 结果层比较任务成功率，并明确成功判定、部分成功和失败分母；
- 轨迹层比较工具选择准确率、参数合法率、冗余调用率和 loop rate；调用次数只作为
  成本/诊断指标，不能把“更少调用”本身当成质量目标；
- 最终回答层检查答案是否与 case reference 对齐，并独立评价解释的合理性、证据支撑、
  完整性和与实际轨迹的一致性；现有数据只有最终类型标签、没有 gold explanation，
  因此首轮只对可客观验证的证据引用和轨迹一致性打分，不能伪造语义合理性分数。

## Acceptance Criteria

- [ ] 正式 evaluate A1 路径使用 compiled LangGraph，evaluator 拒绝无 graph provenance
      的 legacy result；
- [ ] 实际 question bank 与 frozen/development metadata 在 provider 调用前完成 digest
      校验；
- [ ] availability retry 有界，semantic failure 不重采样，per-pair 结果可原子恢复；
- [ ] `test_agent_evaluation_e2e` 覆盖六类整 Agent 离线场景；
- [ ] `test_evaluation_contract` 覆盖 cohort/identity/retry/cache/privacy/artifact 合同；
- [ ] `test_evaluation_metrics` 覆盖结果、轨迹、失败、partition 汇总与成本指标 golden；
- [ ] 第一批 54 个明确 legacy 测试已删除，其余 direct/duplicate 测试只在替代覆盖
      生效后删除或合并；
- [ ] 每个保留测试都映射到 test-to-invariant inventory，无仅为提高覆盖率而保留的测试；
- [ ] development/frozen/smoke split 隔离和 label 不可见性通过验证；
- [ ] end-to-end privacy canary 扫描 provider visibility、events、graph snapshots、
      SQLite 和 artifacts；
- [ ] manifest 中 76 个有效 case 各运行一次；整体、development、frozen 分别输出
      结果、轨迹、最终回答和成本指标，不要求能力 strata；
- [ ] 精简后的合同 suite、三组 evaluate tests、Python compile 和现有 graph-native
      smoke 全部通过；
- [ ] fake-adapter 验证通过后才运行真实 provider；全量评测期间未修改 prompt、理论规则
      或停止阈值，失败 case 保留在分母中。

## Out of Scope

- 首轮的能力 strata；
- 首轮之后的重复采样和稳定性评测；
- 根据 frozen labels 优化 Agent；
- 删除 legacy controller/ToolLoop production code；
- 为追求覆盖率引入大量新的微型单测；
- 调整 Socionics 理论、question bank、scoring 或 Quadra 语义。
