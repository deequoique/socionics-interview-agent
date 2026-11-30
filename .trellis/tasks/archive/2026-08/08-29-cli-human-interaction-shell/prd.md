# CLI 人机交互壳 MVP

## Goal

为 Socionics 测试 Agent 提供一个可在终端直接使用的人机交互入口，先验证真实用户完成一次测试所需的最小对话闭环。本子任务只负责交互层和 CLI 编排，不重新定义评分、收敛或理论协议。

## Requirements

- 提供稳定的 CLI 启动入口，支持显式选择测试模式，并在启动时展示当前运行配置与题目预算。
- 以清晰、可扫描的提示逐题收集用户回答；回答可包含多行，只有独占一行的 `:submit` 才能提交，普通回车或粘贴残留行不得触发下一步。每个回答必须先由模型分析并持久化，模型选出下一题后 CLI 才继续显示。
- 当前草稿支持 `:clear`、`:pause` 和 `:quit`；进入下一题后可在空草稿下用 `:back` 回退到上一题并重新回答。回退必须同时撤销该回答产生的模型决策，且将被丢弃的 checkpoint 保存在本地历史目录中。
- 支持创建本地 CLI session checkpoint、暂停当前运行并恢复未完成运行；恢复后不得重复提交已经持久化的答案。
- 在完成、暂停、失败三种状态下给出一致的终端反馈，并输出运行 ID、停止原因和结果摘要。
- OpenAI 模式必须流式显示安全的生命周期阶段和结构化工具决策 JSON；观察、候选引用、排序和下一题应对用户可见，`source_quote` 等回答原文必须遮蔽；不得输出私有 chain-of-thought、完整回答或 provider response body。
- 单回合模式不允许模型直接填写候选分数、支持/反证分组或 `candidate_changes`；模型只提交观察及其候选范围，运行时按冻结规则生成候选更新、确定证据方向和分数。每题最多允许 4 次修复重试，协议升级后不得静默恢复旧评分 checkpoint。
- 支持机器可读 JSON 与默认人类可读文本两种输出；日志/产物路径必须明确显示。
- 对空输入、非法选项、EOF、Ctrl-C、checkpoint 不存在或损坏等边界情况提供可理解且可测试的错误处理，不打印密钥或完整敏感答案。
- 复用现有 `controller`/`loop`/`state_store`/`protocol` 接口；不得在 CLI 中复制评分逻辑或绕过既有状态机。
- 本阶段限定为本地 CLI，复用现有 OpenAI 与确定性 fake/mock tool adapters；不包含 Web UI、账号体系、远程部署、实时语音或新的模型适配器。

## Acceptance Criteria

- [x] 从项目推荐的 CLI 命令可以启动一次本地测试，并完成至少一个完整的 24 题（或当前冻结题目预算）流程。
- [x] 新运行、暂停后恢复、正常完成、用户中断、非法输入、损坏 session checkpoint 均有自动化测试覆盖。
- [x] 恢复流程验证答案不会重复写入，且最终安全 JSON 产物可被现有审计工具读取。
- [x] 自动化测试证明下一题只会在当前回答完成模型分析后显示；离线 fake 模式保持同一单轮状态机边界。
- [x] Provider 超时/流式失败显示具体失败代码和耗时，并允许恢复当前分析；不再只显示笼统的“数据错误”。
- [x] 多行草稿在未输入 `:submit` 时不会进入模型分析；清空、暂停和回退编辑上一题均有自动化测试覆盖。
- [x] `submit_turn_decision` 工具 schema 不包含 `score_delta` 或两套支持/反证引用；运行时评分的正向、反向、混合方向和模型越权评分均有回归测试。
- [x] CLI 流式显示工具参数增量，并证明跨 SSE 分片的 `source_quote` 会被遮蔽而其他决策字段保持可见。
- [x] 移除单回合 `candidate_changes` 字段，系统按观察 scope 自动应用候选更新，并将修复预算提高到 4 次。
- [x] 默认文本输出包含当前题号/总数、运行状态、运行 ID、停止原因和结果摘要；`--json`（或等价选项）输出合法 JSON 且不混入人类提示文本。
- [x] CLI 退出码对成功、用户主动暂停/中断、输入错误和运行时失败有稳定约定，并在文档中说明。
- [x] 运行现有测试套件无回归；新增 CLI 测试在无网络、无 OpenAI 凭据环境下可重复执行。

## Dependencies and Ordering

- 依赖 `08-28-agent-runtime-stabilization` 稳定 loop/state/checkpoint 合约；若该合约尚未冻结，先记录兼容边界，不擅自修改评分策略。
- 可与数据清洗和基线评估任务并行，但 Pilot 集成前必须先完成本任务的 CLI 冒烟与错误路径验收。

## Notes

- Keep `prd.md` focused on requirements, constraints, and acceptance criteria.
- Lightweight tasks can remain PRD-only.
- For complex tasks, add `design.md` for technical design and `implement.md` for execution planning before `task.py start`.
- 本任务当前处于 planning；实现前需按 Trellis 流程补充必要的设计/执行文档（若复杂度超过轻量 PRD），并经 review 后再 `task.py start`。
