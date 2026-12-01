"""Web-service foundation coverage.

See ``.trellis/tasks/09-26-web-foundation/prd.md`` AC1-AC4, AC6, AC7: the
app factory, SQLite migrations, storage-permission hygiene, the
content-free error contract, the ``web_*`` config accessors, and the
``serve`` CLI parser. ``web_*`` config-variable tests live here rather than
in ``tests/test_config.py`` (see that task's dispatch notes).
"""

from __future__ import annotations

from contextlib import redirect_stderr
import importlib
from io import StringIO
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import Depends
from fastapi.testclient import TestClient

from socionics_agent import config
from socionics_agent.adapters import AdapterError
from socionics_agent.cli import build_parser, main as cli_main
from socionics_agent.web import create_app
from socionics_agent.web import db as web_db
from socionics_agent.web.errors import WebError
from socionics_agent.web.settings import WebSettings


_MISSING = object()
_REPO_ROOT = Path(__file__).resolve().parents[1]
_MIGRATIONS_DIR = _REPO_ROOT / "socionics_agent" / "web" / "migrations"
_STATIC_INDEX = _REPO_ROOT / "socionics_agent" / "web" / "static" / "index.html"


class _Env:
    """Temporarily set (or, with ``None``, unset) environment variables."""

    def __init__(self, **changes):
        self._changes = changes
        self._saved: dict[str, object] = {}

    def __enter__(self):
        self._saved = {key: os.environ.get(key, _MISSING) for key in self._changes}
        for key, value in self._changes.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        return self

    def __exit__(self, *exc_info):
        for key, value in self._saved.items():
            if value is _MISSING:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _settings(root: Path) -> WebSettings:
    web_dir = root / "web"
    return WebSettings(host="127.0.0.1", port=8000, web_dir=web_dir, db_path=web_dir / "app.sqlite3")


class CreateAppTests(unittest.TestCase):
    """AC1."""

    def test_health_and_index_return_200(self):
        with TemporaryDirectory() as root:
            app = create_app(_settings(Path(root)))
            client = TestClient(app, raise_server_exceptions=False)

            health = client.get("/api/health")
            self.assertEqual(health.status_code, 200)
            self.assertEqual(health.json()["status"], "ok")
            self.assertEqual(health.json()["schema_version"], "0006_report_language")

            index = client.get("/")
            self.assertEqual(index.status_code, 200)
            self.assertIn("text/html", index.headers["content-type"])

    def test_create_app_with_no_explicit_settings_reads_a_temporary_web_dir_from_env(self):
        with TemporaryDirectory() as root, _Env(
            SOCIONICS_WEB_DIR=str(Path(root) / "web"),
            SOCIONICS_WEB_HOST=None,
            SOCIONICS_WEB_PORT=None,
        ):
            app = create_app()
            client = TestClient(app, raise_server_exceptions=False)
            self.assertEqual(client.get("/api/health").status_code, 200)
            self.assertEqual(client.get("/").status_code, 200)

    def test_static_mount_serves_the_same_directory(self):
        with TemporaryDirectory() as root:
            app = create_app(_settings(Path(root)))
            client = TestClient(app, raise_server_exceptions=False)
            response = client.get("/static/index.html")
            self.assertEqual(response.status_code, 200)

    def test_index_references_no_external_assets(self):
        # 09-26-web-frontend replaced the placeholder page with the real
        # app shell (a local <script type="module"> and a local
        # <link rel="stylesheet">); the exhaustive "every reference resolves
        # to a file under static/" check lives in
        # tests.test_web_frontend.StaticAssetReferencesTests -- this stays a
        # narrow guard against ever adding an external/CDN reference.
        text = _STATIC_INDEX.read_text(encoding="utf-8")
        self.assertNotIn("http://", text)
        self.assertNotIn("https://", text)
        self.assertNotIn('src="//', text)
        self.assertNotIn('href="//', text)


class MigrationTests(unittest.TestCase):
    """AC2."""

    def test_running_migrations_twice_applies_each_once(self):
        with TemporaryDirectory() as root:
            settings = _settings(Path(root))
            web_db.ensure_storage_dir(settings.web_dir)
            conn = web_db.connect(settings.db_path)
            first = web_db.migrate(conn, _MIGRATIONS_DIR)
            second = web_db.migrate(conn, _MIGRATIONS_DIR)
            versions = {row["version"] for row in conn.execute("SELECT version FROM schema_migrations")}
            conn.close()

        self.assertEqual(
            first, ["0001_base", "0002_auth_users", "0003_runs", "0004_imports", "0005_reports", "0006_report_language"]
        )
        self.assertEqual(second, [])
        self.assertEqual(
            versions, {"0001_base", "0002_auth_users", "0003_runs", "0004_imports", "0005_reports", "0006_report_language"}
        )

    def test_migrations_are_idempotent_across_a_fresh_connection(self):
        """Simulates an app restart: a new connection to the same file must
        not re-apply an already-recorded migration."""

        with TemporaryDirectory() as root:
            settings = _settings(Path(root))
            web_db.ensure_storage_dir(settings.web_dir)
            first_conn = web_db.connect(settings.db_path)
            web_db.migrate(first_conn, _MIGRATIONS_DIR)
            first_conn.close()

            second_conn = web_db.connect(settings.db_path)
            applied_again = web_db.migrate(second_conn, _MIGRATIONS_DIR)
            second_conn.close()

        self.assertEqual(applied_again, [])

    def test_a_failing_migration_rolls_back_only_its_own_statements(self):
        """0001 already committed in its own transaction stays applied; 0002's
        failed transaction (including its earlier, otherwise-valid
        statement) is fully rolled back -- migrations are atomic per file,
        not across the whole run."""

        with TemporaryDirectory() as root:
            root_path = Path(root)
            migrations_dir = root_path / "migrations"
            migrations_dir.mkdir()
            (migrations_dir / "0001_base.sql").write_text(
                "CREATE TABLE schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL);\n"
            )
            (migrations_dir / "0002_broken.sql").write_text(
                "CREATE TABLE ok_table (x INTEGER);\nTHIS IS NOT VALID SQL;\n"
            )
            db_path = root_path / "app.sqlite3"
            conn = web_db.connect(db_path)
            with self.assertRaises(sqlite3.OperationalError):
                web_db.migrate(conn, migrations_dir)
            tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            versions = {row["version"] for row in conn.execute("SELECT version FROM schema_migrations")}
            conn.close()

        self.assertNotIn("ok_table", tables)
        self.assertEqual(versions, {"0001_base"})


class PermissionsTests(unittest.TestCase):
    """AC3 (POSIX only; skipped elsewhere since chmod semantics differ)."""

    @unittest.skipUnless(os.name == "posix", "POSIX file permissions only")
    def test_directory_and_db_file_permissions_after_first_start(self):
        with TemporaryDirectory() as root:
            settings = _settings(Path(root))
            create_app(settings)
            dir_mode = stat.S_IMODE(settings.web_dir.stat().st_mode)
            db_mode = stat.S_IMODE(settings.db_path.stat().st_mode)

        self.assertEqual(dir_mode, 0o700)
        self.assertEqual(db_mode, 0o600)

    @unittest.skipUnless(os.name == "posix", "POSIX file permissions only")
    def test_connect_chmods_a_brand_new_db_file_without_raising(self):
        # ``db_path`` does not exist yet: ``sqlite3.connect`` must create it
        # before ``connect``'s own ``db_path.chmod(0o600)`` call, or that
        # chmod would raise ``FileNotFoundError`` on a fresh database.
        with TemporaryDirectory() as root:
            web_dir = Path(root) / "web"
            web_db.ensure_storage_dir(web_dir)
            db_path = web_dir / "app.sqlite3"
            self.assertFalse(db_path.exists())
            conn = web_db.connect(db_path)
            try:
                self.assertEqual(stat.S_IMODE(db_path.stat().st_mode), 0o600)
            finally:
                conn.close()

    @unittest.skipUnless(os.name == "posix", "POSIX file permissions only")
    def test_wal_and_shm_companion_files_are_also_private(self):
        # WAL mode creates ``<db>-wal``/``<db>-shm`` once the first write
        # transaction runs (``migrate``, here). They are protected primarily
        # by the ``0700`` directory (no non-owner can traverse into it to
        # reach them by name), but SQLite's unix VFS also copies the main
        # file's already-``0600`` mode onto new companion files created after
        # that chmod -- this pins that ordering so a future change to
        # ``connect``/``migrate`` sequencing cannot silently regress it.
        with TemporaryDirectory() as root:
            settings = _settings(Path(root))
            web_db.ensure_storage_dir(settings.web_dir)
            conn = web_db.connect(settings.db_path)
            web_db.migrate(conn, _MIGRATIONS_DIR)
            companions = [settings.db_path.with_name(settings.db_path.name + suffix) for suffix in ("-wal", "-shm")]
            dir_mode = stat.S_IMODE(settings.web_dir.stat().st_mode)
            companion_modes = [stat.S_IMODE(c.stat().st_mode) for c in companions if c.exists()]
            conn.close()

        self.assertEqual(dir_mode, 0o700)
        self.assertTrue(companion_modes, "expected at least one WAL companion file to have been created")
        for mode in companion_modes:
            self.assertEqual(mode, 0o600)


class ErrorContractTests(unittest.TestCase):
    """AC4, and the ``WebError``/validation branches of the same contract."""

    def test_unhandled_exception_in_a_test_only_route_yields_500_with_no_traceback(self):
        with TemporaryDirectory() as root:
            app = create_app(_settings(Path(root)))

            @app.get("/__test/boom")
            async def _boom():
                raise RuntimeError("some private detail that must never leak")

            client = TestClient(app, raise_server_exceptions=False)
            with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as captured:
                response = client.get("/__test/boom")

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.json(),
            {"error_code": "internal_error", "message_zh": "服务器内部错误，请稍后重试。"},
        )
        self.assertNotIn("RuntimeError", response.text)
        self.assertNotIn("private detail", response.text)
        self.assertNotIn("Traceback", response.text)

        # The ``observe("web", ...)`` call in the exception handler may name
        # the exception's class (safe, matches every other stage's
        # safe-failure-detail convention) but never its message text.
        joined = "\n".join(captured.output)
        self.assertIn("stage=web", joined)
        self.assertIn("internal_error:RuntimeError", joined)
        self.assertNotIn("private detail", joined)

    def test_web_error_uses_its_own_status_and_code(self):
        with TemporaryDirectory() as root:
            app = create_app(_settings(Path(root)))

            @app.get("/__test/weberr")
            async def _weberr():
                raise WebError("not_found", "未找到。", status_code=404)

            client = TestClient(app, raise_server_exceptions=False)
            response = client.get("/__test/weberr")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"error_code": "not_found", "message_zh": "未找到。"})

    def test_validation_error_returns_422_invalid_request(self):
        with TemporaryDirectory() as root:
            app = create_app(_settings(Path(root)))

            @app.get("/__test/items/{item_id}")
            async def _item(item_id: int):
                return {"item_id": item_id}

            client = TestClient(app, raise_server_exceptions=False)
            response = client.get("/__test/items/not-a-number")

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error_code"], "invalid_request")


class RequestLoggingMiddlewareTests(unittest.TestCase):
    def test_requests_are_logged_content_free_with_the_route_template(self):
        with TemporaryDirectory() as root:
            app = create_app(_settings(Path(root)))
            client = TestClient(app, raise_server_exceptions=False)
            with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as captured:
                client.get("/api/health")

        joined = "\n".join(captured.output)
        self.assertIn("web_request", joined)
        self.assertIn("GET /api/health 200", joined)

    def test_parametrized_route_logs_the_template_not_the_concrete_value(self):
        with TemporaryDirectory() as root:
            app = create_app(_settings(Path(root)))

            @app.get("/api/_probe/{item}")
            async def _probe(item: str):
                return {"item": item}

            client = TestClient(app, raise_server_exceptions=False)
            with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as captured:
                client.get("/api/_probe/some-concrete-value")

        joined = "\n".join(captured.output)
        self.assertIn("GET /api/_probe/{item} 200", joined)
        self.assertNotIn("some-concrete-value", joined)

    def test_unmatched_route_logs_a_fixed_placeholder_not_the_raw_path(self):
        with TemporaryDirectory() as root:
            app = create_app(_settings(Path(root)))
            client = TestClient(app, raise_server_exceptions=False)
            with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as captured:
                client.get("/totally/unknown/path/with-a-secret-token")

        joined = "\n".join(captured.output)
        self.assertIn("GET <unmatched> 404", joined)
        self.assertNotIn("with-a-secret-token", joined)

    def test_static_mount_request_logs_a_fixed_placeholder_not_the_file_path(self):
        # A ``Mount`` (unlike a ``Route``) never populates ``scope["route"]``
        # in this middleware position (verified live against the installed
        # Starlette version), so a static-file request must fall back to the
        # same fixed placeholder rather than the requested file path.
        with TemporaryDirectory() as root:
            app = create_app(_settings(Path(root)))
            client = TestClient(app, raise_server_exceptions=False)
            with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as captured:
                client.get("/static/index.html")

        joined = "\n".join(captured.output)
        self.assertIn("GET <unmatched> 200", joined)
        self.assertNotIn("index.html", joined)


class GetDbDependencyTests(unittest.TestCase):
    def test_get_db_yields_a_working_connection_per_request(self):
        with TemporaryDirectory() as root:
            app = create_app(_settings(Path(root)))

            @app.get("/__test/db")
            async def _dbcheck(conn: sqlite3.Connection = Depends(web_db.get_db)):
                row = conn.execute("SELECT version FROM schema_migrations").fetchone()
                return {"version": row["version"]}

            client = TestClient(app, raise_server_exceptions=False)
            response = client.get("/__test/db")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"version": "0001_base"})


class ImportWithoutFastapiTests(unittest.TestCase):
    """R1: the base package/CLI import cleanly without the web extra;
    importing ``socionics_agent.web`` itself without it raises a clear,
    install-command-bearing ``AdapterError``."""

    def test_base_package_and_cli_import_without_touching_web(self):
        import socionics_agent  # noqa: F401
        import socionics_agent.cli  # noqa: F401

    def test_base_package_and_cli_never_import_fastapi_in_a_fresh_process(self):
        # This test's own module (and the rest of the suite) may already have
        # ``fastapi`` cached in ``sys.modules`` by the time this runs, so the
        # only reliable check is a fresh subprocess that imports nothing else.
        code = (
            "import sys\n"
            "import socionics_agent\n"
            "import socionics_agent.cli\n"
            "assert 'fastapi' not in sys.modules, sorted(m for m in sys.modules if 'fastapi' in m)\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=_REPO_ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_importing_web_without_fastapi_raises_a_clear_adapter_error(self):
        removed_names = [
            name
            for name in list(sys.modules)
            if name == "socionics_agent.web" or name.startswith("socionics_agent.web.")
        ]
        saved_web_modules = {name: sys.modules.pop(name) for name in removed_names}
        saved_fastapi = sys.modules.get("fastapi")
        sys.modules["fastapi"] = None
        try:
            with self.assertRaises(AdapterError) as ctx:
                importlib.import_module("socionics_agent.web")
            self.assertEqual(ctx.exception.code, "web_dependencies_missing")
            self.assertIn("pip install -e '.[web]'", str(ctx.exception))
        finally:
            sys.modules.pop("fastapi", None)
            if saved_fastapi is not None:
                sys.modules["fastapi"] = saved_fastapi
            for name, module in saved_web_modules.items():
                sys.modules[name] = module
            # Leave a healthy import in place for any test running after this one.
            importlib.import_module("socionics_agent.web")


class WebConfigAccessorTests(unittest.TestCase):
    """AC6 (the three new variables); kept out of ``tests/test_config.py``
    per this task's dispatch notes."""

    def test_web_host_default_and_override(self):
        with _Env(SOCIONICS_WEB_HOST=None):
            self.assertEqual(config.web_host(), "127.0.0.1")
        with _Env(SOCIONICS_WEB_HOST="0.0.0.0"):
            self.assertEqual(config.web_host(), "0.0.0.0")

    def test_web_port_default_and_validation(self):
        with _Env(SOCIONICS_WEB_PORT=None):
            self.assertEqual(config.web_port(), 8000)
        with _Env(SOCIONICS_WEB_PORT="9001"):
            self.assertEqual(config.web_port(), 9001)
        with _Env(SOCIONICS_WEB_PORT="0"):
            with self.assertRaises(config.ConfigurationError):
                config.web_port()
        with _Env(SOCIONICS_WEB_PORT="70000"):
            with self.assertRaises(config.ConfigurationError):
                config.web_port()
        with _Env(SOCIONICS_WEB_PORT="not-a-number"):
            with self.assertRaises(config.ConfigurationError):
                config.web_port()

    def test_web_dir_default_and_override(self):
        with _Env(SOCIONICS_WEB_DIR=None):
            self.assertEqual(config.web_dir(), Path("data/web"))
        with _Env(SOCIONICS_WEB_DIR="/tmp/custom-web"):
            self.assertEqual(config.web_dir(), Path("/tmp/custom-web"))

    def test_describe_lists_the_three_new_variables_with_defaults(self):
        with _Env(SOCIONICS_WEB_HOST=None, SOCIONICS_WEB_PORT=None, SOCIONICS_WEB_DIR=None):
            rows = {row.name: row for row in config.describe()}
        self.assertEqual(rows["SOCIONICS_WEB_HOST"].value, "127.0.0.1")
        self.assertEqual(rows["SOCIONICS_WEB_HOST"].source, "default")
        self.assertEqual(rows["SOCIONICS_WEB_PORT"].value, "8000")
        self.assertEqual(rows["SOCIONICS_WEB_DIR"].value, "data/web")


class ServeParserTests(unittest.TestCase):
    """AC7: ``serve`` is registered and takes no options."""

    def test_serve_is_registered_and_parses_with_no_options(self):
        namespace = build_parser().parse_args(["serve"])
        self.assertEqual(namespace.command, "serve")

    def test_serve_rejects_extra_options(self):
        with self.assertRaises(SystemExit):
            build_parser().parse_args(["serve", "--port", "1234"])


class ServeCommandErrorHandlingTests(unittest.TestCase):
    """``cli.main(["serve"])`` reports a config error through the same
    friendly ValueError/AdapterError contract every other subcommand uses,
    never a bare traceback -- and never touches the real data directory."""

    def test_invalid_web_port_is_reported_without_a_traceback(self):
        with TemporaryDirectory() as root, _Env(
            SOCIONICS_WEB_DIR=str(Path(root) / "web"),
            SOCIONICS_WEB_PORT="not-a-number",
        ):
            captured = StringIO()
            with redirect_stderr(captured):
                code = cli_main(["serve"])

        self.assertEqual(code, 3)
        self.assertIn("Web 服务配置无效", captured.getvalue())
        self.assertNotIn("Traceback", captured.getvalue())

    def test_missing_fastapi_is_reported_as_exit_4_without_a_traceback(self):
        # Simulates the ``web`` extra not being installed via a ``sys.modules``
        # import hook (never actually uninstalling fastapi): ``socionics_agent
        # .web``'s own import guard converts the resulting ``ImportError``
        # into ``AdapterError(code="web_dependencies_missing")``, and
        # ``cli.main`` maps any ``AdapterError`` from ``_serve`` to exit 4.
        removed_names = [
            name
            for name in list(sys.modules)
            if name == "socionics_agent.web" or name.startswith("socionics_agent.web.")
        ]
        saved_web_modules = {name: sys.modules.pop(name) for name in removed_names}
        saved_fastapi = sys.modules.get("fastapi")
        sys.modules["fastapi"] = None
        try:
            with TemporaryDirectory() as root, _Env(SOCIONICS_WEB_DIR=str(Path(root) / "web")):
                captured = StringIO()
                with redirect_stderr(captured):
                    code = cli_main(["serve"])
        finally:
            sys.modules.pop("fastapi", None)
            if saved_fastapi is not None:
                sys.modules["fastapi"] = saved_fastapi
            for name, module in saved_web_modules.items():
                sys.modules[name] = module
            # Leave a healthy import in place for any test running after this one.
            importlib.import_module("socionics_agent.web")

        self.assertEqual(code, 4)
        self.assertIn("Web 服务启动失败", captured.getvalue())
        self.assertIn("pip install -e '.[web]'", captured.getvalue())
        self.assertNotIn("Traceback", captured.getvalue())


if __name__ == "__main__":
    unittest.main()


class ServeProxyHeadersTests(unittest.TestCase):
    """``serve`` trusts a reverse proxy's forwarded headers only when
    ``SOCIONICS_WEB_FORWARDED_ALLOW_IPS`` is set (auth-and-users R3)."""

    def _serve_kwargs(self, **env) -> dict:
        # Explicit test-only fake adapter: serve's model-key check is not what these tests cover.
        env.setdefault("SOCIONICS_INTERVIEW_ADAPTER", "fake")
        with TemporaryDirectory() as root, _Env(SOCIONICS_WEB_DIR=str(Path(root) / "web"), **env), patch(
            "uvicorn.run"
        ) as run:
            captured = StringIO()
            with redirect_stderr(captured):
                code = cli_main(["serve"])
        self.assertEqual(code, 0)
        run.assert_called_once()
        return dict(run.call_args.kwargs)

    def test_no_proxy_headers_by_default(self):
        kwargs = self._serve_kwargs(SOCIONICS_WEB_FORWARDED_ALLOW_IPS=None)
        self.assertNotIn("proxy_headers", kwargs)
        self.assertNotIn("forwarded_allow_ips", kwargs)
        self.assertEqual(kwargs["workers"], 1)

    def test_forwarded_allow_ips_enables_proxy_headers(self):
        kwargs = self._serve_kwargs(SOCIONICS_WEB_FORWARDED_ALLOW_IPS="127.0.0.1")
        self.assertTrue(kwargs["proxy_headers"])
        self.assertEqual(kwargs["forwarded_allow_ips"], "127.0.0.1")
