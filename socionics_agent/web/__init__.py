"""Web service package: FastAPI application factory and SQLite store.

Requires the optional ``web`` dependency group (fastapi, uvicorn[standard],
httpx, python-multipart; see ``pyproject.toml``). ``socionics_agent`` and
``socionics_agent.cli`` import cleanly without it -- only importing this
package (or running the CLI's ``serve`` subcommand, which imports it) does.
The guard below turns a confusing ``ModuleNotFoundError`` deep inside
``app.py`` into one clear, install-command-bearing error at the single point
every caller enters through.
"""

from __future__ import annotations

from ..adapters import AdapterError

try:
    import fastapi  # noqa: F401
except ImportError as exc:  # pragma: no cover - exercised via a simulated-ImportError test
    raise AdapterError(
        "缺少 web 服务的可选依赖；请先运行 pip install -e '.[web]' 再启动。",
        code="web_dependencies_missing",
    ) from exc

from .app import create_app

__all__ = ["create_app"]
