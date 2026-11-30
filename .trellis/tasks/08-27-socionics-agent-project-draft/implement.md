# Socionics 最小测试 Agent：执行计划

> 当前仍处于 Trellis planning。本文件定义后续实现顺序，不代表已经开始编码。

## 1. 冻结实验接口

- [ ] 定义 `RunState`、`CandidateState`、`EvidenceItem`、`QuestionBatch`、`Checkpoint`、`ToolCallRecord` 和 `FinalReport` schema。
- [ ] 编写冻结协议 v0.2，只包含工具使用、证据约束、候选恢复、分批选题和停止规则。
- [ ] 定义 provider-neutral tool-calling 接口，使 Agent loop 不绑定某一家模型 SDK。
- [ ] 废弃“模型每轮直接重写完整 AgentResponse JSON”的主流程；保留旧实现仅作迁移参考，不能继续作为 A1 验收路径。
- [ ] 定义隐藏评分标签与 Agent 可见输入的物理隔离规则。

## 2. 建立最小数据切片

- [ ] 从多个类型选择少量只用于管线验证的开发 fixture；正式跑分前删除任何可见标签、昵称、批注和目录信息。
- [ ] 建立 24Q 规范题目表与版本映射。
- [ ] 将主 24Q、仅回答/稀疏异常、40Q/其他版本、批注及辅助材料分区。
- [ ] 加入 respondent group，保证初测和复检不被当成独立样本。
- [ ] 将 3 个旧 `.doc`、2 个 PDF、7 个图片和 2 个异常 `.docx` 登记为第二轮压力集；它们的转换/OCR 不阻塞首轮 `core_24q`。
- [ ] 盘点完整类型分布后按 respondent group 分层冻结：原则上每型至少 1 人，约 7 人以上的类型可以冻结 2 人。
- [ ] 生成只含匿名 ID、分区和源文件哈希的冻结 manifest；锁定后不得根据模型结果换样本。

注意：如果 fixture 来自 Pilot，它只能用于验证解析和控制器运行，不能再计入最终盲测准确率；正式评测需要冻结未参与调试的样本子集。

## 3. 实现 Loop Runtime、State Store 与 Tools

- [ ] 初始化 16 型候选账本、阶段状态、剩余题池和空 checkpoint。
- [ ] 实现 tool loop：模型响应 → 按顺序执行 tool calls → 返回精简 tool results → 继续模型循环或暂停等待回答；允许同响应多个分析调用，但 `ask_questions` 只提交第一个并形成批次边界。
- [ ] 实现 `inspect_state`、`list_remaining_questions` 和受控 `get_answer_refs`。
- [ ] 实现 `ask_questions`；支持初始小批次和后续一题/小批次，尚未问题目的回答保持不可见。
- [ ] 实现 `record_observations`，由工具生成 evidence ID 并验证回答引用。
- [ ] 实现 `revise_candidates`，只接受 delta，校验软排除、恢复和理由。
- [ ] 实现 `set_current_ranking`、`record_open_discriminations`、`propose_stop` 和 `finalize_assessment`。
- [ ] 每次工具事务保存不可变 tool log、revision history 和原子 checkpoint。
- [ ] provider 超时只重试尚未提交的模型调用；支持从最后 checkpoint 恢复，不重复执行已提交工具事务。
- [ ] 实现回放 answer source 与未来 live answer source 的共同接口。

## 4. 实现首轮 24Q Loop 模式与对照

- [ ] `adaptive-24q`：Agent 先选择配置化的小批初始高价值问题，形成当前候选后，再从剩余冻结 24Q 中选择后续问题。
- [ ] 回放器只在 `ask_questions` 成功后返回所选题目的历史回答；live 模式在相同位置暂停等待真人回答。
- [ ] 每个分析 checkpoint 保存 Agent 的 `agent_would_stop`、停止理由和当时 Top-k，但 v0 回放策略不执行提前停止。
- [ ] v0 始终回放完全部 24 题；24Q 用尽仍不确定时输出 `insufficient_information`。
- [ ] CLI 在运行中持续写入安全进度与 checkpoint，允许用户查看当前阶段、已问题数、最近 tool calls 和失败码。
- [ ] `full-questionnaire` 只作为 B0/B1 对照输入，不作为首版 Agent flow。
- [ ] 首轮不实现题库外问题生成、题目改写或开放式 live interview；只保留后续扩展边界。

## 5. 实现基线

- [ ] B0：直接 16 型判断。
- [ ] B1：短协议直接判断。
- [ ] A1-skeleton：24Q 自适应选题 + 动态候选 flow、无 RAG，只在开发 fixture 上冒烟。
- [ ] 保留 A2/A3 检索接口，但在无 RAG 结果出来前不建设大知识库。

## 5A. 接入必需的 Gulenko 二分法

- [ ] 等待用户提供来源资料；收到前不自行搜索、猜测或硬编码类型映射。
- [ ] 核验上升/下降、中心/边缘、左旋/右旋等二分法的正式来源、中文译名、类型映射和适用模型。
- [ ] 将二分法写入版本化理论协议，区分理论定义、项目操作说明和待验证经验规则。
- [ ] 定义每个二分法何时有资格参与候选排除、保留、比较与恢复，避免把它们实现为固定流水线或机械分数累加。
- [ ] 为候选状态和轨迹增加所用二分法、支持证据、反证及未决状态。
- [ ] 在正式 Agent 验收前运行二分法映射测试和人工轨迹审阅；此阶段不可从路线图删除。
- [ ] 将完成二分法接入的版本标记为正式 A1；只有该版本可以运行冻结 Pilot。

## 6. 评测与日志

- [ ] Top-1、Top-3、Top-4 命中。
- [ ] 每轮正确类型的 Top-k 存活状态。
- [ ] 首次错误软排除与恢复位置。
- [ ] Agent 首次自认为可以停止的题数、后续是否反转，以及最终稳定位置。
- [ ] 运行失败、结构化输出重试、延迟和 token/成本。
- [ ] 所有指标报告分子/分母和 respondent group 数。

## 7. 验证门

- [ ] 用合成 fixture 验证 tool loop、工具事务幂等性、候选不会无理由消失、可恢复、预算会停止。
- [ ] 验证模型无需在任何单次调用中重写完整候选账本、证据账本和运行历史。
- [ ] 注入 provider 超时，验证只重试未提交调用，并可从最后 checkpoint 恢复。
- [ ] 用无标签真实 fixture 验证 24Q 解析和回放。
- [ ] 建立非盲人工轨迹审阅表；审阅者可见最终共识类型，用于检查证据忠实度、候选变更理由、选题针对性、早期判断反转和最终不确定性。
- [ ] 运行泄漏测试，确认 prompt、日志和模型输入不包含目录名、昵称或最终类型。
- [ ] 完成 Gulenko 二分法接入并固定协议、模型配置和评测集版本后，再运行冻结 Pilot。
- [ ] 先完成 B0/B1/正式 A1；只有正式 A1 显示潜在价值才进入 A2/A3。

## 8. 第二轮压力集

- [ ] 转换 3 个旧 `.doc`、2 个 PDF 和 7 个图片文件，并人工抽检转换/OCR 结果。
- [ ] 修复、转换或明确排除 2 个异常 `.docx`。
- [ ] 人工映射 40Q、仅回答和其他问卷版本；与 `core_24q` 主结果分开报告。

## 9. 回滚点

- 如果结构化候选 flow 不优于 B1，停止 RAG 和复杂 Agent 投入，保留直接判断基线与错误分析结果。
- 如果 Pilot 泄漏无法可靠隔离，停止准确率报告，只保留数据管线验证。
- 如果 24Q 题答边界人工抽检失败，回到数据清洗，不允许用错误解析结果比较模型。
