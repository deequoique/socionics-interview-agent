from __future__ import annotations

import hashlib

from socionics_agent.constants import QUESTION_IDS
from socionics_agent.schemas import AgentCase, Answer, derive_answer_id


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
