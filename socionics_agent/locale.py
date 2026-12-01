"""Per-request language for user-visible text.

The language travels with the work through a ``ContextVar``: the web layer
sets it from the ``X-Socionics-Language`` header, worker threads re-enter it
through :func:`bound`, and deep code just calls :func:`language` / :func:`pick`.

``SOCIONICS_LANGUAGE`` is an internal channel (MCP subprocesses, tests, the
CLI), not user configuration; it is consulted only when no request language
is set, and never documented in ``.env.example``.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import ParamSpec, TypeVar

from . import config

LANGUAGES = ("en", "zh")
DEFAULT_LANGUAGE = "en"

P = ParamSpec("P")
T = TypeVar("T")

_current: ContextVar[str | None] = ContextVar("socionics_language", default=None)


def _validate(lang: str) -> str:
    if lang not in LANGUAGES:
        raise ValueError(f"unsupported language {lang!r}; expected one of {LANGUAGES}")
    return lang


def language() -> str:
    """Request language, else the internal env fallback, else ``"en"``."""

    current = _current.get()
    if current is not None:
        return current
    fallback = config.language_fallback()
    if fallback is not None:
        return _validate(fallback)
    return DEFAULT_LANGUAGE


def normalize(value: object) -> str:
    """Map an untrusted value (a request header) to a supported language."""

    return value if isinstance(value, str) and value in LANGUAGES else DEFAULT_LANGUAGE


@contextmanager
def use(lang: str) -> Iterator[None]:
    token = _current.set(_validate(lang))
    try:
        yield
    finally:
        _current.reset(token)


def bound(fn: Callable[P, T]) -> Callable[P, T]:
    """Capture the language now; run ``fn`` under it (for thread-pool submits).

    A single ``Context`` object cannot be run by several threads at once, so
    each submit captures just the language value instead.
    """

    captured = language()

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        with use(captured):
            return fn(*args, **kwargs)

    return wrapper


def pick(table: Mapping[str, T]) -> T:
    lang = language()
    try:
        return table[lang]
    except KeyError:
        raise KeyError(f"language table has no {lang!r} entry (keys: {sorted(table)})") from None
