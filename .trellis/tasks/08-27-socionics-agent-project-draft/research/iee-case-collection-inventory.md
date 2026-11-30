# Research: 已判 IEE 案例集初步盘点

- **Source**: `doc/已判 IEE/`
- **Date**: 2026-08-28
- **Scope**: 只读结构盘点；未复制或传播受访者回答原文

## 已确认事实

- 目录共 11 个文件：10 个 `.docx`、1 个 `.txt`。
- 文件大致对应 10 名独立受访者；其中同一名受访者同时有 24 题初测和 40 题复检记录，后续切分时必须视为同一个 respondent group。
- 大多数记录使用相近的 24 题问卷，问题与回答交替出现；40 题复检属于另一问卷版本。
- 文档结构不完全一致：存在多段长回答、合并题目、仅保留编号回答以及回答长度差异显著等情况。
- Word 文件以普通段落为主，未发现可直接利用的表格结构。
- 目录名提供最终类型标签 `IEE`，但当前文件未提供结构化的候选集合、排除顺序、判型者分歧、证据片段或最终仲裁理由。
- 文件名含受访者昵称，正文可能包含关系、心理状态、工作、性与健康等敏感信息。

## 对项目的意义

这批材料可支持以下用途：

1. 验证问卷解析、题目对齐和 respondent-level 数据 schema；
2. 作为 Pilot Benchmark v0 的 IEE 分层，进行完整问卷判断、固定题库回放和类型内错误分析；
3. 与知识库、few-shot 和提示示例严格隔离，不能再兼作开发案例；
4. 24 题与 40 题复检可用于探索跨问卷版本稳定性，但不能当作两个独立样本。

它目前不能单独支持：

- 构造高质量的 IEE vs 相邻候选鉴别卡；
- 训练候选排除理由或主动追问策略；
- 估计 16 型总体准确性，因为只有单一最终类型且样本不独立均衡。

## 建议的结构化字段

```text
respondent_id_anonymous
questionnaire_version
question_id_canonical
question_text_original
answer_text_original
final_type = IEE
label_protocol
label_provenance
is_retest
respondent_group_id
source_file_internal
consent_scope
privacy_review_status
benchmark_partition
```

## 清洗与隔离规则

- 先建立 24 题规范题目 ID，再记录题目缺失、合并、改写和顺序差异；不得仅按段落序号强行对齐。
- 初测与复检使用同一个 `respondent_group_id`，任何 train/dev/test 切分必须整组移动。
- 生成不可逆匿名 ID；昵称、文件名和源路径不进入 Agent 可见输入。
- 原始敏感文本保留在受控原始层，衍生集按用途最小化访问；研究摘要不引用可识别或敏感原文。
- 若用作测试，评测输入必须隐藏目录名、文件名、元数据和任何 `IEE` 标签痕迹。
- 已确认该目录属于原约 100 份 Pilot；不得将其中任何回答导入 RAG、few-shot、候选鉴别卡示例或提示词开发材料。

## 已确认的分区决策

用户已确认这批 IEE 文件就是此前约 100 份问卷中的一部分。因此整批材料归入 `Evaluation Vault / Pilot Benchmark v0`，不得同时划入案例知识库。若开发阶段需要 IEE few-shot 或鉴别案例，必须另行获取或标注不属于 Pilot 的材料。
