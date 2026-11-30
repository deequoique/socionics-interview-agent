"""Verification-code delivery: a small protocol plus two implementations.

See prd.md R4, design.md §1.
"""

from __future__ import annotations

from email.message import EmailMessage
import smtplib
import sys
from typing import Protocol

from .. import config
from . import texts
from .security import mask_contact


class CodeSender(Protocol):
    """Delivers a verification code to a contact. Implementations never
    raise on a delivery-provider hiccup in a way that leaks the code or the
    contact into an error response -- callers treat ``send`` as best-effort
    once the code row is already persisted."""

    def send(self, contact: str, code: str) -> None: ...


class LogCodeSender:
    """Development default (``SOCIONICS_CODE_SENDER=log``): records every
    send in-memory for tests and prints a masked-contact line with the code
    to stderr. Development-only -- :class:`SmtpCodeSender` never logs the
    code."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send(self, contact: str, code: str) -> None:
        self.sent.append((contact, code))
        print(
            f"[socionics-agent] 验证码已生成 contact={mask_contact(contact)} code={code}",
            file=sys.stderr,
        )


class SmtpCodeSender:
    """Sends the fixed Chinese template through stdlib ``smtplib``
    (``SOCIONICS_CODE_SENDER=smtp``); STARTTLS and login are optional so a
    relay that does not require them still works."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        username: str | None,
        password: str | None,
        sender: str,
        use_starttls: bool,
    ) -> None:
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._sender = sender
        self._use_starttls = use_starttls

    def send(self, contact: str, code: str) -> None:
        message = EmailMessage()
        message["Subject"] = texts.EMAIL_SUBJECT
        message["From"] = self._sender
        message["To"] = contact
        message.set_content(texts.EMAIL_BODY_TEMPLATE.format(code=code))
        with smtplib.SMTP(self._host, self._port, timeout=10) as client:
            if self._use_starttls:
                client.starttls()
            if self._username and self._password:
                client.login(self._username, self._password)
            client.sendmail(self._sender, [contact], message.as_string())


def sender_from_env() -> CodeSender:
    """Build the sender ``SOCIONICS_CODE_SENDER`` selects."""

    kind = config.code_sender_kind()
    if kind == "log":
        return LogCodeSender()
    host = config.smtp_host()
    sender = config.smtp_from()
    if not host or not sender:
        raise config.ConfigurationError(
            "SOCIONICS_SMTP_HOST and SOCIONICS_SMTP_FROM are required when SOCIONICS_CODE_SENDER=smtp"
        )
    return SmtpCodeSender(
        host=host,
        port=config.smtp_port(),
        username=config.smtp_user(),
        password=config.smtp_password(),
        sender=sender,
        use_starttls=config.smtp_starttls(),
    )


__all__ = ["CodeSender", "LogCodeSender", "SmtpCodeSender", "sender_from_env"]
