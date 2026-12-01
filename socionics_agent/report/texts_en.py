"""English wording for the report card; mirrors ``texts_zh`` name for name."""

from __future__ import annotations

__all__ = [
    "CAVEAT_NO_REASONS",
    "CAVEAT_RETEST_STABILITY",
    "CAVEAT_SELF_REPORT_BASIS",
    "VERDICT_LABEL_JUDGED",
    "VERDICT_LABEL_LEANING",
    "VERDICT_LABEL_UNDECIDED",
    "sample_count_sentence",
]

VERDICT_LABEL_JUDGED = "Judged as"
VERDICT_LABEL_LEANING = "Leaning towards"
VERDICT_LABEL_UNDECIDED = "Undecided; candidates:"

CAVEAT_SELF_REPORT_BASIS = (
    "This result is based on what you said about yourself during the interview, "
    "not on observed behaviour. Treat it as a reference only."
)
CAVEAT_RETEST_STABILITY = (
    "The result becomes more reliable with retesting; consider taking the interview again "
    "after some time and comparing."
)
CAVEAT_NO_REASONS = (
    "No reliable evidence could be drawn from your own words this time, so the result is marked "
    "undecided and only the candidate distribution is shown."
)


def sample_count_sentence(total: int, share_count: int) -> str:
    return f"{share_count} of {total} independent judgements"
