"""Background execution of the typing analyst, off the turn path.

Same contract as ``judge.JudgeRunner``: at most one analysis in flight, a newer
submission while one is in flight is stashed (replacing any older stash) and
started the moment the in-flight result is delivered, and ``poll`` is
non-blocking and returns a finished result once. The analysis therefore lags the
conversation by about one turn, which is intended: the user never waits for it.
"""

from __future__ import annotations

from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
import threading
from typing import Any

from .diagnostics import measured
from .trace import background_context


class AnalystRunner:
    """Runs the analyst on one background thread, at most one analysis in flight.

    A request that arrives while one is running replaces any earlier waiting request (only the newest dialogue is worth analysing).
    """

    def __init__(self, analyst: Any) -> None:
        self._analyst = analyst
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="analyst")
        self._lock = threading.Lock()
        self._future: Any = None
        self._meta: Any = None
        self._polled = True
        self._wanted: tuple[Any, Mapping[str, Any]] | None = None
        self._closed = False

    def _start_locked(self, meta: Any, request: Mapping[str, Any]) -> None:
        ctx = background_context("analyst")
        self._future = self._executor.submit(ctx.run, self._timed, request)
        self._meta = meta
        self._polled = False

    def _timed(self, request: Mapping[str, Any]) -> Any:
        with measured("analyst_infer"):
            return self._analyst.analyze(request)

    def submit(self, meta: Any, request: Mapping[str, Any]) -> None:
        """Start an analysis, or queue it as the single pending request if one is already running."""
        with self._lock:
            if self._closed:
                return
            if self._future is not None and not self._polled:
                self._wanted = (meta, request)
                return
            self._start_locked(meta, request)

    def poll(self) -> tuple[Any, Any] | None:
        """``(meta, result_or_exception)`` for a finished analysis, once; else ``None``."""

        with self._lock:
            future, meta = self._future, self._meta
            if future is None or self._polled or not future.done():
                return None
            self._polled = True
            wanted, self._wanted = self._wanted, None
            if wanted is not None:
                self._start_locked(*wanted)
        try:
            return meta, future.result()
        except Exception as exc:  # noqa: BLE001 - handed to the caller, never raised here
            return meta, exc

    @property
    def in_flight(self) -> bool:
        """True while a started analysis has not yet been collected by ``poll``."""
        with self._lock:
            return self._future is not None and not self._polled

    def close(self) -> None:
        """Reject further work, drop any queued request and shut the worker down without waiting."""
        with self._lock:
            self._closed = True
            self._wanted = None
            if self._future is not None:
                self._future.cancel()
        self._executor.shutdown(wait=False, cancel_futures=True)


__all__ = ["AnalystRunner"]
