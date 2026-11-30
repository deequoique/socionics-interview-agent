"""Frozen web-service settings, built once per app from config accessors."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .. import config

_DB_FILENAME = "app.sqlite3"


@dataclass(frozen=True)
class WebSettings:
    """Resolved host/port/storage for one running app instance.

    Built from the host/port/directory environment-variable accessors in
    ``socionics_agent.config`` (never read directly here, so every operational
    setting keeps flowing through that single validated source). Tests
    construct an explicit instance pointing at a temporary directory instead
    of calling :meth:`from_config`, so no test ever touches the real data
    directory.
    """

    host: str
    port: int
    web_dir: Path
    db_path: Path

    @classmethod
    def from_config(cls) -> "WebSettings":
        web_dir = config.web_dir()
        return cls(
            host=config.web_host(),
            port=config.web_port(),
            web_dir=web_dir,
            db_path=web_dir / _DB_FILENAME,
        )


__all__ = ["WebSettings"]
