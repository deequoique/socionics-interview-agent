# 实施计划

依据：`prd.md`、`design.md`。三批，A 先做，B、C 在 A 完成后并行，D 由主会话做。

## 关键决定

- **新流程放在新的协调器路径上，旧代码和旧测试不动。**
  - 新增 `FreeInterviewCoordinator`（可以继承或复用 `InterviewCoordinator` 的存档、trace、护栏裁判、同意等设施），只替换"处理一句话""开场""结束"这条链路。
  - `interview/factory.py` 和网页的 run registry、命令行都改用新协调器，这是默认路径，不加开关。
  - 旧的 `InterviewCoordinator` 和 `natural_flow` 保留，它们的测试照跑。
- **状态模型沿用 `InterviewState`**（对话轮次、存档、序号），新增字段放进 `progress`，并兼容旧存档。
- **离线假实现**：`fake` adapter 给新协调器配 `FakeAnalyst` / `FakeInterviewer`，用于测试和离线演示 notebook（T8 需要）。

## 接口约定（B、C 依赖这些，A 必须按此实现）

**trace 的 `internals`**，新增两个键：

```json
"analyst": {
  "status": "ok|stale|failed|absent",
  "learn": "下一步想了解什么", "kind_of_experience": "……", "anchor_quote": "用户原话或 null",
  "unresolved": [{"between": ["Ne", "Ni"], "why": "……"}],
  "tool_calls": [{"tool": "search_theory", "query": "……"}],
  "enough_to_type": false,
  "leaning": [{"type": "ILE", "confidence": 0.4}]
}
"interviewer": {"reply_kind": "follow_up|new_story|acknowledge|wrap_up_offer|review", "used_intent": true, "repaired": false}
```

- `analyst` 是当轮访谈者实际使用的那一版分析。分析滞后一轮，所以 `status` 为 `stale` 时也照常显示。
- `leaning` 沿用现有 thinking 面板的显示规则，只放在技术细节里。
- `route_kind`、`guardrail`、`route_examples` 照旧。

**复核**：

- 新状态 `awaiting_final_review`，现有状态名，沿用。
- `progress.review = {"items": [{"item_id": "r1", "text": "……", "removed": false}], "confirmed": false}`
- 命令（走现有的回合接口，冒号前缀）：
  - `:review_remove <item_id>`：标记删除；
  - `:review_confirm`：确认，访谈结束，触发报告。
- 复核期间，用户发的普通文字当作纠正：写进对话记录，然后重新生成复核条目。
- 网页的 transcript 响应在 `runtime_status == "awaiting_final_review"` 时附带 `review` 字段（由 C 实现）。

**评审材料**：

- `progress.analysis` 保存最新一版完整分析，其中 `retrieved_passages = [{"passage_id", "title"}]` 是分析员工具检索到的理论条目。
- 复核里未删除的条目，作为"摘要（不作证据）"进入材料（由 B 实现）。

## A：核心

1. **探针意图工具**：`knowledge/tools.py` 新增只读工具，例如 `probe_intents(element=None, contrast=None, limit=5)`，返回 `item_id`、`element`、`contrast`、`expected_observations.markers` 和简短的"想测什么"，**不返回 `prompt_zh` 原文**。`knowledge/mcp_server.py` 注册该工具。补测试。
2. **`interview/analyst.py`**：
   - 提示词（中文；不对用户说话，只做判断）和 JSON schema（见 design）；
   - 复用书记员的 MCP 工具循环（`report/scribe/loop.py` 的做法），限制工具调用次数和超时；
   - `key_evidence.quote` 逐字校验，不合格的丢掉；
   - 失败返回 `None`。
3. **`interview/analyst_runner.py`**：照 `JudgeRunner` 的方式做后台提交和取最新结果，coordinator 关闭时清理。
4. **`interview/interviewer.py`**：
   - 提示词按 design 写，包含示范：求建议时绕回来、拒绝时换个切入点、意图翻成好答的问法；
   - schema 为 `{reply, used_intent, reply_kind}`；
   - 硬检查只有一条，即不含类型标签和内部编号（复用 `_labels_and_ids_are_safe`），违反时重写一次，再失败用兜底句；
   - 路由提示的用法按 design。
5. **`FreeInterviewCoordinator` 和单轮流程**（`interview/free_flow.py`）：
   - 流程顺序：护栏（复用 `guardrails.check`、`block_message`、`route_beside_judge`）→ 路由 → 访谈者 → 提交分析员；
   - finish 意图或"结束访谈"进入复核，生成复核条目需要一次调用；
   - `enough_to_type` 为真或达到轮数上限（常量，20）时，访谈者提议结束；
   - 危机暂停和 `:continue` 照旧；
   - trace 的 internals 按上面的约定写。
6. **接线**：`factory.py`、网页 run registry、命令行都走新协调器；`fake` adapter 配假实现。
7. **测试**（假模型）：
   - 意图传给访谈者；
   - 后台运行不阻塞；
   - 工具调用写进 trace；
   - 证据逐字校验；
   - 够判型后提议结束；
   - 复核删除、纠正、确认；
   - 类型标签拦截加重写；
   - 护栏拦截和危机暂停仍然有效；
   - 旧存档能读。
8. **小规模实测**：命令行跑一场，不超过 20 次调用，确认能跑通。

## B：评审材料（A 完成后）

- `context/build_interview.py`、`context/render.py`：
  - `render_panel` 加入复核摘要，标明"摘要（不作为证据）"；
  - 加入理论条目，只写标题和编号；
  - 不加入分析员的 `leaning`。
- 评审的证据校验不变：引文只能来自用户原话。
- 测试：摘要和理论条目出现、`leaning` 不出现、证据校验仍然拒绝来自摘要的引文。

## C：前端和网页接口（A 完成后）

- `web/runs.py`：transcript 在复核状态时附带 `review` 字段。
- `components/thinking.js`：
  - **感知**：不变；
  - **推理**：显示 `unresolved` 和 `learn`；`kind_of_experience` 和 `anchor_quote` 作为小字；`analyst.status` 为 `stale` 或 `failed` 时注明；
  - **行动**：`tool_calls` 列表、`reply_kind` 的中文名、调用次数；
  - **学习**：不变；
  - 技术细节里加 `leaning`，按现有显示规则控制。
- `pages/interview.js`：
  - 复核界面：条目列表，每条带"删掉"按钮，发 `:review_remove`；
  - 输入框提示改为"哪里不对就直接说"；
  - "确认，生成报告"按钮发 `:review_confirm`；
  - 所有字符串放在 `strings.js`。
- 测试：沿用源码钉住的写法。

## D：主会话

- 四类模拟用户的实测（R9），对照每轮分析员的意图和访谈者的实际问法。
- 浏览器里走一场完整流程，桌面和手机都看。
- 每一批审查后提交。规范更新：`conversation-first-interview.md` 写新流程，`theory-knowledge-mcp.md` 写新工具。

## 校验命令

```bash
python3 -m pytest -q -p no:cacheprovider
```

## 回滚

新流程都在新文件和新类里。出问题时，把 `factory.py` 和 registry 的接线改回旧协调器即可。
