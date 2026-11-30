# B0 versus current A1 evaluation harness

## Goal

在同一批 frozen respondent case 上，比较一次性读取完整 24Q 的 B0 与当前代码中的 A1 真实工作流。B1 不进入正式实验。

A1 不为“公平”而强制跑满 24 题：它使用当前 single-turn threshold runtime，在证据收敛后执行 Quadra 语言风格验证；验证通过才允许停止，冲突或证据不足则继续读取剩余回答，q24 仍未解决时保留不确定结论。

## Requirements

### R1. Frozen paired cohort

- B0 与 A1 必须使用同一份 smoke-excluded frozen manifest 和相同 opaque respondent IDs；
- reference labels 只在 evaluator sidecar 中读取，不能进入 B0 request、A1 state、prompt、checkpoint 或 provider payload；
- 每个 respondent 生成一个稳定 pair ID，不能用两套各自随机的 run ID 拼接；
- 缺失 visible case、label、manifest membership 或重复 ID 时 fail closed。

### R2. Protocols under comparison

- B0 一次性读取该 respondent 的完整 canonical 24Q，只输出完整、唯一的 16 型排序；
- A1 使用当前 `SingleTurnThresholdStopPolicy`、当前 evidence scoring 配置和当前 Quadra registry，不复制或简化成 evaluator 内部逻辑；
- A1 按当前 runtime 决定何时停止：分数收敛只是候选停止点，Quadra 验证是最终 gate；
- Quadra 冲突、低置信或证据不足时继续提问；q24 仍未解决时允许 uncertain finalization；
- B1 不运行、不纳入报告分母，也不作为隐藏 fallback。

### R3. Outcome and trajectory metrics

- 分别报告 B0/A1 的 Top-1、Top-3、Top-4 原始分子、分母和比率；
- 配对报告 A1 相对 B0 的 improved、regressed、unchanged、net，并列出预测转移；
- A1 报告回答题数、首次分数收敛题数、最终 gate 通过题数、stop reason、uncertain、Quadra gate 状态与冲突；
- 聚合报告平均/中位/P90 回答题数，以及在 q24 前结束和 q24 uncertain 的数量；
- 可用时记录模型调用数、HTTP 尝试数、input/output/total tokens 与 latency；缺失遥测必须显示为 unavailable，不能填零冒充。

### R4. Failure accounting

- provider、schema、policy、checkpoint、repair exhaustion 和 incomplete run 分开计数；
- 失败 case 不进入准确率分母，但必须进入总 case/failure 分母；
- B0 成功/A1 失败或相反的 pair 必须显式列出，不能静默丢弃；
- evaluator 错误与模型错误分开，evaluator contract failure 使整次报告失败。

### R5. Safe artifacts

- machine JSON 是审计源，Markdown/CLI 摘要是确定性投影；
-默认报告只包含 opaque IDs、预测、指标、机制状态与安全遥测，不含回答文本、source quote、source path/hash 或自由推理；
- reference label 只允许出现在 evaluator-private 明细和 confusion matrix；公开安全报告必须支持隐藏 reference 与逐 case 正误；
- 报告绑定 dataset metadata digest、manifest digest、question-bank digest、模型版本、A1 policy/config/tool-schema/Quadra registry digest。

### R6. Current task boundary

- 本任务实现并验证评测 harness，不自动调用真实 provider；
- 正式 20-case Pilot 需要用户另行明确启动，并使用本地受控输出目录；
- 不修改 A1 stopping、scoring 或 Quadra 机制来改善评测结果。

## Acceptance Criteria

- [ ] B0 路径只能接受完整 24Q 且无 protocol/B1 注入；
- [ ] A1 评测包装器直接读取当前 RunResult/RunState 的收敛与 Quadra gate 状态；
- [ ] 同一 pair ID 上完成 B0/A1 成功、单侧失败和双侧失败的统计；
- [ ] Top-k、改对/改错、预测转移、题数分布、uncertain 和 gate 结果均有单元测试；
- [ ] 遥测缺失不会被统计为零，token/latency 聚合可复核；
- [ ] evaluator labels 不进入任何 Agent/provider request，安全序列化不含 reference 或回答文本；
- [ ] dataset/manifest/question-bank/model/policy/registry identity 被写入报告；
- [ ] B1 不出现在正式协议、报告 schema 或 CLI 选择中；
- [ ] 全量 unittest、compileall 和 synthetic no-network paired smoke 通过。

## Out of scope

- 修改当前 A1 的机制阈值或 Quadra 规则；
- 用 frozen labels 调 prompt、规则或参数；
- 正式解读误判案例的理论原因；
- B1 或其他 prompt ablation；
- 在本任务内产生正式 Pilot 成绩。
