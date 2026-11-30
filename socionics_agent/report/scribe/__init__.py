"""Report scribe agent: writes the card's theory basis and discussion summary
through MCP tool calls (task ``11-27-report-scribe``)."""

from .fake import FakeScribe
from .input import build_scribe_input
from .loop import LiveScribe, ScribeLoop
from .result import ScribeResult

__all__ = ["FakeScribe", "LiveScribe", "ScribeLoop", "ScribeResult", "build_scribe_input"]
