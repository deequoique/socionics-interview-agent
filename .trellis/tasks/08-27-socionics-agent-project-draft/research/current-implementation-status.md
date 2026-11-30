# 当前实现盘点（2026-08-28，停止点）

## 已实现并曾通过验证

- provider-neutral `loop / state / tools` 主路径；10 个工具；replay/live answer source。
- 回答可见性边界、同响应多工具顺序执行、首个 `ask_questions` 批次边界。
- tool-call 幂等、独立事务 checkpoint、provider 失败恢复、安全默认输出。
- OpenAI Responses tool adapter 与无状态 function-call/output 回传修复。
- 24Q synthetic smoke 曾完成 24/24；在加入评分实验前后，完整测试最高记录为 49 tests passed。
- 问卷 inventory、24Q 题库 JSON、部分规范化数据与 IEE development smoke 已存在。

## 真实 IEE checkpoint

- `data/checkpoints-iee-run5/run_b68c8d91a446b8395a08.checkpoint.json`
- protocol `a1-tools.v0.2`；回答 2 题；phase `analyzing`；6 checkpoints；最后成功工具为 `ask_questions`。
- 没有自动恢复、没有继续发送真实回答、没有正式准确率结论。

## 当前未完成的评分实验

- 已加入候选粗分与 `score_delta ∈ {-2,-1,0,+1,+2}` 的部分字段/工具逻辑。
- 已将默认工具协议标记为 v0.3，并开始加入 per-batch analysis、scored evidence/answer 与 runtime policy digest 字段。
- 用户叫停时这些安全加固尚未接线完成，也尚未完成中断后的全量验证；当前工作区不能被视为一个可运行的 scoring milestone。

## 独立审查发现、仍需由 scoring child 处理

1. 分析门必须绑定“最新一批回答”，不能只检查历史上是否曾计分。
2. 去重必须落到 `candidate × source answer/evidence`，防止换 Evidence ID 或 old+new 混用重复计分。
3. 正分只能使用支持证据，负分只能使用反证，不接受混合方向绕过。
4. 提前收敛时完整 ranking 的 Top-1 必须与 score leader 一致，且 leader 不得已被 soft-excluded。
5. 阈值和 batch policy 必须进入 checkpoint policy digest；resume 时不得静默改变实验配置。
6. v0.2 full-replay 与 v0.3 scoring/stop 必须版本隔离或显式迁移。
7. 阈值必须是有限正数；默认安全输出中的 score 应明确作为允许公开的推断结果。

## 当前结论

Runtime 主体已经形成，但“评分 + 收敛”仍是单独的设计与实现任务，不能以目前中断状态继续真实样本回放。

