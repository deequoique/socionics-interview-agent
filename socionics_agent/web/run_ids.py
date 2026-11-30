"""Server-generated interview run identifiers.

See ``.trellis/tasks/09-26-interview-runs-api/prd.md`` R2: run ids are
generated here, never client-supplied, and their character shape is a
strict subset of what the private interview store accepts as a session id
(``PrivateInterviewStore``'s own ``_safe_session_id`` allows the wider
``[A-Za-z0-9_.:-]`` set; ``_RUN_ID_RE`` below only ever produces digits,
lowercase hex, and underscores, so anything :func:`is_valid_run_id` accepts
is always accepted by the private store too).
"""

from __future__ import annotations

from datetime import datetime, timezone
import re
import secrets

_RUN_ID_RE = re.compile(r"^run_[0-9]{8}_[0-9a-f]{12}$")


def new_run_id() -> str:
    """``run_<yyyymmdd>_<12 hex>`` (PRD R2), e.g. ``run_20260927_1a2b3c4d5e6f``."""

    date_part = datetime.now(timezone.utc).strftime("%Y%m%d")
    return f"run_{date_part}_{secrets.token_hex(6)}"


def is_valid_run_id(value: str) -> bool:
    """Whether ``value`` has the exact shape :func:`new_run_id` produces.

    Used as a cheap pre-check before ever touching the database or the
    private store: a path segment that cannot possibly be a run id this
    service generated is rejected the same way an unknown one is (404
    ``run_not_found``), without a wasted lookup.
    """

    return isinstance(value, str) and bool(_RUN_ID_RE.fullmatch(value))


__all__ = ["is_valid_run_id", "new_run_id"]
