"""Scripted panelist for tests and the demo notebook (no network)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

import jsonschema

from .client import PanelistAbstained, PanelistResult, SemanticValidator

__all__ = ["ABSTAIN", "FakePanelist"]

ABSTAIN = "abstain"
ScriptEntry = Mapping[str, Any] | Callable[[str], Mapping[str, Any]] | str | Exception


class FakePanelist:
    """Returns one scripted entry per call, in order.

    An entry is an output dict, a callable ``(user_prompt) -> dict``, the
    ``ABSTAIN`` marker or a ``PanelistAbstained``. Like the real client, the
    output is schema- and semantically validated; a failure abstains.
    """

    def __init__(self, vendor: str, model: str, script: list[ScriptEntry]) -> None:
        self.vendor = vendor
        self.model = model
        self._script = list(script)
        self.prompts: list[tuple[str, str]] = []

    def call(
        self,
        system: str,
        user: str,
        schema: Mapping[str, Any],
        name: str,
        *,
        semantic_validator: SemanticValidator | None = None,
        normalizer: Any = None,
    ) -> PanelistResult:
        """Return the next scripted answer after the same schema and semantic checks as the live client; scripted abstains and exhaustion raise ``PanelistAbstained``."""
        self.prompts.append((system, user))
        index = len(self.prompts) - 1
        if index >= len(self._script):
            raise PanelistAbstained("script_exhausted")
        entry = self._script[index]
        if isinstance(entry, PanelistAbstained):
            raise entry
        if entry == ABSTAIN:
            raise PanelistAbstained("scripted_abstain")
        output = dict(entry(user)) if callable(entry) else dict(entry)
        normalized: list[str] = []
        try:
            jsonschema.validate(output, schema)
            if normalizer is not None:
                output, normalized = normalizer(output)
            if semantic_validator is not None:
                semantic_validator(output)
        except jsonschema.ValidationError as exc:
            raise PanelistAbstained("schema_invalid", exc.message) from exc
        except ValueError as exc:
            raise PanelistAbstained("semantic_invalid", str(exc)) from exc
        return PanelistResult(output=output, elapsed_ms=1, usage={"prompt_tokens": 1, "completion_tokens": 1}, normalized=tuple(normalized))
