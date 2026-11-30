"""Per-run context document: assembly and rendering (``09-26-context-document``).

Assembles one document per test run from that run's own sources -- the
imported questionnaire answers and the interview's user turns/accepted
facts -- and renders it deterministically as model context. Pure library:
no LLM calls, no provider imports, no ``socionics_agent.web`` import;
``build_questionnaire.py``/``build_interview.py`` only ever read
already-loaded records/state, never a file or the network themselves
(except the small, explicit ``load_question_bank`` convenience loader).
"""

from __future__ import annotations

from .build_interview import from_interview_state
from .build_questionnaire import (
    DEFAULT_QUESTION_BANK_PATH,
    from_import,
    from_normalized_record,
    load_question_bank,
)
from .document import RENDER_VERSION, SCHEMA_VERSION, Provenance, Segment, SubjectDocument, merge
from .labels import MASK_TOKEN, mask
from .render import ManifestEntry, RenderedContext, render_full

__all__ = [
    "DEFAULT_QUESTION_BANK_PATH",
    "MASK_TOKEN",
    "ManifestEntry",
    "Provenance",
    "RENDER_VERSION",
    "RenderedContext",
    "SCHEMA_VERSION",
    "Segment",
    "SubjectDocument",
    "from_import",
    "from_interview_state",
    "from_normalized_record",
    "load_question_bank",
    "mask",
    "merge",
    "render_full",
]
