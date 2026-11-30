# Fix A1 OpenAI tools schema nesting

## Goal

修复 A1 通过 LangChain/OpenAI Responses API 发起首次工具请求时的工具定义格式错误，
并允许单回合分析在不提供 `source_quote` 时继续提交。
当前错误为 `HTTP 400 Missing required parameter: 'tools[0].name'`，根因是工具名被
嵌套到错误的 `function.name` 位置。修复后，A1 应能用新 case 成功越过首次工具请求。

## Requirements

- 保持策略层的 provider-neutral 工具定义和工具 schema digest 语义不变。
- 在 A1 的 OpenAI/LangChain 适配边界，确保最终传给 Responses API 的每个 function tool
  都将 `name` 放在工具对象顶层，并保留 `description`、`parameters`、`strict` 等字段。
- `source_quote` 对所有 observation 都是可选的；缺失或为 null 时不阻塞决策或评分。
- 如果提供 `source_quote`，仍必须是当前回答中的逐字片段；错误引用继续返回
  `invalid_source_span`，不得被当作有效证据。
- 不破坏已有的 Chat Completions 兼容行为、流式调用、工具调用解析和隐私边界。
- 添加针对性回归测试，覆盖单工具与包含多个工具的请求，并断言不会生成嵌套的
  `function.name` 结构。
- 使用一个新的 development case 做实际 A1 单 case 验证；不运行 frozen evaluation，
  不覆盖或修改现有 checkpoint 和用户未提交的无关改动。

## Acceptance Criteria

- [x] A1 发给 OpenAI Responses API 的第一个工具定义满足 `tools[0].name` 为非空字符串。
- [x] A1 工具列表中的每个 function tool 都没有错误的 `function` 嵌套，且 schema 内容未丢失。
- [x] 不提供 `source_quote` 的 supports/contradicts observation 可以成功提交并产生系统分数。
- [x] 提供错误 `source_quote` 的 observation 仍被拒绝且不会产生部分状态变更。
- [x] 适配器相关单元测试通过，包含旧格式输入或 LangChain 转换边界的回归断言。
- [x] 使用新 case 的真实 development 单 case A1 请求不再因 `tools[0].name` 返回 HTTP 400。
- [ ] 任务结束时明确记录测试命令、真实请求结果和仍未运行 frozen 的事实。

## Notes

- Keep `prd.md` focused on requirements, constraints, and acceptance criteria.
- Lightweight tasks can remain PRD-only.
- For complex tasks, add `design.md` for technical design and `implement.md` for execution planning before `task.py start`.
