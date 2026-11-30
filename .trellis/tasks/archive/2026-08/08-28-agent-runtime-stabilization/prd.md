# Runtime 分层收敛与 Quadra 复核机制

## Goal

在现有 loop/state/tools runtime 已经可以稳定跑通的基础上，把当前单层收敛改为可审计的分层收敛。第一层继续形成 16 型候选排序；满足初步收敛后，第二层根据语言风格独立判断 Alpha/Beta/Gamma/Delta Quadra。只有两层一致且 Quadra 置信度达到门槛时才最终停止；否则进入诊断追问，再重新评估。

- 从受访者回答中提取语言风格信号，并把信号转成有来源的 Quadra 观察/证据；
- 将现有候选收敛降级为 `provisional`，增加独立的 Quadra verification gate；
- 当 Quadra 低置信度或与候选结果冲突时，只能从剩余 24Q 中选择有明确鉴别意图的追加问题；
- 后续可用相同层次结构接入上升/下降等理论复核层；
- 保持回答可见性、checkpoint、幂等事务和安全输出不变。

本任务仍是 runtime 机制任务，不直接承诺 Socionics 准确率，也不把未经确认的理论解释写成事实。

## Current Context

- loop、live/replay answer source、tool transaction、checkpoint/resume 和 OpenAI adapter 已经可以运行；
- 现有 runtime 能执行“回答 → 模型分析 → 下一题”，但机制层主要停留在模型自由观察和候选更新；
- 缺少稳定的语言风格信号抽取协议、证据来源和理论维度排除/恢复规则；
- 用户提供的理论资料已整理为项目文档 [`docs/theory/quadra-language-reference.md`](../../../../../docs/theory/quadra-language-reference.md)；
- 项目规则 [`data/rules/quadra-language-rules.v0.1.json`](../../../../../data/rules/quadra-language-rules.v0.1.json) 已获确认，冻结语言轴、四象限画像、16 型映射和分层 runtime gate；数值置信度和正式 Pilot 审计仍单独处理；
- scoring/convergence 已有独立实现和历史任务，本任务只定义它们消费的机制输入，不重新发明评分语义。

## Design Principles

1. **信号先形成独立层结论**：语言风格证据可以形成 Quadra 层的 Alpha/Beta/Gamma/Delta 排序与置信度，但不能直接改写 16 型分数。
2. **理论规则显式化**：上升/下降、Beta 等维度必须有版本、适用条件和证据要求；缺少来源时只能作为待确认假设。
3. **证据可回放**：每个信号都能追溯到 answer/turn/question，不在默认输出中暴露回答原文。
4. **机制与 policy 解耦**：机制负责提取和合并 Quadra 证据；policy 负责初步收敛、复核、诊断追问与最终停止的状态转换。
5. **失败可解释**：规则冲突、证据不足、理论版本不兼容和模型越权都返回稳定错误码，并允许从 checkpoint 恢复。

## Requirements

### R1. Frozen Quadra mechanism

- 以版本化 JSON registry 表示三条语言轴、四个 Quadra 和 16 型成员映射；
- 模型只能提交注册轴上的 polarity/strength，不能提交 provenance、score 或最终类型；
- runtime 生成稳定 signal ID，补充 question/answer provenance，并跨回答合并；
- registry version/digest 与 schema digest 纳入 checkpoint identity。

### R2. Layered convergence

- 评分阈值只代表第一层初步收敛，不得单独关闭问题；
- Quadra 层根据累计语言信号形成定性 ranking/confidence/status；
- 只有 Top-1 类型所属 Quadra 与高置信语言 Quadra 一致时才设置最终 latch；
- 无证据、低置信度、同轴反证或跨层矛盾时继续从剩余 24Q 选择问题；
- 持久化实际通过最终 gate 的 turn ID，不把较早的评分收敛误画成最终停止点。

### R3. Bounded diagnosis and uncertainty

- 诊断题来源固定为尚未回答的冻结 24Q，不生成题库外问题；
- 追加题仍使用现有 discrimination intent，不暗示 Quadra 标签或隐藏 reference label；
- 24Q 用完仍有 Quadra 冲突时，拒绝确定性的 `all_24_completed`，要求 `insufficient_information`；
- Quadra 只作为停止复核门，不直接改写 16 型分数或排序。

### R4. Safety and compatibility

- signal ledger、assessment、conflict history 和 final convergence turn 支持 checkpoint round-trip；
- registry 或 tool schema 变化时拒绝静默 resume；
- 默认 state、trace、错误和 provider telemetry 不暴露回答原文、source quote 或隐藏标签；
- live/replay 继续共用 single-turn 事务、暂停/恢复和幂等边界。

### R5. Validation

- 覆盖正向、未知、单轴低置信、跨层冲突和同轴反向证据；
- 覆盖初步收敛但无 Quadra 证据、最终 gate、q24 冲突和审计投影；
- 覆盖 provenance、checkpoint round-trip、registry digest mismatch 和模型越权；
- 完整 unittest、compileall、tool-check、full-replay 和 threshold smoke 通过。

## Acceptance Criteria

- [x] 用户确认的第一版语言风格信号 registry、字段、方向和定性证据规则已写入版本化配置；
- [x] Quadra registry 覆盖 Alpha/Beta/Gamma/Delta 与 16 型映射，并保留来源和版本；
- [x] 16 型初步收敛不会提前锁死问题；只有 Quadra 复核通过才设置最终停止锁；
- [x] 低置信度和跨层矛盾均会触发有鉴别意图的 24Q 内追加提问；
- [x] 24Q 用完仍矛盾时不会强行输出确定结论，也不会生成题库外问题；
- [x] Quadra mechanism 与 tool transaction、policy、scoring 的边界有契约测试；
- [x] 单回答 provenance、跨回答合并、混合/未知和冲突记录有自动化测试；
- [x] live/replay、暂停/恢复和 checkpoint round-trip 保持原有事务边界；
- [x] 默认安全输出无回答原文、隐藏标签和 provider body；
- [x] 机制规则版本或 schema 变化会产生明确 compatibility error；
- [x] 134 个测试、compileall 和 synthetic smoke 通过；
- [x] 未经用户确认的理论映射不会进入正式 Pilot 或准确率报告。

## Out of Scope

- 重新实现 loop、checkpoint、OpenAI adapter 或 CLI；
- 直接定义最终 Socionics 类型、准确率或停止阈值；
- 通用理论维度的 exclude/restore 状态机；
- 在没有来源资料和用户确认的情况下冻结上升/下降等第三层理论映射；
- 数值化 Quadra 置信度和题库外生成诊断题；
- RAG、OCR、数据清洗、正式 Pilot 和生产 Web UI。

## Resolved decisions

- 第一版只使用三条冻结 Quadra 轴；
- Quadra 只做停止门，不软改 16 型分数；
- 置信度先用定性条件，不引入数字阈值；
- 上升/下降延后；
- 在拥有独立测试集前，不生成 24Q 之外的新题。
