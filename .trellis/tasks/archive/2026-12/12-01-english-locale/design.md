# 设计：演示链路英文化

依据 `research/` 下三份盘点：`web-and-report-card.md`、`interview-and-guardrails.md`、`panel-scribe-theory.md`（文件、行号和测试清单都在里面）。

## D1 语言从哪来：随请求走，用 ContextVar 传到深处

负责人要求在网页上热切换，并且聊到一半切换时下一句就换语言，所以语言是**每个请求**的属性，不是进程设置。

- **新模块 `socionics_agent/locale.py`**，不依赖其他业务模块：
  - `LANGUAGES = ("en", "zh")`；
  - 一个 `ContextVar` 保存当前语言；
  - `language()`：取 ContextVar。没设过时退回环境变量 `SOCIONICS_LANGUAGE`，再退回 `"en"`。这个环境变量只是内部通道，给 MCP 子进程和测试用，不写进 `.env.example`；需要的话由 `config.py` 提供访问器，保持"只有 config.py 读环境变量"的约定；
  - `use(lang)`：上下文管理器，在一段代码里把语言设成 `lang`；
  - `bound(fn)`：先记下调用这一刻的语言，返回一个包装函数，在别的线程里运行时先进入 `use(那个语言)`。用于线程池提交；
  - `pick(table)`：从 `{"zh": …, "en": …}` 里取当前语言，缺 key 时报错。
- **为什么用 ContextVar，不逐层传参**：要用到语言的地方有几十个函数，包括提示词、短文案、长度限制、护栏回复、PII 占位符、文档标签、语料库。逐层加 `language` 参数，三个并行子任务都要改函数签名，互相冲突。用 ContextVar，各子任务只管在自己的模块里调 `language()` / `pick()`，语言怎么传进来由 web 第一块和 report 子任务在入口处统一负责。
- **入口在哪里设语言**：

| 入口 | 谁设、怎么设 |
|---|---|
| 网页接口 | FastAPI 依赖读请求头 `X-Socionics-Language`，非法或缺省时用 `en`，并对整个请求 `use()` |
| `run_registry` 的对话线程池（`_process_turn`、`_run_background_job`） | 提交时用 `bound()`，取的是发起这一轮的请求的语言 |
| 分析员后台线程（`analyst_runner.py:34`） | 已经用 `copy_context().run` 复制上下文，会继承这一轮的语言，不用改，只加测试确认 |
| 报告线程（`report/runner.py`） | `reports.language` 列（迁移 `0006`，可为空）。确认生成报告时写入请求的语言；`_generate` 读出来后用 `use()` 包住整个生成过程；为空表示旧报告，按 `zh` 处理。重试和重启续跑都读这一列 |
| 评审团并发（`panel/protocol.py:258` 线程池、`panel/client.py:193` 线程） | 用 `bound()` 提交。不能把同一个 `Context` 交给多个线程同时 `run`，那样会报错 |
| MCP 子进程（书记员和分析员都通过 `scribe/loop.py:69` 的 `_server_params` 启动） | `StdioServerParameters` 显式传 `env`，内容是 SDK 默认环境加上 `SOCIONICS_LANGUAGE=<当前语言>`。MCP SDK 默认只带少量安全变量进子进程，所以不能指望它自己继承。子进程是每次调用时新起的，所以每次都能拿到当时的语言 |

- **在调用时取语言，不在导入时取**：所有提示词和文案都在函数里取，例如 `system_prompt()`，不在模块顶层写 `PROMPT = TABLE[language()]`。
- **中途切换**：每一轮用那一轮请求的语言。之前的记录、分析员已经写下的备注都不改。访谈员看到的是中文历史加英文指令，下一句会说英文。
- **测试**：
  - `tests/conftest.py` 用 `os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")` 把测试的兜底语言设成中文，现有测试不用改；
  - 英文测试用 `locale.use("en")`，或者在请求里带英文请求头；
  - 关键检查：测试进程默认中文，用英文请求头走完整条网页链路，再扫描返回里有没有中文。任何一个线程入口漏设语言，都会退回中文而被抓到。

## D2 文案放在哪

沿用"文案单独成文件"的现有做法，按层就近放：

| 层 | 中文（保持不动） | 英文 |
|---|---|---|
| 前端 | `web/static/strings.js` 里的表 | 新建 `web/static/strings.en.js`；`strings.js` 按 `document.documentElement.lang` 导出 `STRINGS`，7 个引用处不改 |
| 网页后端 | `web/texts.py` | 同一文件里只把会被用户看到的几条（邮件主题和正文、导入开场提示）改成按语言取；`message_zh` 前端不显示，不翻 |
| 报告卡 | `report/texts_zh.py` | 新建 `report/texts_en.py`，`builder.py` 按语言选 |
| 访谈短文案 | 各模块常量 | 新建 `interview/texts.py`，放约 30 条 `{"zh","en"}` 短文案和长度限制表 |
| 长提示词 | 各模块常量 | 访谈员、分析员、复核、护栏判官、评审团、书记员的长提示词，挪到同目录的 `*_prompts.py`，每个文件含 `ZH` / `EN` 两份；原模块提供 `system_prompt()` |
| 护栏回复 | `data/guardrails/rules.v2.json` | 同文件加 `replies_en` / `helpline_en`，19 条规则本身中英共用 |
| 理论库 | `docs/theory/*.md`、`type-display` JSON、探针 | 见 D6 |

原模块里被测试按名字导入的常量（如 `SYSTEM_PROMPT`、`FALLBACK_REPLY`）保留为中文版的别名，现有测试不用改。新代码一律走函数。

## D3 `*_zh` 字段名不改

`claim_zh`、`discussion_summary_zh`、`caveats_zh`、`name_zh`、`notes_zh`、`rationale_zh`、`message_zh` 是 JSON 契约，检查点、报告存档、前端和测试都依赖它们。英文模式下这些字段装的是英文。在这些字段所在的 schema 模块里加一行注释："`_zh` 是历史命名，内容跟随 SOCIONICS_LANGUAGE"。

风险：模型看到 `claim_zh` 这样的字段名，可能写出中文。处理办法：英文 schema 的字段描述写明 "in English"，并由集成验收的真实运行来确认。如果真漏出中文，再把面向模型的字段名在英文下映射成中性名，这一步留作后备，现在不做。

## D4 长度限制按语言分表

现在的上限按中文字数设定，用 `len()` 计数。英文表达同样意思需要约 2.5 倍字符数，所以每个限制改为 `{"zh": 原值, "en": 新值}`，提示词里写的数字也跟着换。初定值如下，实现时可微调：

| 限制 | 位置 | zh | en |
|---|---|---|---|
| 选项字数 | `interviewer.MAX_OPTION_CHARS` | 12 | 32 |
| 复核条目 | `review.MAX_ITEM_CHARS` | 80 | 200 |
| 短回复判定 | `free_flow.SHORT_REPLY_CHARS` | 8 | 3 words |
| 分析员各字段 | `analyst` 20/40/80/200 | 原值 | ×2.5 |
| 判官理由 | `guardrails/judge._RATIONALE_MAX` | 80 | 240 |
| 引文每段 | 评审团 200（`normalize.py:59` 超长静默丢弃） | 200 | 500 |
| 截断修复的 claim | `panel/client` 40 | 40 | 120 |
| 书记员纪要 | `scribe/schema.MAX_SUMMARY_CHARS` | 300 | 800 |

几处中文专用的切分逻辑也要处理：
- `review._first_clause` 只按 `。！？!?` 切，要加上英文句号；
- 前端 `interview.js:634` 关怀卡按 `；。` 切；
- 报告卡里的全角标点和拼接顺序。

## D5 前端

- **语言在浏览器里决定**：
  - `strings.js` 在模块加载时读 `localStorage` 里的 `socionics.language`，读写都包在 try/catch 里，取不到就用 `en`；
  - 据此导出 `STRINGS`，并设置 `document.documentElement.lang`；
  - 中文表留在 `strings.js` 里（有测试按文本读这个文件），英文表放在新文件 `strings.en.js`；
  - 7 个引用 `STRINGS` 的地方都不用改。
- **切换按钮**：
  - 页头和登录页都放一个 EN / 中文 切换；
  - 点击后先写 `localStorage`，再把输入框里没发出去的草稿存进 `sessionStorage`，然后重新加载页面；
  - 访谈记录都在服务端，重新加载后会原样恢复，草稿从 `sessionStorage` 取回。
  - 不在页面上直接替换文字，因为 `STRINGS` 是 7 个模块静态导入的单例，各页面又有轮询状态，原地重渲染容易出错。重新加载在体感上也是立刻切换。
- **请求带语言**：`api.js` 给每个请求加 `X-Socionics-Language` 请求头。
- **首页**：`index.html` 仍是静态文件。`<html lang>`、`<title>` 和导航文字由 `app.js` 用 `STRINGS` 设置，服务端不用改写 HTML。
- 新建 `strings.en.js`，键结构和中文表完全一致，由测试检查。英文表里要处理单复数，比如 `1 turn` / `2 turns`、"Two of three judges agree"。凡是靠拼接组句的地方（`login.js:114,171`，以及 `panelShareSentence` 这类模板），英文表里改成整句模板，不按中文语序拼。
- `thinking.js` 里写死的约 25 行收进 `STRINGS`。
- `history.js:23` 的日期 locale 按语言取：`en` 用 `en-GB`，`zh` 用 `zh-CN`。
- 护栏危机回复里提到的按钮名，必须和 `strings.en.js` 里那个按钮的文案一致，由测试交叉检查。

## D6 理论库

- 规则 JSON 已经是英文，不用动。`type-display-reference.md` 也已经是英文，两种语言共用。
- 新建 `docs/theory/en/information-theory-reference.md` 和 `quadra-language-reference.md`，标题层级和顺序与中文版逐一对应。
- `type-display.v0.1.json` 加 `name_en` / `one_line_en`，`report/type_display.py` 按语言取。报告卡、书记员输入和语料库都经过这个加载器。
- 探针标记（906 条，约 2 万字）放进独立文件 `data/question-banks/probes.v0.1.markers.en.json`，按 `item_id` 和标记的位置对齐。不改那份已审阅的大文件，`load_probe_bank` 也不动。`probe_intents` 和 `probe:` 段落在英文下读这份。
- **段落编号**：
  - `rules:*`、`type:*`、`probe:*` 两种语言下相同；
  - 文档段落的编号带着标题文字，中文编号必须逐字不变（存档报告里引用了它们）；英文按英文标题生成，序号前缀 `NN-` 和中文对齐。所以 PRD R5 改为"序号对齐，英文编号不含中文"；
  - `tools.py:52` 里写死的 `02-信息元素`，改成按序号或按语言查。
- `ELEMENT_DOC_HEADING` 和 `POSITION_NAMES_ZH` 按语言分表，英文位置名用 leading / creative / role / vulnerable / suggestive / mobilizing / ignoring / demonstrative。
- `get_corpus`、`_index`、`_by_id` 的缓存以语言为键。`ALLOWED_SOURCES` 加入英文文档路径。
- BM25 对英文不用改：ASCII 词转小写后整体作为一个词，没有词干化。
- 翻译工作由实现子代理完成，不调用产品自己的模型 API。

## D7 访谈与护栏

- 访谈员、分析员、复核、护栏判官四份长提示词出英文版。分析员和访谈员的提示词里没有"用什么语言回答"这句，输出语言跟着提示词语言走，所以必须整份翻译。
- `prompt_roles.DATA_NOTICE_ZH` 按语言分表。它会被追加到访谈员、复核和路由的系统消息里。
- PII 占位符按语言分表（英文用 `[phone]` 之类）。转写、模型输入、判官提示词三处用到它们，必须一起切换。
- 路由的少样本库里 110 条有 102 条是中文用户输入，英文输入时选出来的例子几乎是随机的。所以补约 20 条英文示例到 `data/fewshot/`，原有中文行不动。
- `conversation.py` 的离线指令识别补齐英文缺口。离线复核也是在线复核失败时的兜底，所以它的切句同样要支持英文。

## D8 评审团与书记员

- `context/render.py` 里的文档标签（`提问（不是证据）`、`回答`、`（选择）`、`问:` / `答:`、`[第N轮 | 用户发言]`、开头的来源行）和 `context/labels.py` 的 `MASK_TOKEN`，与 `report/panel/protocol.py` 提示词里对这些标签的描述，放进同一张按语言分的表，保证两边一起切换。
- 逐字引文校验本身与语言无关：匹配时忽略空白和标点，区分大小写。实现时确认一下 `_normalize_with_index_map` 是否把弯引号和撇号当标点处理。
- 书记员提示词里的"简短中文"、工具反馈、校验报错，以及 `scribe/fake.py` 的假输出，都出英文版。

## 不改的东西

判型逻辑、评审团协议和投票、报告结构、`*_zh` 字段名、旧流程（24 题事实门控、LangGraph、CLI trace）、评估脚本。数据库只给 `reports` 加一个可为空的 `language` 列。

CLI 没有请求头，所以它走 D1 里的兜底：没设环境变量时是 `en`。CLI 已经是历史代码，不另做处理。

## 回滚

所有中文路径保持原样，用户在页面上切回中文，就是改动前的行为。每个子任务单独提交，出问题时可以只回退那一个提交。`0006` 迁移只加一个可为空的列，回退代码不需要回退数据库。
