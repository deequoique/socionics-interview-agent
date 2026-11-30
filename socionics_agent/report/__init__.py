"""Report generation: sampled document judge, verbatim reasons, probability.

See ``.trellis/tasks/09-26-report-generation/{prd,design}.md``. Consumed
only by the web service (``socionics_agent.web.reports``/``web.app``); the
interview runtime itself is untouched and unaware this package exists.

``runner.ReportRunner`` is deliberately *not* re-exported here: it imports
``socionics_agent.web.db``/``.security``/``.settings`` (transitively
requiring the optional ``web`` dependency group, see ``web/__init__.py``),
while every other name below is plain-stdlib pure. Importing this package
(or any of its pure submodules) must never require ``fastapi``; only
``socionics_agent.report.runner`` does, and only ``web/app.py`` imports it
directly (``from ..report.runner import ReportRunner``).
"""

from __future__ import annotations

from .builder import REPORT_SCHEMA_VERSION, ReportCard
from .document_typer import (
    DOCUMENT_TYPER_CONTRACT_VERSION,
    DeterministicDocumentTyper,
    ProviderDocumentTyper,
)
from .sampling import Candidate, Verdict
from .type_display import TypeDisplay, get_display, load_type_display

__all__ = [
    "DOCUMENT_TYPER_CONTRACT_VERSION",
    "REPORT_SCHEMA_VERSION",
    "Candidate",
    "DeterministicDocumentTyper",
    "ProviderDocumentTyper",
    "ReportCard",
    "TypeDisplay",
    "Verdict",
    "get_display",
    "load_type_display",
]
