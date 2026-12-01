"""Fixed Chinese user-facing strings for the auth/users API.

Centralized so a wording change touches one file, and so ``senders.py``
(the SMTP email template) and ``auth.py``/``users.py`` (error messages)
share one source of truth. See prd.md R4, R7.
"""

from __future__ import annotations

from .. import locale

EMAIL_SUBJECT = "您的验证码"
EMAIL_BODY_TEMPLATE = "您的验证码是：{code}，10 分钟内有效，请勿泄露给他人。"

EMAIL_SUBJECT_EN = "Your verification code"
EMAIL_BODY_TEMPLATE_EN = "Your verification code is {code}. It is valid for 10 minutes. Please do not share it with anyone."

MSG_CONTACT_INVALID = "联系方式格式不正确。"
MSG_CONTACT_KIND_UNSUPPORTED = "暂不支持该类型的联系方式，请使用邮箱。"
MSG_CODE_EXPIRED = "验证码不存在或已过期，请重新获取。"
MSG_CODE_INCORRECT = "验证码不正确。"
MSG_CODE_ATTEMPTS_EXHAUSTED = "验证码错误次数过多，请重新获取验证码。"
MSG_CODE_RATE_LIMITED = "请求过于频繁，请稍后再试。"
MSG_CODE_DELIVERY_FAILED = "验证码发送失败，请稍后重试。"
MSG_CSRF_HEADER_MISSING = "缺少必要的请求头。"
MSG_UNAUTHENTICATED = "请先登录。"
MSG_CONSENT_REQUIRED = "请先同意用户协议。"

MSG_RUN_NOT_FOUND = "未找到对应的测试记录。"
MSG_TURN_IN_PROGRESS = "上一步还在处理，请稍候再试。"
MSG_RUN_NOT_ACTIVE = "这次测试已经结束。"
MSG_THINKING_PANEL_DISABLED = "该功能当前未开放。"

# 09-26-report-generation (PRD R7): report status/error messages.
MSG_REPORT_NOT_FOUND = "报告暂时无法读取，请稍后重试。"
MSG_REPORT_FAILED = "报告生成失败，请稍后重试。"

# 09-26-questionnaire-import (PRD R7): opening notice when a run started
# from an imported questionnaire, and the import endpoint's validation
# messages (R2/R3).
MSG_IMPORT_OPENING_NOTICE = "已收到你之前填写的问卷，接下来我们聊几件具体发生过的事"
MSG_IMPORT_OPENING_NOTICE_EN = (
    "I received the questionnaire you filled in earlier. Next, let's talk about a few specific things that actually happened."
)
MSG_IMPORT_CONFLICTING_FIELDS = "请只提交问卷文件或粘贴文本中的一种。"
MSG_IMPORT_FILE_TYPE_UNSUPPORTED = "暂不支持该文件格式，请使用 .docx 或 .txt。"
MSG_IMPORT_FILE_TOO_LARGE = "文件过大，请上传 2MB 以内的文件。"
MSG_IMPORT_TEXT_TOO_LONG = "文本过长，请控制在 6 万字以内。"
MSG_IMPORT_FILE_INVALID = "文件内容无法解析，请检查文件是否完整。"
MSG_INVALID_REQUEST = "请求参数无效。"


# The constants above are the Chinese wording (kept under their original
# names); these accessors pick the wording for the current request language.
def email_subject() -> str:
    return locale.pick({"zh": EMAIL_SUBJECT, "en": EMAIL_SUBJECT_EN})


def email_body(code: str) -> str:
    return locale.pick({"zh": EMAIL_BODY_TEMPLATE, "en": EMAIL_BODY_TEMPLATE_EN}).format(code=code)


def import_opening_notice() -> str:
    return locale.pick({"zh": MSG_IMPORT_OPENING_NOTICE, "en": MSG_IMPORT_OPENING_NOTICE_EN})


__all__ = [
    "email_body",
    "email_subject",
    "import_opening_notice",
    "EMAIL_BODY_TEMPLATE",
    "EMAIL_SUBJECT",
    "MSG_CODE_ATTEMPTS_EXHAUSTED",
    "MSG_CODE_DELIVERY_FAILED",
    "MSG_CODE_EXPIRED",
    "MSG_CODE_INCORRECT",
    "MSG_CODE_RATE_LIMITED",
    "MSG_CONSENT_REQUIRED",
    "MSG_CONTACT_INVALID",
    "MSG_CONTACT_KIND_UNSUPPORTED",
    "MSG_CSRF_HEADER_MISSING",
    "MSG_IMPORT_CONFLICTING_FIELDS",
    "MSG_IMPORT_FILE_INVALID",
    "MSG_IMPORT_FILE_TOO_LARGE",
    "MSG_IMPORT_FILE_TYPE_UNSUPPORTED",
    "MSG_IMPORT_OPENING_NOTICE",
    "MSG_IMPORT_TEXT_TOO_LONG",
    "MSG_INVALID_REQUEST",
    "MSG_REPORT_FAILED",
    "MSG_REPORT_NOT_FOUND",
    "MSG_RUN_NOT_ACTIVE",
    "MSG_RUN_NOT_FOUND",
    "MSG_THINKING_PANEL_DISABLED",
    "MSG_TURN_IN_PROGRESS",
    "MSG_UNAUTHENTICATED",
]
