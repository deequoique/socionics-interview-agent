"""``/me`` endpoints (profile, consent, self-report) plus the
``current_user``/``require_consented_user`` dependencies later children
reuse to gate their own routes.

See prd.md R7-R10, design.md §2.
"""

from __future__ import annotations

from dataclasses import dataclass
import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, field_validator

from .. import config
from ..constants import SOCIONICS_TYPES
from .db import get_db, transaction
from .errors import WebError
from . import texts
from .security import (
    SESSION_COOKIE_NAME,
    hash_token,
    mask_contact,
    now_str,
    set_session_cookie,
    shifted_str,
)

router = APIRouter(prefix="/api/me", tags=["users"])

# ``current_user`` only writes ``users.last_seen_at`` when it is already
# stale by more than this, so an active session does not turn every request
# into a write (design.md §2).
_LAST_SEEN_STALE_SECONDS = 300


@dataclass(frozen=True)
class User:
    id: int


def current_user(
    request: Request,
    response: Response,
    conn: sqlite3.Connection = Depends(get_db),
) -> "User":
    """401 ``unauthenticated`` with no cookie, an unknown/expired/revoked
    one; otherwise a sliding refresh (R5: renewed once less than half the
    lifetime remains) and the resolved :class:`User`."""

    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        raise WebError("unauthenticated", texts.MSG_UNAUTHENTICATED, status_code=401)

    moment = now_str()
    row = conn.execute(
        """
        SELECT id, user_id, expires_at FROM login_sessions
        WHERE token_hash = ? AND revoked_at IS NULL AND expires_at > ?
        """,
        (hash_token(token), moment),
    ).fetchone()
    if row is None:
        raise WebError("unauthenticated", texts.MSG_UNAUTHENTICATED, status_code=401)

    session_seconds = config.session_days() * 86400
    half_life_cutoff = shifted_str(session_seconds / 2)
    if row["expires_at"] < half_life_cutoff:
        conn.execute(
            "UPDATE login_sessions SET expires_at = ? WHERE id = ?",
            (shifted_str(session_seconds), row["id"]),
        )
        set_session_cookie(
            response, token, max_age_seconds=session_seconds, secure=config.web_secure_cookies()
        )

    user_row = conn.execute("SELECT last_seen_at FROM users WHERE id = ?", (row["user_id"],)).fetchone()
    if user_row is not None and user_row["last_seen_at"] < shifted_str(-_LAST_SEEN_STALE_SECONDS):
        conn.execute("UPDATE users SET last_seen_at = ? WHERE id = ?", (moment, row["user_id"]))

    return User(id=row["user_id"])


def require_consented_user(
    user: User = Depends(current_user),
    conn: sqlite3.Connection = Depends(get_db),
) -> "User":
    """403 ``consent_required`` until a ``consents`` row for the currently
    configured version exists (R8). Later children (run creation) depend on
    this instead of re-checking consent themselves."""

    consented = conn.execute(
        "SELECT 1 FROM consents WHERE user_id = ? AND version = ?", (user.id, config.consent_version())
    ).fetchone()
    if consented is None:
        raise WebError("consent_required", texts.MSG_CONSENT_REQUIRED, status_code=403)
    return user


class ProfileUpdate(BaseModel):
    age_band: Literal["under_18", "18_24", "25_34", "35_44", "45_plus", "prefer_not"] | None = None
    gender: Literal["female", "male", "other", "prefer_not"] | None = None
    occupation: str | None = Field(default=None, max_length=100)
    region: str | None = Field(default=None, max_length=100)


class ConsentBody(BaseModel):
    version: str = Field(min_length=1, max_length=50)


class SelfReportCreate(BaseModel):
    claimed_type: str | None = None
    source_kind: Literal["self", "typist", "group"]
    note: str | None = Field(default=None, max_length=500)

    @field_validator("claimed_type")
    @classmethod
    def _claimed_type_is_known(cls, value: str | None) -> str | None:
        if value is not None and value not in SOCIONICS_TYPES:
            raise ValueError("claimed_type must be one of the 16 type codes")
        return value


def _profile_dict(conn: sqlite3.Connection, user_id: int) -> dict[str, object]:
    row = conn.execute(
        "SELECT age_band, gender, occupation, region FROM profiles WHERE user_id = ?", (user_id,)
    ).fetchone()
    if row is None:
        return {"age_band": None, "gender": None, "occupation": None, "region": None}
    return dict(row)


def known_background(conn: sqlite3.Connection, user_id: int) -> dict[str, str]:
    """Profile items handed to the interviewer: age band and occupation only
    (gender and region never leave the profile)."""

    profile = _profile_dict(conn, user_id)
    return {key: profile[key] for key in ("age_band", "occupation") if profile.get(key)}


def _self_reports_list(conn: sqlite3.Connection, user_id: int) -> list[dict[str, object]]:
    """Only the newest row per ``source_kind`` (design.md §3); older rows
    stay in the table for research but are never surfaced here."""

    rows = conn.execute(
        """
        SELECT sr.claimed_type, sr.source_kind, sr.note, sr.reported_at
        FROM self_reports sr
        JOIN (
            SELECT source_kind, MAX(id) AS max_id FROM self_reports WHERE user_id = ? GROUP BY source_kind
        ) latest ON sr.id = latest.max_id
        ORDER BY sr.source_kind
        """,
        (user_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def _masked_contact(conn: sqlite3.Connection, user_id: int) -> str | None:
    row = conn.execute(
        """
        SELECT value FROM contacts WHERE user_id = ? AND verified_at IS NOT NULL
        ORDER BY verified_at DESC LIMIT 1
        """,
        (user_id,),
    ).fetchone()
    return mask_contact(row["value"]) if row is not None else None


@router.get("")
def get_me(
    user: User = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)
) -> dict[str, object]:
    configured_version = config.consent_version()
    consented = conn.execute(
        "SELECT 1 FROM consents WHERE user_id = ? AND version = ?", (user.id, configured_version)
    ).fetchone()
    return {
        "user_id": user.id,
        "contact_masked": _masked_contact(conn, user.id),
        "consent_required": consented is None,
        "consent_version": configured_version,
        "profile": _profile_dict(conn, user.id),
        "self_reports": _self_reports_list(conn, user.id),
    }


def upsert_profile(conn: sqlite3.Connection, user_id: int, body: ProfileUpdate) -> None:
    """Full-replace upsert of one user's profile (design.md §2).

    Factored out so ``web/imports.py``'s run-creation flow can accept a
    ``profile`` field in the same request without duplicating this SQL
    (``09-26-questionnaire-import`` R2).
    """

    with transaction(conn):
        conn.execute(
            """
            INSERT INTO profiles (user_id, age_band, gender, occupation, region, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                age_band = excluded.age_band,
                gender = excluded.gender,
                occupation = excluded.occupation,
                region = excluded.region,
                updated_at = excluded.updated_at
            """,
            (user_id, body.age_band, body.gender, body.occupation, body.region, now_str()),
        )


def insert_self_report(conn: sqlite3.Connection, user_id: int, body: SelfReportCreate) -> None:
    """Append one self-report row (design.md §2); see :func:`upsert_profile`
    for why this is factored out of the route below."""

    with transaction(conn):
        conn.execute(
            "INSERT INTO self_reports (user_id, claimed_type, source_kind, note, reported_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, body.claimed_type, body.source_kind, body.note, now_str()),
        )


@router.put("/profile")
def update_profile(
    body: ProfileUpdate,
    user: User = Depends(current_user),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, object]:
    upsert_profile(conn, user.id, body)
    return _profile_dict(conn, user.id)


@router.post("/consent")
def accept_consent(
    body: ConsentBody,
    user: User = Depends(current_user),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, object]:
    configured_version = config.consent_version()
    with transaction(conn):
        if body.version == configured_version:
            # One row per accepted version: a repeated post is a no-op.
            existing = conn.execute(
                "SELECT 1 FROM consents WHERE user_id = ? AND version = ?", (user.id, configured_version)
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO consents (user_id, version, scope, accepted_at) VALUES (?, ?, ?, ?)",
                    (user.id, configured_version, "general", now_str()),
                )
        consented = conn.execute(
            "SELECT 1 FROM consents WHERE user_id = ? AND version = ?", (user.id, configured_version)
        ).fetchone()
    return {"consent_required": consented is None}


@router.post("/self-report")
def create_self_report(
    body: SelfReportCreate,
    user: User = Depends(current_user),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, object]:
    insert_self_report(conn, user.id, body)
    return {"self_reports": _self_reports_list(conn, user.id)}


__all__ = [
    "ProfileUpdate",
    "SelfReportCreate",
    "User",
    "current_user",
    "insert_self_report",
    "require_consented_user",
    "router",
    "upsert_profile",
]
