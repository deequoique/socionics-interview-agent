from __future__ import annotations

import hashlib
from pathlib import Path

from socionics_agent.constants import QUESTION_IDS
from socionics_agent.schemas import AgentCase, Answer, derive_answer_id

# The normalized questionnaire data is private and git-ignored. Tests that run
# the frozen-pilot runner or load the repository cohort skip when it is absent
# (e.g. in a fresh public clone).
_NORMALIZED_DIR = Path(__file__).parents[1] / "data/normalized"
PRIVATE_COHORT_PRESENT = all(
    (_NORMALIZED_DIR / name).exists()
    for name in (
        "agent-visible.core_24q.all.jsonl",
        "evaluator-labels.core_24q.all.jsonl",
        "agent-visible.core_24q.iee-smoke-excluded.frozen.jsonl",
        "evaluator-labels.core_24q.iee-smoke-excluded.frozen.jsonl",
        "freeze-manifest.core_24q.iee-smoke-excluded.json",
        "freeze-metadata.core_24q.iee-smoke-excluded.json",
    )
)


def complete_case(respondent_id: str = "r_0123456789abcdef0123") -> AgentCase:
    return AgentCase(
        respondent_id=respondent_id,
        questionnaire_version="core_24q.v1",
        answers=tuple(
            Answer(
                answer_id=derive_answer_id(respondent_id, question_id),
                question_id=question_id,
                text=f"private synthetic answer {question_id}",
            )
            for question_id in QUESTION_IDS
        ),
    )


def digest(seed: str) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()
