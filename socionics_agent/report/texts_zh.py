"""Fixed Chinese wording for the report card (``09-26-report-generation`` PRD R10).

Centralized so a wording change touches one file, mirroring
``web/texts.py``. Never composed by a model -- every string here is a
constant or a simple ``str.format``-style template over already-validated
numbers.
"""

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

# PRD R3/R5: the three verdict-kind labels shown next to the (possibly
# absent) type code on the report card.
VERDICT_LABEL_JUDGED = "判定为"
VERDICT_LABEL_LEANING = "倾向于"
VERDICT_LABEL_UNDECIDED = "未能判定，候选为"

CAVEAT_SELF_REPORT_BASIS = "本次判定基于你在测试中的自述内容，而非外部行为观察，仅供参考。"
CAVEAT_RETEST_STABILITY = "结论的稳定性会随着重新测试而提高，建议间隔一段时间后再次测试进行比对。"
# R4: shown only when a judged/leaning verdict is downgraded to undecided
# because every candidate reason failed the verbatim check.
CAVEAT_NO_REASONS = "本次未能从你的原话中提取到可靠依据，结论已标记为未定，仅展示候选类型分布。"


def sample_count_sentence(total: int, share_count: int) -> str:
    """PRD R5's disclosed-probability sentence: "N 次独立判定中出现 K 次"."""

    return f"{total} 次独立判定中出现 {share_count} 次"
