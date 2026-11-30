# Questionnaire normalization and Pilot freeze

## Goal

把现有本地问卷语料的 normalization 结果冻结成可重复、可审计、按 respondent group 隔离且不会向 Agent 泄漏标签的 Pilot 数据边界。

本任务只冻结“案例数据”：每个案例仍使用现有 core 24Q。它不会创建新的题目测试集，也不会运行正式 Pilot。

## Current baseline

- controlled source corpus：118 份文件；
- 可直接读取的 DOCX/TXT：106 份；
- 已形成 normalized record：98 份；
- 合格、完整且 canonical 的 core 24Q respondent group：77 个；
- 非 core review/stress record：29 份；
- 当前未直接处理的 DOC/JPG/PDF：12 份；
- 当前 smoke-excluded stratified freeze：20 个 respondent group；
- 本地敏感产物位于 gitignored `data/normalized/`，原始语料不纳入仓库。

这些数字是待验证的 baseline，不因本 PRD 自动成为最终冻结结果。

## Requirements

### R1. Read-only normalization

- normalization 只读原始 source root，不改写、移动或重命名源文件；
- v1 只直接解析 DOCX/TXT，不调用模型、不做 OCR、不转换 legacy DOC；
- 只有 24 个 canonical question marker 顺序完整、答案非空、版本一致且不是 retest/annotation/auxiliary 的记录进入 core；
- 不满足条件的来源进入结构化 issue/review 输出，不静默补答案或升级为 core。

### R2. Respondent-level identity and grouping

- respondent ID、group ID 和 answer ID 必须是不透明、稳定、无昵称的派生 ID；
- 同一 respondent 的 retest/variant 必须留在同一 group，不能跨 development/frozen；
- 只在 exact-body duplicate 或本地显式 alias 有 variant anchor 时合并；
- 冲突标签、冲突 core answers、同 source hash 跨 group 必须失败，不自动择一。

### R3. Deterministic freeze

- freeze 以 respondent group 为单位，按 evaluator label 分层；
- 每个有可用 core case 的类型至少冻结 1 个；该类型达到 7 个 core group 时冻结 2 个；
- development smoke group 永久排除于 frozen Pilot；
- 相同 source corpus、question bank、alias config 和 freeze policy 必须生成相同 manifest digest 与相同 partition；
- freeze 后输出 development/frozen 数量、类型覆盖和 excluded group 审计。

### R4. Privacy and leakage boundary

- Agent-visible JSONL 只能包含 opaque respondent ID、questionnaire version、question/answer ID 和回答文本；
- visible export 不得包含 final/reference type、group ID、source path/hash、quality status、partition 或 evaluator metadata；
- evaluator label sidecar 与 visible export 分离，且 respondent ID 一一对应；
- manifest 只包含 opaque IDs、partition 和 source digest，不包含回答、类型或源路径；
- aggregate audit 不包含回答、昵称、原始路径或可关联到具体 visible case 的类型信息。

### R5. Reproducibility and validation

- 在临时输出目录重新运行 normalizer，不覆盖已冻结产物，比较结构化 counts、manifest 和文件 digests；
- 验证 77 个 core record 均为唯一 q01–q24、非空回答和 `core_24q.v1`；
- 验证 frozen/development/smoke exclusion 三者互斥，且同 group 不跨 partition；
- 验证 visible/labels/manifest 的 ID 集合和数量一致；
- 为 parser boundary、grouping、deterministic freeze、smoke exclusion、privacy scan 和 output consistency 增加自动化测试；
- 完整 unittest、compileall、CLI validate/freeze smoke 通过。

## Acceptance criteria

- [x] 临时目录重跑与当前 baseline 的结构化结果一致，差异有明确解释；
- [x] core 24Q admission rule 有 parser-level fixtures，非 core 不会被误收；
- [x] respondent grouping 和 split integrity 有自动化覆盖；
- [x] freeze policy 覆盖全部 16 型，并按 `>=7 -> 2` 规则选出预期数量；
- [x] development smoke group 不出现在 frozen visible、labels 或 manifest frozen partition；
- [x] visible、labels、manifest 三类输出通过字段 allowlist 和跨文件一致性检查；
- [x] freeze 结果带 dataset version、question-bank digest、normalizer/policy version和可复核 digest；
- [x] 29 个非 core record 与 12 个 unsupported source 保留为 review inventory，不被丢弃或冒充 core；
- [x] 全量测试、compileall 和 no-network CLI validation 通过；
- [x] 任务只产生本地受控敏感产物与可安全提交的代码/aggregate 文档，不提交回答或原始文件。

## Out of scope

- OCR、JPG/PDF/legacy DOC 内容提取；
- 人工修复无法证明边界的答案；
- 改写或扩展 24Q；
- 使用 Pilot/frozen case 做 prompt、RAG、few-shot 或开发 smoke；
- 执行 B0/B1/A1 正式 Pilot、计算准确率或解冻标签；
- 判断 evaluator label 的理论正确性。
