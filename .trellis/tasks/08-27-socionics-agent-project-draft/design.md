# Socionics 最小测试 Agent：流程设计

## 1. 设计目标

构建一个可审计、可回退的最小判型闭环，用于验证“显式维护候选并进行差异化追问”是否比直接让模型输出 16 型更有效。

首版不是完整消费产品，也不是理论问答机器人。它只完成：从冻结的 24Q 题池选择问题、读取已有或现场回答、维护候选、记录证据、停止并输出 Top-k。

首版不一次性把完整 24Q 答案交给 Agent，也不允许 Agent 生成题库外问题。24Q 是可选题池；Agent 每轮只得到已问题目的回答。

## 2. “短小冻结协议”的含义

冻结协议是每次实验保持不变、带版本号的 Agent 操作规程，不是完整 Socionics 文档库。A1 允许模型使用自身已有的 Socionics 知识，协议只约束如何操作这些判断。建议包含：

1. 16 型标签及项目采用的基础映射；
2. 候选状态的含义；
3. 什么证据可以支持、反对或软排除候选；
4. 不得把话题、关键词、职业或单句自我描述直接当成类型结论；
5. 新证据如何恢复被软排除候选；
6. 如何比较剩余候选并选择下一问题；
7. 停止条件和最终输出格式；
8. 对不确定、冲突和缺失信息的处理。

它应足够短，可以整体放入 Agent 指令上下文；只有候选鉴别卡和来源材料需要按需检索。

A1 最早的 flow 冒烟测试可以暂不硬编码理论二分法，但后续 Agent 必须加入上升/下降、中心/边缘、左旋/右旋等 Gulenko 体系二分法。它们不是可有可无的增强项。正式接入前需核验术语、来源、类型映射、适用条件，并定义它们如何参与候选排除、保留、比较和恢复。

## 3. 系统边界：Loop / State / Tools

```text
           Sanitized case / live respondent
                         ↕
              Conversation Loop Runtime
               ↙         ↓          ↘
       State Store   Tool Executor   LLM Agent
           ↑              ↕            ↓
           └──── validated state delta ─┘
                         ↓
            Final report / next questions
                         ↓
           Evaluator with hidden reference label
```

- **Loop Runtime**：把当前的必要状态摘要和可用工具交给模型，执行 tool calls，把工具结果送回模型，直到进入等待回答、形成 checkpoint 或最终完成。
- **State Store**：拥有完整题池、候选账本、证据账本、历史、checkpoint 和断点；模型不负责重复序列化这些状态。
- **Tool Executor**：执行小粒度、确定性的状态读取与写入工具，生成 ID，校验引用和状态转移，并只返回模型继续判断所需的结果。
- **LLM Agent**：负责 Socionics 语义判断、候选比较、鉴别目标和选题策略；它通过 tool calls 行动，而不是每轮直接生成整份 AgentResponse JSON。
- **Validator**：确保引用来自已暴露回答、候选不会无理由消失、选题来自剩余题池、标签不泄漏。
- **Evaluator**：在 Agent 完成后读取隐藏标签并评分；Agent 永远不能访问评分文件。

模型的 tool-call arguments 仍然是结构化参数，但每次只描述一个动作或一个状态增量。它们不是要求模型重建完整运行状态的“结构化大作文”。

## 4. 核心状态

### 4.1 RunState

```yaml
run_id: anonymous id
protocol_version: frozen protocol version
model_version: exact model snapshot/alias
mode: adaptive_24q
phase: selecting_seed | awaiting_answers | analyzing | selecting_followup | finalizing | completed | failed
question_budget: integer
pending_question_ids: []
answered_question_ids: []
candidate_ledger: []
evidence_ledger: []
open_discriminations: []
revision_history: []
checkpoint_history: []
tool_call_log: []
stability_counter: integer
agent_would_stop: boolean
agent_stop_rationale: null | text
stop_reason: null | all_24_completed | data_error
```

### 4.2 CandidateState

每个类型始终保留一条记录，避免“从输出中消失即被永久排除”。

```yaml
type: IEE
status: active | weak | soft_excluded | reintroduced
tier: leading | plausible | unlikely
support_evidence_ids: []
counter_evidence_ids: []
exclusion_reason: null | text
unresolved_questions: []
last_updated_turn: integer
```

首版不要求把所有证据机械换算成概率。`tier` 是排序层级，最终可以输出经过校准实验后再定义的置信表达。

### 4.3 EvidenceItem

```yaml
evidence_id: stable id
answer_id: source answer id
source_span: exact or normalized span reference
observation: what was observed
effect: supports | contradicts | ambiguous
candidate_scope: []
alternative_explanations: []
strength: weak | moderate | strong
```

证据必须指回原回答；理论描述、Agent 自己的推断和受访者原话不能混成同一种来源。

## 5. 工具边界

### 5.1 只读工具

- `inspect_state(view)`：读取压缩后的当前候选、未决差异、已回答题号和预算；不返回隐藏标签。
- 当 24 题均已回答但尚未形成候选排序或评分时，状态摘要标记 `analysis_required=true`；此阶段不得无限重复只读调用，必须先写入分析 checkpoint。
- `list_remaining_questions()`：返回尚未回答的规范题号和题干。
- `get_answer_refs(question_ids)`：仅在题目已被正式询问且回答已提交后，返回相应匿名回答及稳定 answer ID。

### 5.2 状态变更工具

- `ask_questions(question_ids, discrimination_intent)`：校验题号均来自剩余 24Q，建立当前问题批次；回放模式返回对应历史回答，真人模式进入 `awaiting_answers`。
- `record_observations(answer_id, observations)`：workflow 生成 evidence ID，校验 answer ID 和可选原文区间，然后写入证据账本。
- `revise_candidates(changes)`：只接受发生变化的候选 delta；除状态/层级外，初版允许提交 `score_delta ∈ {-2,-1,0,+1,+2}`，workflow 校验软排除、恢复、证据引用和理由，不接受整份候选账本覆盖。
- `set_current_ranking(candidate_order, rationale)`：在分析 checkpoint 写入模型当前明确排序；早期允许只提交有意义的候选前缀，最终必须提交完整 16 型排序。
- `record_open_discriminations(items)`：保存下一轮需要区分的候选差异。
- `propose_stop(reason)`：记录模型此刻认为可以停止；回放评测模式记录但继续，未来真人模式可由策略决定是否接受。
- `finalize_assessment(candidate_order, uncertainty)`：仅在题池用尽或策略允许停止时执行，workflow 从状态账本渲染最终报告。

### 5.3 工具执行原则

- 工具负责 ID、去重、合法状态转移、版本号、checkpoint 和落盘；模型不生成这些基础设施字段。
- 一次模型响应可以包含一个或多个有序 tool calls；workflow 按依赖顺序执行并把精简结果送回同一个 loop。只读调用和同一分析阶段的状态增量可以连续执行。
- `ask_questions` 是回答可见性的边界：同一响应最多提交第一个 `ask_questions`；它之后的调用不执行，第二个及后续提问必须以安全的边界错误记录。这样既不丢弃前面的有效分析动作，也不允许一次响应偷问多个批次。
- 超时或 provider 失败只重试当前尚未提交的模型调用；已经成功提交的工具事务不得重复执行。
- 每次工具事务后写入本地 checkpoint，使进程可观察、可恢复，不必失败后从第一题重跑。

## 6. 最小 Agent Flow

### Step 0：初始化 state 与 loop

- 加载冻结协议版本；
- 初始化 16 个 CandidateState，全部为 `active/plausible`；
- 创建空证据账本；
- 只向 Agent 暴露匿名问卷和题库，不暴露路径、文件名和最终标签。

### Step 1：选择初始高价值问题批次

- Agent 先调用 `list_remaining_questions()`；
- 在完全看不到回答的前提下，调用 `ask_questions(...)` 选择一个小批次的高价值初始问题，并说明它们的覆盖与鉴别目的；
- 初始批次大小是版本化实验配置，不把“单题一轮”写死为系统架构；
- Pilot 回放时工具返回该受访者历史问卷中的对应回答；真人模式则暂停并把问题交给受访者；
- 首版不生成第 25 个问题，也不允许改写题目后当作新题。

### Step 2：分析已获得的一批回答

Agent 读取本批回答，通过 `record_observations(...)` 写入少量可核查观察，再通过 `revise_candidates(...)` 提交真正发生的候选变化。不得直接从关键词跳到类型，也不得强迫每个回答都产生类型证据。

模型只提交新增观察和候选 delta；工具生成 ID、校验引用并保存历史。

### Step 3：建立当前假设与 checkpoint

- 模型调用 `set_current_ranking(...)` 表达当前最可能的候选顺序；
- 早期可以只形成候选前缀，不要求在没有信息时伪造有意义的完整 16 型排序；
- 更新 leading / plausible / unlikely 层级时只提交发生变化的候选；
- 候选只能带理由软排除；
- 新证据允许候选进入 `reintroduced`；
- workflow 保存 state diff 和 checkpoint，不从零覆盖整个历史。

### Step 4：形成未决差异

- 早期可以保留较多候选；
- 初始分析不强制形成 Top-4：可以先对 16 型累积粗粒度支持分。当前工具运行时以 `leader_score >= 3` 且 `leader_score - runner_up_score >= 2` 作为保守的可收敛信号（阈值可配置，后续用开发集校准）；最终仍输出完整排序及 Top-1/Top-3/Top-4 指标。
- 正式 Agent 必须具备上升/下降、象限、中心/边缘、左旋/右旋和主要元素等鉴别能力，但每个个案只按区分价值选用，不把它们变成强制关卡。

### Step 5：对比剩余候选

为当前 leading/plausible 候选生成对比：

- 哪些观察同时支持多个候选；
- 哪个未决差异最可能改变排序；
- 哪些候选只是表面相似；
- 当前最危险的过早排除是什么。

Agent 通过 `record_open_discriminations(...)` 保存真正可能改变排序的差异，而不是生成全量状态文本。

### Step 6：从剩余 24Q 选择下一题或下一小批问题

下一批必须通过 `ask_questions(...)` 绑定 `discrimination_intent`：它想区分哪些候选、观察什么差异、什么回答仍然无法区分。

- 只能从尚未回答的 24Q 中选择；
- 每个分析 checkpoint 要求 Agent 必要时调用 `propose_stop(...)`，用于观察它自己的判断；
- v0 Controller 不执行模型提出的提前停止，继续按 Agent 选择顺序回放，直至 24Q 全部完成；
- 如果 Agent 认为剩余问题无法减少不确定性，它仍必须选择一个未问题目，并记录该判断；
- 题库外追问和模型创作问题明确延后到后续版本。

### Step 7：Loop 继续、暂停或完成

```text
model response
  ├─ tool calls → execute tools → persist checkpoint → feed tool results back → continue loop
  ├─ questions pending in live mode → pause and await respondent answers
  └─ finalize tool accepted → render report → completed
```

### Step 8：停止与输出

v0 仅在 24Q 全部回放后正式停止。模型每轮可以声明它主观上已经足够稳定，但该声明只进入轨迹，不控制流程。

输入无法解析或对应回答缺失时记录数据错误；不得让模型补写答案。

最终输出：

```yaml
top_candidates:
  - type: ...
    tier: ...
    support: []
    counter: []
excluded_candidates:
  - type: ...
    reason: ...
key_uncertainties: []
recommended_followups: []
stop_reason: ...
trace_ref: ...
```

## 7. 首版运行模式与基线

### Adaptive 24Q：首版 Agent flow

24Q 是冻结的候选题池。Agent 首先选择一小批高价值问题，在获得这些回答并形成当前候选后，再根据候选差异从剩余题池选择后续问题。选择、分析和状态变更均通过 tools 完成；v0 回放策略始终继续到 24 题全部完成。首版的核心评测对象是这条 tool/state/checkpoint 轨迹。

Pilot 阶段使用历史回答离线回放；未来可在不改变题池的情况下切换为真人现场回答。

### Full questionnaire：只作为基线

把完整 24Q 一次性提供给模型，只用于 B0/B1 对照，不作为首版 Agent 交互流程。

### 题库外追问：延后

当 24Q 用尽仍不确定时，首版只输出不确定性和建议补充方向，不真正生成或询问题库外问题。

## 8. 首轮对照

- `B0`：模型直接读取完整问卷并输出 Top-1/Top-3；
- `B1`：模型 + Socionics Skill/短协议，直接判断；
- `A1-skeleton`：24Q 自适应选题 + 上述候选状态机，不使用 RAG，仅用于开发冒烟；
- `A1`：A1-skeleton + 验收所需 Gulenko 二分法，用于冻结 Pilot；
- `A2`：A1 + 结构化候选鉴别卡检索；
- `A3`：A1 + 原始理论文档 RAG，仅用于消融比较。

## 9. 不变量与失败保护

- 隐藏标签和标签路径绝不进入模型上下文；
- 每条重要证据必须引用回答；
- 每次候选状态变化必须有理由；
- 软排除可恢复，不能无痕删除候选；
- 初测与复检共享 respondent group；
- 无效 tool call 只重试当前未提交动作；provider 超时不得让已提交工具事务重复执行；
- 每次工具事务后持久化 checkpoint，进程失败后可从最后成功状态恢复；
- 所有运行记录协议、模型、提示和数据版本。

## 10. 人工轨迹审阅

v0 跑完后先由人工审阅，不用自动总分代替过程判断。每个受访者至少检查：

- 每轮引用的证据是否真的出现在回答中；
- 候选保留、软排除和恢复是否有充分理由；
- 下一问题是否针对当前竞争候选，而非随机选择；
- Agent 首次声明 `would_stop` 的位置是否合理；
- 后续回答是否推翻了它的早期判断；
- 最终 Top-k 的支持、反证和不确定性是否忠实。

人工审阅者可以看到最终共识类型，以便直接定位错误排除和候选恢复问题。该审阅定位为探索性诊断，不作为盲法、无偏的过程质量验证。人工审阅结果仍与自动准确率分开保存，避免把“解释看起来合理”与“最终类型命中”混为一项。

## 11. 延后事项

- 概率校准和严格数值置信度；
- 自动提前停止规则；
- 多 Agent 辩论；
- 微调；
- 题库外自动生成和真人在线访谈；
- 完整原始文档库导入；
- subtype 和关系预测。

上升/下降、中心/边缘、左旋/右旋等二分法不属于本节“延后且可省略”的事项：它们只是在 flow 骨架之后实施，并且是正式 Agent 验收的必需阶段。
