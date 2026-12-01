"""FastAPI application factory.

Builds a fully migrated app: static mount, health route, a content-free
error contract, and a request-log middleware. See
``.trellis/tasks/09-26-web-foundation/design.md`` §1-2. Later children
register their own routers here through a small ``ROUTERS`` list so this
file stays short.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
import time
from typing import AsyncIterator, Callable

import anyio.to_thread
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .. import config, locale
from ..interview.diagnostics import observe
from ..interview.factory import InterviewAdapters
from ..report.runner import ReportRunner
from . import auth, db, reports, runs, trace_api, users
from .errors import WebError, error_response
from .run_registry import RunRegistry
from .security import csrf_violation, resolve_server_secret
from .senders import CodeSender, sender_from_env
from .settings import WebSettings
from .texts import MSG_CSRF_HEADER_MISSING

_PACKAGE_DIR = Path(__file__).resolve().parent
_STATIC_DIR = _PACKAGE_DIR / "static"
_MIGRATIONS_DIR = _PACKAGE_DIR / "migrations"
# The browser's EN/中文 choice, sent on every request (12-01-english-locale).
LANGUAGE_HEADER = "X-Socionics-Language"
# Paths that serve the single-page shell (web-frontend R1).
_SHELL_ROUTES = frozenset({"/", "/interview", "/history"})

# Every router this app mounts; each defines its own full ``/api/...``
# prefix, so registering one is always just this one call (design.md §1).
_ROUTERS = (auth.router, users.router, runs.router, trace_api.router, reports.router)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """App startup/shutdown.

    Startup: every route handler and dependency in this service (auth,
    users, runs) is a plain ``def``, so Starlette runs each one on anyio's
    worker threadpool instead of the event loop -- required so a slow
    synchronous call (a DB write, a provider call while building a
    coordinator, or the runs transcript long-poll waiting on a
    ``threading.Condition`` for up to ``SOCIONICS_WEB_POLL_WAIT_SECONDS``)
    never freezes every other in-flight request. The default limiter caps
    concurrent worker threads at 40, which a handful of simultaneous
    long-polls could exhaust; raise it once here, before the app starts
    accepting requests.

    Shutdown: close every cached coordinator and stop the sweeper.
    ``app.state.run_registry`` is always set by ``create_app`` before this
    ever runs (startup/shutdown only fire once the app is actually served),
    regardless of assignment order inside ``create_app`` itself.

    ``09-26-report-generation`` R8: resumes any ``pending``/``running``
    report row left by a previous process *after* the thread limiter is
    raised (it submits to its own single-worker executor, not anyio's
    threadpool, but doing this after keeps startup ordering easy to reason
    about); the report runner is closed at shutdown only after the run
    registry, since a report generation reads the private store the run
    registry's own coordinators write to.
    """

    anyio.to_thread.current_default_thread_limiter().total_tokens = 64
    app.state.report_runner.resume_pending()
    try:
        yield
    finally:
        app.state.run_registry.close_all()
        app.state.report_runner.close()


def create_app(
    settings: WebSettings | None = None,
    *,
    code_sender: CodeSender | None = None,
    run_adapters_factory: Callable[[], InterviewAdapters] | None = None,
    document_typer: object | None = None,
    panelists: list | None = None,
    scribe: object | None = None,
) -> FastAPI:
    """Build the FastAPI app against ``settings`` (default: environment variables).

    Runs storage hygiene and migrations synchronously before the app is
    returned -- a failing migration raises here, so the app never starts
    with a half-applied schema. Tests always pass an explicit ``settings``
    pointing at a temporary directory; nothing here ever touches the real
    data directory unless the caller asks for the default. ``code_sender``
    lets a test inject a ``LogCodeSender()`` instance directly instead of
    going through ``SOCIONICS_CODE_SENDER``; production always leaves it
    unset so :func:`sender_from_env` resolves it from the environment.
    ``run_adapters_factory`` is the same kind of test seam for the interview
    runs API (``09-26-interview-runs-api``): production always leaves it
    unset so :class:`~socionics_agent.web.run_registry.RunRegistry` builds
    adapters through :func:`~socionics_agent.interview.factory.build_interview_adapters`.
    ``document_typer`` is the same kind of seam for report generation
    (``09-26-report-generation``): a test injects a single shared
    ``DeterministicDocumentTyper`` instance directly; production always
    leaves it unset so :class:`~socionics_agent.report.runner.ReportRunner`
    builds a real ``ProviderDocumentTyper`` fresh on first use.
    ``panelists`` injects fake panelists (11-27-review-panel): they take
    precedence; otherwise an injected ``document_typer`` disables the panel.
    ``scribe`` injects the report scribe (11-27-report-scribe; ``False``
    disables it); an injected ``document_typer`` or ``panelists`` without a
    scribe disables it so tests never reach real keys.
    """

    resolved_settings = settings or WebSettings.from_config()
    db.ensure_storage_dir(resolved_settings.web_dir)
    connection = db.connect(resolved_settings.db_path)
    try:
        db.migrate(connection, _MIGRATIONS_DIR)
        current_schema_version = db.schema_version(connection)
    finally:
        connection.close()

    app = FastAPI(title="Socionics Agent Web", lifespan=_lifespan)
    app.state.settings = resolved_settings
    app.state.schema_version = current_schema_version
    # Resolved once per app instance, never per-request (R3): a restart
    # (== a new process == a new app) invalidates every outstanding code and
    # session when no persistent secret is configured.
    app.state.web_secret = resolve_server_secret(config.web_secret())
    app.state.code_sender = code_sender or sender_from_env()
    app.state.run_registry = RunRegistry(resolved_settings, adapters_factory=run_adapters_factory)
    app.state.report_runner = ReportRunner(
        resolved_settings, document_typer=document_typer, panelists=panelists, scribe=scribe
    )
    app.state.run_registry.register_completion_hook(app.state.report_runner.on_run_completed)

    # Registered first, so it is the innermost layer: everything that reaches
    # an endpoint runs under the request's language. The downstream app runs
    # in a task/threadpool that copies this context, so sync endpoints,
    # dependencies and ``locale.bound`` submits all see it. A missing or
    # unsupported header sets nothing, so ``locale.language()`` falls back
    # (``en`` in production; the test suite pins its fallback to ``zh``).
    @app.middleware("http")
    async def _request_language(request: Request, call_next):
        header = request.headers.get(LANGUAGE_HEADER)
        if header not in locale.LANGUAGES:
            return await call_next(request)
        with locale.use(header):
            return await call_next(request)

    # Registration order matters: Starlette wraps the *last*-registered
    # middleware outermost, so registering CSRF first and logging second
    # makes logging the outer layer. That way a CSRF rejection (which
    # returns straight from ``_enforce_csrf`` without calling ``call_next``)
    # still passes back through ``_log_requests``'s ``try/finally`` and gets
    # a ``web_request`` log record. The reverse order silently drops those
    # rejections from the log (live finding during the check pass).
    @app.middleware("http")
    async def _revalidate_static(request: Request, call_next):
        # The frontend is plain ES modules served by StaticFiles, which sends
        # ETag/Last-Modified but no Cache-Control; browsers then keep module
        # scripts in their heuristic cache and a deploy would leave users on
        # stale JavaScript until the cache expires (live finding during the
        # browser walkthrough). ``no-cache`` keeps the ETag revalidation but
        # forces it on every load, for the HTML shell and every asset.
        response = await call_next(request)
        path = request.url.path
        if path.startswith(("/static/", "/report/")) or path in _SHELL_ROUTES:
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.middleware("http")
    async def _enforce_csrf(request: Request, call_next):
        # A same-origin-only header check (R6): unsafe methods under /api
        # must carry it, or a cross-site form/script could otherwise ride
        # the browser's own session cookie. No CORS headers are ever
        # emitted alongside this -- this service is same-origin only.
        if csrf_violation(request):
            return error_response("csrf_header_missing", MSG_CSRF_HEADER_MISSING, status_code=403)
        return await call_next(request)

    @app.middleware("http")
    async def _log_requests(request: Request, call_next):
        # Best-effort, content-free: method/route-template/status/elapsed
        # only, never a raw path (which could carry a bound path parameter
        # value) or any request/response body. ``try/finally`` logs even
        # when a downstream handler raised, without masking that exception.
        started = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            # ``scope["route"]`` is only populated for a matched ``Route``
            # (including parametrized ones, e.g. ``/api/x/{item}`` -- it
            # carries the template, never the bound value). It stays unset
            # for a ``Mount`` match (the static-file mount) and for a 404
            # with no match at all; both must fall back to a fixed
            # placeholder rather than ``request.url.path``, which is the
            # raw, attacker-controlled path this middleware exists to avoid
            # logging.
            route = request.scope.get("route")
            route_template = getattr(route, "path", None) if route is not None else None
            if route_template is None:
                route_template = "<unmatched>"
            observe(
                "web_request",
                f"{request.method} {route_template} {status_code}",
                elapsed_ms=(time.perf_counter() - started) * 1000,
            )

    @app.exception_handler(WebError)
    async def _handle_web_error(_request: Request, exc: WebError) -> JSONResponse:
        return error_response(exc.error_code, exc.message_zh, status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        _request: Request, _exc: RequestValidationError
    ) -> JSONResponse:
        return error_response("invalid_request", "请求参数无效。", status_code=422)

    @app.exception_handler(Exception)
    async def _handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        # Never the exception message or a traceback: only the class name,
        # matching every other stage's safe-failure-detail convention.
        observe("web", f"internal_error:{type(exc).__name__}")
        return error_response("internal_error", "服务器内部错误，请稍后重试。", status_code=500)

    @app.get("/api/health")
    async def health() -> dict[str, object]:
        return {"status": "ok", "schema_version": app.state.schema_version}

    # Three client-side routes share one shell (09-26-web-frontend PRD R1):
    # app.js's own history-API router reads ``location.pathname`` to decide
    # which page to mount, so a full reload/deep link on ``/interview`` or
    # ``/history`` must serve the exact same file as ``/`` rather than 404.
    @app.get("/")
    @app.get("/interview")
    @app.get("/history")
    @app.get("/report/{run_id}")
    async def index() -> FileResponse:
        return FileResponse(_STATIC_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    for router in _ROUTERS:
        app.include_router(router)

    return app


__all__ = ["create_app"]
