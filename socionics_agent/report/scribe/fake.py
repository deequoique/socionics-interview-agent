"""Offline scribe for tests and the notebook.

``FakeScribe`` drives the *real* MCP server and the real loop; only the model
is scripted. ``ScriptedCompletions`` is the scripted model; tests can also
build their own with :func:`tool_call_response` / :func:`text_response`.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from types import SimpleNamespace
from typing import Any

from ... import locale
from .loop import ScribeLoop
from .result import ScribeResult
from .schema import SUBMIT_TOOL_NAME

__all__ = ["FakeScribe", "ScriptedCompletions", "text_response", "tool_call_response"]


_FAKE_TEXT = {
    "zh": {
        "profile": "{type} 的类型画像与模型 A 功能位次一致。",
        "search": "检索到的理论段落支持该判断的依据。",
        "summary": "评审团围绕该类型的证据进行了讨论。",
    },
    "en": {
        "profile": "The type profile of {type} is consistent with its Model A function positions.",
        "search": "The retrieved theory passages support the grounds for this judgement.",
        "summary": "The panel discussed the evidence for this type.",
    },
}


def tool_call_response(*calls: tuple[str, Mapping[str, Any]], content: str | None = None) -> Any:
    """A chat completion whose message calls ``(name, arguments)`` tools."""

    tool_calls = [
        SimpleNamespace(id=f"call_{index}", function=SimpleNamespace(name=name, arguments=json.dumps(args, ensure_ascii=False)))
        for index, (name, args) in enumerate(calls)
    ]
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=tool_calls))], usage=None)


def text_response(text: str) -> Any:
    """A plain-text completion in the shape the loop expects, for scripting model replies in tests."""
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text, tool_calls=None))], usage=None)


def _tool_result_ids(messages: list[dict[str, Any]]) -> list[str]:
    ids: list[str] = []
    for message in messages:
        if message["role"] != "tool":
            continue
        try:
            payload = json.loads(message["content"])
        except ValueError:
            continue
        for passage in payload.get("passages", ()) if isinstance(payload, dict) else ():
            if passage["id"] not in ids:
                ids.append(passage["id"])
    return ids


class ScriptedCompletions:
    """Fixed script: profile lookup, a search, then submit two claims citing what came back."""

    def __init__(self, scribe_input: Mapping[str, Any]) -> None:
        self._input = scribe_input
        self.requests: list[dict[str, Any]] = []

    def create(self, **request: Any) -> Any:
        """Replay a fixed run: fetch the verdict type's profile, search once, then submit a basis citing the returned passage ids."""
        self.requests.append({"tools": request["tools"], "messages": list(request["messages"])})
        step = len(self.requests)
        verdict_type = self._input["verdict"]["type"]
        first_claim = next(iter(self._input["reasons"]), {}).get("claim_zh", "")
        if step == 1:
            return tool_call_response(("get_type_profile", {"type": verdict_type}))
        if step == 2:
            return tool_call_response(("search_theory", {"query": f"{verdict_type} {first_claim}", "k": 3}))
        ids = _tool_result_ids(request["messages"])
        profile_id, search_ids = ids[0], ids[1:]
        text = locale.pick(_FAKE_TEXT)
        basis = [{"claim_zh": text["profile"].format(type=verdict_type), "passage_ids": [profile_id]}]
        if search_ids:
            basis.append({"claim_zh": text["search"], "passage_ids": search_ids[:2]})
        summary = text["summary"] if self._input["changes"] or self._input["panel_theory_claims"] else ""
        return tool_call_response((SUBMIT_TOOL_NAME, {"theory_basis": basis, "discussion_summary_zh": summary}))


class FakeScribe:
    """Same ``run(scribe_input) -> ScribeResult`` interface as ``LiveScribe``."""

    vendor = "fake"
    model = "fake-scribe"

    def __init__(self, completions_factory: Callable[[Mapping[str, Any]], Any] = ScriptedCompletions) -> None:
        self._factory = completions_factory
        self.completions: Any = None

    def run(self, scribe_input: Mapping[str, Any]) -> ScribeResult:
        """Run the real scribe loop with a scripted model built from this input."""
        self.completions = self._factory(scribe_input)
        return ScribeLoop(self.completions, self.vendor, self.model).run(scribe_input)
