"""Server secret, code/session hashing, cookie helpers, contact masking, and
the CSRF header check shared by ``auth.py`` and ``users.py``.

See prd.md R3/R5/R6/R10 and design.md §4.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
import sys

from fastapi import Request
from fastapi.responses import Response

_CODE_DIGITS = 6
_SESSION_TOKEN_BYTES = 32
_TS_FORMAT = "%Y-%m-%d %H:%M:%S"

SESSION_COOKIE_NAME = "soc_session"

_CSRF_HEADER = "x-requested-with"
_CSRF_HEADER_VALUE = "soc-web"
_CSRF_UNSAFE_METHODS = frozenset({"POST", "PUT", "DELETE"})
_CSRF_EXEMPT_PATHS = frozenset({"/api/health"})


def resolve_server_secret(configured: str | None) -> str:
    """The configured ``SOCIONICS_WEB_SECRET``, or a freshly generated one.

    Generated exactly once per app instance -- this is called once from
    ``create_app``, never per-request -- so a restart makes every
    outstanding code and session unusable. That is an accepted tradeoff at
    pilot scale (see design.md §5) and strictly safer than silently reusing
    a guessable default across processes.
    """

    if configured:
        return configured
    print(
        "[socionics-agent] 未设置 SOCIONICS_WEB_SECRET，已生成一次性密钥；"
        "本进程重启后所有验证码与登录会话都会失效。",
        file=sys.stderr,
    )
    return secrets.token_urlsafe(32)


def now_str() -> str:
    """The current UTC instant, formatted like every stored timestamp."""

    return _format_ts(datetime.now(timezone.utc))


def shifted_str(seconds: float) -> str:
    """``now`` shifted by ``seconds`` (negative moves into the past),
    formatted the same way as every stored timestamp so a plain string
    comparison in a SQL ``WHERE`` clause orders correctly."""

    return _format_ts(datetime.now(timezone.utc) + timedelta(seconds=seconds))


def _format_ts(moment: datetime) -> str:
    return moment.strftime(_TS_FORMAT)


def generate_code() -> str:
    """A 6-decimal-digit code drawn from ``secrets`` (R3)."""

    return "".join(str(secrets.randbelow(10)) for _ in range(_CODE_DIGITS))


def hash_code(secret: str, contact_kind: str, contact_value: str, code: str) -> str:
    """``sha256(server_secret + contact + code)`` per R3, as one hex digest."""

    payload = "|".join((secret, contact_kind, contact_value, code)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def code_matches(secret: str, contact_kind: str, contact_value: str, code: str, expected_hash: str) -> bool:
    """Constant-time comparison against a stored code hash."""

    return hmac.compare_digest(hash_code(secret, contact_kind, contact_value, code), expected_hash)


def generate_session_token() -> str:
    """32 random bytes, urlsafe-encoded (R5); only :func:`hash_token` of
    this value is ever stored."""

    return secrets.token_urlsafe(_SESSION_TOKEN_BYTES)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def set_session_cookie(response: Response, token: str, *, max_age_seconds: int, secure: bool) -> None:
    """The one place ``soc_session`` is ever set, so its attributes
    (R5: ``HttpOnly``, ``SameSite=Lax``, conditional ``Secure``) stay
    consistent across every call site."""

    response.set_cookie(
        SESSION_COOKIE_NAME,
        token,
        max_age=max_age_seconds,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )


def clear_session_cookie(response: Response, *, secure: bool) -> None:
    response.delete_cookie(SESSION_COOKIE_NAME, path="/", samesite="lax", secure=secure)


def mask_contact(value: str) -> str:
    """``ab***@domain`` (R10); a value with no ``@`` degrades to ``***``
    rather than leaking it unmasked."""

    local, sep, domain = value.partition("@")
    if not sep:
        return "***"
    return f"{local[:2]}***@{domain}"


def csrf_violation(request: Request) -> bool:
    """True when an unsafe ``/api`` request (R6) is missing the required
    ``X-Requested-With: soc-web`` header. ``/api/health`` is exempt; every
    other ``/api`` route (and any future one) is covered automatically."""

    if request.method not in _CSRF_UNSAFE_METHODS:
        return False
    path = request.url.path
    if not path.startswith("/api") or path in _CSRF_EXEMPT_PATHS:
        return False
    return request.headers.get(_CSRF_HEADER) != _CSRF_HEADER_VALUE


__all__ = [
    "SESSION_COOKIE_NAME",
    "clear_session_cookie",
    "code_matches",
    "csrf_violation",
    "generate_code",
    "generate_session_token",
    "hash_code",
    "hash_token",
    "mask_contact",
    "now_str",
    "resolve_server_secret",
    "set_session_cookie",
    "shifted_str",
]
