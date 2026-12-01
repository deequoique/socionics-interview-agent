"""Session-wide test safety net (``09-26-report-generation`` review fix #3).

Runs once, at collection time, before any test module imports run -- so both
defaults below are in place before *any* code under test can read them.

- ``SOCIONICS_REPORT_ENABLED=0``: report generation would otherwise lazily
  build a real ``ProviderDocumentTyper`` the moment any test's run registry
  fires a ``RunCompletedHook``. Most web tests never pass an explicit
  ``document_typer=`` because they do not exercise reports at all, so
  without this default a stray completed run could trigger a real,
  network-calling provider request from a background thread.
  ``tests.test_web_reports._ReportsTestCase`` explicitly re-enables this for
  its own tests, which always inject a ``DeterministicDocumentTyper``.

- ``OPENAI_API_KEY=""``: this sandbox's own local ``.env`` carries a
  real-looking key, and ``config.load_local_env()`` (called by CLI-driving
  tests, e.g. ``tests.test_interview_cli_config``) loads it via
  ``python-dotenv``, whose ``load_dotenv(override=False)`` never overrides a
  variable already present in ``os.environ`` -- so presetting a blank value
  here keeps that real key out of every test process from the start.
  ``config.api_key()`` treats a blank value identically to unset
  (``_blank_to_none``), so this changes nothing for any test that already
  manages ``OPENAI_API_KEY`` itself via an explicit context manager.

- ``SOCIONICS_LANGUAGE=zh``: existing tests assert Chinese output, so the
  fallback language is Chinese; English tests opt in with
  ``locale.use("en")`` or the ``X-Socionics-Language`` request header.

All use ``setdefault`` so a value already exported by the caller's shell
(or a platform CI secret) is never overridden.
"""

from __future__ import annotations

import os

os.environ.setdefault("SOCIONICS_REPORT_ENABLED", "0")
os.environ.setdefault("OPENAI_API_KEY", "")
os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")
