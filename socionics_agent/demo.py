"""Live demo harness for ``notebooks/CA6123_demo.ipynb`` (exists only for the notebook and its tests).

Drives the real web app in-process through ``fastapi.testclient``: the provider
interviewer, analyst, router and guardrail judge, the real review panel and the
real scribe over the MCP server. A persona (``data/demo/*.json``) supplies only
the user's side. It needs the model key from ``.env`` and makes real calls;
there is no offline or scripted fallback.

Runs use a temporary web/checkpoint directory, so nothing under ``data/`` is touched.
"""

from __future__ import annotations

import io
import json
import os
import time
from collections.abc import Callable
from contextlib import redirect_stderr
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import config, locale

DEMO_DIR = Path(__file__).resolve().parents[1] / "data" / "demo"
_CSRF = {"X-Requested-With": "soc-web"}
_KEY_HELP = (
    "The demo calls real models. Put a model key in .env (copy .env.example): "
    "SOCIONICS_SILICONFLOW_API_KEY=<key>, OPENAI_BASE_URL=https://api.siliconflow.cn/v1, "
    "SOCIONICS_OPENAI_MODEL=deepseek-ai/DeepSeek-V4.1-Flash, SOCIONICS_OPENAI_STRUCTURED_OUTPUT=chat."
)


def load_persona(name: str) -> dict[str, Any]:
    """``name`` is a file stem under ``data/demo`` (for example ``persona-1-hiker``)."""

    return json.loads((DEMO_DIR / f"{name}.json").read_text(encoding="utf-8"))


def require_key() -> None:
    """Load ``.env`` and stop with a clear message when no model key is available."""

    config.load_local_env()
    if config.api_key() is None or config.siliconflow_api_key() is None:
        raise RuntimeError(_KEY_HELP)


@dataclass
class Reply:
    """One exchange in a demo run: what the persona said, the AI's answer and any options it offered."""

    user: str
    assistant: str
    options: list[str]


class DemoSession:
    """One persona's interview through the real app. Every request carries the language header."""

    def __init__(self, persona: dict[str, Any], workdir: Path, *, language: str = "en") -> None:
        require_key()
        from fastapi.testclient import TestClient

        from .web.app import create_app
        from .web.senders import LogCodeSender
        from .web.settings import WebSettings

        self.persona = persona
        self.language = locale.normalize(language)
        self._headers = {**_CSRF, "X-Socionics-Language": self.language}
        self._checkpoint_dir = workdir / "checkpoints"
        os.environ["SOCIONICS_INTERVIEW_ADAPTER"] = "openai"
        os.environ["SOCIONICS_REPORT_ENABLED"] = "1"
        # A fixed throwaway secret keeps the app from printing its "one-time secret" notice.
        os.environ.setdefault("SOCIONICS_WEB_SECRET", "demo-secret-not-for-production")
        self._activate()
        web_dir = workdir / "web"
        settings = WebSettings(host="127.0.0.1", port=8000, web_dir=web_dir, db_path=web_dir / "app.sqlite3")
        sender = LogCodeSender()
        self.app = create_app(settings, code_sender=sender)
        self.client = TestClient(self.app)
        contact = f"{persona['persona_id']}@example.com"
        with redirect_stderr(io.StringIO()):  # the log sender also prints the code to stderr
            self.client.post("/api/auth/code", json={"contact": contact}, headers=self._headers)
        _contact, code = sender.sent[-1]
        self.client.post("/api/auth/verify", headers=self._headers,
                         json={"contact": contact, "code": code, "consent_version": config.consent_version()})
        self.run_id = self.client.post("/api/runs", headers=self._headers).json()["run_id"]
        self._count = 0

    def _activate(self) -> None:
        """Several sessions can be open at once; the checkpoint directory is process-wide state."""

        os.environ["SOCIONICS_CHECKPOINT_DIR"] = str(self._checkpoint_dir)

    def _get(self, suffix: str = "") -> dict[str, Any]:
        self._activate()
        return self.client.get(f"/api/runs/{self.run_id}{suffix}", headers=self._headers).json()

    @staticmethod
    def _wait(predicate: Callable[[], bool], timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.5)
        raise TimeoutError("demo run did not settle")

    def turns(self) -> list[dict[str, Any]]:
        """The run's transcript turns as the web API returns them."""
        return self._get("/transcript")["turns"]

    def opening(self) -> dict[str, Any]:
        """Wait (up to 120 s) for the AI's opening message and return it."""
        self._wait(lambda: bool(self.turns()), 120)
        return self.turns()[0]

    def _post(self, text: str, **extra: Any) -> None:
        self._activate()
        self._count += 1
        body = {"text": text, "client_turn_id": f"demo-{self._count}", **extra}
        resp = self.client.post(f"/api/runs/{self.run_id}/turns", json=body, headers=self._headers)
        assert resp.status_code in (200, 202), resp.text

    def _settle(self, before: int, timeout: float = 180) -> dict[str, Any]:
        """Wait until the AI has added a message and the run is idle."""

        self._wait(lambda: len(self.turns()) > before and not self._get()["busy"], timeout)
        return self.turns()[-1]

    def say(self, text: str, answer_kind: str = "free") -> Reply:
        """Send one user message, wait for the AI's reply and return it."""

        before = len(self.turns())
        self._post(text, answer_kind=answer_kind)
        last = self._settle(before)
        return Reply(text, last["text"], list(last.get("options") or []))

    def play_interview(self) -> list[Reply]:
        """Play every scripted interview step of the persona in order and return the replies."""
        return [self.say(step["say"], step["answer_kind"]) for step in self.persona["interview"]]

    def finish(self) -> dict[str, Any]:
        """Ask to finish; returns the review the AI presents."""

        self._activate()
        self.client.post(f"/api/runs/{self.run_id}/finish", headers=self._headers)
        self._wait(lambda: self._get()["runtime_status"] == "awaiting_final_review" and not self._get()["busy"], 180)
        return self._get("/transcript")["review"]

    def run_review(self) -> list[Reply]:
        """Apply the persona's review step: remove an item (by 1-based position, only if two or more are listed), then the typed correction."""

        steps, replies = self.persona["review"], []
        items = [i for i in (self._get("/transcript")["review"] or {}).get("items", []) if not i.get("removed")]
        if steps.get("remove_item") and len(items) >= 2:
            replies.append(self._review_turn(f":review_remove {items[steps['remove_item'] - 1]['item_id']}"))
        if steps.get("correction"):
            replies.append(self._review_turn(steps["correction"]))
        return replies

    def _review_turn(self, text: str) -> Reply:
        before = len(self.turns())
        self._post(text)
        last = self._settle(before)
        return Reply(text, last["text"], [])

    def confirm_and_get_report(self, timeout: float = 900) -> dict[str, Any]:
        """Confirm the review, then poll until the report is ready and return it.

        Raises ``RuntimeError`` if generation failed (HTTP 409) and ``TimeoutError`` after ``timeout`` seconds.
        """
        self._post(":review_confirm")

        def ready() -> bool:
            self._activate()
            status = self.client.get(f"/api/runs/{self.run_id}/report", headers=self._headers).status_code
            if status == 409:
                raise RuntimeError("report generation failed")
            return status == 200

        self._wait(ready, timeout)
        return self.client.get(f"/api/runs/{self.run_id}/report", headers=self._headers).json()

    def trace(self) -> dict[str, Any]:
        """The run's content-free trace, as served to the web UI."""
        return self._get("/trace")

    def close(self) -> None:
        """Shut down the app's run registry and report runner so no background threads outlive the demo."""
        self.app.state.run_registry.close_all()
        self.app.state.report_runner.close()


__all__ = ["DEMO_DIR", "DemoSession", "Reply", "load_persona", "require_key"]
