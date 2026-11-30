# 自然语言人格分类（MBTI / Big Five）产品与论文调研：实现方式与稳定性/信度保障

日期：2026-09-21。只读调研，未改动项目。三份原始笔记（英文，含全部 URL）：
`raw-notes-2026-09-21/research-papers-text-classification.md`、`raw-notes-2026-09-21/research-conversational-agents-and-rater-stability.md`、`raw-notes-2026-09-21/research-products.md`。
标注「未核实」的条目只找到二手来源或营销页。

---

## 0. 一页结论

1. **实现路线只有四种**：(a) 静态文本 → 微调编码器/特征回归；(b) 静态文本 → LLM 零样本/CoT 直接打标；(c) 文本 → LLM 逐题「代答问卷」再聚合（questionnaire-as-CoT）；(d) 会话式自适应测评：LLM 提问 + 代码维护的 16 型概率表/IRT 参数，按「最能区分 top-2 候选」选下一题。本项目属于 (d)，且比现有公开系统多了「逐字证据 span + judge 引用校验」这一层。
2. **上限很低，这是常识而非缺陷**：文本推 Big Five 与自评的相关 r≈0.3（社交媒体）到 0.45–0.58（专门引导的对话或长篇口述）；MBTI 单维一致率 75–85% 时，四维全对只有 ~48–65%；MBTI 问卷自身 5 周复测四字母完全一致仅 47–65%。任何声称 16 型 90%+ 的说法都不可信。
3. **稳定性的最强证据是「重复采样 + 平均」**：单次 ICC(2,1) 0.64–0.89，平均 10 次后 ICC(2,k) ≥ 0.95（Marengo 2025）。temperature=0 只是掩盖方差，且略降准确率（Rating Roulette）。
4. **稳定 ≠ 有效**：judge 复测 α 0.89–0.99 却与人工 κ 只有 0.38–0.51、位置偏差 0.19（"Reliability without validity" 2026）。必须同时报告自一致性和外部效度。
5. **商业产品几乎不发表心理测量数据**：只有 IBM Watson PI 公布过 r≈0.33 / MAE≈0.12（独立复现 r≈0），Receptiviti 公布复测和 α 但不公布与自评的相关；Crystal / Humantic 的「80–97% 准确」是用户认可率。所有产品共同的稳定性手段是**最低证据门槛 + 百分位/连续分数 + 显式置信度或抽样误差 + 数据不足状态**。

---

## 1. 学术侧：静态文本分类（2019–2026）

### 1.1 数据集与陷阱

| 数据集 | 标签 | 已知问题 |
|---|---|---|
| Kaggle MBTI (PersonalityCafe, 8,675 用户) | 论坛自报 16 型 | 极度不平衡（I 77%、N 86%）；帖子里直接写型号导致标签泄露（MBTIBench 测得 31% 样本受影响）；约 30% 标签与文本不符；自选样本 |
| Essays (Pennebaker & King) | Big Five 中位数二值化 | 2,468 篇，上限 ~58–61%，仅高于多数类基线 51% |
| PANDORA (Reddit) | Big Five 百分位 + MBTI | 标签半自动解析自自报分数；Big Five r 仅 .16–.39 |
| MBTIBench (COLING 2025) | 软标签 0–1（Dawid-Skene 三人标注） | 专为修正上述问题而建；发现 LLM 输出严重极化到 0/1 |

### 1.2 代表性论文

| 论文 | 方法 | 评测协议 | 结果 | 可靠性处理 |
|---|---|---|---|---|
| Keh & Cheng 2019 | BERT 微调，型号替换为占位符 | 单帖 16 分类 | 单维 .72–.76 → 四维全对 .48 | 无 |
| Mehta et al. 2020 (ICDM) | BERT 嵌入 + 心理语言学特征 (LIWC 等) → MLP/SVM | 10 折 × 10 seed | Essays 60.6，Kaggle 77.1（多数类 69.2） | 唯一明确报告 seed 方差的 PLM 论文 |
| PQ-Net, Yang 2021 (EMNLP Findings) | 帖子编码器 + 26 题 MBTI 问卷流作为辅助监督 | 60/20/20，逐维 macro-F1 | Kaggle 71.32 | 因不平衡改用 macro-F1，成为社区规范 |
| Ji et al. 2023 | gpt-3.5 零样本/CoT，temp 0 | 逐特质准确率 | Essays 57.8，不优于 RoBERTa | 仅确定性解码；性别/年龄偏差审计 |
| Rao et al. 2023 (EMNLP Findings) | 「无偏 prompt」：选项随机置换、多次运行取均值 | 15 次独立运行；一致性/鲁棒性/公平性三指标 | 一致性 .92，鲁棒性 .94，公平性 .78 | 提出可复用的三指标，但**没有人类真值** |
| PsyCoT, Yang 2023 (EMNLP Findings) | 多轮对话让 LLM 逐条给 BFI-44 / MBTI 题目打 1–5 分再聚合 | 200 个 Kaggle 用户 | Essays +4.2 F1，Kaggle +10.6 F1 | 选项顺序互换、帖子顺序打乱后的「预测不变率」 |
| TAE, Hu 2024 (AAAI) | LLM 生成语义/情感/语言学分析 + 对比学习进小模型 | 60/20/20 | Kaggle 72.07 vs ChatGPT 零样本 66.89 | 说明零样本 LLM 仍不如微调小模型 |
| Peters & Matz 2024 (PNAS Nexus) | GPT-4 零样本对 Facebook 状态打连续分 | 与 IPIP-100 自评的 Pearson r | 平均 r=.29（与人类观察者 .27–.30 持平） | 每块文本 3 次评分，评分间 r .73–.96 |
| Peters, Cerf & Matz 2025 | 566 人与 GPT-4 聊 15 轮，三种机器人角色 | r vs BFI-2 | **专门引导特质的对话 r=.44**，闲聊 .22，助手用法 .12 | 3 次打分取均值 |
| Marengo et al. 2025 (J. Personality) | Gemini 1.5 Pro / GPT-4o，temp 0.5，每人每年 10 次 | ICC(2,1)、ICC(2,k)、跨年 ρ | 收敛效度 ρ 仅 .13–.23；跨年稳定 .44–.60 | **ICC(2,1) .64–.98 → 平均 10 次后 ≥ .95**；跨模型平均提升效度 |
| Wright et al. 2025/26 (Nature Human Behaviour) | 7 个商用 LLM 对 30 分钟口述/日记打分 | r、剖面 r、对 EMA 的预测效度 | 单模型 r .16–.55，**7 模型平均 r .44–.48** | 跨模型集成；LLM 题目分数 α .76–.88 |
| 中文咨询对话 2024 (arXiv 2406.17287) | Llama-3-8B SFT+DPO 角色扮演来访者代答 BFI-2 | 70/30，r/MAE | 平均 r=.58（目前对话推 Big Five 最高） | 10 次运行 SD .008–.027；α .71–.81 |
| 访谈文本 2025 (arXiv 2509.13244) / JPBS 2026 | GPT-4.1-mini、LoRA 等被动读访谈 | r、κ、ICC | 全部 r<.26；κ≤.11 | **加 CoT 后跨模型 ICC 从 .54–.76 跌到 .11–.34** |
| PerDet-R1 2026 | SFT+GRPO，输出 16 型**排序**而非 4 个二分类 | 16 类 F1 | Kaggle +8.8% | top-k 带置信排序更诚实 |

### 1.3 从论文归纳的可靠性技术

1. **重复运行 + 均值/多数票**，报告 ICC(2,1) 与 ICC(2,k)、逐维翻转率。
2. **扰动鲁棒性**：选项顺序互换、题目顺序置换、帖子顺序打乱，报告预测不变率或均值剖面距离。
3. **问卷脚手架**：让模型逐题作答再聚合，得到题目级分数，从而可算 Cronbach α，且可追溯。
4. **跨模型集成**优于跨推理风格集成（CoT 反而降低跨模型一致性）。
5. **以与自评问卷的相关为主指标**，而非准确率；补充时间稳定性（复测）。
6. **软标签 / 连续分数 / 排序输出**替代硬 16 型标签；报告校准误差。
7. **Kaggle 必须屏蔽型号字符串、用逐维 macro-F1 / per-class recall**。
8. 核心论文中**没有一篇报告 LLM 与人工评分者的 Cohen's κ**，这是文献空白。

---

## 2. 学术侧：会话式 / agent 测评

| 系统 | 交互 | 评分机制 | 验证方式 | 关键数字 |
|---|---|---|---|---|
| **PsyDI**（OpenDILab 2024，Apache-2.0，中英部署） | 标签选择 → 短自评 → 投射图/音乐 → 4–5 阶段、每阶段 3–5 轮 LLM 生成题 | Llama-2-7b+LoRA 四头**排序模型**（margin loss，标签是 ChatGPT 对陈述的 MBTI 概率作代理）；代码里维护 16 型概率表，逐阶段更新；**下一题选「top-2 候选最含糊的陈述」**；置信「稳定在 80 以上」即停（无正式阈值） | 排序准确率（Reddit 自报、LLM 模拟对话、Diamante）；端到端用 16 个 Character.AI 人设机器人验证；随机初始剖面收敛测试 | 排序准确率 84–85%，超 GPT-4 7.6–27.2 pp；多数机器人真型在 top-3；**无真人复测、无与自评的一致性研究** |
| **Park et al. 2024**（Stanford 1,052 人） | AI 访谈员 2 小时半结构化语音访谈 → 以逐字稿条件化 agent 回答问卷 | LLM 基于全文答题 | **归一化准确率** = agent–本人一致 ÷ 本人两周复测一致 | GSS 0.83–0.85；Big Five ≈ 0.80（以本人复测为分母） |
| **TestAgent** (2025) | LLM 对话式自适应测验（MBTI / SCL-90 / MATH） | 自由回答 → LLM 映射为题目分 + 异常检测 → IRT 更新 θ → Fisher/KL 信息量选题 | 模拟 1,000 名测者；MSE vs 题数；50 人 UX | 同精度少 20% 题；**失败审计：幻觉 34%、角色偏离 28%**；作者承认 LLM 增大测验方差 |
| **Adaptive Interviewing** (2026) | 10 核心题 + CAT 式追问，推理必须引用逐字稿证据 | LLM 预测决策 | 决策预测准确率 | 有证据锚定的追问 45.5% vs 仅核心题 39.3%；上下文更多但不锚定证据则无提升 |
| 中文产品 | Ava（6 分钟语音聊 → MBTI）宣称「与 45 分钟量表 93% 一致」，**未核实**；微信小程序基本是传统问卷 + AI 报告；豆包/Coze/元器上约千个 MBTI agent 均为单 prompt 无验证；华为云教程微调 Qwen2.5-14B 于 48k 合成对话，声称 99%，**无方法学** | | | |

### 2.1 LLM 作为评分者的不稳定性证据

- 同义 prompt、选项顺序、否定句改写都显著改变分数（Gupta/Song 2024，Shu NAACL 2024，Wang ACL 2024）。
- LLM 会同时同意「我内向」和「我外向」（Sühr/Dorner 2023）：朴素题目计分会高估一致性。
- 5 天复测：GPT-4 / Gemini 21 个量表里仅 5–6 个达「尚可」（Bodroža 2024）。
- 亲社会「默认人格」偏差：评分压向高 A/C（JPBS 2026），off-by-one 准确率 >70% 时 κ 仍近 0。
- LLM-as-judge 位置偏差在 2026 年的判官上仍高达 0.19；**测试-复测 α 0.89–0.99 与人工 κ 0.38–0.51 并存**。
- BayesBench 2026：LLM 能推断潜变量后验，却不能可靠地把它用到预测里 → **后验要放在代码里，不放在 prompt 里**（PsyDI、TestAgent 都这么做）。

### 2.2 缓解手段与证据强度

| 手段 | 谁在用 | 证据 |
|---|---|---|
| 重复采样 + 平均 / 多数票 | Marengo（k=10）、Rating Roulette（3 次）、Wang MEC | **最强**：ICC(2,1) .64–.89 → ICC(2,10) ≥ .95；三次多数票 +2.5 pp |
| temperature 0 | 常见默认 | 提高自一致但略降准确率，且掩盖了本应测量的方差 |
| 位置/选项平衡（AB+BA） | Wang BPC、Zheng swap | 必需；顺序效应对几乎所有模型显著 |
| 跨模型集成 | Marengo、Wright | 跨模型 ρ .58–.83；集成提升效度；**不要**集成 CoT/非 CoT |
| 问卷式 CoT / 题目级评分 | PsyCoT、ROME、中文咨询、TestAgent | +4–11 F1；r .58；可算 α/κ |
| 逐字引用的证据锚定 | Rulers 2026、Adaptive Interviewing、Wang MEC | 人工一致性和改写稳定性都提升；模糊匹配引文可抓出捏造证据 |
| 代码维护的贝叶斯/IRT 后验 | PsyDI、TestAgent | 随机初始可收敛；同精度少 20% 题 |
| 针对 top-2 候选的主动探测 | PsyDI Eq.5、TestAgent 信息量选题 | CAT 文献：更少题达同精度 |
| 排序 / top-k / 软标签输出 | PerDet-R1、PsyDI、MBTIBench | 16 类 F1 +8.8%；公开硬标签 29.6% 是错的 |
| 校准 / conformal 区间 | EMNLP 2025 判官区间、Rulers | 有覆盖率保证；**尚无人格领域应用（空白）** |
| 与人工的 κ / Krippendorff α / ICC | Bodroža、JPBS、Rating Roulette | 领域规范：自一致性与人工一致性都要报；人类 α≈0.80 是基准 |
| 高熵样本转人工 / 报「未定」 | Wang et al. | 直接对应「undecided between two types」 |

### 2.3 心理测量参照点

- MBTI Form M：4 周连续量表复测 r .85–.91，但**四字母完全一致仅 65%**；单维一致率 ≈ .80–.85；老数据 5 周同型 47%，12 个月 r≈.60。
- Big Five：BFI-2 α ≥ .83，两月复测约 .8（精确逐域值未核实）。
- 人类观察者读文本推 Big Five r≈.27–.30，与零样本 LLM 一样。
- 因此：**单维一致率 0.80–0.85、全型一致 ~0.6 就等于 MBTI 问卷自身的复测水平**；用 Park 的「归一化准确率」（以本人复测为分母）来报最公平。

---

## 3. 产品侧

| 产品 | 推什么 | 输入 | 披露的方法 | 披露的信度/效度 | 不确定性 UX |
|---|---|---|---|---|---|
| IBM Watson Personality Insights（2021-12 退役） | Big Five+30 面、需求、价值观 | 任何文本 | GloVe + 回归（Arnoux 2017「25 Tweets」） | 官方 r≈.33 / MAE≈.12；独立复现 r −.20–.14 | **百分位 + 每特质抽样误差**；100 词最低、600 词可接受、3,000 词饱和 |
| Crystal Knows | DISC | LinkedIn/简历/邮件 | 「专家系统 10,000 信号」，明确非 LLM | 自称预测 80%、验证 97%（用户认可率，邻近类型算对）；Rhea 2022 审计：简历格式间稳定 .82–.83，LinkedIn vs PDF r .23–.53 | Predicted/Verified 标签；用户可背书修正；无数值置信 |
| Humantic AI | DISC + OCEAN 0–100 | LinkedIn/简历/≥300 词文本 | 心理语言学 + ML + 元数据 | 自称 85%+，引用 n=120 r=.71 研究（找不到，未核实）；Rhea 审计 r .09–.30 | **每档案置信度 0–100%，<40–50% 不出结果，API 返回 INSUFFICIENT_DATA** |
| Receptiviti | Big Five 30 面 | ≥350/500 词 | LIWC 派生、非黑箱 | 单作者两年复测 r .96；跨情境 r .60；α 低至 .37（O）；**不公布与自评相关** | 百分位 vs 基线语料 |
| 16Personalities / Truity / Traitify | 问卷（非文本） | 问卷 | 连续量表，型号取符号 | 16P：α .75–.87，5–7 月复测 .74–.83 (n=2,900)；Truity α .89–.94 (N=217k)；Traitify 复测 .66–.77 | 每维偏好强度 %，型号本身无置信区间 |
| TypeMyVibe (2025) | MBTI/九型/Big Five | 聊天记录导出 ~50 条 | 未披露 LLM 分析 | 「94% 认同」，无验证 | 逐维 %、MBTI 置信 0.78、标出框架间分歧 |
| PsyDI | MBTI | 多模态 + 12–15 轮 | 排序模型 + 16 型概率表 + top-2 分裂选题 | 见上；对人设机器人验证 | 内部概率表不展示给用户 |
| 国内 LLM agent（豆包/Coze/元器/清言） | MBTI | 多轮闲聊 | 单 prompt | 无 | 单标签无置信 |

**监管口径**（仅招聘场景）：EEOC/UGESP 要求有不利影响时做效度研究；NYC LL144 只要求偏差审计**不要求准确率**；EU AI Act 把招聘 AI 列为高风险。pymetrics 的独立审计明确「不评估效度」。所以「通过审计」≠ 心理测量上有效。

**产品让结果「显得/确实」稳定的共同模式**：
1. 最低证据门槛（100/300/350/600 词，或置信 <40–50% 不出结果）。
2. 百分位/连续分数，型号只是派生视图。
3. 显式误差项或置信度（IBM 抽样误差、Humantic 置信、TypeMyVibe 系数）。
4. 预测 vs 验证 来源标记 + 用户反馈回路。
5. 承认歧义（框架分歧、邻近类型算对、机器人免责声明）。
6. 证据高亮（Crystal 信号、TypeMyVibe 语气分解、PsyDI 最诊断性帖子）——**没有任何产品做到 quote 级证据 + 覆盖度**。

**没人公布的东西**：外部样本上的自评相关、复测/扰动稳定性、校准（「72% 内向」是否真的 72% 对）、常模人群、16 型准确率、「数据不足」阈值与误差曲线的关系。

---

## 4. 对照本项目（soc-test）的映射

| 文献/产品做法 | 本项目现状 | 评价 |
|---|---|---|
| 后验放代码里（PsyDI 概率表、TestAgent IRT） | `interview/bayes.py` 影子后验，judge 不读它 | 一致；且比 PsyDI 多了逐观察 log-likelihood 审计 |
| 针对 top-2 主动探测 | `sufficiency.gate` 的 `top2_contrast_covered` + `select_probe` 的 contrast probe | 一致，且以 Model A 位置对比而非 LLM 主观「含糊度」选题，更可解释 |
| 逐字证据锚定（Rulers、Adaptive Interviewing） | `evidence_span` 必须逐字定位，judge 引用 id 必须在 live observations 内 | 超过所有公开系统；文献证明这类锚定同时提升人工一致性与改写稳定性 |
| 报排序/未定而非硬标签 | judge `top3` + `undecided_between`；收敛需两次 judgement 同 top1 且 margin ≥ .15 | 一致 |
| 重复采样 + ICC / 翻转率 | 24Q 校准里已有「repeat stability」；live judge 只跑一次 | **主要差距**：文献最强证据是 k≥3–10 次平均；单次 judge 的 ICC(2,1) 在 GPT-4o 上可低到 .64 |
| 位置/选项顺序平衡（AB+BA） | judge 的 `pairwise` 固定顺序 top3[0]/top3[1] | 未做；成对比较是位置偏差最重的形态 |
| 跨模型集成 | 单 provider | 未做；Wright/Marengo 显示集成提升效度，成本可控时值得 |
| 与自评/参考型的收敛效度 | `reference_type` 标签 + `bayes_calibrate.py` | 有机制，但样本还少；文献标准是报 per-dichotomy 一致率、κ，以及 Park 式归一化准确率 |
| 校准（「概率 0.7 是否真 0.7」） | `bayes-confusion.v0.1.json` 标 `theory_prior_uncalibrated` | 进行中；文献里也是空白，做出来即领先 |
| 最低证据门槛 | gate：≥5 事件、≥3 领域、8 元素覆盖 | 一致，且比「词数」更有构念意义 |
| CoT 降低跨模型一致性 | judge 有推理字段 | 值得留意：若日后做多模型集成，应集成「无 CoT 的评分」或只集成最终分布 |

---

## 5. 可选的后续方向（仅供选择，未启动任何工作）

A. **judge 重复采样稳定性实验**：同一冻结 profile 跑 k=5–10 次（temp>0），报 top1 翻转率、ICC(2,1)/ICC(2,k)、margin 分布；决定 live 是否要 k 次平均或至少「两次一致才记录」。
B. **成对比较的 AB/BA 平衡**：pairwise 两种顺序各跑一次，不一致即降权或标未定。
C. **扰动测试**：观察顺序打乱、fact_summaries 同义改写后的 judge 不变率（对应 PsyCoT / Rao 的鲁棒性指标）。
D. **效度报表标准化**：对已标注 run 报 per-dichotomy（或 Socionics 对应二分）一致率、κ、以及以人类复测为分母的归一化准确率，与 MBTI 自身 .80–.85 / 全型 .65 对比。
E. **跨模型影子 judge**：第二个 provider 只写影子记录，观察跨模型 ICC；文献显示跨模型平均是效度最便宜的提升。
F. **校准评估**：24Q 校准语料上做 reliability diagram / ECE，回答「后验 0.7 是否真的 70% 对」——目前无公开系统做到。
