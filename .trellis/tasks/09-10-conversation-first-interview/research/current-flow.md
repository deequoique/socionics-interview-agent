# Verified Current Flow

- interview/orchestrator.py submit_narrative blocks narratives while awaiting
  confirmation and otherwise unconditionally invokes extraction.
- interview/renderer.py asks for four event fields together and exposes IDs,
  sources, missing fields, and command/JSON syntax for confirmation.
- interview/extractor.py fake fallback maps arbitrary short text to action and
  supplies context/outcome placeholders. Fake provider reads the latest narrative
  only; distinguish fixture behavior from production behavior in evaluation.
- Coordinator queues incomplete event candidates while fact_verification.py
  rejects their confirmation when missing_fields is nonempty: a fragment dead end.
- cli.py _interview rejects natural verification replies before coordinator;
  renderer-only changes cannot resolve this.
- interview/models.py already separates turn kinds, private state, and safe
  projections; reuse these boundaries for new state/evidence eligibility.
- Existing verifier records response turn IDs/history; retain safety guarantees.
- tests/test_fact_interview.py asserts narrative blocking today; deliberately
  update that behavior while retaining low-level gate coverage.
- Local .agents/skills and .codex/agents are absent; trellis-brainstorm could
  not be loaded. workflow.md supplies planning and review requirements.
- Preexisting dirty AGENTS.md, backend quality-guidelines.md, and docs/diagrams/
  are outside this task's edits.
