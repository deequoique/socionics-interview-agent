# 三层事实闸门人格访谈技术设计

## 1. 模块边界

```text
ConversationContext + Dialogue
          |
          v
Relationship / ConversationRenderer
          | 只影响表达、节奏、压力控制
          v
FactExtractor -> FactCandidateStore -> FactVerifier
                                      | 用户确认/否认/修正
                                      v
                              ConfirmedFactStore
                                      |
                                      v
InferenceEngine -> InferenceState -> QuestionPlanner
                                      |
                                      v
                              QuestionIntent
```

关系层、事实层、推断层使用不同的输入类型，避免通过共享可变状态形成隐式反馈。推断层只能依赖 `ConfirmedFact` 及其证据元数据；关系层可以读取推断层生成的 `QuestionIntent`，但不能读取或写入评分细节。

## 2. 核心数据模型

### `EventFact`

字段：`event_id`、`situation`、`actual_action`、`decision_factors`、`outcome`、`source_turns`、`verification_status`、`alternative_explanations`、`counterevidence`、`evidence_grade`、时间戳和修订版本。

`verification_status` 至少包含 `candidate`、`user_confirmed`、`user_denied`、`user_corrected`、`conflicted`。修正不覆盖原始记录，而是创建新版本并保留审计链。

### `FactCandidate`

包含抽取结果、字段级置信度、来源轮次、缺失字段、冲突提示和需要确认的问题。候选对象不能被推断引擎直接消费。

### `AuxiliarySignals`

保存情绪强度、语言风格、叙事完整度、回避和矛盾等访谈辅助信息。类型系统和 API 应避免把它作为 `ConfirmedFact` 的子类型或可隐式转换值。

### `QuestionIntent`

包含 `goal`、`missing_fact`、`preferred_context`、`question_mode` 和 `avoid`。它描述要确认的证据，不包含人格标签暗示，也不携带自然语言答案。

## 3. 状态与持久化

每轮对话至少关联 `conversation_id`、`turn_id`、候选事实版本和确认操作。确认操作记录用户对候选的 `confirm`、`deny` 或 `correct`，并建立到原始轮次的来源关系。

推断快照记录输入事实版本集合、理论规则版本、问题规划版本和输出摘要，使同一输入可以复现。关系层的情绪和表达状态不进入推断快照的证据集合。

## 4. 运行流程

1. 关系层读取上下文并决定当前适合澄清、确认或支持。
2. 事实层从对话生成候选事件和辅助信号。
3. 关系层将事实层的确认请求渲染为自然问题。
4. 用户确认、否认或修正后，事实层写入版本化确认结果。
5. 推断层只消费确认事实，更新候选排序、证据、反证、缺口和停止状态。
6. 问题规划器输出下一步 `QuestionIntent`；关系层负责最终表达。

## 5. 关键不变量

- 任何 `candidate`、`user_denied` 或 `conflicted` 事实都不能参与人格评分。
- 关系层不得写入 `evidence_grade`、类型排序、停止条件或理论规则。
- 用户表达的自我评价只能作为待验证叙事内容，不能自动升级为事实证据。
- 情绪、风格和用户满意度只能改变渲染策略、追问节奏和危机处理。
- 事实版本发生变化时，相关推断快照必须失效或重新计算。
- 所有推断证据都能回溯到确认事实及来源轮次。

## 6. 兼容与迁移

先增加事实闸门和适配器，再逐步替换现有直接读取对话的推断入口。迁移期间可保留旧入口用于对照测试，但正式推断路径必须拒绝缺少确认事实版本的输入。

