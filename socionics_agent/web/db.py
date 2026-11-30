"""SQLite storage hygiene, versioned migrations, and the per-request connection.

See ``.trellis/tasks/09-26-web-foundation/prd.md`` R2/R8 and ``design.md`` §2.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sqlite3
from typing import Iterator

from fastapi import Request

_DIR_MODE = 0o700
_FILE_MODE = 0o600


def ensure_storage_dir(web_dir: Path) -> None:
    """Create ``web_dir`` (and any parents) and enforce ``0700`` on it.

    Idempotent and cheap enough to call on every app start: an
    already-existing directory has its mode corrected too, in case something
    outside this app left it more permissive.
    """

    web_dir.mkdir(parents=True, exist_ok=True)
    web_dir.chmod(_DIR_MODE)


def connect(db_path: Path) -> sqlite3.Connection:
    """Open one SQLite connection: WAL journal, foreign keys on, row-by-name access.

    ``isolation_level=None`` puts the connection in autocommit mode so
    ``migrate`` (below) can manage explicit transactions itself --
    ``executescript`` cannot be used for that (see its docstring).
    ``check_same_thread=False`` is safe only because every caller opens and
    closes its own connection within one request/one migration call (never
    shared across threads in practice). The file is chmod'd to ``0600`` on
    every connect: cheap, and self-healing if something external left it
    more permissive.
    """

    connection = sqlite3.connect(str(db_path), check_same_thread=False, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA foreign_keys=ON")
    db_path.chmod(_FILE_MODE)
    return connection


def _strip_line_comments(script: str) -> str:
    """Drop everything from ``--`` to end-of-line on each line.

    A migration file's own explanatory comments may legitimately contain a
    semicolon (prose, not SQL); stripping comments first keeps
    ``_split_statements``'s plain ``;`` split from misreading one as a
    statement boundary.
    """

    stripped_lines = []
    for line in script.splitlines():
        comment_at = line.find("--")
        stripped_lines.append(line[:comment_at] if comment_at != -1 else line)
    return "\n".join(stripped_lines)


def _split_statements(script: str) -> list[str]:
    """Split a migration file into individually executable statements.

    Migration files are our own frozen DDL, never user input and never
    containing a semicolon inside a string literal or trigger body, so a
    naive split on ``;`` (after stripping ``--`` comments) is sufficient --
    and necessary: see ``migrate``'s docstring for why each statement must be
    executed separately rather than handed to ``executescript`` as one
    script.
    """

    without_comments = _strip_line_comments(script)
    return [statement.strip() for statement in without_comments.split(";") if statement.strip()]


def _applied_versions(conn: sqlite3.Connection) -> set[str]:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
    ).fetchone()
    if exists is None:
        return set()
    return {row["version"] for row in conn.execute("SELECT version FROM schema_migrations")}


def migrate(conn: sqlite3.Connection, migrations_dir: Path) -> list[str]:
    """Apply every ``NNNN_name.sql`` file absent from ``schema_migrations``, in order.

    Each migration runs inside one explicit transaction so a failure rolls
    back cleanly and the caller (``app.py``) refuses to start with a
    half-applied schema. ``sqlite3.Connection.executescript`` is
    deliberately not used: it silently auto-commits each statement as it runs
    regardless of an outer ``BEGIN`` (verified live -- a later statement's
    syntax error still left an earlier statement's table committed after an
    explicit ``rollback()``), which defeats atomicity on a mid-script
    failure. Splitting the script and running each statement through
    ``execute`` inside one real transaction does roll back correctly.
    Returns the versions newly applied, in order; an already-up-to-date
    database returns an empty list. ``migrations_dir`` holds only the
    ``0001_base.sql`` file that creates ``schema_migrations`` itself in this
    task; later children add more numbered files here.
    """

    already_applied = _applied_versions(conn)
    newly_applied: list[str] = []
    for path in sorted(migrations_dir.glob("*.sql")):
        version = path.stem
        if version in already_applied:
            continue
        conn.execute("BEGIN")
        try:
            for statement in _split_statements(path.read_text(encoding="utf-8")):
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, datetime('now'))",
                (version,),
            )
        except Exception:
            conn.rollback()
            raise
        else:
            conn.commit()
        newly_applied.append(version)
    return newly_applied


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """Wrap a sequence of writes in one explicit transaction.

    ``connect`` leaves the connection in autocommit mode (see its docstring)
    so a caller doing several related statements -- e.g. "check a code is
    unconsumed, then mark it consumed" -- otherwise runs each as its own
    immediately-committed unit, leaving a check-then-act race between two
    concurrent requests. ``BEGIN IMMEDIATE`` acquires SQLite's write lock up
    front instead of lazily on the first write, so a second concurrent
    caller blocks (rather than racing) until this transaction resolves.
    Commits on a clean exit; rolls back and re-raises on any exception, so a
    ``WebError`` raised mid-transaction still undoes partial writes.
    """

    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except Exception:
        conn.rollback()
        raise
    else:
        conn.commit()


def schema_version(conn: sqlite3.Connection) -> str | None:
    """The most recently applied migration version, or ``None`` if none yet."""

    row = conn.execute(
        "SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1"
    ).fetchone()
    return row["version"] if row is not None else None


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    """FastAPI dependency: one connection per request, always closed after.

    Reads the app's resolved settings off ``request.app.state`` (set once in
    ``create_app``) rather than re-reading environment variables, so a
    request always talks to the same database the app was started against.
    """

    connection = connect(request.app.state.settings.db_path)
    try:
        yield connection
    finally:
        connection.close()


__all__ = [
    "connect",
    "ensure_storage_dir",
    "get_db",
    "migrate",
    "schema_version",
    "transaction",
]
