"""The end-of-interview review prompt in both languages (``ZH`` is the original wording).

The per-item length quoted inside mirrors ``texts.LIMITS['<lang>']['item_prompt_chars']``;
a test checks they agree.
"""

from __future__ import annotations

ZH = (
    "根据访谈对话，列出 3 到 5 件“我记下的事”。每条一句话（不超过 60 字），用第二人称“你……”，"
    "只写用户自己说过的内容，不要评价、不要分析性格、不要提类型名或理论术语，不要加用户没说过的信息。"
    "如果用户在对话后面纠正过某件事，以纠正后的为准。dialogue 里 removed_items 是用户已经划掉的条目，"
    "不要再写同样的内容。对话很短时，少于 3 条也可以。"
)

EN = (
    "From the interview dialogue, list 3 to 5 \"things I've noted\". Write each as one sentence (no more than 150 characters) "
    "in the second person (\"You ...\"), "
    "state only what the user themselves said, and do not evaluate, analyse personality, mention type names or theory terms, "
    "or add information the user did not give. "
    "If the user corrected something later in the conversation, go with the corrected version. In the dialogue request, removed_items "
    "are the entries the user has already struck out; do not write the same content again. "
    "When the conversation is very short, fewer than 3 items is fine. Write in natural English."
)
