# 执行计划：演示链路英文化

时间线：12-01 规划和第一块；12-02 三个子任务并行完成，并做集成验收；12-03 录视频。

## 分派方式

- 实现交给 Sonnet 子代理（`trellis-implement`），主会话负责审 diff、重跑测试、决定是否提交。每个子任务按下面的分块分派，每块都可以单独审。
- 并行的前提是文件不重叠。三个并行子任务各自的文件归属如下，有交叉的地方写明由谁改：

| 文件 / 目录 | 归属 |
|---|---|
| `config.py`、`locale.py`、`tests/conftest.py`、`web/**`（含 `migrations/0006`）、`report/runner.py`、`report/texts_*.py`、`report/builder.py` | web |
| `interview/**`、`guardrails/**`、`prompt_roles.py`、`data/guardrails/**`、`data/fewshot/**` | interview |
| `knowledge/**`、`docs/theory/en/**`、`data/question-banks/probes.v0.1.markers.en.json`、`report/type_display.py`、`data/rules/type-display.v0.1.json` | theory |
| `context/**`、`report/panel/**`、`report/scribe/**` | report |

- 跨子任务的约定，派发前已由主会话定死：
  - 危机回复里提到的按钮，英文文案是 `I'm feeling better now — continue the interview`。web 写进 `strings.en.js` 的 `resumeAfterSupport`，interview 写进 `replies_en.crisis`，interview 加一个测试交叉检查两边一致。
  - 类型英文名（JSON 字段和 `type_display.py`）归 theory；报告卡读的是报告 JSON 里已有的字段，web 不用碰它们。

## 步骤

1. **web 第一块：让语言随请求传下去**（单独提交，阻塞后续所有步骤；设计见 design D1）
   - 新建 `socionics_agent/locale.py`，提供 ContextVar、`language()`、`use()`、`bound()`、`pick()`，兜底读内部环境变量；`tests/conftest.py` 把兜底语言设为 `zh`；
   - 网页层：一个依赖读请求头 `X-Socionics-Language`，非法值退回 `en`，并对整个请求生效；`run_registry` 提交对话线程和后台任务时用 `bound()`；
   - 报告：迁移 `0006` 给 `reports` 加可为空的 `language` 列；确认生成报告时写入；`report/runner.py` 的 `_generate` 读这一列，为空当作 `zh`，用它包住整个生成过程；
   - 新增 `tests/test_locale.py`：兜底顺序、`use` 嵌套、`bound` 跨线程、`pick` 缺 key 时报错。再加网页测试：带英文请求头的一轮对话，在对话线程和分析员线程里读到的都是 `en`；报告行记下了语言，重启续跑时用的也是它；
   - 跑全量测试，必须和改动前一样全部通过。
2. **三个子任务并行**：web 第二块（前端和报告卡）、interview、theory、report。每个子任务的分块和验证见各自的 `prd.md`。
3. **每块审完就提交**（已有长期授权：审过的块直接提交，push 另外问）。提交前跑全量测试。
4. **集成验收**（父任务）：
   - 全量测试，`zh` 下通过；
   - 用假适配器跑完整条 `en` 链路，扫描接口返回里有没有中文；
   - 用 preview 起 `web`，浏览器里在 `en` 下走一遍，并截图；
   - 征得负责人同意后，用真实模型在 `en` 下跑一次对话和报告。
5. **收尾**：更新 spec（`theory-knowledge-mcp.md`、`web-service.md`、`conversation-first-interview.md`、`review-panel.md` 里补"语言"一节），记日志，提醒 `11-27-submission-package` 和视频脚本改用英文。

## 验证命令

```bash
python3 -m pytest -q -p no:cacheprovider
```

```bash
SOCIONICS_LANGUAGE=en python3 -m pytest -q -p no:cacheprovider tests/test_locale*.py tests/test_en_*.py
```

扫描中文（英文文案表、英文提示词、英文理论文档）：

```bash
grep -nP '[\x{4e00}-\x{9fff}]' socionics_agent/web/static/strings.en.js docs/theory/en/*.md data/question-banks/probes.v0.1.markers.en.json
```

## 审核关卡

- 第一块合入前：确认 `zh` 下全量测试数和改动前相同（基线：1621 passed, 1 skipped，以开工时实测为准）。
- 每个子任务合入前：中文测试零改动，或者只把被导入的常量名改成别名，而且要在提交说明里说明。
- 集成前：抽查英文提示词的质量（主会话通读访谈员、分析员、评审团提示词的英文版）。

## 回滚点

- 每个子任务一个或几个提交，可以单独回退。
- 运行时回滚：`.env` 设 `SOCIONICS_LANGUAGE=zh`。
