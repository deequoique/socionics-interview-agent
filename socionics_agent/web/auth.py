"""Verification-code login: request/verify/logout, database-backed rate
limits, and session issuance.

See prd.md R2-R8, design.md §2.
"""

from __future__ import annotations

import re
import sqlite3

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from .. import config
from ..interview.diagnostics import observe
from . import texts
from .db import get_db, transaction
from .errors import WebError
from .security import (
    SESSION_COOKIE_NAME,
    clear_session_cookie,
    code_matches,
    generate_code,
    generate_session_token,
    hash_code,
    hash_token,
    now_str,
    set_session_cookie,
    shifted_str,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Very small, deliberately permissive syntax checks (R2: "basic syntax
# check") -- not full RFC 5322/E.164 validation, just enough to route a
# contact to the right kind or reject obvious garbage.
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_RE = re.compile(r"^\+?[0-9][0-9\-\s]{5,}$")

_CODE_TTL_SECONDS = 600
_MAX_ATTEMPTS = 5
_CONTACT_MINUTE_LIMIT = 1
_CONTACT_DAY_LIMIT = 10
_PRUNE_AGE_SECONDS = 48 * 3600


class RequestCodeBody(BaseModel):
    contact: str = Field(min_length=1, max_length=254)


class VerifyBody(BaseModel):
    contact: str = Field(min_length=1, max_length=254)
    code: str = Field(min_length=1, max_length=20)
    consent_version: str | None = Field(default=None, max_length=50)


def _classify_contact(raw: str) -> tuple[str, str]:
    """Normalize ``raw`` and return ``(kind, value)``, or raise a
    ``WebError``. ``email`` is fully supported in 0.1; a value that looks
    like a phone number is a *known* kind that is not yet supported (R2)."""

    value = raw.strip()
    if "@" in value:
        normalized = value.lower()
        if not _EMAIL_RE.match(normalized):
            raise WebError("invalid_request", texts.MSG_CONTACT_INVALID, status_code=422)
        return "email", normalized
    if _PHONE_RE.match(value):
        raise WebError("contact_kind_unsupported", texts.MSG_CONTACT_KIND_UNSUPPORTED, status_code=400)
    raise WebError("invalid_request", texts.MSG_CONTACT_INVALID, status_code=422)


def _client_ip(request: Request) -> str:
    return request.client.host if request.client is not None else "unknown"


def _prune_old_codes(conn: sqlite3.Connection) -> None:
    """Opportunistic hygiene: drop rows no rate-limit window still needs
    (design.md §3). Runs on every code request, never on verify."""

    conn.execute("DELETE FROM auth_codes WHERE created_at < ?", (shifted_str(-_PRUNE_AGE_SECONDS),))


def _check_rate_limits(conn: sqlite3.Connection, kind: str, value: str, ip: str) -> None:
    """R3: 1/60s and 10/24h per contact, ``SOCIONICS_AUTH_IP_DAY_LIMIT``/24h per
    IP -- all database-backed counts, never in-process state."""

    minute_count = conn.execute(
        "SELECT COUNT(*) AS n FROM auth_codes WHERE contact_kind = ? AND contact_value = ? AND created_at >= ?",
        (kind, value, shifted_str(-60)),
    ).fetchone()["n"]
    if minute_count >= _CONTACT_MINUTE_LIMIT:
        raise WebError("code_rate_limited", texts.MSG_CODE_RATE_LIMITED, status_code=429)

    day_count = conn.execute(
        "SELECT COUNT(*) AS n FROM auth_codes WHERE contact_kind = ? AND contact_value = ? AND created_at >= ?",
        (kind, value, shifted_str(-86400)),
    ).fetchone()["n"]
    if day_count >= _CONTACT_DAY_LIMIT:
        raise WebError("code_rate_limited", texts.MSG_CODE_RATE_LIMITED, status_code=429)

    ip_day_count = conn.execute(
        "SELECT COUNT(*) AS n FROM auth_codes WHERE request_ip = ? AND created_at >= ?",
        (ip, shifted_str(-86400)),
    ).fetchone()["n"]
    if ip_day_count >= config.auth_ip_day_limit():
        raise WebError("code_rate_limited", texts.MSG_CODE_RATE_LIMITED, status_code=429)


@router.post("/code", status_code=204)
def request_code(
    body: RequestCodeBody,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> None:
    """Always 204, whether or not the contact already has an account (R7):
    no response difference must let a caller enumerate registered
    contacts."""

    kind, value = _classify_contact(body.contact)
    ip = _client_ip(request)
    secret: str = request.app.state.web_secret
    code = generate_code()
    with transaction(conn):
        _prune_old_codes(conn)
        _check_rate_limits(conn, kind, value, ip)
        cursor = conn.execute(
            """
            INSERT INTO auth_codes
                (contact_kind, contact_value, code_hash, created_at, expires_at, attempts, request_ip)
            VALUES (?, ?, ?, ?, ?, 0, ?)
            """,
            (kind, value, hash_code(secret, kind, value, code), now_str(), shifted_str(_CODE_TTL_SECONDS), ip),
        )
        row_id = cursor.lastrowid
    try:
        request.app.state.code_sender.send(value, code)
    except Exception as exc:
        # Delivery failed after the row was persisted: remove it so the
        # per-contact 60 s window is not burned by a code nobody received,
        # log the exception class only, and tell the caller to retry later.
        with transaction(conn):
            conn.execute("DELETE FROM auth_codes WHERE id = ?", (row_id,))
        observe("auth", f"code_send_failed:{type(exc).__name__}")
        raise WebError("code_delivery_failed", texts.MSG_CODE_DELIVERY_FAILED, status_code=503) from exc


@router.post("/verify")
def verify_code(
    body: VerifyBody,
    request: Request,
    response: Response,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, object]:
    """One ``BEGIN IMMEDIATE`` transaction covers the check-then-consume of
    the code and the account/session writes, so two concurrent verifies
    with the same code cannot both succeed (the second finds it consumed).
    A failed attempt's ``attempts`` increment is committed *before* the
    error is raised -- raising inside the transaction would roll it back
    and defeat the 5-attempt limit."""

    kind, value = _classify_contact(body.contact)
    moment = now_str()
    secret: str = request.app.state.web_secret
    failure: tuple[str, str, int] | None = None
    result: dict[str, object] = {}
    token: str | None = None
    session_seconds = config.session_days() * 86400

    with transaction(conn):
        row = conn.execute(
            """
            SELECT id, code_hash, attempts FROM auth_codes
            WHERE contact_kind = ? AND contact_value = ? AND consumed_at IS NULL AND expires_at > ?
            ORDER BY id DESC LIMIT 1
            """,
            (kind, value, moment),
        ).fetchone()
        if row is None:
            failure = ("code_expired", texts.MSG_CODE_EXPIRED, 400)
        elif row["attempts"] >= _MAX_ATTEMPTS:
            failure = ("code_attempts_exhausted", texts.MSG_CODE_ATTEMPTS_EXHAUSTED, 429)
        elif not code_matches(secret, kind, value, body.code, row["code_hash"]):
            new_attempts = row["attempts"] + 1
            conn.execute("UPDATE auth_codes SET attempts = ? WHERE id = ?", (new_attempts, row["id"]))
            if new_attempts >= _MAX_ATTEMPTS:
                failure = ("code_attempts_exhausted", texts.MSG_CODE_ATTEMPTS_EXHAUSTED, 429)
            else:
                failure = ("code_incorrect", texts.MSG_CODE_INCORRECT, 400)
        else:
            consumed = conn.execute(
                "UPDATE auth_codes SET consumed_at = ? WHERE id = ? AND consumed_at IS NULL",
                (moment, row["id"]),
            )
            if consumed.rowcount != 1:
                failure = ("code_expired", texts.MSG_CODE_EXPIRED, 400)
            else:
                contact_row = conn.execute(
                    "SELECT user_id FROM contacts WHERE kind = ? AND value = ?", (kind, value)
                ).fetchone()
                is_new = contact_row is None
                if is_new:
                    cursor = conn.execute(
                        "INSERT INTO users (created_at, last_seen_at) VALUES (?, ?)", (moment, moment)
                    )
                    user_id = cursor.lastrowid
                    conn.execute(
                        "INSERT INTO contacts (user_id, kind, value, verified_at) VALUES (?, ?, ?, ?)",
                        (user_id, kind, value, moment),
                    )
                else:
                    user_id = contact_row["user_id"]
                    conn.execute(
                        "UPDATE contacts SET verified_at = ? WHERE kind = ? AND value = ?", (moment, kind, value)
                    )
                    conn.execute("UPDATE users SET last_seen_at = ? WHERE id = ?", (moment, user_id))

                configured_version = config.consent_version()
                if body.consent_version == configured_version:
                    _record_consent_once(conn, user_id, configured_version, moment)
                consent_required = (
                    conn.execute(
                        "SELECT 1 FROM consents WHERE user_id = ? AND version = ?", (user_id, configured_version)
                    ).fetchone()
                    is None
                )

                token = generate_session_token()
                conn.execute(
                    """
                    INSERT INTO login_sessions (user_id, token_hash, created_at, expires_at, user_agent)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        user_id,
                        hash_token(token),
                        moment,
                        shifted_str(session_seconds),
                        request.headers.get("user-agent"),
                    ),
                )
                result = {"is_new": is_new, "consent_required": consent_required}

    if failure is not None:
        error_code, message_zh, status_code = failure
        raise WebError(error_code, message_zh, status_code=status_code)
    assert token is not None  # a successful branch always issues a token
    set_session_cookie(
        response, token, max_age_seconds=session_seconds, secure=config.web_secure_cookies()
    )
    return result


def _record_consent_once(conn: sqlite3.Connection, user_id: int, version: str, moment: str) -> None:
    """Insert a ``consents`` row only when none exists for this user and
    version, so repeated logins or repeated consent posts never pile up
    duplicate rows (one row per accepted document version)."""

    existing = conn.execute(
        "SELECT 1 FROM consents WHERE user_id = ? AND version = ?", (user_id, version)
    ).fetchone()
    if existing is None:
        conn.execute(
            "INSERT INTO consents (user_id, version, scope, accepted_at) VALUES (?, ?, ?, ?)",
            (user_id, version, "general", moment),
        )


@router.post("/logout", status_code=204)
def logout(
    request: Request,
    response: Response,
    conn: sqlite3.Connection = Depends(get_db),
) -> None:
    """Idempotent: revokes the session behind the cookie if there is one,
    and always clears the cookie."""

    token = request.cookies.get(SESSION_COOKIE_NAME)
    if token:
        with transaction(conn):
            conn.execute(
                "UPDATE login_sessions SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
                (now_str(), hash_token(token)),
            )
    clear_session_cookie(response, secure=config.web_secure_cookies())


__all__ = ["router"]
