# OpenAI-compatible Adapter Smoke Test

- Date: 2026-08-28
- Model configuration: `gpt-5.6-luna`
- Transport: user-configured local OpenAI-compatible Responses API endpoint
- Storage request flag: `store=false`
- Question bank: `data/question-banks/core_24q.v1.json`

## Boundaries

- The user explicitly approved sending the frozen 24Q question text to the configured local endpoint.
- No respondent answers, names, source paths, type labels, or Pilot case text were sent.
- This was one initial-selection call, not a typing-accuracy run.

## Result

- Structured response validation: passed
- Complete explicit candidate ranking: 16/16 types
- Selected question: `q14`
- Selected question exists in the frozen bank: passed

This establishes adapter connectivity and schema compatibility only. It does
not establish Socionics accuracy, question-selection quality, or readiness for
the frozen Pilot.
