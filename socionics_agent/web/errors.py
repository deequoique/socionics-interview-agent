"""Content-free JSON error contract for the web service.

Every handled error response is exactly ``{"error_code", "message_zh"}`` --
never a traceback, a provider payload, or raw user text. See
``.trellis/tasks/09-26-web-foundation/prd.md`` R7.
"""

from __future__ import annotations

from fastapi.responses import JSONResponse


class WebError(Exception):
    """A handled web-layer error: a stable code, a fixed short Chinese
    message, and an HTTP status. Route/dependency code raises this instead
    of a bare ``HTTPException`` so every error in this service goes through
    one contract."""

    def __init__(self, error_code: str, message_zh: str, *, status_code: int = 400) -> None:
        super().__init__(error_code)
        self.error_code = error_code
        self.message_zh = message_zh
        self.status_code = status_code


def error_response(error_code: str, message_zh: str, *, status_code: int) -> JSONResponse:
    """Build the fixed-shape JSON error body used by every handler in ``app.py``."""

    return JSONResponse({"error_code": error_code, "message_zh": message_zh}, status_code=status_code)


__all__ = ["WebError", "error_response"]
