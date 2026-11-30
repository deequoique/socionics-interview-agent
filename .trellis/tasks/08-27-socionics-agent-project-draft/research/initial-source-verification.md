# Research: Socionics 数据源初步核查

- **Query**: 当前有哪些可用于 Socionics 测试 Agent 的公开数据、数据型资源或潜在语料？
- **Scope**: external
- **Date**: 2026-08-28

## 结论摘要

截至本轮核查，公开互联网中可以找到大量 Socionics 理论文本、类型描述、问卷题目、汇总统计和公开访谈，但尚未确认存在一套同时满足以下条件、可直接下载使用的数据集：

1. 包含真人逐样本原始回答或完整访谈；
2. 包含可追溯的 Socionics 标签及标注方法；
3. 标签学派/模型明确；
4. 许可允许训练或独立评测；
5. 能够避免把模型训练语料中的公开名人资料当作独立测试集。

因此，现阶段不能先假设有条件评测“16 型 Top-1/Top-3”。可行的首轮实验形式必须等数据源盘点、许可核验和样本检查后再决定。

## 已核查来源

| 来源 | 实际内容 | 标签/方法 | 访问与许可 | 初步用途判断 |
|---|---|---|---|---|
| [Kaggle: Socionics-gulenko-profile](https://www.kaggle.com/datasets/chakrabhuanavdeva/socionics-gulenko-profile) | 两个 JSON 文件，页面显示总版本约 2.09 MB；其中一个文件收录 16 型的 Gulenko 类型描述，来源指向 Wikisocion，另一个为 instruction dataset | 每条内容按类型代码组织，但不是对真人样本的专家标注 | Kaggle 页面由上传者标为 Apache 2.0；上游 Wikisocion/Gulenko 内容的再许可链仍需单独核验 | 可作理论/RAG 或提示词实验材料；**不能**证明 Agent 能辨型真人，也不应直接视为可信训练标签 |
| [Kaggle 数据集搜索：socionics](https://www.kaggle.com/datasets?search=socionics) | 2026-08-28 页面返回 6 项；只有上述 Gulenko profile 明确为 Socionics，其余主要是 MBTI 或通用人格数据 | 混杂 | 各数据集许可不同 | 说明关键词搜索会大量召回 MBTI；必须人工审计，不可把 16 类型数据自动当作 Socionics |
| [Hugging Face Datasets 搜索：socionics](https://huggingface.co/datasets?search=socionics) | 页面在核查时显示 0 个结果 | 无 | 无 | 当前未发现 Hugging Face 上以 Socionics 命名的可下载数据集 |
| [GitHub repository search：socionics dataset](https://github.com/search?q=socionics+dataset&type=repositories) | 页面在核查时显示 0 个仓库结果 | 无 | 无 | 不能据此断言 GitHub 完全没有零散文件，但未发现明确的数据集仓库 |
| [Terra Socionika 类型统计](https://terra-socionika.ru/statistics.html) | 2006–2017 年线下辨型的 5,000 多人汇总统计；公布类型、性别、四象限等分布，并说明样本偏向莫斯科年轻、高学历、中层/办公室人群 | 页面称采用该中心的“integral typing”方法；没有逐样本记录、访谈或多标注者一致度 | 页面底部写明转载信息须经作者许可；未见原始数据下载 | 可研究类别不平衡、样本偏差和先验分布；不能直接训练或逐样本评测 Agent |
| [World Socionics Society diagnostic interview](https://worldsocionics.org/home/services/socionics-type-diagnostic/) | 网站嵌入/链接公开 diagnostic interview，并说明多数访谈实际为私密；公开仅限受访者愿意公开者 | 一小时诊断访谈 + 一小时 follow-up；网站称只有 typist 与受访者都同意结果才算确认 | 视频公开观看不等于允许批量转录、训练或再发布；需逐项核验 YouTube 许可及受访者同意范围 | 是当前最接近“真人原始回答 + 最终标签”的候选来源；在取得授权前仅可用于人工方法研究或少量内部可行性核查 |
| [Talanov questionnaire statistics archive](https://socionavigator.com/Talanov/statistics_en) | 英文页面提供与 Socionics dichotomies 相关的人格特征统计图 | 页面称来自 V. L. Talanov 问卷统计，但未提供原始答卷、样本表、完整方法和可下载数据 | 图表可公开浏览；原始数据和再利用许可未见 | 可帮助理解问卷构念与候选特征；目前不能作为逐样本训练/评测集 |
| [Sociotype.xyz — State of Sociotype 2025](https://sociotype.xyz/2025) | 声称题目公开，初始题库主要源自 Talanov 问卷，后续经过筛选、补充和自动组合；网站提供连续画像及统计说明 | 自有量化/相关性方法，不基于单一经典模型；页面含大量效度主张，但本轮未发现独立论文、原始答卷导出或逐样本标签下载 | 无需注册可做测试；公开题目不自动等于可复制、训练或再发布 | 可作为题库/测量设计参考和潜在合作方；没有原始数据前不能作为 Agent 评测集 |
| [Sociotype.xyz personalities](https://sociotype.xyz/personalities) | 公开人物的类型与连续特征档案 | 页面未在本轮核查中清楚显示每个人的标注者、证据协议或独立仲裁 | 可浏览；批量使用许可未核验 | 可能适合案例研究；不适合作为无泄漏基准，因为公共人物资料很可能已进入基础模型训练语料 |
| [arXiv: Toward AI Systems That Understand Self and Others](https://arxiv.org/abs/2605.29930) | 2026 年理论框架论文，讨论认知多样性、推断目标和 Socionics 等认知类型学 | 论文明确是理论/形式化框架，未来才需经验对象和实验 | CC BY-NC-ND 4.0（以 arXiv 页面为准） | 理论/研究问题参考；不是数据集 |

## 数据资产分层

### A. 可直接用于真人辨型评测

本轮尚未确认。

### B. 可能通过授权转化为评测集

- WSS 等专业 typist 的公开/私有诊断访谈及 follow-up；
- Terra Socionika 等中心保存的逐样本历史记录；
- Talanov/Sociotype.xyz 等问卷平台的匿名原始答卷、复测和他评记录。

这类资源的价值最高，但必须与权利方合作，确认受访者同意、匿名化、学派协议、标签形成过程和数据使用范围。

### C. 可用于方法开发但不能充当 ground truth

- 公共问卷题目；
- 类型描述、Model A/Model G 理论资料；
- 按类型生成的 instruction dataset；
- 只有最终标签、没有原始访谈和标签证据的公开人物库。

### D. 只能用于背景研究或分布估计

- 汇总统计图；
- 理论论文；
- 没有许可或无法追溯来源的社区帖子与二次翻译。

## 对清洗方案的直接影响

在选定来源前，统一数据表至少需要保留：

- `source_id`、原始 URL、获取日期和许可状态；
- 语言、模态、访谈/问卷协议；
- Socionics 学派、模型版本和类型命名映射；
- `label_source`（自我、问卷、单一专家、多专家、专家+受访者共识）；
- 原始回答、问题边界、最终类型、竞争类型、证据片段；
- 是否可能已出现在基础模型公开训练语料中；
- 允许的用途：理论/RAG、方法开发、训练、内部评测、公开基准。

## Caveats / Not Found

- 未确认可合法批量下载的“专家辨型真人完整访谈 + 最终标签”数据集。
- 未确认 Talanov 问卷的逐答卷原始数据公开下载入口。
- 未核验各 YouTube 访谈的具体许可证及受访者是否同意机器学习用途。
- Kaggle 上传者填写的许可证不能自动证明其对上游文本拥有再许可权。
- 搜索结果中的大量 MBTI 16 型数据不能直接转成 Socionics 标签；两者同为 16 型并不代表构念或标签可互换。
