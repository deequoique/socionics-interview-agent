# 英文化：语言底座、网页界面、报告卡

父任务 `12-01-english-locale`。设计依据见父任务的 `design.md`：D1 讲语言怎么随请求传、D2 讲文案放哪、D3 讲字段名不改、D5 讲前端，另有 D6 里类型英文名那一条。文件和行号清单见父任务的 `research/web-and-report-card.md`。

## 分块与顺序

**第一块：让语言随请求传下去**（阻塞其他子任务，单独提交）
- 新建 `socionics_agent/locale.py`，提供以下接口（细节见 D1）：
  - `LANGUAGES`；
  - 一个 ContextVar；
  - `language()`：先取 ContextVar，再取内部环境变量 `SOCIONICS_LANGUAGE`，最后用 `"en"`；
  - `use(lang)`；
  - `bound(fn)`；
  - `pick(table)`：缺 key 时报错。

  内部环境变量通过 `config.py` 的访问器读取，不写进 `.env.example`。如果 `test_config.py` 要求所有登记的变量都在 `.env.example` 里出现，就不往 `_VARIABLE_DEFAULTS` 里登记它，改在 `config.py` 里加一个单独的访问器，并写注释说明它是内部通道。
- `tests/conftest.py`：用 `os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")` 设兜底语言。
- 网页层：
  - 一个 FastAPI 依赖，读请求头 `X-Socionics-Language`，值不在 `LANGUAGES` 里时用 `en`，并对整个请求 `use()`。实现时先确认 FastAPI 同步端点的依赖和端点本身是否跑在同一个上下文里；如果不是，就在端点函数里显式 `use()`；
  - `run_registry` 往线程池提交 `_process_turn`、`_run_background_job` 时用 `bound()`；
  - 创建访谈时生成的开场白，也要在请求语言下生成。
- 报告：
  - 迁移 `web/migrations/0006_report_language.sql` 给 `reports` 加可为空的 `language TEXT` 列；
  - 确认生成报告、把报告加入队列时写入当前语言；
  - `report/runner.py` 的 `_generate` 读出这一列，为空时按 `zh`，用 `use()` 包住整个生成过程；重试和启动续跑都走这里。
- 测试：
  - 新建 `tests/test_locale.py`；
  - 网页测试：英文请求头下，一轮对话的处理线程和分析员线程里 `language()` 都是 `en`；中途换成中文请求头，下一轮是 `zh`；报告行记下了语言，续跑时用的也是它。

**第二块：英文界面**
- 前端：
  - `strings.js` 在加载时读 `localStorage['socionics.language']`（包在 try/catch 里，默认 `en`），据此导出 `STRINGS`，并设置 `<html lang>`；中文表留在原文件，英文表放在新文件 `strings.en.js`；
  - 页头和登录页加 EN / 中文 切换按钮：写入选择，把未发送的草稿存进 `sessionStorage`，然后重新加载，加载后恢复草稿；
  - `api.js` 给每个请求带上 `X-Socionics-Language`；
  - `app.js` 用 `STRINGS` 设置 `<title>` 和导航文字，`index.html` 里写死的中文去掉；
  - `thinking.js` 里写死的文字收进 `STRINGS`；
  - `history.js` 的日期 locale 跟着语言变（`en-GB` / `zh-CN`）；
  - `report.js`、`login.js`、`interview.js` 里的全角标点和按中文语序的拼接，改成从文案表取整句；英文表要处理单复数。
- 网页后端：`web/texts.py` 里的登录验证码邮件（主题和正文）、导入开场提示，按当前语言取；`senders.py` 跟着改。`message_zh` 不翻，前端不显示它。
- 报告卡：新建 `report/texts_en.py`，`builder.py` 按当前语言选用。类型英文名（JSON 和 `type_display.py`）改归 `12-01-en-theory-corpus`，本任务不碰。

## 需求

- R1 英文下所有页面（包括登录、同意页面）没有中文固定文案；中文下与改动前一致。
- R2 点切换按钮后界面立即切换；没发出去的草稿还在；在访谈中途切换，下一句 AI 回复用新语言。
- R3 中英两张文案表的键结构一致，英文表里不含中文字符，都由测试检查。
- R4 `resumeAfterSupport` 的英文是 `I'm feeling better now — continue the interview`（主会话定的，interview 子任务的 `replies_en.crisis` 引用同一句），在 `strings.en.js` 里加注释说明这一点。
- R5 `*_zh` 字段名不改（父任务 design D3）。

## 验收

- [ ] 第一块合入后，中文下全量测试数与基线相同。
- [ ] 新增测试覆盖：
  - 请求头决定语言，非法值退回 `en`；
  - 线程入口继承语言，中途切换后下一轮跟着变；
  - 报告记下语言，续跑时沿用；
  - 中英文案表键一致，英文表里没有中文；
  - 邮件和类型显示名按语言输出。
- [ ] 用 preview 起 `web`，在英文下截图：登录页、同意页、开始页、访谈页、历史页；再截一次切换到中文后的图。
- [ ] 现有中文测试的断言不改。
