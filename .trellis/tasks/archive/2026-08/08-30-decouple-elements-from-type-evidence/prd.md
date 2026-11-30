# Decouple information-element observations from type evidence

## Goal

修正规则引擎的证据边界：回答中出现某个信息元素，只能说明该回答在当前语境下使用了该元素相关的信息内容；它本身不能支持、反驳、排序或排除任何 Socionics 类型。

用户价值是避免系统把普遍可出现的信息内容误当成类型结构证据，从而制造不可审计的候选分数和虚假收敛。

除防错外，本任务还要让信息观察产生实际用途：用它识别尚未测到的理论参数并选择后续问题，使系统成为主动测量规划器，而不是元素计数器。

## Confirmed Facts

- 当前 `InformationTheoryRules` 不导入候选类型，只把可观察特征累计到 `element_scores`，并把相关维度保持为 `unassessed`（`socionics_agent/information_theory.py:1-5,54-77,165-191`）。
- 当前 single-turn tool schema 把 `candidate_scope`、`effect` 和 `information_features` 放在同一个 observation 中（`socionics_agent/tools.py:568-592`）。
- runtime 会把该 observation 无条件写入通用 evidence ledger，并依据 `candidate_scope` 和 `effect` 生成候选类型分数；`information_features` 同时被写入独立 information signal ledger（`socionics_agent/tools.py:2012-2211`）。
- 因此，尽管规则模块没有显式的 element-to-type 映射，provider 仍可以在一次 observation 中把“元素出现”和“类型支持/反证”语义绑定，runtime 无法证明候选证据独立于元素出现。
- protocol 声称 runtime 会跟踪已展示的 `1D-4D ceiling`，但当前实现只产生 `status=unassessed`，没有实际维度推断（`socionics_agent/protocol.py:119-123`; `socionics_agent/information_theory.py:178-181`）。
- 理论文档已经说明单个元素取向不能单独推出 Quadra 或维度，但“元素、维度、类型由 runtime 组合”的表述仍超出了当前 runtime 的实际能力（`docs/theory/information-theory-reference.md:54-64`）。
- 用户提供的《判型标准》把理论信号分成元素内容、维度参数、功能块和多组功能属性；类型相关信息来自元素上的结构参数，而不是元素是否出现。详见 `research/theoretical-typing-standard-review.md`。
- 《判型标准》中多条 indicator 自身具有两个可能归因，且词语指标受提问语境影响；因此孤立 indicator 也不能成为确定性类型证据。
- 第一轮 24Q 覆盖审计确认：题库主要按八个信息域组织，但不能把题面做成机械的 `8 × 4` 补齐矩阵。部分元素自然承载时间、空间、关系或变化内容；元素决定“谈什么”，维度观察回答者“如何处理”。元素内生内容既不自动成为维度证据，也不自动制造补题缺口。详见 `research/core-24q-theory-coverage-audit.md`。
- 当前 `question_routes` 合并了不同元素域、把 q14 放入 logic route、并完全遗漏 q20；它只能视为粗粒度换题分组，不能作为元素或维度覆盖的证据模型。

## Requirements

- 元素出现不得直接或间接改变候选类型分数、状态、排序收敛或停止条件。
- 信息元素信号必须拥有独立于类型证据的输入、持久化和审计语义。
- absence/低信息不得成为任何元素或类型的负面证据。
- 对外 protocol、tool schema、runtime state、checkpoint identity 和文档必须描述同一能力边界；不得声称尚未实现的维度推断。
- 旧 checkpoint 不得被静默解释为新证据语义；若 schema 或协议语义变化，应通过版本/digest 不匹配显式拒绝恢复。
- 保留回答来源与题目上下文，以便未来实现“题目诱发 + 追问反馈 + 跨题一致性”的高阶证据链，但本任务是否实现该链路尚待范围决定。
- 理论层至少应区分：元素内容观察、参数 indicator、跨题结构假设、类型结构比较；只有最后一层可以产生类型支持或反证。
- 元素内容可以影响选题，但不得影响类型分数。首版先把现有 24Q 扩展为有理论元数据、可审核的受控题库，由 AI 选择目标参数和现有问题；仅为已确认的覆盖缺口增加 follow-up probe，不从零创建第二套问卷。
- 测试分层：确定性 runtime 测试、开发集 24Q shadow routing、前瞻性真人受控追问实验；合成回答只测流程，不估计准确率。
- 现有 20-case frozen cohort 没有自由追问答案，不能用于迭代新问题；规则和 probe bank 冻结后才可用于最终检验。开发期优先使用现有 56 个 development records。
- 题库设计与真人答案采集分开：先为现有 24Q 建立 `元素 × 理论参数` 覆盖矩阵和 elicitation metadata；新增 probe 只填补缺口，经少量理论专家内容审阅和 5–10 人认知访谈修订，再做约 20–30 人的小规模前瞻性验证；不以开放式大问卷作为第一步。
- 真人验证必须记录理论熟悉度，并尽量包含理论不了解的受访者，避免参与者识别测试目标后给出“理论正确答案”。
- 社群参与可以用于招募理论审阅者、受访者和独立参考判型者，但三种角色及其数据用途应区分。
- 冻结题干与理论元数据分开版本化；先新增旁路 metadata registry，待 checkpoint 和 digest 策略明确后再决定是否改变 question-bank identity。

## Out of Scope (provisional)

- 仅凭元素频次、强度或跨题重复次数建立 element-to-type lookup。
- 从最终标签反推回答的信息元素或维度标签。
- 在缺少可审计维度/功能位置证据时，用 prompt 指示代替 runtime 约束。

## Open Product Decision

- 《判型标准》在本项目中的权威等级尚未确定：是作为待来源审计的研究参考，还是作为可以直接冻结成机器规则的规范来源？
- 首个可运行版本是否包含“带理论元数据的 24Q + 缺口追问路由”，还是只交付隔离层和数据模型？推荐前者，且新增题数量由覆盖审计决定，不预设必须新增 8–12 道。

## Confirmed Product Decision (2026-08-30)

- 首版直接使用现有冻结 24Q，不扩大到其余 48 份 development 做可观察性审计，也不因参数矩阵未填满而新增追问。
- 先为 24Q 建立旁路理论 metadata，并在真实运行中记录是否出现实际的结构观察阻断；只有运行证据显示某个追问确实必要时，才重新开启补题讨论。
- 当前校准样本和审计材料用于设计判例与元数据，不作为模型的类型答案模板，也不改变 frozen evaluation 的用途。

## Acceptance Criteria

- [ ] 一个只包含信息元素特征的回答不会产生 candidate score application，也不会改变候选状态或触发 score convergence。
- [ ] tool schema/runtime 能明确区分 information observation 与 type evidence，不能靠同一个 object 的语义约定来区分。
- [ ] 信息元素的出现次数、累计强度和缺失均不被表述为类型可信度。
- [ ] protocol 和人类文档不再声称 runtime 已实现 1D-4D ceiling 或可从元素观察组合出类型，除非本任务实际实现并验证该能力。
- [ ] 新旧 checkpoint 的证据语义不混用；兼容策略有自动化测试。
- [ ] 回归测试覆盖 schema、runtime transaction、scoring/convergence 和 state projection。
- [ ] 任一孤立 indicator，包括文档中标注为多重可能解释的 indicator，都不能直接生成类型 score application。
- [ ] 信息观察能够产生一个明确、可审计的 `observation_gap` 和下一 probe 选择，而不是类型加减分；`observation_gap` 只能表示现有材料不足以检查某个结构假设，不能表示回答者缺少该参数，也不能为了补齐矩阵自动生成。
- [ ] 受控 probe 的目标元素、目标参数、诱发要求和混淆因素均为版本化 registry 数据。
- [ ] 离线评测不会把不存在的自由追问答案伪造为真人答案；真人准确率只通过前瞻性数据评估。

## Notes

- 当前工作区包含用户正在进行中的大批未提交修改；规划和后续实现必须只触碰本任务明确列出的文件，不能覆盖或清理现有改动。
