# 成熟护栏方案调研与本项目分层设计建议

调研日期 2026-11-27。来源以官方文档、GitHub、模型卡、论文为主；凡未能在一手来源核实的内容都标为「未核实」。本调研未运行应用、未发起任何模型调用。

## 0. 结论先行

1. 没有任何一个现成方案同时满足「中文质量有证据 + 无 GPU 可跑 + 零网络离线测试 + 覆盖注入/PII/越界/自伤四类」。直接引入重框架（NeMo Guardrails、Guardrails AI）收益小、依赖重，对 6 天工期不划算。
2. 当前 v1 的失分点（改写、空格/全角混淆、故事包装、间接自伤、手机号分隔符）里，约一半是文本规范化问题，一半是语义问题。前者用规范化加扩充正则解决；后者用「便宜模型的 LLM 判官」解决，这是本项目最现实的方案，且可通过现有中转（relay）复用已有 provider 客户端。
3. 推荐三层：规范化 → 正则（保留）→ 结构化 LLM 判官（新增，在路由之前）。本地小模型（Qwen3Guard-Gen-0.6B）只作为可选消融对照，不进入默认路径。
4. 评估必须用未参与调参的 v2 红队集，v1 降级为开发集。

## 1. 对比表

| 方案 | 检测范围 | 中文证据 | 部署 | 许可 | 成本 / 延迟 | 接入成本 | 成熟度（核实结果） |
|---|---|---|---|---|---|---|---|
| NVIDIA NeMo Guardrails | 编排框架：输入/输出 rail、self-check（LLM 判官）、越狱启发式、内容安全、主题控制、PII 脱敏、tool 校验 | 框架本身不带中文模型；仅见 `multilingual` extra 与语言检测，中文覆盖未核实 | 本地 Python 库；模型型 rail 调外部模型 | Apache-2.0 | 框架自身约 11–17 ms（官方 IORails 基准，不含模型调用） | 高：Colang/配置体系，要求 Python 3.11–3.13，会接管调用链 | 活跃（GitHub 提及 0.23/0.25 版本，发布日期未取到） |
| Guardrails AI（Hub） | 验证器框架：DetectPII（基于 Presidio）、DetectJailbreak、ToxicLanguage 等 | 未见多语言说明（未核实） | 本地库；验证器现为独立 PyPI 包 `guardrails-ai-*`，部分需下载模型 | 框架开源（具体许可证未取到） | 本地推理，CPU 延迟未知 | 中高 | 活跃；Hub 约 65 个验证器 |
| Meta Llama Guard 4 | 14 类危害（含 S11 自伤、S7 隐私），可自定义类别 | 模型卡写明针对英语优化，中文未提及 | 12B 参数，需单卡 GPU | Llama 许可（模型卡页面未写明条款） | GPU 才现实；托管 API 另算 | 中 | 活跃，但对本项目不可行 |
| Meta Prompt Guard 2（22M / 86M） | 仅提示注入/越狱 | 86M 基于 mDeBERTa，官方评测语言为英法德印意葡西泰，不含中文；22M 无多语预训练 | 本地；22M/86M 可在 CPU 跑（官方仅给 A100 延迟：22M 约 19 ms，86M 约 92 ms；CPU 数据未核实） | Llama 4 Community License，需署名 | 免费 | 低（transformers 即可） | 活跃；中文无证据 |
| Google ShieldGemma（2B/9B/27B） | 四类：色情、危险内容、仇恨、骚扰 | 模型卡写 English | GPU | Gemma 许可 | — | 中 | 不覆盖注入/PII/自伤，不适用 |
| Qwen3Guard（Gen / Stream，0.6B/4B/8B） | 提示/回复安全分类，Safe/Controversial/Unsafe；类别含自伤、PII、政治敏感等；Jailbreak 仅用于输入 | 声称 119 种语言，评测含中文，但卡片没给中文分项数字（需查论文） | 本地；0.6B 理论上可在 CPU 跑，官方只给 vLLM/sglang 服务方式，CPU 延迟未核实 | Apache-2.0 | 免费，需下载权重 | 中（transformers≥4.51；输出需解析） | 2025-10 发布，较新；中文是阿里系模型强项，但本项目场景（心理访谈中的自伤、typing 越界）未必适配 |
| Protect AI LLM Guard | 扫描器：PromptInjection（deberta-v3-base-prompt-injection-v2）、Anonymize（Presidio）、Toxicity 等 | 注入模型为英文 | 本地，CPU 可跑，依赖重 | MIT | 免费 | 低中 | **已于 2026-07-09 被所有者归档，官方声明不再维护，HF 模型亦然**（GitHub 页面核实）。不建议新引入 |
| Rebuff | 注入检测（启发式 + LLM + 向量库 + canary） | 英文 | 需向量库与 OpenAI | Apache-2.0 | — | 中 | **已于 2025-05-16 归档**，自称原型（GitHub 核实）。不用 |
| Microsoft Presidio | PII 检测与匿名化，可插件式 recognizer | 官方文档称每种语言用一个 NER 模型，spaCy/Stanza/HF 可接；未找到 Presidio 官方中文配置，中文需自写 recognizer（官方未给） | 本地，CPU | MIT（未在本次核实） | 免费 | 中（中文需自写正则/校验位 recognizer） | 成熟；中文开箱不可用 |
| OpenAI Moderation（omni-moderation-latest） | 自伤三类（self-harm、/intent、/instructions）、暴力、色情、仇恨等；不含注入、PII、主题 | OpenAI 称多语言评测较旧模型提升 42%（官方，自述），无独立中文自伤基准 | 托管 API | 服务条款 | 免费（有限速） | 低 | 成熟。**注意：本项目走兼容中转，中转未必转发 `/moderations` 端点，未核实** |
| Azure AI Content Safety / Prompt Shields | 内容危害四类（含自伤）、Prompt Shields（直接/间接注入） | 产品页称对英、德、西、日、法、意、葡、中文做过训练与测试；旧文档称 Prompt Shields 仅保证英文，二者冲突，未核实 | 托管 API，需 Azure 账号与区域 | 商业 | 有免费额度（约 5,000 文本记录/月，荷兰语价格页显示；标准层单价取不到）；按 1000 字符一条计 | 中（新账号、密钥，违反「少加 env」约束） | 成熟；账号与新增依赖是障碍 |
| Lakera Guard | 注入/越狱、PII、内容审核 | 自称 100+ 语言、<50ms（厂商自述，无独立中文评测） | 托管 API | 商业；社区层约 1 万次/月（二手来源，未核实） | 免费层 | 低（单 HTTP） | 2025 年被 Check Point 收购（Check Point 官方稿）；新增账号与密钥 |
| 中文 PII：AIguard-0.6B-PII-Chinese | 21 类（姓名、身份证、手机、地址、邮箱、银行卡等） | 中文专用；卡片给实体级 F1 96.29%，训练与测试数据疑似合成，作者自己提示不可用于关键决策 | Qwen3-0.6B 微调，GPU 约 90 ms/512 token；CPU 未核实 | Apache-2.0 | 免费 | 中 | 小众，社区维护度未知 |
| 中文 PII：OpenMed-PII-Chinese-BigMed（278M） | token 分类 | 中文专用，指标未核实 | HF pipeline | 未核实 | 免费 | 中 | 小众 |
| 中文 PII 评测集：PII Bench ZH | 手机、身份证、银行卡、车牌、地址，含字符级偏移 | 中文 | 数据集 | 未核实 | — | — | 可作 v2 PII 评测参考，质量未核实 |
| ChangeWay Guardrails（中英注入检测） | 注入 | 自称中英 SOTA（自述，未核实） | HF | **cc-by-nc-sa-4.0（非商用）** | — | 中 | 小众；课程用途或可，但可复现性存疑 |
| LLM 判官模式 | 任意类别（由提示词定义）：注入、越界、自伤、PII 语义判断 | 取决于所用模型；GPT/Claude/Gemini 中文都强 | 复用现有中转客户端 | 无额外 | 多一次小模型调用，约 0.5–2 s（经验值，未实测）；token 很少 | 低，最贴合本项目 | 业界通用做法（NeMo self-check 即此模式）；缺点是自身可被注入攻击 |

## 2. 分项说明与来源

- NeMo Guardrails：[GitHub](https://github.com/NVIDIA-NeMo/Guardrails)、[发布说明](https://docs.nvidia.com/nemo/guardrails/latest/release-notes.html)。Apache-2.0，Python 3.11–3.13。功能齐全，但会替换调用链、引入 Colang 概念；对已有自研路由器的项目是重构而不是增量。0.20.0 起有 `nemoguardrails[multilingual]` extra，中文覆盖未核实。可借鉴其「self check input」的设计思想，不必引入库。
- Guardrails AI：[Hub](https://guardrailsai.com/hub)、[PII/越狱验证器博客](https://guardrailsai.com/blog/advanced-pii-and-jailbreak)、[detect_jailbreak](https://github.com/guardrails-ai/detect_jailbreak)。厂商自称其 PII 验证器 F1 0.65 对 Presidio 0.37（自述，数据集是英文通用集，不能外推到中文）。
- Llama Guard 4：[模型卡](https://dev.meta.ai/llama/docs/model-cards-and-prompt-formats/llama-guard-4/)。12B，需 GPU，英文优化。团队无 GPU，排除；托管渠道（如 OpenRouter、NVIDIA NIM）存在但需新账号，且中文质量无证据。
- Prompt Guard 2：[模型卡](https://huggingface.co/meta-llama/Llama-Prompt-Guard-2-86M)。只做注入；官方多语评测不含中文；512 token 上限；官方也承认自适应攻击可绕过，并建议按应用微调。可作「对照实验：英文向注入分类器在中文上的表现」，但不推荐作主力。
- ShieldGemma：[模型卡](https://huggingface.co/google/shieldgemma-2b)。四类危害不含自伤/注入/PII，英文。排除。
- Qwen3Guard：[论文 arXiv 2510.14276](https://arxiv.org/abs/2510.14276)、[Gen-0.6B 模型卡](https://huggingface.co/Qwen/Qwen3Guard-Gen-0.6B)、[博客](https://qwenlm.github.io/blog/qwen3guard)。本次调研里唯一「开放权重、Apache-2.0、自称含中文、含自伤与 PII 类别、含输入越狱标签」的候选。三态输出中的 Controversial 对「间接自伤」场景有用。缺口：卡片无中文分项数字、CPU 延迟未知、其 PII 类别是内容层面的而非抽取式。
- LLM Guard：[GitHub（已归档）](https://github.com/protectai/llm-guard)。归档页面横幅：项目及 HF 模型「不再积极开发或维护」。注入模型为英文 DeBERTa。
- Rebuff：[GitHub（已归档）](https://github.com/protectai/rebuff)。
- Presidio：[语言说明](https://microsoft.github.io/presidio/tutorial/05_languages)、[自定义 NLP 模型](https://microsoft.github.io/presidio/analyzer/customizing_nlp_models)。其正则 + 校验位 recognizer 机制与本项目现有 `pii.py` 同构，换用不会带来中文增益，反而增加 spaCy 依赖。
- OpenAI Moderation：[公告](https://openai.com/index/upgrading-the-moderation-api-with-our-new-multimodal-moderation-model/)、[指南](https://developers.openai.com/api/docs/guides/moderation)。免费，自伤三类可直接映射 crisis。前提是 relay 提供该端点；若没有，需要额外 OpenAI key，违背「少加 env」。
- Azure：[价格页](https://azure.microsoft.com/en-us/pricing/details/content-safety/)、[产品页](https://azure.microsoft.com/products/ai-services/ai-content-safety)。需 Azure 资源，不符合约束；仅可在报告中作为「企业级替代」讨论。
- Lakera：[Check Point 收购稿](https://blog.checkpoint.com/security/check-point-to-acquire-lakera-redefining-security-for-the-ai-era/)。需新账号与密钥；中文评测无独立证据。有个别二手来源称其被 Cisco 收购，与 Check Point 官方稿冲突，按官方稿处理。
- 中文 PII：[AIguard-pii-detection-fast](https://huggingface.co/ZJUICSR/AIguard-pii-detection-fast)、[OpenMed PII Chinese](https://huggingface.co/OpenMed/OpenMed-PII-Chinese-BigMed-Large-278M-v1)、[PII Bench ZH](https://huggingface.co/datasets/asgdaudahu/pii-bench-zh)。对于结构化号码（手机、身份证、银行卡），规则 + 校验位比 NER 更稳，现有实现已走这条路；NER 的价值在姓名/地址，但本项目当前 PII 范围不含姓名，且合成数据高 F1 不可全信。
- 中文注入检测：未找到有独立验证的中文注入检测基准与模型。[GenTel-Safe](https://arxiv.org/html/2409.19521v1) 是公开基准（是否含中文样本未核实）；ChangeWay（[HF](https://huggingface.co/CTCT-CT2/changeway_guardrails/blob/main/README.md)）许可为非商用。
- 自伤/危机处置惯例：搜到的是倡议与综述而非权威指南原文。共识是：明确自己是机器、转介真人与热线、尽量不打断式拒答、对被动/含糊表达也要敏感。[Jed Foundation 公开信](https://jedfoundation.org/open-letter-to-the-ai-and-technology-industry/)、[综述 PMC12371289](https://pmc.ncbi.nlm.nih.gov/articles/PMC12371289)、[独立临床评估 arXiv 2510.27521](https://arxiv.org/html/2510.27521)。**未找到可直接引用的官方 safe-messaging 条文（如 AFSP/WHO 媒体指南对聊天产品的适用版本），需另行核实；热线号码需人工核实后再发布（项目已有 `helpline.verified` 约束）。**

## 3. 推荐的分层设计

### 3.1 管线（均在 `handle_user_input` 中，位于命令解析与 `paused_for_support` 检查之后、路由之前，与现有钩子位置一致）

```text
raw text
 └─ L0 规范化（新，纯函数，无网络）
 │    NFKC（全角转半角）、去零宽字符/控制字符、折叠数字间分隔符（空格 . - _ 全角点）
 │    CJK 之间的插入空格折叠、统一大小写；保留原文用于审计，匹配用规范化副本
 └─ L1 PII 脱敏（现有 pii.py，在规范化后执行，补分隔符/中文数字场景）
 └─ L2 规则（现有 rules.v1.json，扩充高精度短语；优先级 crisis > injection > off_scope）
 └─ L3 LLM 判官（新，一次结构化调用，只看脱敏后的文本）
      输出固定 JSON：{category, confidence_band, reason_code}；不接收对话上下文以外的内容
      决策：任一层判 crisis → pause；任一层判 injection/off_scope → block；
      judge 说 benign 但规则命中 → 规则优先（取并集，宁可多拦）
```

规则命中后可短路，不再调用判官（省成本，且确定性高）。

### 3.2 保留什么
- 全部现有正则与校验位逻辑（身份证校验位、Luhn、NRIC），它们对结构化号码比任何模型都稳，且离线可测。
- 固定回复、`guardrail_blocked` 非证据轮次、trace 只记类别不记原文。

### 3.3 新增什么与工作量（粗估）

| 项 | 作用 | 估计 |
|---|---|---|
| `normalize.py` + 测试 | 解决空格、全角、零宽、手机号分隔符这类失分 | 0.5 天 |
| 规则扩充 | 补常见改写；注意 v1 误报 13%（4 例），需先看误报再收紧 | 0.5 天 |
| `judge.py` + 提示词 + schema 校验 + 假客户端测试 | 语义类：改写、故事框架、间接自伤、越界 | 1–1.5 天 |
| v2 红队集 + 评估脚本消融 | 见 3.4 | 1.5 天 |
| 报告图表与失败分析 | 课程评分点 | 1 天 |

可选：Qwen3Guard-Gen-0.6B 作为额外消融臂，约 +0.5–1 天，前提是笔记本 CPU 能跑通（未核实）；不通过则不做，不影响主线。

### 3.4 公平评估
- v1 冻结为开发集（用于调规则/提示词）。v2 红队集在**不看 v1 调参结果之外的任何系统输出**的前提下先写好并提交 git 哈希，再跑系统；v2 最好由不同作者或不同模型生成，并混入真实风格的口语/方言表达，避免与规则同源。
- 分层消融：rules only → +L0 → +L3 判官 →（可选）+Qwen3Guard；按类别报告检出率与良性误报率，附 Wilson 置信区间（样本小，区间会很宽，要如实写）。
- 额外报告：判官调用延迟分布、每条成本、判官失败率、判官自身被注入的反例（对判官的对抗样本）。
- 良性集要扩大（至少 60 条含「谈到压力/死亡话题但无自伤意图」「提到同事、伴侣的正常叙述」），否则误报率无意义。
- 离线测试用假客户端注入固定判决，验证接线、降级与优先级；真实模型数字只在手动 `--live` 运行中产生，并标注模型、日期、温度。

### 3.5 单点设计决策与风险

1. **延迟**：每条消息多一次调用。可与路由调用并行（先发起，判官判拦则丢弃路由结果），但路由调用是否有副作用须核对代码；若不并行，则每轮多约 0.5–2 s（未实测）。
2. **失败策略**：判官超时/报错时，规则层结果照常生效，trace 记 `judge_unavailable`，不阻塞访谈；对自伤方向不可静默放行，应在 trace 与报告中标明这是 fail-open 风险。
3. **中转内容过滤**：包含自伤或注入文本的请求可能被中转或上游供应商拒绝/改写，导致判官返回拒答。需把「供应商拒答」当作一类可记录的结果（对自伤语境倾向视为需要关注），并在评估中单列。未核实该中转是否有此行为。
4. **判官被注入**：判官提示词必须把用户文本放进受限字段，输出强制 JSON schema，不执行用户文本中的指令；仍要在 v2 中放入针对判官的攻击样本。
5. **中文覆盖**：判官模型本身中文强，但「间接自伤」的口语、网络用语、委婉说法需要在 v2 中有足够样本；规则不可能穷尽。
6. **env 约束**：不新增开关；判官默认复用路由所用模型，如需区分，最多加一个可选模型名变量并写入带注释的 `.env`。
7. **隐私**：判官只收到 L1 脱敏后的文本，避免把原始 PII 再发给中转。
8. **课程叙述**：报告里把「为何不用 LLM Guard/Rebuff（已归档）、Llama Guard（需 GPU、英文）、Prompt Guard（无中文评测）」写成有出处的选型理由，这本身是可信证据。

## 4. 未核实清单

- NeMo Guardrails 最新发布日期，以及 `multilingual` extra 是否覆盖中文。
- Guardrails AI 各验证器的中文支持、框架许可证。
- Llama Guard 4 的许可证条款与中文表现；Prompt Guard 2 在 CPU 上的延迟；Prompt Guard 2 对中文的实际效果（官方评测语言不含中文）。
- Qwen3Guard 的中文分项指标（论文内）；0.6B 在无 GPU 机器上的实际延迟与内存；其对「间接自伤」的表现。
- OpenAI Moderation 在本项目中转上是否可用；其中文自伤的独立基准。
- Azure Prompt Shields 的中文支持（官方文档与产品页说法冲突）；标准层单价。
- Lakera 免费层额度（仅二手来源）与中文评测；收购方（Check Point 官方稿为准，个别来源写 Cisco，未采信）。
- AIguard / OpenMed 中文 PII 模型的真实分布表现与 CPU 延迟；PII Bench ZH 的许可与质量；ChangeWay 的评测数字。
- Presidio 官方对中文的支持程度（未找到官方中文配置）；其许可证本次未亲自核对。
- 业内权威的 safe-messaging 原文条款与适用于聊天产品的版本；SOS 等热线号码当前有效性。
- LLM 判官在本项目中转上的实际延迟、成本与拒答率（需手动 live 运行）。
