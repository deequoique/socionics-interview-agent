# Documentation

Start with the top-level [README.md](../README.md); [SUBMISSION.md](../SUBMISSION.md) explains how to run and reproduce everything.

- [`results/`](results/) — evaluation results as `.md` summaries with the `.json` data: intent routing (`route-fewshot.v1`), guardrail red-team sets (`guardrails-redteam.*`) and the review-panel ablation before and after the robustness fixes (`panel-ablation.v1`, `panel-ablation.v2`).
- [`theory/en/`](theory/en/) — the Socionics theory references used by the knowledge base and the MCP server, in English: information elements and evidence boundaries, Quadra language signals, and how types are displayed. [`theory/`](theory/) has the Chinese originals.
- [`legacy/`](legacy/) — notes on the earlier 24-question and fact-gated runtime. That code is kept for reference and is not part of the graded submission.

Machine-readable runtime data (guardrail rules, red-team sets, few-shot examples, theory rules, demo personas) lives under [`../data/`](../data/). Design specs for each part of the system are in [`../.trellis/spec/backend/`](../.trellis/spec/backend/).
