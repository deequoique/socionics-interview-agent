# Socionics Agent Pilot：父子任务地图（Draft）

## Parent responsibility

父任务只负责：保存完整需求、维护子任务地图与依赖、裁决跨模块产品决策、执行最终集成审查。父任务不再直接承载实现。

## Child tasks

| Child | 独立交付物 | 前置条件 | 当前状态 |
|---|---|---|---|
| `08-28-agent-runtime-stabilization` | 分层收敛：16 型初步收敛后以语言风格复核 Alpha/Beta/Gamma/Delta，低置信度或矛盾时在剩余 24Q 内选择诊断题 | 现有 loop/state/tools 可运行 | completed；Quadra v0.1 registry、分层停止门、checkpoint identity 和不确定结论已落地 |
| `08-28-evidence-scoring-convergence` | `-2..+2` 粗分、逐批分析门、证据去重、阈值与停止语义 | runtime contract 稳定；需要用户确认停止语义 | completed；评分、收敛、阈值策略与审计 trace 已归档 |
| `08-28-dataset-normalization-freeze` | respondent grouping、24Q 映射、匿名化、泄漏审计、Pilot freeze | 可与 runtime 并行 | planning；已有 inventory 和部分 normalization 结果 |
| `08-28-baselines-evaluation` | B0/B1/A1 配对框架、Top-k/轨迹/失败指标、安全报告 | 数据接口与 runtime 输出契约稳定 | planning；已有基础 evaluator，未形成正式 Pilot harness |
| `08-28-gulenko-dichotomy-protocol` | 来源核验、译名/映射、版本化理论协议、Agent 接入规则 | 等待用户提供来源资料 | planning；阻塞正式 A1 验收 |
| `08-28-pilot-execution-integration` | 冻结 Pilot 运行、人工轨迹审阅、配对报告、Go/No-Go | 前五个子任务通过各自验收 | planning；不得提前启动 |
| `08-28-rag-knowledge-ablation` | no-RAG / 原始理论 RAG / 鉴别卡 RAG 消融 | Pilot 给出继续投入的 Go 决策 | planning/deferred；不得使用 Pilot 案例建库 |
| `08-29-cli-human-interaction-shell` | 本地 CLI 人机交互壳：逐题输入、暂停/恢复、结果与错误反馈 | runtime loop/state/checkpoint 合约稳定 | completed；逐题输入、暂停/恢复、回退编辑和安全进度输出已归档 |

## Intended order

```text
runtime stabilization ──→ scoring/convergence ──────────────┐
                                                            │
dataset normalization/freeze ──→ baselines/evaluation ─────┼─→ Gulenko protocol complete ─→ Pilot integration
                                                            │
                                                    Go only └─→ RAG ablation
```

数据任务可以与 runtime/scoring 并行；树结构本身不表达依赖，以上顺序必须继续写入各 child 的 PRD/implement。

## Blocking product decision

已批准拆成两种明确策略：

- `development_full_replay`：阈值只记录“此处本可停止”，仍完成 24Q，用于阈值校准与稳定性分析；
- `interactive_threshold_stop`：达到冻结阈值后真正停止提问，用于未来真实对话体验。

冻结 Pilot 的主准确率使用 full replay，同时报告 counterfactual stop 题数；交互模式另报平均题数与阈值命中后的反转风险。
